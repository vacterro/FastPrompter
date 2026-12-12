"""T-1539 V7 wave F -- native child-process crash drills.

The V4/V5 controls simulate a crash by writing the on-disk state a crash
would leave.  That is useful, but it cannot prove what a terminated process
actually leaves behind.  These drills start a real child process, stop it at
a deterministic barrier between two durable steps, and then prove from the
surviving bytes that the last known good package still verifies and still
restores every note and attachment.

Every database, package root and recovery target is disposable under
``tmp_path``.  No production file is read or written.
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


def notes_in(path):
    con = sqlite3.connect(str(path))
    try:
        return [row[0] for row in con.execute(
            "SELECT content FROM temp_presets_v2 ORDER BY slot")]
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


def config(**kw):
    base = dict(include_attachments=True, include_audio=False)
    base.update(kw)
    return backup_config.BackupConfig(**base)


def _child_script(action: str) -> str:
    return textwrap.dedent(f"""
        import json
        import sys
        import time
        sys.path.insert(0, {str(Path(__file__).resolve().parents[1] / 'src')!r})
        from fastprompter.utils import backup_config, db_backup

        active = sys.argv[1]
        root = sys.argv[2]
        if {action!r} == "publish":
            cfg = backup_config.BackupConfig(
                include_attachments=True, include_audio=False)
            result = db_backup.publish_set(active, cfg=cfg, root=root)
        else:
            cfg = backup_config.BackupConfig(
                keep_five_min_hours=0.0001, keep_hourly_hours=0.0001,
                keep_daily_days=0.0001, keep_weekly_weeks=0.0001,
                keep_monthly_months=0.0001,
                include_attachments=True, include_audio=False)
            result = db_backup.prune(
                root, cfg, now=time.time() + 400 * 86400)
        print(json.dumps(result, sort_keys=True))
    """)


def _run_to_barrier(tmp_path, action, stage, active, root, timeout=90.0):
    barrier = tmp_path / "barrier"
    barrier.mkdir()
    env = dict(os.environ)
    env["FASTPROMPTER_TEST_BARRIER_DIR"] = str(barrier)
    env["FASTPROMPTER_TEST_BARRIER_STAGE"] = stage
    env.pop("FASTPROMPTER_TEST_MODE", None)
    env.pop("FASTPROMPTER_SANDBOX_ROOT", None)
    env.pop("FASTPROMPTER_SANDBOX_ID", None)
    env.pop("PYTEST_CURRENT_TEST", None)
    proc = subprocess.Popen(
        [sys.executable, "-c", _child_script(action), str(active), str(root)],
        cwd=str(Path(__file__).resolve().parents[1]),
        env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True)
    ready = barrier / f"{stage}.ready"
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            if ready.is_file():
                proc.kill()
                stdout, stderr = proc.communicate(timeout=30)
                return stdout, stderr
            if proc.poll() is not None:
                stdout, stderr = proc.communicate()
                pytest.fail(
                    f"child exited before barrier {stage}: "
                    f"{(stderr or stdout)[-2000:]}")
            time.sleep(0.05)
        proc.kill()
        proc.communicate(timeout=30)
        pytest.fail(f"child never reached barrier {stage}")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=30)


def _verify_and_restore(root, set_id, tmp_path, expected_notes):
    verdict = db_backup.verify_set(str(root), set_id, deep=True)
    assert verdict["state"] == db_backup.VERIFIED, verdict["problems"]
    target = tmp_path / f"clean-{set_id}"
    result = db_backup.recover_set(str(root), set_id, str(target))
    assert result["installation_verified"] is True, result
    assert notes_in(target / "local_data_v15.db") == expected_notes
    assert (target / "files" / "a.txt").read_bytes() == b"attachment payload"


@pytest.mark.parametrize("stage", [
    "prepare",
    "directory_rename",
    "generation_manifest",
    "manifest_publish",
    "durable_commit",
    "cleanup",
])
def test_a_native_kill_between_durable_steps_keeps_the_last_good_set(
        tmp_path, stage):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    first = db_backup.publish_set(active, cfg=config(), root=str(root))
    assert first["state"] == db_backup.VERIFIED, first
    # A second publication is the operation that gets killed.
    _, stderr = _run_to_barrier(tmp_path, "publish", stage, active, root)
    assert stderr == "" or "Traceback" not in stderr, stderr

    # A dead child releases the OS package lock; recovery may now inspect it.
    db_backup.recover_retention(str(root))
    _verify_and_restore(root, first["set_id"], tmp_path, ["note one", "note two"])
    # The interrupted operation must never make the first set disappear.
    generation = root / first["generations"][0]["generation"]
    assert db_backup.read_manifest(str(generation))["sha256"] == \
        first["generations"][0]["sha256"]


@pytest.mark.parametrize("stage,expect_whole_rollback", [
    ("retention_retirement", True),
    ("retention_gc", False),
])
def test_a_native_kill_during_retention_keeps_the_last_good_set(
        tmp_path, stage, expect_whole_rollback):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    ids = []
    for _index in range(3):
        info = db_backup.publish_set(active, cfg=config(), root=str(root))
        assert info["state"] == db_backup.VERIFIED, info
        ids.append(info["set_id"])
        time.sleep(1.05)

    _run_to_barrier(tmp_path, "prune", stage, active, root)
    db_backup.recover_retention(str(root))
    survivors = ids if expect_whole_rollback else ids[-2:]
    for set_id in survivors:
        verdict = db_backup.verify_set(str(root), set_id, deep=True)
        assert verdict["state"] == db_backup.VERIFIED, (set_id,
                                                        verdict["problems"])
    _verify_and_restore(root, ids[-1], tmp_path, ["note one", "note two"])


def _current_user_sid() -> str:
    """This process user's SID, for an unambiguous ACL principal.

    A bare ``USERNAME`` is ambiguous whenever the machine name and the user
    name agree case-insensitively: ``icacls /deny "vacster:..."`` then resolves
    the token as the nonexistent principal ``VACSTER\\`` -- it reports success,
    the deny ACE lands on nobody, and the write it was supposed to refuse
    succeeds. The SID form ``*S-1-5-...`` names exactly one principal.
    """
    proc = subprocess.run(
        ["whoami", "/user", "/fo", "csv", "/nh"],
        capture_output=True, text=True)
    if proc.returncode != 0:
        return ""
    fields = [f.strip().strip('"') for f in proc.stdout.strip().split(",")]
    return next((f for f in fields if f.upper().startswith("S-1-")), "")


@pytest.mark.skipif(os.name != "nt", reason="Windows ACL contract")
def test_a_real_acl_denial_refuses_backup_and_a_retry_succeeds(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    first = db_backup.publish_set(active, cfg=config(), root=str(root))
    assert first["state"] == db_backup.VERIFIED, first
    sid = _current_user_sid()
    if not sid:
        pytest.skip("no user SID for icacls")
    principal = f"*{sid}"
    deny = subprocess.run(
        ["icacls", str(root), "/deny", f"{principal}:(OI)(CI)(W)"],
        capture_output=True, text=True)
    if deny.returncode != 0:
        pytest.skip(f"icacls deny unavailable: {deny.stderr.strip()[:200]}")
    try:
        with pytest.raises(Exception):
            db_backup.publish_set(active, cfg=config(), root=str(root))
    finally:
        removed = subprocess.run(
            ["icacls", str(root), "/remove:d", principal],
            capture_output=True, text=True)
        if removed.returncode != 0:
            pytest.fail(f"could not remove the deny ACL: "
                        f"{removed.stderr.strip()[:300]}")
    _verify_and_restore(root, first["set_id"], tmp_path, ["note one", "note two"])
    retry = db_backup.publish_set(active, cfg=config(), root=str(root))
    assert retry["state"] == db_backup.VERIFIED, retry


@pytest.mark.skipif(os.name != "nt", reason="Windows byte-range lock")
def test_a_real_os_lock_makes_retention_refuse_instead_of_waiting(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    first = db_backup.publish_set(active, cfg=config(), root=str(root))
    assert first["state"] == db_backup.VERIFIED, first
    lock_path = root / ".fp-package.lock"
    ready = tmp_path / "lock.ready"
    script = textwrap.dedent("""
        import msvcrt
        import os
        import sys
        import time
        fd = os.open(sys.argv[1], os.O_CREAT | os.O_RDWR)
        if os.fstat(fd).st_size == 0:
            os.write(fd, b"x")
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        with open(sys.argv[2], "w", encoding="utf-8") as handle:
            handle.write("locked")
        time.sleep(60)
    """)
    holder = subprocess.Popen([sys.executable, "-c", script,
                               str(lock_path), str(ready)])
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not ready.is_file():
            if holder.poll() is not None:
                pytest.fail("lock holder exited before signalling")
            time.sleep(0.05)
        assert ready.is_file(), "lock holder never acquired the OS lock"
        with pytest.raises(db_backup.RestoreBusy):
            with db_backup.package_lock(str(root), timeout=0.5):
                pass
        result = db_backup.prune(
            str(root),
            backup_config.BackupConfig(**TIGHT, include_attachments=True,
                                       include_audio=False),
            now=time.time() + 400 * 86400, lock_timeout=0.5)
        assert result["refusals"], result
    finally:
        holder.kill()
        holder.communicate(timeout=30)
    _verify_and_restore(root, first["set_id"], tmp_path, ["note one", "note two"])


@pytest.mark.skipif(os.name != "nt", reason="Windows subst namespace")
def test_a_real_disconnected_destination_keeps_the_last_good_set(tmp_path):
    subst = subprocess.run(["subst"], capture_output=True, text=True)
    if subst.returncode != 0:
        pytest.skip("subst is unavailable")
    used = {line.split(":", 1)[0].strip().upper()
            for line in subst.stdout.splitlines() if ":" in line}
    letter = next((name for name in "ZYXWVU"
                   if name not in used and not os.path.exists(f"{name}:\\")),
                  None)
    if letter is None:
        pytest.skip("no free drive letter for subst")
    volume = tmp_path / "volume"
    volume.mkdir()
    drive = f"{letter}:"
    added = subprocess.run(["subst", drive, str(volume)],
                           capture_output=True, text=True)
    if added.returncode != 0:
        pytest.skip(f"subst mapping failed: {added.stderr.strip()[:200]}")
    root = Path(f"{drive}/gen")
    try:
        data, active = workspace(tmp_path)
        first = db_backup.publish_set(active, cfg=config(), root=str(root))
        assert first["state"] == db_backup.VERIFIED, first

        barrier = tmp_path / "barrier"
        barrier.mkdir()
        env = dict(os.environ)
        env["FASTPROMPTER_TEST_BARRIER_DIR"] = str(barrier)
        env["FASTPROMPTER_TEST_BARRIER_STAGE"] = "prepare"
        for name in ("FASTPROMPTER_TEST_MODE", "FASTPROMPTER_SANDBOX_ROOT",
                     "FASTPROMPTER_SANDBOX_ID", "PYTEST_CURRENT_TEST"):
            env.pop(name, None)
        proc = subprocess.Popen(
            [sys.executable, "-c", _child_script("publish"),
             str(active), str(root)],
            cwd=str(Path(__file__).resolve().parents[1]), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            ready = barrier / "prepare.ready"
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline and not ready.is_file():
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
            assert ready.is_file(), "child never reached the prepare barrier"
            removed = subprocess.run(["subst", drive, "/D"],
                                     capture_output=True, text=True)
            assert removed.returncode == 0, removed.stderr
            (barrier / "prepare.release").write_text("go", encoding="utf-8")
            stdout, stderr = proc.communicate(timeout=120)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=30)
        assert proc.returncode != 0, (stdout, stderr)
    finally:
        subprocess.run(["subst", drive, "/D"], capture_output=True, text=True)
    remapped = subprocess.run(["subst", drive, str(volume)],
                              capture_output=True, text=True)
    assert remapped.returncode == 0, remapped.stderr
    try:
        _verify_and_restore(root, first["set_id"], tmp_path,
                            ["note one", "note two"])
    finally:
        subprocess.run(["subst", drive, "/D"], capture_output=True, text=True)


def _recover_child_script() -> str:
    return textwrap.dedent(f"""
        import json
        import sys
        sys.path.insert(0, {str(Path(__file__).resolve().parents[1] / 'src')!r})
        from fastprompter.utils import db_backup

        root, set_id, target = sys.argv[1], sys.argv[2], sys.argv[3]
        result = db_backup.recover_set(root, set_id, target)
        print(json.dumps(result, sort_keys=True))
    """)


def _run_recover_to_barrier(tmp_path, stage, root, set_id, target,
                            timeout=120.0):
    barrier = tmp_path / "barrier-recover"
    barrier.mkdir()
    env = dict(os.environ)
    env["FASTPROMPTER_TEST_BARRIER_DIR"] = str(barrier)
    env["FASTPROMPTER_TEST_BARRIER_STAGE"] = stage
    for name in ("FASTPROMPTER_TEST_MODE", "FASTPROMPTER_SANDBOX_ROOT",
                 "FASTPROMPTER_SANDBOX_ID", "PYTEST_CURRENT_TEST"):
        env.pop(name, None)
    proc = subprocess.Popen(
        [sys.executable, "-c", _recover_child_script(), str(root),
         str(set_id), str(target)],
        cwd=str(Path(__file__).resolve().parents[1]), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    ready = barrier / f"{stage}.ready"
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            if ready.is_file():
                return proc, barrier
            if proc.poll() is not None:
                stdout, stderr = proc.communicate()
                pytest.fail(
                    f"recover child exited before barrier: "
                    f"{(stderr or stdout)[-2000:]}")
            time.sleep(0.05)
        proc.kill()
        proc.communicate(timeout=30)
        pytest.fail(f"recover child never reached barrier {stage}")
    except BaseException:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=30)
        raise


def test_concurrent_retention_refuses_while_restore_holds_the_package(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    ids = []
    for _index in range(3):
        info = db_backup.publish_set(active, cfg=config(), root=str(root))
        assert info["state"] == db_backup.VERIFIED, info
        ids.append(info["set_id"])
        time.sleep(1.05)

    target = tmp_path / "clean" / "data"
    proc, barrier = _run_recover_to_barrier(
        tmp_path, "restore_locked", root, ids[-1], target)
    try:
        refusal = db_backup.prune(
            str(root),
            backup_config.BackupConfig(**TIGHT, include_attachments=True,
                                       include_audio=False),
            now=time.time() + 400 * 86400, lock_timeout=0.5)
        assert refusal["refusals"], refusal
        assert refusal.get("retired_units", []) == [], refusal
        assert refusal.get("pruned", []) == [], refusal
        (barrier / "restore_locked.release").write_text("go", encoding="utf-8")
        stdout, stderr = proc.communicate(timeout=120)
        assert proc.returncode == 0, (stdout, stderr)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=30)
    assert notes_in(target / "local_data_v15.db") == ["note one", "note two"]
    assert (target / "files" / "a.txt").read_bytes() == b"attachment payload"
    verdict = db_backup.verify_set(str(root), ids[-1], deep=True)
    assert verdict["state"] == db_backup.VERIFIED, verdict["problems"]


def _run_publish_to_barrier(tmp_path, stage, active, root, timeout=120.0):
    barrier = tmp_path / "barrier-publish"
    barrier.mkdir()
    env = dict(os.environ)
    env["FASTPROMPTER_TEST_BARRIER_DIR"] = str(barrier)
    env["FASTPROMPTER_TEST_BARRIER_STAGE"] = stage
    for name in ("FASTPROMPTER_TEST_MODE", "FASTPROMPTER_SANDBOX_ROOT",
                 "FASTPROMPTER_SANDBOX_ID", "PYTEST_CURRENT_TEST"):
        env.pop(name, None)
    proc = subprocess.Popen(
        [sys.executable, "-c", _child_script("publish"), str(active), str(root)],
        cwd=str(Path(__file__).resolve().parents[1]), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    ready = barrier / f"{stage}.ready"
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            if ready.is_file():
                return proc, barrier
            if proc.poll() is not None:
                stdout, stderr = proc.communicate()
                pytest.fail(
                    f"publish child exited before barrier: "
                    f"{(stderr or stdout)[-2000:]}")
            time.sleep(0.05)
        proc.kill()
        proc.communicate(timeout=30)
        pytest.fail(f"publish child never reached barrier {stage}")
    except BaseException:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=30)
        raise


def test_an_attachment_modified_during_capture_cannot_verify(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    proc, barrier = _run_publish_to_barrier(
        tmp_path, "attachment_hash", active, root)
    try:
        (data / "files" / "a.txt").write_bytes(b"changed during capture")
        (barrier / "attachment_hash.release").write_text("go", encoding="utf-8")
        stdout, stderr = proc.communicate(timeout=120)
        assert proc.returncode == 0, (stdout, stderr)
        result = json.loads(stdout)
        assert result["state"] != db_backup.VERIFIED, result
        assert result["manifest_data"]["capture_consistency"][
            "attachments_consistent"] is False, result
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=30)
