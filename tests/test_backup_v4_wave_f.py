"""V4 Wave F — installation recovery is atomic and semantically correct.

The source package is materialized into a disposable sibling staging tree,
compared with the source generations on note content, settings, identities and
history, and only then published by one directory rename. A later failure
leaves the intended destination exactly as it was.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

import pytest

from fastprompter.utils import backup_config, db_backup


def make_db(path, category="Code", profile_id=1, nested=True):
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE temp_presets_v2 (category TEXT, slot INTEGER,"
                    " content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE archive_temp_presets_v2 (category TEXT,"
                    " slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("CREATE TABLE silo_identity_v1 (category TEXT,"
                    " is_archive INTEGER, slot INTEGER, silo_id TEXT,"
                    " PRIMARY KEY (category, is_archive, slot))")
        con.execute("CREATE TABLE silo_text_history_v1 (seq INTEGER PRIMARY"
                    " KEY AUTOINCREMENT, silo_id TEXT, before_content TEXT,"
                    " after_content TEXT, before_hash TEXT, after_hash TEXT,"
                    " timestamp REAL, reason TEXT)")
        note = ("# Project\n## Nested heading\nbody" if nested else "note")
        con.execute("INSERT INTO temp_presets_v2 VALUES (?,0,?)",
                    (category, note))
        con.execute("INSERT INTO temp_presets_v2 VALUES (?,1,?)",
                    (category, "second body"))
        con.execute("INSERT INTO archive_temp_presets_v2 VALUES (?,0,?)",
                    (category, "archived body"))
        con.execute("INSERT INTO settings VALUES ('cats_order',?)",
                    (json.dumps([category]),))
        con.execute("INSERT INTO settings VALUES ('profile_id',?)",
                    (str(profile_id),))
        con.execute("INSERT INTO settings VALUES ('sync_mode','oneway')")
        con.execute("INSERT INTO silo_identity_v1 VALUES (?,?,?,?)",
                    (category, 0, 0, "silo-id-1"))
        con.execute("INSERT INTO silo_identity_v1 VALUES (?,?,?,?)",
                    (category, 1, 0, "silo-id-2"))
        con.execute("INSERT INTO silo_text_history_v1 (silo_id, before_hash,"
                    " after_hash, timestamp, reason) VALUES (?,?,?,?,?)",
                    ("silo-id-1", "a" * 64, "b" * 64, 1.0, "edit"))
        con.commit()
    finally:
        con.close()


def workspace(tmp_path, profiles=(1,), nested=True):
    data = tmp_path / "data"
    data.mkdir()
    active = None
    for pid in profiles:
        name = ("local_data_v15.db" if pid == 1
                else f"local_data_v15_p{pid}.db")
        path = data / name
        make_db(str(path), "Code" if pid == 1 else "Text", pid, nested)
        if pid == 1:
            active = str(path)
    return data, active


def cfg(**kw):
    base = dict(include_attachments=True, include_audio=False)
    base.update(kw)
    return backup_config.BackupConfig(**base)


def publish(active, root):
    return db_backup.publish_set(active, cfg=cfg(), root=str(root))


def staging_leftovers(parent):
    return [name for name in os.listdir(parent)
            if ".fp-recovery-" in name or name.startswith(
                db_backup.RECOVERY_INTENT_PREFIX)]


# --- atomicity -------------------------------------------------------------


def test_a_later_profile_failure_leaves_the_destination_untouched(
        tmp_path, monkeypatch):
    data, active = workspace(tmp_path, profiles=(1, 2))
    (data / "files").mkdir()
    (data / "files" / "a.txt").write_text("a", encoding="utf-8")
    root = tmp_path / "gen"
    info = publish(active, root)
    assert info["state"] == db_backup.VERIFIED, info

    target = tmp_path / "clean" / "data"
    target.mkdir(parents=True)
    real = db_backup.recover_into_clean_installation

    def failing(path, staging, profile_id=1):
        if int(profile_id) == 2:
            raise RuntimeError("simulated second-profile failure")
        return real(path, staging, profile_id=profile_id)

    monkeypatch.setattr(db_backup, "recover_into_clean_installation", failing)
    with pytest.raises(RuntimeError, match="second-profile"):
        db_backup.recover_set(str(root), info["set_id"], str(target))

    assert os.listdir(target) == [], "the empty destination stays empty"
    assert staging_leftovers(target.parent) == [], (
        "no staging tree or publication intent survives a failed recovery")


def test_a_semantic_mismatch_is_refused(tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    (data / "files").mkdir()
    (data / "files" / "a.txt").write_text("a", encoding="utf-8")
    root = tmp_path / "gen"
    info = publish(active, root)
    target = tmp_path / "clean" / "data"
    target.mkdir(parents=True)

    real = db_backup.database_semantics

    def tampered(path):
        out = real(path)
        if ".fp-recovery-" in str(path):
            out = dict(out)
            out["normal_digest"] = "0" * 64
        return out

    monkeypatch.setattr(db_backup, "database_semantics", tampered)
    with pytest.raises(db_backup.BackupRefused) as exc:
        db_backup.recover_set(str(root), info["set_id"], str(target))
    assert exc.value.code == "recovered_installation_invalid"
    assert os.listdir(target) == []
    assert staging_leftovers(target.parent) == []


def test_acceptance_preserves_content_settings_identity_and_history(
        tmp_path):
    data, active = workspace(tmp_path, profiles=(1, 2))
    (data / "profiles.json").write_text('[{"id": 1}, {"id": 2}]',
                                        encoding="utf-8")
    (data / "backup_config.json").write_text(
        json.dumps({"schema": 2, "interval_seconds": 777,
                    "secondary_dir": "D:/mirror"}), encoding="utf-8")
    (data / "files").mkdir()
    (data / "files" / "nested.bin").write_bytes(b"bytes")
    root = tmp_path / "gen"
    info = publish(active, root)
    assert info["state"] == db_backup.VERIFIED, info

    target = tmp_path / "clean" / "data"
    result = db_backup.recover_set(str(root), info["set_id"], str(target))
    assert result["installation_verified"] is True
    assert result["scope"] == db_backup.SCOPE_COMPLETE

    for gen in info["generations"]:
        recovered = target / db_backup._profile_db_name(gen["profile_id"])
        source = gen["path"]
        expected = db_backup.database_semantics(source)
        actual = db_backup.database_semantics(str(recovered))
        assert db_backup._semantics_equal(expected, actual) == []
        assert actual["normal_count"] == 2
        assert actual["archive_count"] == 1
        assert actual["identity_count"] == 2
        assert actual["history_count"] == 1
        assert actual["settings_count"] == 3

    restored_policy = json.loads(
        (target / "backup_config.json").read_text(encoding="utf-8"))
    assert restored_policy["secondary_dir"] == "D:/mirror"
    assert json.loads((target / "profiles.json").read_text(
        encoding="utf-8")) == [{"id": 1}, {"id": 2}]
    assert (target / "files" / "nested.bin").read_bytes() == b"bytes"
    assert not (target / "local_data_v15.db-wal").exists()


def test_application_level_readback_from_a_clean_installation(
        tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    (data / "files").mkdir()
    (data / "files" / "a.txt").write_text("a", encoding="utf-8")
    root = tmp_path / "gen"
    info = publish(active, root)

    # The ORIGINAL installation is gone: only the recovered target remains.
    import shutil
    shutil.rmtree(data)

    target = tmp_path / "clean" / "data"
    db_backup.recover_set(str(root), info["set_id"], str(target))

    import fastprompter.core.state as state_mod
    monkeypatch.setattr(state_mod, "get_db_path",
                        lambda profile_id=1: str(target / "local_data_v15.db"))
    monkeypatch.setattr(
        "fastprompter.utils.portable_backup.run_portable_backup",
        lambda data, profile_id=1, **kw: None)
    state = state_mod.FastPrompterState(profile_id=1)
    try:
        assert state.conn is not None
        rows = state.conn.execute(
            "SELECT category, slot, content FROM temp_presets_v2 "
            "ORDER BY category, slot").fetchall()
        assert rows[0][0] == "Code"
        assert rows[0][2].startswith("# Project")
        assert rows[1][2] == "second body"
        archived = state.conn.execute(
            "SELECT content FROM archive_temp_presets_v2").fetchall()
        assert archived == [("archived body",)]
        assert json.loads(state.data["cats_order"] or '[]') == ["Code"] \
            if isinstance(state.data["cats_order"], str) \
            else state.data["cats_order"] == ["Code"]
    finally:
        state.conn.close()


# --- publication intents ---------------------------------------------------


def _write_intent(parent, *, state, staging_exists, target_exists,
                  preexisted=True, txn="0123456789abcdef"):
    import os
    staging = parent / ".data.fp-recovery-4242-abcd"
    target = parent / "data"
    if staging_exists:
        staging.mkdir(parents=True, exist_ok=True)
        (staging / "partial.db").write_bytes(b"partial")
        stat = os.stat(staging)
        (staging / db_backup.RECOVERY_OWNERSHIP).write_text(
            json.dumps({
                "schema": db_backup.RECOVERY_OWNERSHIP_SCHEMA,
                "producer": "fastprompter",
                "kind": db_backup.RECOVERY_KIND,
                "txn": txn,
                "staging": str(staging),
                "target": str(target),
                "dev": stat.st_dev,
                "ino": stat.st_ino,
                "created_utc": "2026-12-02T00:00:00Z",
            }), encoding="utf-8")
    if target_exists:
        target.mkdir(parents=True, exist_ok=True)
    intent = {"schema": db_backup.RECOVERY_INTENT_SCHEMA,
              "producer": "fastprompter", "kind": db_backup.RECOVERY_KIND,
              "txn": txn, "state": state,
              "staging": str(staging), "target": str(target),
              "target_preexisted": preexisted,
              "created_utc": "2026-12-02T00:00:00Z"}
    path = parent / (db_backup.RECOVERY_INTENT_PREFIX + "data.json")
    path.write_text(json.dumps(intent), encoding="utf-8")
    return staging, target, path


def test_a_prepared_intent_rolls_back_to_an_empty_destination(tmp_path):
    parent = tmp_path / "clean"
    parent.mkdir()
    staging, target, intent = _write_intent(
        parent, state="prepared", staging_exists=True, target_exists=False)

    result = db_backup.recover_installations(str(parent))
    assert result["preserved"] == []
    assert result["resolved"][0]["state"] == "rolled_back"
    assert not staging.exists()
    assert target.is_dir() and os.listdir(target) == []
    assert not intent.exists()


def test_a_prepared_intent_with_no_preexisting_target_leaves_no_target(
        tmp_path):
    parent = tmp_path / "clean"
    parent.mkdir()
    staging, target, intent = _write_intent(
        parent, state="prepared", staging_exists=True, target_exists=False,
        preexisted=False)
    result = db_backup.recover_installations(str(parent))
    assert result["preserved"] == []
    assert not staging.exists()
    assert not target.exists()
    assert not intent.exists()


def test_a_completed_rename_without_commit_marker_is_kept(tmp_path):
    parent = tmp_path / "clean"
    parent.mkdir()
    staging, target, intent = _write_intent(
        parent, state="prepared", staging_exists=False, target_exists=True)
    (target / "local_data_v15.db").write_bytes(b"recovered")
    result = db_backup.recover_installations(str(parent))
    assert result["resolved"][0]["state"] == "published"
    assert (target / "local_data_v15.db").read_bytes() == b"recovered"
    assert not intent.exists()


def test_an_ambiguous_intent_is_preserved(tmp_path):
    parent = tmp_path / "clean"
    parent.mkdir()
    staging, target, intent = _write_intent(
        parent, state="prepared", staging_exists=True, target_exists=True)
    result = db_backup.recover_installations(str(parent))
    assert result["preserved"]
    assert staging.exists() and target.exists() and intent.exists()


# --- source-independent drills --------------------------------------------


def test_secondary_only_recovery_after_the_primary_and_source_are_gone(
        tmp_path):
    data, active = workspace(tmp_path, profiles=(1, 2))
    (data / "files").mkdir()
    (data / "files" / "x.bin").write_bytes(b"x")
    primary = tmp_path / "primary"
    secondary = tmp_path / "secondary"
    config = cfg(primary_dir=str(primary), secondary_dir=str(secondary))
    info = db_backup.publish_set(active, cfg=config, root=str(primary))
    assert info["mirror"]["state"] == "ok", info["mirror"]

    import shutil
    shutil.rmtree(primary)
    shutil.rmtree(data)

    root = os.path.join(str(secondary), db_backup.GEN_DIR)
    target = tmp_path / "clean" / "data"
    result = db_backup.recover_set(root, info["set_id"], str(target))
    assert result["installation_verified"] is True
    assert len(result["profiles"]) == 2
    assert (target / "files" / "x.bin").read_bytes() == b"x"


def test_a_corrupt_newest_set_falls_back_to_a_valid_older_set(tmp_path):
    data, active = workspace(tmp_path)
    (data / "files").mkdir()
    (data / "files" / "a.txt").write_text("a", encoding="utf-8")
    root = tmp_path / "gen"
    older = publish(active, root)
    import time
    time.sleep(1.05)
    newer = publish(active, root)

    victim = newer["generations"][0]["path"]
    stat = os.stat(victim)
    con = sqlite3.connect(victim)
    try:
        con.execute("UPDATE temp_presets_v2 SET content='EVIL' WHERE slot=0")
        con.commit()
    finally:
        con.close()
    os.utime(victim, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    target = tmp_path / "new-target" / "data"
    with pytest.raises(db_backup.BackupRefused):
        db_backup.recover_set(str(root), newer["set_id"], str(target))
    assert not target.exists() or os.listdir(target) == []

    older_target = tmp_path / "old-target" / "data"
    result = db_backup.recover_set(str(root), older["set_id"],
                                   str(older_target))
    assert result["installation_verified"] is True
    assert (older_target / "files" / "a.txt").read_text() == "a"
