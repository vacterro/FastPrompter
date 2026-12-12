"""V4 Wave G — capture states and snapshot consistency are told truthfully.

A requested attachment scan is not a completed capture. The package records
whether the source was complete, honestly empty, missing, inaccessible or
skipped as unsafe, and whether the source changed between the database and
attachment snapshots.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

import pytest

from fastprompter.utils import backup_config, db_backup


def make_db(path, profile_id=1):
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE temp_presets_v2 (category TEXT, slot INTEGER,"
                    " content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE archive_temp_presets_v2 (category TEXT,"
                    " slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("INSERT INTO temp_presets_v2 VALUES ('Code',0,'note')")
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
        make_db(str(path), pid)
        if pid == 1:
            active = str(path)
    return data, active


def cfg(**kw):
    base = dict(include_attachments=True, include_audio=False)
    base.update(kw)
    return backup_config.BackupConfig(**base)


def publish(active, root):
    return db_backup.publish_set(active, cfg=cfg(), root=str(root))


def inventory_of(info):
    with open(info["attachments"]["inventory"], encoding="utf-8") as handle:
        return json.load(handle)


def manifest_of(info):
    with open(info["manifest"], encoding="utf-8") as handle:
        return json.load(handle)


def make_directory_junction(link: str, target: str) -> bool:
    """Create a directory junction without requiring admin rights."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        pass
    proc = subprocess.run(["cmd", "/c", "mklink", "/J", link, target],
                          capture_output=True, text=True)
    return proc.returncode == 0 and os.path.isdir(link)


# --- capture states --------------------------------------------------------


def test_an_absent_files_tree_is_an_empty_complete_capture(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = publish(active, root)
    assert info["state"] == db_backup.VERIFIED, info
    scope = inventory_of(info)["capture_scope"]
    assert scope["files_scan"] == "empty"
    assert scope["skipped_count"] == 0
    coverage = info["coverage"]
    attachments = next(item for item in coverage["items"]
                       if item["item"] == "attachments")
    assert attachments["included"] is True


def test_an_empty_files_tree_is_a_complete_capture(tmp_path):
    data, active = workspace(tmp_path)
    (data / "files").mkdir()
    root = tmp_path / "gen"
    info = publish(active, root)
    assert info["state"] == db_backup.VERIFIED, info
    assert inventory_of(info)["capture_scope"]["files_scan"] == "empty"


def test_a_files_path_that_is_not_a_directory_is_missing(tmp_path):
    data, active = workspace(tmp_path)
    (data / "files").write_text("not a directory", encoding="utf-8")
    root = tmp_path / "gen"
    info = publish(active, root)
    assert info["state"] == db_backup.PARTIAL
    assert inventory_of(info)["capture_scope"]["files_scan"] == "missing"
    coverage = info["coverage"]
    attachments = next(item for item in coverage["items"]
                       if item["item"] == "attachments")
    assert attachments["included"] is False
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.PARTIAL


def test_a_junctioned_files_root_is_skipped_not_complete(tmp_path):
    data, active = workspace(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "payload.bin").write_bytes(b"outside")
    if not make_directory_junction(str(data / "files"), str(outside)):
        pytest.skip("directory junctions are not available here")

    root = tmp_path / "gen"
    info = publish(active, root)
    assert info["state"] == db_backup.PARTIAL
    scope = inventory_of(info)["capture_scope"]
    assert scope["files_scan"] == "skipped_unsafe"
    assert scope["skipped_count"] >= 1
    assert "files/" in scope["skipped"][0]["path"]
    assert not any("payload.bin" in rel for rel in
                   inventory_of(info)["files"]), (
        "no byte from outside the data directory may be captured")


def test_audio_policy_is_recorded_honestly(tmp_path):
    data, active = workspace(tmp_path)
    (data / "audio.db").write_bytes(b"audio bytes")
    root = tmp_path / "gen"
    with_audio = db_backup.publish_set(
        active, cfg=cfg(include_audio=True), root=str(root))
    inventory = inventory_of(with_audio)
    assert "audio.db" in inventory["files"]
    assert inventory["capture_scope"]["include_audio"] is True
    audio_item = next(item for item in with_audio["coverage"]["items"]
                      if item["item"] == "user_audio")
    assert audio_item["included"] is True

    import time
    time.sleep(1.05)
    without_audio = db_backup.publish_set(
        active, cfg=cfg(include_audio=False), root=str(root))
    assert "audio.db" not in inventory_of(without_audio)["files"]
    audio_item = next(item for item in without_audio["coverage"]["items"]
                      if item["item"] == "user_audio")
    assert audio_item["included"] is False


# --- snapshot consistency --------------------------------------------------


def _mutating_publish(monkeypatch, mutate):
    real = db_backup.store_attachments

    def wrapper(*args, **kwargs):
        result = real(*args, **kwargs)
        mutate()
        return result

    monkeypatch.setattr(db_backup, "store_attachments", wrapper)


def test_a_source_mutation_during_attachment_capture_is_detected(
        tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    (data / "files").mkdir()
    (data / "files" / "a.txt").write_text("a", encoding="utf-8")

    def mutate():
        con = sqlite3.connect(active)
        try:
            con.execute("UPDATE temp_presets_v2 SET content='CHANGED' "
                        "WHERE slot=0")
            con.commit()
        finally:
            con.close()

    _mutating_publish(monkeypatch, mutate)
    root = tmp_path / "gen"
    info = publish(active, root)
    assert info["state"] == db_backup.PARTIAL
    consistency = manifest_of(info)["capture_consistency"]
    assert consistency["consistent"] is False
    assert consistency["window"] == "databases-then-attachments"
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.PARTIAL
    assert any("changing source" in p for p in verdict["problems"])
    target = tmp_path / "clean" / "data"
    with pytest.raises(db_backup.BackupRefused):
        db_backup.recover_set(str(root), info["set_id"], str(target))


def test_a_registry_change_during_capture_is_detected(tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    (data / "profiles.json").write_text("[]", encoding="utf-8")
    (data / "files").mkdir()

    def mutate():
        (data / "profiles.json").write_text('[{"id": 1}]', encoding="utf-8")

    _mutating_publish(monkeypatch, mutate)
    root = tmp_path / "gen"
    info = publish(active, root)
    assert info["state"] == db_backup.PARTIAL
    consistency = manifest_of(info)["capture_consistency"]
    assert consistency["registry_changed"] is True
    assert consistency["consistent"] is False


def test_a_profile_created_during_capture_is_detected(tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    (data / "files").mkdir()

    def mutate():
        make_db(str(data / "local_data_v15_p2.db"), 2)

    _mutating_publish(monkeypatch, mutate)
    root = tmp_path / "gen"
    info = publish(active, root)
    assert info["state"] == db_backup.PARTIAL
    consistency = manifest_of(info)["capture_consistency"]
    assert consistency["profile_set_changed"] is True
    assert consistency["consistent"] is False


def test_a_coherent_capture_is_verified_and_recoverable(tmp_path):
    data, active = workspace(tmp_path)
    (data / "files").mkdir()
    (data / "files" / "a.txt").write_text("a", encoding="utf-8")
    root = tmp_path / "gen"
    info = publish(active, root)
    assert info["state"] == db_backup.VERIFIED, info
    consistency = manifest_of(info)["capture_consistency"]
    assert consistency["consistent"] is True
    assert consistency["profile_set_changed"] is False
    assert consistency["registry_changed"] is False
    target = tmp_path / "clean" / "data"
    result = db_backup.recover_set(str(root), info["set_id"], str(target))
    assert result["installation_verified"] is True


def test_verify_set_honors_a_forged_inconsistent_capture(tmp_path):
    data, active = workspace(tmp_path)
    (data / "files").mkdir()
    (data / "files" / "a.txt").write_text("a", encoding="utf-8")
    root = tmp_path / "gen"
    info = publish(active, root)
    manifest = manifest_of(info)
    manifest["capture_consistency"]["consistent"] = False
    with open(info["manifest"], "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=2)
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.PARTIAL
    assert any("not coherent" in p for p in verdict["problems"])
