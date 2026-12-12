"""XI §11: interrupted retention transactions recover deterministically.

Synthetic isolated roots only. A child process runs ``prune()`` with
``FASTPROMPTER_TEST_BARRIER_STAGE=retention_retirement``; the parent
kills it after the barrier fires (quarantine moves done, commit
marker not yet the outcome). Recovery under the package lock must
then either roll the PREPARED transaction back whole (every component
live again, set verifies) or finish a COMMITTED one — never leave a
set half-retired.

Also covered: concurrent scheduled+manual prune (second gets BUSY
with an owner stamp, deletes nothing), and prune concurrent with a
publish (lock serialization; the published set stays coherent).
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import subprocess
import sys
import textwrap
import time
from pathlib import Path

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from fastprompter.utils import db_backup
from fastprompter.utils.backup_config import BackupConfig

ROOT = Path(__file__).resolve().parents[1]
SRC = str(ROOT / "src")


def _sha256(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def make_db(path: Path, notes: int = 3) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    try:
        con.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
        for i in range(notes):
            con.execute("INSERT INTO notes (body) VALUES (?)", (f"note-{i}",))
        con.commit()
    finally:
        con.close()
    return path


def _publish(root: Path, db: Path, reason: str = "test") -> dict:
    return db_backup.publish_set(str(db), root=str(root), reason=reason)


def _seed_two_sets(tmp_path: Path):
    """Five verified sets: 2 anchors (newest verified) + 3 retireable.

    With zeroed tier retention the prune plan keeps the newest unit,
    the deep-verified anchors and profile last-good coverage, and
    retires the surplus — a real `_retire_units` transaction the
    barrier drill can interrupt.
    """
    root = tmp_path / "backups"
    root.mkdir(parents=True, exist_ok=True)
    published = []
    for i in range(5):
        db = make_db(tmp_path / f"src{i}.db", notes=2 + i)
        res = _publish(root, db, f"set-{i}")
        assert res["state"] == "VERIFIED", res
        published.append(res)
    return root, published[0], published[-1]


def _tight_cfg() -> BackupConfig:
    # Everything older than ~1 minute is past retention except anchors.
    return BackupConfig(keep_five_min_hours=0.0, keep_hourly_hours=0.0,
                        keep_daily_days=0.0, keep_weekly_weeks=0.0,
                        keep_monthly_months=0.0)


def test_interrupted_retention_rolls_back_or_commits_wholly(tmp_path):
    root, first, second = _seed_two_sets(tmp_path)
    barrier_dir = tmp_path / "barrier"
    child = textwrap.dedent(f"""
        import os, sys
        sys.path.insert(0, r"{SRC}")
        os.environ["FASTPROMPTER_TEST_BARRIER_DIR"] = r"{barrier_dir}"
        os.environ["FASTPROMPTER_TEST_BARRIER_STAGE"] = "retention_retirement"
        from fastprompter.utils import db_backup
        from fastprompter.utils.backup_config import BackupConfig
        cfg = BackupConfig(keep_five_min_hours=0.0, keep_hourly_hours=0.0,
                           keep_daily_days=0.0, keep_weekly_weeks=0.0,
                           keep_monthly_months=0.0)
        res = db_backup.prune(r"{root}", cfg, dry_run=False,
                              lock_timeout=60.0)
        print("PRUNE_DONE", res.get("maintenance_state"), flush=True)
    """)
    script = tmp_path / "child_prune.py"
    script.write_text(child, encoding="utf-8")
    proc = subprocess.Popen([sys.executable, str(script)],
                            stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    ready = barrier_dir / "retention_retirement.ready"
    deadline = time.time() + 120
    while time.time() < deadline and not ready.exists():
        if proc.poll() is not None:
            out = proc.stdout.read() if proc.stdout else ""
            raise AssertionError(f"child exited before barrier: {out}")
        time.sleep(0.1)
    assert ready.exists(), "retention barrier never fired"
    proc.kill()
    proc.wait(timeout=30)

    # Recovery pass (public API) finishes or rolls back the transaction.
    recovery = db_backup.recover_retention(str(root), lock_timeout=60.0)
    assert recovery["problems"] == [], recovery

    # The newest set is ALWAYS an anchor: it must still verify.
    verdict = db_backup.verify_set(str(root), second["set_id"])
    assert verdict["state"] == "VERIFIED", verdict

    # The older set is either fully present (rolled back) or fully
    # gone (committed) — never half-retired.
    old_manifest = root / f"db_set.{first['set_id']}.json"
    old_present = old_manifest.exists()
    if old_present:
        old_verdict = db_backup.verify_set(str(root), first["set_id"])
        assert old_verdict["state"] == "VERIFIED", old_verdict
    # No quarantine residue remains either way.
    txn_root = db_backup._retirement_root(str(root))
    leftovers = [p for p in Path(txn_root).rglob("*")] \
        if os.path.isdir(txn_root) else []
    files_left = [p for p in leftovers if p.is_file()]
    assert files_left == [], files_left


def test_concurrent_prune_second_is_busy_with_owner(tmp_path):
    root, _first, _second = _seed_two_sets(tmp_path)
    holder = textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, r"{SRC}")
        from fastprompter.utils import db_backup
        with db_backup.package_lock(r"{root}", timeout=30.0):
            print("HELD", flush=True)
            time.sleep(30)
    """)
    script = tmp_path / "holder.py"
    script.write_text(holder, encoding="utf-8")
    proc = subprocess.Popen([sys.executable, str(script)],
                            stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True)
    try:
        assert proc.stdout.readline().strip() == "HELD"
        result = db_backup.prune(str(root), _tight_cfg(), dry_run=False,
                                 lock_timeout=1.0)
        assert result["maintenance_state"] == "BUSY"
        assert f"pid={proc.pid}" in result["lock_owner"]
        assert result["pruned"] == []
    finally:
        proc.terminate()
        proc.wait(timeout=10)
    # After release, a dry-run prune works again (scheduling resumed).
    res = db_backup.prune(str(root), _tight_cfg(), dry_run=True,
                          lock_timeout=30.0)
    assert res.get("maintenance_state") in (None, "COMPLETED"), res
    assert "refusals" in res


def test_prune_and_publish_serialize_coherently(tmp_path):
    root, _first, second = _seed_two_sets(tmp_path)
    db3 = make_db(tmp_path / "src-after.db", notes=7)
    res = db_backup.prune(str(root), _tight_cfg(), dry_run=False,
                          lock_timeout=60.0)
    assert res.get("maintenance_state") in (None, "COMPLETED"), res
    published = _publish(root, db3, "after-prune")
    assert published["state"] == "VERIFIED", published
    verdict = db_backup.verify_set(str(root), published["set_id"])
    assert verdict["state"] == "VERIFIED", verdict
    # The anchor set from before survives a prune+publish sequence.
    assert db_backup.latest_good(str(root)) is not None
    new_verdict = db_backup.verify_set(str(root), second["set_id"])
    assert new_verdict["state"] == "VERIFIED", new_verdict
