"""T-1538 wave H -- deterministic disaster-recovery drills on disposable data.

Every drill builds its own synthetic installation. No production database,
audio file or installed binary is touched. Semantic equivalence is checked by
reading the recovered SQLite rows, not by asserting that files exist.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time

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


def cfg(**kw):
    base = dict(include_attachments=True, include_audio=False)
    base.update(kw)
    return backup_config.BackupConfig(**base)


def publish(active, root):
    return db_backup.publish_set(active, cfg=cfg(), root=str(root))


def notes_in(path):
    con = sqlite3.connect(str(path))
    try:
        return [row[0] for row in con.execute(
            "SELECT content FROM temp_presets_v2 ORDER BY slot")]
    finally:
        con.close()


def recover(root, set_id, target):
    return db_backup.recover_set(str(root), set_id, str(target))


# A: the notes vanish from the live store, the package still restores them.
def test_a_all_but_the_first_note_vanish_and_recovery_restores_all(tmp_path):
    data, active = workspace(tmp_path, notes=("keep", "lost two", "lost three"))
    root = tmp_path / "gen"
    info = publish(active, root)
    assert info["state"] == db_backup.VERIFIED, info

    con = sqlite3.connect(active)
    try:
        con.execute("DELETE FROM temp_presets_v2 WHERE slot > 0")
        con.commit()
    finally:
        con.close()

    target = tmp_path / "clean" / "data"
    result = recover(root, info["set_id"], target)
    assert result["installation_verified"] is True
    assert notes_in(target / "local_data_v15.db") == \
        ["keep", "lost two", "lost three"]
    assert (target / "files" / "a.txt").read_bytes() == b"attachment payload"


# B: a corrupted primary database does not corrupt the generation.
def test_b_a_corrupted_primary_database_does_not_touch_the_package(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = publish(active, root)
    with open(active, "r+b") as handle:
        handle.write(b"X" * 32)

    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.VERIFIED, verdict["problems"]
    target = tmp_path / "clean" / "data"
    recover(root, info["set_id"], target)
    assert notes_in(target / "local_data_v15.db") == ["note one", "note two"]


# C/P: the live data directory disappears; recovery does not need it.
def test_c_and_p_recovery_works_after_the_live_data_directory_is_deleted(
        tmp_path):
    import shutil
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = publish(active, root)
    shutil.rmtree(data)

    target = tmp_path / "clean" / "data"
    result = recover(root, info["set_id"], target)
    assert result["installation_verified"] is True
    assert notes_in(target / "local_data_v15.db") == ["note one", "note two"]


# D: a missing attachment blob invalidates the package and refuses recovery.
def test_d_a_missing_attachment_blob_refuses_recovery(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = publish(active, root)
    inventory = info["attachments"]["inventory"]
    with open(inventory, encoding="utf-8") as handle:
        blobs = list(json.load(handle)["files"].values())
    digest = blobs[0]["sha256"]
    os.remove(os.path.join(db_backup._blob_root(str(root)), digest))

    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    with pytest.raises(db_backup.BackupRefused):
        recover(root, info["set_id"], tmp_path / "clean" / "data")


# E: a corrupted inventory is refused, not guessed about.
def test_e_a_corrupted_inventory_refuses_recovery(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = publish(active, root)
    with open(info["attachments"]["inventory"], "w", encoding="utf-8") as handle:
        handle.write("{not json")

    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    with pytest.raises(db_backup.BackupRefused):
        recover(root, info["set_id"], tmp_path / "clean" / "data")


# F: an interrupted publication leaves the destination as it was.
def test_f_an_interrupted_publication_leaves_the_destination_unchanged(
        tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = publish(active, root)
    target = tmp_path / "clean" / "data"
    target.mkdir(parents=True)
    sentinel = target / "sentinel.txt"
    sentinel.write_text("untouched")

    real_replace = db_backup.os.replace

    def failing(source, destination):
        if str(destination) == str(target):
            raise OSError("simulated crash before publication")
        return real_replace(source, destination)

    monkeypatch.setattr(db_backup.os, "replace", failing)
    with pytest.raises(db_backup.BackupRefused):
        recover(root, info["set_id"], target)

    assert sentinel.read_text() == "untouched"
    assert target.is_dir()
    assert not [name for name in os.listdir(target) if "recovery" in name]


# G: a failed retention move restores every component of the unit.
def test_g_an_interrupted_retention_transaction_keeps_the_whole_set(
        tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    publish(active, root)
    time.sleep(1.05)
    second = publish(active, root)
    assert second["state"] == db_backup.VERIFIED
    time.sleep(1.05)
    third = publish(active, root)
    assert third["state"] == db_backup.VERIFIED

    real_move = db_backup._move_to_quarantine
    seen = {"count": 0}

    def failing(source, destination):
        seen["count"] += 1
        if seen["count"] == 2:
            raise OSError("simulated move failure")
        return real_move(source, destination)

    monkeypatch.setattr(db_backup, "_move_to_quarantine", failing)
    cfg_tight = backup_config.BackupConfig(**TIGHT,
                                           include_attachments=True,
                                           include_audio=False)
    result = db_backup.prune(str(root), cfg_tight, now=time.time() + 400 * 86400)

    assert result["retired_units"] == []
    assert any("aborted" in reason for reason in result["refusals"])
    verdict = db_backup.verify_set(str(root), third["set_id"], deep=True)
    assert verdict["state"] == db_backup.VERIFIED, verdict["problems"]


# H: an unavailable secondary degrades the mirror, never the primary.
def test_h_an_unavailable_secondary_degrades_only_the_mirror(tmp_path):
    data, active = workspace(tmp_path)
    primary = tmp_path / "primary"
    occupied = tmp_path / "secondary"
    occupied.write_text("not a directory")
    config = cfg(primary_dir=str(primary), secondary_dir=str(occupied))

    info = db_backup.publish_set(active, cfg=config, root=str(primary))
    assert info["state"] == db_backup.VERIFIED, info
    assert info["mirror"]["state"] in ("degraded", "failed", "error")
    verdict = db_backup.verify_set(str(primary), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.VERIFIED


# I: a publication failure after the generations leaves no set manifest.
def test_i_a_failed_set_commit_publishes_no_unverified_set(tmp_path,
                                                           monkeypatch):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    real = db_backup._atomic_json
    calls = {"sets": 0}

    def failing(path, payload):
        if str(path).startswith(str(root)) and str(path).endswith(".json"):
            calls["sets"] += 1
            raise OSError("simulated disk full")
        return real(path, payload)

    monkeypatch.setattr(db_backup, "_atomic_json", failing)
    with pytest.raises(OSError):
        publish(active, root)
    assert calls["sets"] >= 1
    assert not [name for name in os.listdir(root)
                if name.startswith(db_backup.SET_PREFIX)]


# O: backup configuration survives a save/load restart.
def test_o_backup_configuration_survives_a_restart(tmp_path):
    # The config file lives in the installed storage context. Writing it into
    # the shared session sandbox leaks include_attachments=False into every
    # later test in the same pytest process (observed: a mass-delete
    # checkpoint in test_app_smoke refused for missing attachments). This
    # drill is about one config's round trip, so it owns a disposable context.
    from fastprompter.utils.storage_context import (
        create_sandbox,
        current_context,
        install,
    )

    previous = current_context()
    install(create_sandbox("dr-config-restart"))
    try:
        config = backup_config.BackupConfig(
            primary_dir=str(tmp_path / "p"),
            secondary_dir=str(tmp_path / "s"),
            interval_seconds=321, include_attachments=False,
            include_audio=True, keep_daily_days=7)
        backup_config.save(config)
        loaded = backup_config.load()
        assert loaded.primary_dir == config.primary_dir
        assert loaded.secondary_dir == config.secondary_dir
        assert loaded.interval_seconds == 321
        assert loaded.include_attachments is False
        assert loaded.include_audio is True
        assert loaded.keep_daily_days == 7
        # An unchanged shared config must still be in force after this drill.
    finally:
        install(previous)
