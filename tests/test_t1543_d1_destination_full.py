"""T-1543 Wave D1 -- native destination-full / quota exhaustion drill.

The V7 matrix could not exercise a full destination: no disposable small
volume was available and filling the operator's disk is forbidden. This test
creates a 32 MB fixed VHD in the system temp directory, formats it, mounts it
at an empty folder, and proves on the REAL filesystem that:

* a publish that needs more space refuses with an actionable
  ``destination_full`` error instead of publishing a partial package;
* the last known good set still verifies and restores every note/attachment;
* no staging debris is left behind by the failed write;
* a clean-install recovery whose payload does not fit refuses before writing
  anything into the destination;
* when the fault disappears, the same publish and recovery succeed.

The drill is skipped unless the session is elevated (diskpart) and the volume
really reports the expected small size. It never touches an existing volume:
the VHD is created in a fresh temp directory and detached in teardown.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from fastprompter.utils import backup_config, db_backup


def _is_admin() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:                                    # noqa: BLE001
        return False


def _diskpart(script: str, timeout: float = 180.0) -> subprocess.CompletedProcess:
    return subprocess.run(["diskpart"], input=script, text=True,
                          capture_output=True, timeout=timeout)


def _wait_for_volume(path: str, timeout: float = 10.0) -> int:
    deadline = time.monotonic() + timeout
    last = 0
    while time.monotonic() < deadline:
        try:
            usage = shutil.disk_usage(path)
        except OSError:
            usage = None
        if usage is not None:
            last = usage.total
            if usage.total > 0:
                return usage.total
        time.sleep(0.2)
    return last


@pytest.fixture()
def small_volume():
    if os.name != "nt" or not _is_admin():
        pytest.skip("a disposable VHD requires an elevated Windows session")
    base = tempfile.mkdtemp(prefix="fp-t1543-vhd-")
    vhd = os.path.join(base, "small.vhd")
    mnt = os.path.join(base, "mount")
    os.makedirs(mnt)
    script = (
        f'create vdisk file="{vhd}" maximum=32 type=fixed\n'
        f'select vdisk file="{vhd}"\n'
        "attach vdisk\n"
        "create partition primary\n"
        "format fs=ntfs quick label=FPFULL\n"
        f'assign mount="{mnt}"\n'
        "exit\n"
    )
    result = _diskpart(script)
    total = _wait_for_volume(mnt)
    if not (20 * 1024 * 1024 <= total <= 64 * 1024 * 1024):
        _diskpart(f'select vdisk file="{vhd}"\ndetach vdisk\nexit\n')
        shutil.rmtree(base, ignore_errors=True)
        pytest.skip("disposable VHD unavailable: "
                    f"{(result.stdout or result.stderr or '')[-600:]}")
    try:
        yield mnt
    finally:
        _diskpart(f'select vdisk file="{vhd}"\ndetach vdisk\nexit\n')
        time.sleep(0.5)
        shutil.rmtree(base, ignore_errors=True)


def make_workspace(tmp_path, with_attachment=True):
    data = tmp_path / "data"
    data.mkdir()
    active = data / "local_data_v15.db"
    con = sqlite3.connect(str(active))
    try:
        con.execute("CREATE TABLE temp_presets_v2 (category TEXT, slot INTEGER,"
                    " content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE archive_temp_presets_v2 (category TEXT,"
                    " slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("INSERT INTO temp_presets_v2 VALUES ('Code',0,'note one')")
        con.execute("INSERT INTO temp_presets_v2 VALUES ('Code',1,'note two')")
        con.execute("INSERT INTO settings VALUES ('profile_id','1')")
        con.commit()
    finally:
        con.close()
    (data / "files").mkdir()
    if with_attachment:
        (data / "files" / "a.txt").write_bytes(b"attachment payload")
    return data, str(active)


def notes_in(path):
    con = sqlite3.connect(str(path))
    try:
        return [row[0] for row in con.execute(
            "SELECT content FROM temp_presets_v2 ORDER BY slot")]
    finally:
        con.close()


def config():
    return backup_config.BackupConfig(include_attachments=True,
                                      include_audio=False)


def fill_to(mnt, reserve: int) -> str:
    filler = os.path.join(mnt, "filler.bin")
    chunk = b"\0" * (1 << 20)
    with open(filler, "wb") as handle:
        for _ in range(64):
            free = shutil.disk_usage(mnt).free
            if free <= reserve:
                break
            size = min(len(chunk), free - reserve)
            if size <= 0:
                break
            try:
                handle.write(chunk[:size])
                handle.flush()
                os.fsync(handle.fileno())
            except OSError:
                break
    return filler


def test_a_real_full_destination_refuses_cleanly_and_retry_succeeds(
        small_volume, tmp_path):
    mnt = small_volume
    data, active = make_workspace(tmp_path)
    root = os.path.join(mnt, "gen")
    cfg = config()

    first = db_backup.publish_set(active, cfg=cfg, root=root)
    assert first["state"] == db_backup.VERIFIED, first
    assert db_backup.verify_set(
        root, first["set_id"], deep=True)["state"] == db_backup.VERIFIED

    filler = fill_to(mnt, reserve=1_500_000)
    assert shutil.disk_usage(mnt).free < 2_000_000

    (data / "files" / "large.bin").write_bytes(b"L" * (8 << 20))
    second = db_backup.publish_set(active, cfg=cfg, root=root)
    assert second["state"] != db_backup.VERIFIED, second["state"]
    assert second["failures"], second
    errors = " ".join(str(item.get("error") or "")
                      for item in second["failures"])
    assert "destination_full" in errors, errors
    assert "Free space" in errors, errors
    assert "files/large.bin" in errors, errors
    assert db_backup.verify_set(
        root, second["set_id"], deep=True)["state"] != db_backup.VERIFIED

    # Last known good set survived and restores every note plus attachment.
    verdict = db_backup.verify_set(root, first["set_id"], deep=True)
    assert verdict["state"] == db_backup.VERIFIED, verdict["problems"]
    recovered = db_backup.recover_set(
        root, first["set_id"], str(tmp_path / "restore-first"))
    assert recovered["installation_verified"] is True
    first_target = tmp_path / "restore-first"
    assert notes_in(first_target / "local_data_v15.db") == [
        "note one", "note two"]
    assert (first_target / "files" / "a.txt").read_bytes() == \
        b"attachment payload"

    blob_root = os.path.join(root, "attachments", "blobs")
    assert [name for name in os.listdir(blob_root)
            if name.startswith(".staging-")] == []

    # Fault disappears: the same publish now succeeds and restores the body.
    os.remove(filler)
    third = db_backup.publish_set(active, cfg=cfg, root=root)
    assert third["state"] == db_backup.VERIFIED, third
    assert db_backup.verify_set(
        root, third["set_id"], deep=True)["state"] == db_backup.VERIFIED
    target = tmp_path / "restore-third"
    recovered = db_backup.recover_set(root, third["set_id"], str(target))
    assert recovered["installation_verified"] is True
    assert (target / "files" / "large.bin").read_bytes() == b"L" * (8 << 20)

    # Recovery whose payload does not fit refuses BEFORE writing a target.
    blocker = fill_to(mnt, reserve=64 * 1024)
    full_target = os.path.join(mnt, "restore-no-space")
    with pytest.raises(db_backup.BackupRefused) as refused:
        db_backup.recover_set(root, third["set_id"], full_target)
    assert refused.value.code == "destination_full"
    assert not os.path.exists(full_target)
    os.remove(blocker)
