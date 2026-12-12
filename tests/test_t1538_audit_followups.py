"""T-1538 audit follow-ups: destructive admission and journal edges.

Every case is disposable. The controls cover the independent reviewer's
findings: a blob mutated between admission and the move, an escaped blob root,
an empty committed target, a journal that must not be overwritten, a swallowed
marker cleanup, a malformed retention intent, and a symlinked live database.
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


def make_db(path, notes=("note",), profile_id=1):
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


def workspace(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    active = data / "local_data_v15.db"
    make_db(str(active))
    (data / "files").mkdir()
    (data / "files" / "a.txt").write_bytes(b"attachment body")
    return data, str(active)


def cfg(**kw):
    base = dict(include_attachments=True, include_audio=False)
    base.update(kw)
    return backup_config.BackupConfig(**base)


def test_a_blob_mutated_after_admission_aborts_retention(tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    first = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    time.sleep(1.05)
    second = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    time.sleep(1.05)
    third = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    assert first["state"] == second["state"] == third["state"] == \
        db_backup.VERIFIED

    real_retire = db_backup._retire_units

    def mutating_retire(root_arg, plan):
        for unit in plan:
            if unit.get("kind") != "set" or not unit["set"].get("attachments"):
                continue
            name = os.path.basename(
                str(unit["set"]["attachments"]["inventory"]))
            inventory = json.loads(
                open(os.path.join(root_arg, "attachments", name),
                     encoding="utf-8").read())
            digest = next(iter(inventory["files"].values()))["sha256"]
            blob = os.path.join(db_backup._blob_root(root_arg), digest)
            stat = os.stat(blob)
            body = bytearray(open(blob, "rb").read())
            body[0] ^= 0xFF
            with open(blob, "wb") as handle:
                handle.write(body)
            os.utime(blob, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            break
        return real_retire(root_arg, plan)

    monkeypatch.setattr(db_backup, "_retire_units", mutating_retire)
    result = db_backup.prune(str(root),
                             backup_config.BackupConfig(**TIGHT,
                                                        include_attachments=True,
                                                        include_audio=False),
                             now=time.time() + 400 * 86400)

    assert result["retired_units"] == []
    assert any("attachment body" in reason for reason in result["refusals"]), \
        result["refusals"]
    assert db_backup.list_generations(str(root))


def test_blob_prune_refuses_a_blob_root_outside_the_package(tmp_path,
                                                            monkeypatch):
    root = tmp_path / "gen"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    keep = outside / "important.wav"
    keep.write_bytes(b"do not delete")
    monkeypatch.setattr(db_backup, "_blob_root", lambda _root: str(outside))
    monkeypatch.setattr(
        db_backup, "_list_inventories", lambda _root: [])

    result = db_backup.prune_attachment_blobs(str(root))

    assert result["removed"] == 0
    assert result.get("skipped")
    assert keep.read_bytes() == b"do not delete"


def _recovery_parent(tmp_path):
    parent = tmp_path / "clean"
    parent.mkdir()
    return parent


def _intent(parent, state="committed", txn="0123456789abcdef"):
    target = parent / "data"
    staging = parent / ".data.fp-recovery-4242-abcd"
    return {
        "schema": db_backup.RECOVERY_INTENT_SCHEMA,
        "producer": "fastprompter",
        "kind": db_backup.RECOVERY_KIND,
        "txn": txn,
        "state": state,
        "staging": str(staging),
        "target": str(target),
        "target_preexisted": True,
        "created_utc": "2026-12-03T00:00:00Z",
    }


def test_a_committed_intent_with_an_empty_target_is_preserved(tmp_path):
    parent = _recovery_parent(tmp_path)
    (parent / "data").mkdir()
    path = parent / (db_backup.RECOVERY_INTENT_PREFIX + "data.json")
    path.write_text(json.dumps(_intent(parent)), encoding="utf-8")

    result = db_backup.recover_installations(str(parent))

    assert result["resolved"] == []
    assert result["preserved"]
    assert path.exists()


def test_a_preserved_journal_blocks_a_new_publication(tmp_path):
    parent = _recovery_parent(tmp_path)
    staging_a = parent / ".data.fp-recovery-4242-abcd"
    staging_a.mkdir()
    (staging_a / "partial.db").write_bytes(b"x")
    path = parent / (db_backup.RECOVERY_INTENT_PREFIX + "data.json")
    path.write_text(json.dumps(_intent(parent, state="prepared")),
                    encoding="utf-8")
    staging_b = parent / ".data.fp-recovery-5252-beef"
    staging_b.mkdir()
    (staging_b / "local_data_v15.db").write_bytes(b"x")

    with pytest.raises(db_backup.BackupRefused):
        db_backup._publish_recovered_installation(
            str(staging_b), str(parent / "data"))
    assert path.exists()


def test_a_marker_cleanup_failure_keeps_the_committed_journal(
        tmp_path, monkeypatch):
    parent = _recovery_parent(tmp_path)
    staging = parent / ".data.fp-recovery-4242-abcd"
    staging.mkdir()
    (staging / "local_data_v15.db").write_bytes(b"x")
    real_remove = os.remove

    def failing(path, *args, **kwargs):
        if str(path).endswith(db_backup.RECOVERY_OWNERSHIP):
            raise OSError("simulated marker cleanup failure")
        return real_remove(path, *args, **kwargs)

    monkeypatch.setattr(db_backup.os, "remove", failing)
    db_backup._publish_recovered_installation(
        str(staging), str(parent / "data"))

    intent = parent / (db_backup.RECOVERY_INTENT_PREFIX + "data.json")
    assert intent.exists()
    saved = json.loads(intent.read_text(encoding="utf-8"))
    assert saved["state"] == "committed"
    assert (parent / "data" / db_backup.RECOVERY_OWNERSHIP).exists()


def test_a_malformed_retention_intent_is_preserved_not_a_crash(tmp_path):
    root = tmp_path / "gen"
    root.mkdir()
    folder = db_backup._retirement_root(str(root))
    txn = "txn-synthetic-1"
    txn_dir = os.path.join(folder, txn)
    os.makedirs(txn_dir)
    (open(os.path.join(txn_dir, db_backup.RETIREMENT_INTENT), "w",
          encoding="utf-8").write(json.dumps({
              "schema": db_backup.RETIREMENT_SCHEMA,
              "txn": txn, "state": "prepared", "units": "not-a-list"})))

    result = db_backup._recover_retention_locked(str(root))

    assert result["preserved"] == 1
    assert result["problems"]
    assert os.path.isdir(txn_dir)


def test_a_symlinked_live_database_captures_its_wal(tmp_path):
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    real_db = real_dir / "actual.db"
    make_db(str(real_db))
    data = tmp_path / "data"
    data.mkdir()
    (data / "files").mkdir()
    (data / "files" / "a.txt").write_bytes(b"attachment")
    link = data / "local_data_v15.db"
    try:
        os.symlink(str(real_db), str(link))
    except OSError:
        pytest.skip("symlinks are not available on this filesystem")

    writer = sqlite3.connect(str(link))
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute("INSERT INTO settings VALUES ('wal_only','1')")
    writer.commit()
    try:
        root = tmp_path / "gen"
        info = db_backup.publish_set(str(link), cfg=cfg(), root=str(root))
        assert info["state"] == db_backup.VERIFIED, info
        # The captured generation must carry the WAL-committed row.
        generation = info["generations"][0]["path"]
        con = sqlite3.connect(generation)
        try:
            row = con.execute(
                "SELECT value FROM settings WHERE key='wal_only'").fetchone()
        finally:
            con.close()
        assert row == ("1",)
    finally:
        writer.close()
