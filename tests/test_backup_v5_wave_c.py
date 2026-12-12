"""V5 Wave C -- a snapshot must witness WAL commits and open before copy.

The independent audit committed a value through SQLite's WAL only and saw
``_source_profile_identities`` answer identically before and after. It also
showed the baseline was taken after the publication loop, hiding mutations
that happened during capture. These controls are disposable and build their
own databases.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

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


def manifest_of(info):
    with open(info["manifest"], encoding="utf-8") as handle:
        return json.load(handle)


# --- the audit reproduction -------------------------------------------------


def test_a_wal_only_commit_changes_the_source_witness(tmp_path):
    path = str(tmp_path / "wal.db")
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute("CREATE TABLE t(x)")
    con.execute("INSERT INTO t VALUES(1)")
    con.commit()

    before = db_backup._source_profile_identities([(1, path)])

    con.execute("UPDATE t SET x=2")
    con.commit()

    after = db_backup._source_profile_identities([(1, path)])
    con.close()

    assert before != after


def test_a_wal_checkpoint_reset_also_changes_the_witness(tmp_path):
    path = str(tmp_path / "wal.db")
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA wal_autocheckpoint=0")
    con.execute("CREATE TABLE t(x)")
    con.execute("INSERT INTO t VALUES(1)")
    con.commit()
    con.execute("UPDATE t SET x=2")
    con.commit()
    before = db_backup._source_profile_identities([(1, path)])
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    after = db_backup._source_profile_identities([(1, path)])
    con.close()

    assert before != after


# --- the window opens before the first component ----------------------------


def test_a_mutation_after_the_first_profile_is_detected(tmp_path, monkeypatch):
    data, active = workspace(tmp_path, profiles=(1, 2))
    (data / "files").mkdir()
    real = db_backup.publish
    mutated = {"done": False}

    def wrapper(path, *args, **kwargs):
        info = real(path, *args, **kwargs)
        if int(kwargs.get("profile_id") or 1) == 1 and not mutated["done"]:
            mutated["done"] = True
            con = sqlite3.connect(active)
            try:
                con.execute("UPDATE temp_presets_v2 SET content='CHANGED' "
                            "WHERE slot=0")
                con.commit()
            finally:
                con.close()
        return info

    monkeypatch.setattr(db_backup, "publish", wrapper)
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))

    assert mutated["done"] is True
    consistency = manifest_of(info)["capture_consistency"]
    assert consistency["consistent"] is False
    assert consistency["profiles_before"] != consistency["profiles_after"]
    assert info["state"] == db_backup.PARTIAL

    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.PARTIAL
    assert any("changing source" in problem
               for problem in verdict["problems"])
    with pytest.raises(db_backup.BackupRefused):
        db_backup.recover_set(
            str(root), info["set_id"], str(tmp_path / "clean" / "data"))


def test_a_coherent_multi_profile_capture_verifies(tmp_path):
    data, active = workspace(tmp_path, profiles=(1, 2))
    (data / "files").mkdir()
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    assert info["state"] == db_backup.VERIFIED, info
    consistency = manifest_of(info)["capture_consistency"]
    assert consistency["consistent"] is True
    assert consistency["profiles_before"] == consistency["profiles_after"]


def test_a_wal_source_capture_is_coherent_and_does_not_checkpoint(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    path = str(data / "local_data_v15.db")
    make_db(path)
    writer = sqlite3.connect(path)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute("INSERT INTO settings VALUES ('wal_only','1')")
    writer.commit()
    try:
        assert os.path.exists(path + "-wal")
        size_before = os.path.getsize(path)
        root = tmp_path / "gen"
        info = db_backup.publish_set(path, cfg=cfg(), root=str(root))
        assert info["state"] == db_backup.VERIFIED, info
        consistency = manifest_of(info)["capture_consistency"]
        assert consistency["consistent"] is True
        # The read-only capture connection must not have checkpointed or
        # otherwise rewritten the live source.
        assert os.path.getsize(path) == size_before
        assert os.path.exists(path + "-wal")
    finally:
        writer.close()


def test_a_wal_only_commit_between_profiles_is_detected(tmp_path,
                                                        monkeypatch):
    data, active = workspace(tmp_path, profiles=(1, 2))
    (data / "files").mkdir()
    writer = sqlite3.connect(active)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.commit()
    real = db_backup.publish
    mutated = {"done": False}

    def wrapper(path, *args, **kwargs):
        info = real(path, *args, **kwargs)
        if int(kwargs.get("profile_id") or 1) == 1 and not mutated["done"]:
            mutated["done"] = True
            writer.execute("UPDATE temp_presets_v2 SET content='WALCHANGE' "
                           "WHERE slot=0")
            writer.commit()
        return info

    monkeypatch.setattr(db_backup, "publish", wrapper)
    try:
        root = tmp_path / "gen"
        info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
        assert mutated["done"] is True
        consistency = manifest_of(info)["capture_consistency"]
        assert consistency["consistent"] is False
        assert info["state"] == db_backup.PARTIAL
    finally:
        writer.close()


# --- checkpoint admission ---------------------------------------------------


def test_a_checkpoint_refuses_an_incoherent_capture(tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    (data / "files").mkdir()
    (data / "backup_config.json").write_text("{}", encoding="utf-8")
    real_store = db_backup.store_attachments

    def mutating_store(*args, **kwargs):
        result = real_store(*args, **kwargs)
        con = sqlite3.connect(active)
        try:
            con.execute("UPDATE temp_presets_v2 SET content='CHANGED' "
                        "WHERE slot=0")
            con.commit()
        finally:
            con.close()
        return result

    monkeypatch.setattr(db_backup, "store_attachments", mutating_store)
    root = tmp_path / "gen"
    config = cfg(primary_dir=str(root))

    with pytest.raises(RuntimeError, match="changing source"):
        db_backup.checkpoint(active, "migration", cfg=config)
