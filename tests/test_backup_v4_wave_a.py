"""V4 Wave A — deep verification must never trust stat identity.

Every case is a disposable negative witness: a valid SQLite database whose
bytes changed while size and mtime stayed put, an unstable file, an unreadable
payload, and a historical proof that must not become a destructive
authorization. No production storage is touched.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor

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


def workspace(tmp_path, profiles=(1,)):
    data = tmp_path / "data"
    data.mkdir()
    active = None
    for pid in profiles:
        name = ("local_data_v15.db" if pid == 1
                else f"local_data_v15_p{pid}.db")
        path = data / name
        make_db(str(path), [f"note {pid}"], pid)
        if pid == 1:
            active = str(path)
    return data, active


def cfg(**kw):
    base = dict(include_attachments=True, include_audio=False)
    base.update(kw)
    return backup_config.BackupConfig(**base)


def publish(active, root):
    return db_backup.publish_set(active, cfg=cfg(), root=str(root))


def sha256(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def alter_note_in_place(path):
    """Change a note body inside valid SQLite without changing file size."""
    stat = os.stat(path)
    before = sha256(path)
    con = sqlite3.connect(path)
    try:
        old = con.execute(
            "SELECT content FROM temp_presets_v2 WHERE slot=0").fetchone()[0]
        con.execute("UPDATE temp_presets_v2 SET content=? WHERE slot=0",
                    ("X" * len(old),))
        con.commit()
    finally:
        con.close()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    return stat, before, sha256(path)


# --- the reproduced P0-A exploit ------------------------------------------


def test_same_size_same_mtime_valid_sqlite_alteration_is_detected(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = publish(active, root)
    assert info["state"] == db_backup.VERIFIED, info
    path = info["generations"][0]["path"]

    stat, before, after = alter_note_in_place(path)
    assert os.path.getsize(path) == stat.st_size
    assert os.stat(path).st_mtime_ns == stat.st_mtime_ns
    assert after != before, "the witness must actually change the bytes"

    verdict = db_backup.verify_generation(path, deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert verdict["content_check"] == "hashed"
    assert any("content hash" in p for p in verdict["problems"])

    assert db_backup.verify_set(str(root), info["set_id"],
                                deep=True)["state"] == db_backup.CORRUPT

    health = db_backup.package_status(str(root), deep=True)
    assert health["healthy"] is False
    assert health["state"] == db_backup.CORRUPT
    assert health["verification_basis"] == "current"

    light = db_backup.package_status(str(root))
    assert light["deep"] is False
    assert light["healthy"] is False
    assert light["verification_basis"] == "structural"


def test_same_size_same_mtime_whole_file_replacement_is_detected(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = publish(active, root)
    path = info["generations"][0]["path"]
    stat = os.stat(path)

    replacement = str(tmp_path / "replacement.db")
    with open(path, "rb") as src, open(replacement, "wb") as dst:
        dst.write(src.read())
    alter_note_in_place(replacement)
    os.replace(replacement, path)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert os.path.getsize(path) == stat.st_size

    verdict = db_backup.verify_generation(path, deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert verdict["content_check"] == "hashed"


def test_a_changed_setting_with_valid_integrity_check_is_detected(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = publish(active, root)
    path = info["generations"][0]["path"]
    stat = os.stat(path)
    before = sha256(path)

    con = sqlite3.connect(path)
    try:
        con.execute("UPDATE settings SET value='2' WHERE key='profile_id'")
        con.commit()
    finally:
        con.close()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    ok, _detail = db_backup.verify(path)
    assert ok is True, "the witness must remain structurally valid"
    assert sha256(path) != before

    verdict = db_backup.verify_generation(path, deep=True)
    assert verdict["state"] == db_backup.CORRUPT


# --- structured non-success instead of a false VERIFIED --------------------


def test_a_hash_read_failure_is_a_structured_non_success(tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = publish(active, root)
    path = info["generations"][0]["path"]

    def refuse(_path):
        raise OSError("simulated read failure")

    monkeypatch.setattr(db_backup, "sha256_file", refuse)
    verdict = db_backup.verify_generation(path, deep=True)
    assert verdict["state"] != db_backup.VERIFIED
    assert verdict["content_check"] == "failed"
    assert any("could not be read" in p for p in verdict["problems"])

    monkeypatch.setattr(db_backup, "sha256_file", sha256)
    assert db_backup.verify_generation(path, deep=True)["state"] == \
        db_backup.VERIFIED


def test_a_file_that_moves_during_verification_is_stale(tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = publish(active, root)
    path = info["generations"][0]["path"]
    real = db_backup.sha256_file

    def moving_hash(target):
        digest = real(target)
        stat = os.stat(target)
        os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns + 10_000_000))
        return digest

    monkeypatch.setattr(db_backup, "sha256_file", moving_hash)
    verdict = db_backup.verify_generation(path, deep=True)
    assert verdict["state"] == db_backup.STALE
    assert verdict["content_check"] == "failed"
    assert any("kept changing" in p for p in verdict["problems"])


def test_a_same_bytes_replacement_during_verification_is_stale(
        tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = publish(active, root)
    path = info["generations"][0]["path"]
    stat = os.stat(path)
    copy_path = str(tmp_path / "identical-copy.db")
    with open(path, "rb") as src, open(copy_path, "wb") as dst:
        dst.write(src.read())
    os.utime(copy_path, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    real = db_backup.sha256_file

    def replacing_hash(target):
        digest = real(target)
        os.replace(copy_path, target)
        os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        return digest

    monkeypatch.setattr(db_backup, "sha256_file", replacing_hash)
    verdict = db_backup.verify_generation(path, deep=True)
    assert verdict["state"] == db_backup.STALE
    assert any("replaced" in p for p in verdict["problems"])


def test_concurrent_generation_verification_is_consistent(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = publish(active, root)
    path = info["generations"][0]["path"]
    wanted = info["generations"][0]["sha256"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        verdicts = list(pool.map(
            lambda _i: db_backup.verify_generation(path, deep=True),
            range(16)))

    assert {v["state"] for v in verdicts} == {db_backup.VERIFIED}
    assert {v["sha256"] for v in verdicts} == {wanted}


# --- evidence semantics ----------------------------------------------------


def test_structural_verdict_never_claims_hashing(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = publish(active, root)
    verdict = db_backup.verify_generation(
        info["generations"][0]["path"], deep=False)
    assert verdict["state"] == db_backup.STRUCTURAL_OK
    assert verdict["content_check"] == "none"
    assert verdict["verification_basis"] == "structural"
    assert verdict["sha256"] is None


def test_a_cached_query_is_historical_and_never_current_verified(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = publish(active, root)
    path = info["generations"][0]["path"]

    cached = db_backup.verify_generation(path, deep=True, use_cache=True)
    assert cached["state"] == db_backup.HISTORICALLY_VERIFIED
    assert cached["state"] != db_backup.VERIFIED
    assert cached["content_check"] == "cached"
    assert cached["verification_basis"] == "historical"

    # The set-level gate ignores the historical path and hashes anyway.
    assert db_backup.verify_set(str(root), info["set_id"],
                                deep=True)["state"] == db_backup.VERIFIED


def test_a_historical_proof_cannot_authorize_retention(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    # Three verified anchors: the safety floor for one profile. The forged
    # stat identity belongs to the NEWEST one, so a cached proof would make it
    # the anchor and retire the oldest healthy copy.
    first = publish(active, root)
    time.sleep(1.05)
    second = publish(active, root)
    time.sleep(1.05)
    newest = publish(active, root)
    first_gen = first["generations"][0]["path"]
    second_gen = second["generations"][0]["path"]
    newest_gen = newest["generations"][0]["path"]

    stat, _before, _after = alter_note_in_place(newest_gen)
    assert os.path.getsize(newest_gen) == stat.st_size

    # The recorded proof still matches the forged stat identity; it must be
    # reported as historical only.
    cached = db_backup.verify_generation(newest_gen, deep=True, use_cache=True)
    assert cached["state"] == db_backup.HISTORICALLY_VERIFIED
    assert cached["content_check"] == "cached"

    result = db_backup.prune(
        str(root), backup_config.BackupConfig(**TIGHT),
        now=time.time() + 400 * 86400)

    assert os.path.isfile(first_gen), (
        "the oldest healthy copy must survive: it is one of the two current "
        "recovery anchors once the forged newest is refused")
    assert os.path.isfile(second_gen)
    assert os.path.isfile(newest_gen), (
        "a suspect generation is preserved as evidence")
    assert first_gen not in result["pruned"]
    assert second_gen not in result["pruned"]
    assert newest_gen not in result["pruned"]
    assert any("deep verification" in r for r in result["refusals"])


def test_a_current_payload_still_verifies_and_reports_its_basis(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = publish(active, root)
    path = info["generations"][0]["path"]

    verdict = db_backup.verify_generation(path, deep=True)
    assert verdict["state"] == db_backup.VERIFIED
    assert verdict["content_check"] == "hashed"
    assert verdict["verification_basis"] == "current"
    assert verdict["sha256"] == info["generations"][0]["sha256"]
    assert verdict["hash_sha256"] == verdict["sha256"]

    health = db_backup.package_status(str(root), deep=True)
    assert health["healthy"] is True
    assert health["state"] == db_backup.VERIFIED
