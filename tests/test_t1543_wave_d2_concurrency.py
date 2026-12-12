"""T-1543 Wave D2 -- real concurrent restore vs retention and retry drills.

The existing native drill proves retention refuses while a restore holds the
package lock. V10 requires the inverse and the interrupted case too:

* retention owns the package -> a restore refuses promptly instead of waiting
  behind a 15-minute maintenance pass or reading partially retired data;
* a retention process killed between quarantine and commit -> restore refuses,
  the next maintenance pass rolls the transaction back, and the same restore
  then succeeds with exact notes and attachment bytes;
* a failed restore publishes nothing, releases the lock, and a retry works.

Both operations run in separate child processes, so the lock and the on-disk
transaction are real OS objects, not thread-local stand-ins.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from fastprompter.utils import backup_config, db_backup

TIGHT = dict(keep_five_min_hours=0.0001, keep_hourly_hours=0.0001,
             keep_daily_days=0.0001, keep_weekly_weeks=0.0001,
             keep_monthly_months=0.0001)


def make_db(path, notes, profile_id=1):
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE temp_presets_v2 (category TEXT, slot INTEGER,"
                    " content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE archive_temp_presets_v2 (category TEXT,"
                    " slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        for slot, text in enumerate(notes):
            con.execute("INSERT INTO temp_presets_v2 VALUES ('Code',?,?)",
                        (slot, text))
        con.execute("INSERT INTO settings VALUES ('profile_id',?)",
                    (str(profile_id),))
        con.commit()
    finally:
        con.close()


def workspace(tmp_path, notes=("note one", "note two")):
    data = tmp_path / "data"
    data.mkdir()
    active = data / "local_data_v15.db"
    make_db(str(active), list(notes))
    (data / "files").mkdir()
    (data / "files" / "a.txt").write_bytes(b"attachment payload")
    return data, str(active)


def config():
    return backup_config.BackupConfig(include_attachments=True,
                                      include_audio=False)


def tight():
    return backup_config.BackupConfig(**TIGHT, include_attachments=True,
                                      include_audio=False)


def notes_in(path):
    con = sqlite3.connect(str(path))
    try:
        return [row[0] for row in con.execute(
            "SELECT content FROM temp_presets_v2 ORDER BY slot")]
    finally:
        con.close()


def publish_sets(active, root, count=3):
    ids = []
    for _index in range(count):
        info = db_backup.publish_set(active, cfg=config(), root=str(root))
        assert info["state"] == db_backup.VERIFIED, info
        ids.append(info["set_id"])
        time.sleep(1.05)
    return ids


def _child_script() -> str:
    return textwrap.dedent(f"""
        import json, sys, time
        sys.path.insert(0, {str(Path(__file__).resolve().parents[1] / 'src')!r})
        from fastprompter.utils import backup_config, db_backup
        cfg = backup_config.BackupConfig(**{TIGHT!r},
            include_attachments=True, include_audio=False)
        result = db_backup.prune(sys.argv[1], cfg,
                                 now=time.time() + 400 * 86400)
        print(json.dumps(result, sort_keys=True))
    """)


def _run_prune_to_barrier(tmp_path, root, timeout=120.0):
    barrier = tmp_path / "barrier-prune"
    barrier.mkdir()
    env = dict(os.environ)
    env["FASTPROMPTER_TEST_BARRIER_DIR"] = str(barrier)
    env["FASTPROMPTER_TEST_BARRIER_STAGE"] = "retention_retirement"
    for name in ("FASTPROMPTER_TEST_MODE", "FASTPROMPTER_SANDBOX_ROOT",
                 "FASTPROMPTER_SANDBOX_ID", "PYTEST_CURRENT_TEST"):
        env.pop(name, None)
    proc = subprocess.Popen(
        [sys.executable, "-c", _child_script(), str(root)],
        cwd=str(Path(__file__).resolve().parents[1]), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    ready = barrier / "retention_retirement.ready"
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            if ready.is_file():
                return proc, barrier
            if proc.poll() is not None:
                stdout, stderr = proc.communicate()
                pytest.fail(f"prune child exited before barrier: "
                            f"{(stderr or stdout)[-2000:]}")
            time.sleep(0.05)
        proc.kill()
        proc.communicate(timeout=30)
        pytest.fail("prune child never reached the retirement barrier")
    finally:
        if proc.poll() is None and not ready.is_file():
            proc.kill()
            proc.communicate(timeout=30)


def _planned_victim(root):
    now = time.time() + 400 * 86400
    plan = db_backup.prune(str(root), tight(), now=now, dry_run=True)
    sets = [unit.split("set:", 1)[1] for unit in plan.get("would_retire") or []
            if unit.startswith("set:")]
    assert sets, plan
    return sets[0]


def test_restore_refuses_promptly_while_retention_owns_the_package(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    ids = publish_sets(active, root)
    victim = _planned_victim(root)
    assert victim in ids

    proc, barrier = _run_prune_to_barrier(tmp_path, root)
    try:
        target = tmp_path / "restore-during-prune"
        started = time.monotonic()
        with pytest.raises(db_backup.RestoreBusy):
            db_backup.recover_set(str(root), victim, str(target),
                                  lock_timeout=0.5)
        assert time.monotonic() - started < 10.0
        assert not target.exists()
        (barrier / "retention_retirement.release").write_text(
            "go", encoding="utf-8")
        stdout, stderr = proc.communicate(timeout=180)
        assert proc.returncode == 0, (stdout, stderr)
        result = json.loads(stdout)
        assert result["retired_units"], result
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=30)

    # The retired set is gone as a unit; the newest set still verifies and
    # restores, so retention did not take the last good package.
    with pytest.raises(db_backup.BackupRefused):
        db_backup.recover_set(str(root), victim,
                              str(tmp_path / "restore-victim"))
    survivor = ids[-1]
    assert db_backup.verify_set(
        str(root), survivor, deep=True)["state"] == db_backup.VERIFIED
    target = tmp_path / "restore-survivor"
    db_backup.recover_set(str(root), survivor, str(target))
    assert notes_in(target / "local_data_v15.db") == ["note one", "note two"]
    assert (target / "files" / "a.txt").read_bytes() == b"attachment payload"


def test_interrupted_retention_blocks_restore_then_rolls_back_and_retries(
        tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    ids = publish_sets(active, root)
    victim = _planned_victim(root)
    assert victim in ids

    proc, barrier = _run_prune_to_barrier(tmp_path, root)
    try:
        # The child is killed AFTER components moved to quarantine and BEFORE
        # the commit marker: a real interrupted retention transaction.
        proc.kill()
        proc.communicate(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=30)

    target = tmp_path / "restore-partial"
    with pytest.raises(db_backup.BackupRefused) as refused:
        db_backup.recover_set(str(root), victim, str(target), lock_timeout=5.0)
    assert refused.value.code in ("no_manifest", "package_not_verified"), \
        refused.value.code
    assert not target.exists()

    recovery = db_backup.recover_retention(str(root))
    assert recovery["preserved"] == 0, recovery
    assert recovery["recovered"] > 0, recovery
    assert db_backup.verify_set(
        str(root), victim, deep=True)["state"] == db_backup.VERIFIED

    recovered = db_backup.recover_set(str(root), victim, str(target))
    assert recovered["installation_verified"] is True
    assert notes_in(target / "local_data_v15.db") == ["note one", "note two"]
    assert (target / "files" / "a.txt").read_bytes() == b"attachment payload"


def test_failed_restore_publishes_nothing_and_releases_the_lock(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=config(), root=str(root))
    occupied = tmp_path / "occupied"
    occupied.write_bytes(b"not a directory")
    with pytest.raises((OSError, db_backup.BackupRefused)):
        db_backup.recover_set(str(root), info["set_id"], str(occupied),
                              lock_timeout=5.0)
    assert occupied.read_bytes() == b"not a directory"
    target = tmp_path / "clean-retry"
    result = db_backup.recover_set(str(root), info["set_id"], str(target),
                                   lock_timeout=5.0)
    assert result["installation_verified"] is True
    assert notes_in(target / "local_data_v15.db") == ["note one", "note two"]
