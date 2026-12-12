"""V4 Wave E — checkpoint admission and the destructive-operation contract.

The typed operation floor is a minimum: an explicit scope can strengthen it but
never shrink it, the checkpoint must verify the package's actual bytes now, and
the record binds the exact operation, source database, profile set and storage
root it was taken for.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

import pytest

from fastprompter.utils import backup_config, db_backup


def make_db(path):
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE temp_presets_v2 (category TEXT, slot INTEGER,"
                    " content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE archive_temp_presets_v2 (category TEXT,"
                    " slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("INSERT INTO temp_presets_v2 VALUES ('Code',0,'note')")
        con.execute("INSERT INTO settings VALUES ('profile_id','1')")
        con.commit()
    finally:
        con.close()


def workspace(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    active = str(data / "local_data_v15.db")
    make_db(active)
    return data, active


def cfg(**kw):
    base = dict(include_attachments=True, include_audio=False)
    base.update(kw)
    return backup_config.BackupConfig(**base)


# --- the safety floor is a minimum, never a ceiling -----------------------


def test_an_explicit_scope_cannot_weaken_the_mass_delete_floor(tmp_path):
    data, active = workspace(tmp_path)
    with pytest.raises(db_backup.CheckpointCoverage) as exc:
        db_backup.checkpoint(active, "mass-delete",
                             cfg=cfg(include_attachments=False),
                             scope=["profile_databases"])
    assert set(exc.value.missing) >= {"attachments", "local_files"}


def test_an_explicit_scope_can_strengthen_the_migration_floor(tmp_path):
    data, active = workspace(tmp_path)
    (data / "files").mkdir()
    (data / "files" / "a.txt").write_text("a", encoding="utf-8")
    info = db_backup.checkpoint(
        active, "migration", cfg=cfg(),
        scope=["attachments", "local_files"])
    assert info["checkpoint"]["required_items"] == sorted([
        "profile_databases", "backup_configuration",
        "attachments", "local_files"])
    assert info["scope"] == db_backup.SCOPE_COMPLETE


def test_an_unknown_scope_item_is_refused(tmp_path):
    data, active = workspace(tmp_path)
    with pytest.raises(ValueError):
        db_backup.checkpoint(active, "restore", cfg=cfg(),
                             scope=["not_a_coverage_item"])


# --- current bytes, not a recorded status --------------------------------


def test_a_checkpoint_reverifies_the_actual_bytes(tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    real = db_backup.publish_set

    def corrupt_after_publish(*args, **kwargs):
        info = real(*args, **kwargs)
        victim = info["generations"][0]["path"]
        stat = os.stat(victim)
        con = sqlite3.connect(victim)
        try:
            con.execute("UPDATE temp_presets_v2 SET content='EVIL' "
                        "WHERE slot=0")
            con.commit()
        finally:
            con.close()
        os.utime(victim, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        return info

    monkeypatch.setattr(db_backup, "publish_set", corrupt_after_publish)
    with pytest.raises(RuntimeError, match="did not verify from its actual"):
        db_backup.checkpoint(active, "mass-delete", cfg=cfg())


def test_a_checkpoint_refuses_a_publication_failure(tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    real = db_backup.publish_set

    def failing_publish(*args, **kwargs):
        info = real(*args, **kwargs)
        info["failures"] = [{"profile_id": 1, "error": "simulated"}]
        return info

    monkeypatch.setattr(db_backup, "publish_set", failing_publish)
    with pytest.raises(RuntimeError, match="could not be published"):
        db_backup.checkpoint(active, "restore", cfg=cfg())


# --- exact binding ---------------------------------------------------------


def test_a_checkpoint_records_source_profile_and_storage_identity(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "primary"
    info = db_backup.checkpoint(
        active, "restore",
        cfg=cfg(primary_dir=str(root)))
    binding = info["checkpoint"]
    assert binding["operation"] == "restore"
    assert binding["source_db"] == os.path.abspath(active)
    assert binding["profile_ids"] == [1]
    assert binding["expected_profile_count"] == 1
    assert binding["storage_root"] == os.path.abspath(
        db_backup.root_for(cfg(primary_dir=str(root))))
    assert "profile_databases" in binding["required_items"]

    with open(info["manifest"], encoding="utf-8") as handle:
        manifest = json.load(handle)
    assert manifest["checkpoint"] == binding
    assert manifest["protected"] is True
    assert manifest["reason"] == "restore"

    verdict = db_backup.verify_set(
        db_backup.root_for(cfg(primary_dir=str(root))), info["set_id"],
        deep=True)
    assert verdict["state"] == db_backup.VERIFIED, verdict["problems"]


def test_a_database_only_checkpoint_is_explicitly_database_only(tmp_path):
    data, active = workspace(tmp_path)
    info = db_backup.checkpoint(active, "migration",
                                cfg=cfg(include_attachments=False))
    assert info["scope"] == db_backup.SCOPE_DATABASE
    with open(info["manifest"], encoding="utf-8") as handle:
        manifest = json.load(handle)
    assert manifest["scope"] == db_backup.SCOPE_DATABASE
    assert manifest["checkpoint"]["required_items"] == sorted([
        "profile_databases", "backup_configuration"])
    verdict = db_backup.verify_set(
        db_backup.root_for(backup_config.BackupConfig(
            include_attachments=False)), info["set_id"], deep=True)
    assert verdict["database_ready"] is True
    assert verdict["state"] == db_backup.PARTIAL


def test_a_stale_recorded_status_cannot_authorize_a_checkpoint(
        tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    real = db_backup.publish_set

    def stale_status_publish(*args, **kwargs):
        info = real(*args, **kwargs)
        # Forge the recorded proof and its stat identity, without changing
        # the bytes: a status reader would trust it, the checkpoint must not.
        manifest = json.loads(open(info["manifest"], encoding="utf-8").read())
        manifest["deep_verified"] = True
        manifest["verified_at_utc"] = "2030-01-01T00:00:00Z"
        with open(info["manifest"], "w", encoding="utf-8") as handle:
            json.dump(manifest, handle)
        info["state"] = db_backup.VERIFIED
        return info

    monkeypatch.setattr(db_backup, "publish_set", stale_status_publish)
    real_verify = db_backup.verify_set

    def forced_partial(root, set_id, deep=True):
        verdict = real_verify(root, set_id, deep=deep)
        verdict = dict(verdict)
        verdict["state"] = db_backup.PARTIAL
        verdict["database_ready"] = False
        return verdict

    monkeypatch.setattr(db_backup, "verify_set", forced_partial)
    with pytest.raises(RuntimeError):
        db_backup.checkpoint(active, "restore", cfg=cfg())
