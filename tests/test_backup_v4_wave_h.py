"""V4 Wave H (operational half) — truthful status data and cancellation.

The operator-facing labels for the new facts need the 21-locale translation
campaign, so this ticket verifies the data and control surface: independent
status fields, persisted retention outcome, and cancellable deep verification.
"""

from __future__ import annotations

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


def test_package_status_reports_coverage_checkpoints_and_last_verified_set(
        tmp_path):
    data, active = workspace(tmp_path)
    (data / "files").mkdir()
    (data / "files" / "a.txt").write_text("a", encoding="utf-8")
    primary = tmp_path / "primary"
    policy = cfg(primary_dir=str(primary))
    root = db_backup.root_for(policy)
    info = db_backup.publish_set(active, cfg=policy)
    assert info["state"] == db_backup.VERIFIED
    db_backup.checkpoint(active, "restore", cfg=policy, scope=None)

    health = db_backup.package_status(root, deep=True)
    assert health["last_verified_set"]
    assert health["protected_checkpoints"] >= 1
    assert health["recovery_coverage"]["complete"] is True
    assert health["recovery_coverage"]["scope"] == db_backup.SCOPE_COMPLETE


def test_deep_verification_can_be_cancelled_between_components(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    with pytest.raises(db_backup.VerificationCancelled):
        db_backup.verify_set(str(root), info["set_id"], deep=True,
                             cancel=lambda: True)
    with pytest.raises(db_backup.VerificationCancelled):
        db_backup.package_status(str(root), deep=True, cancel=lambda: True)


def test_a_cancelled_verification_never_reports_health(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    db_backup.publish_set(active, cfg=cfg(), root=str(root))
    calls = {"n": 0}

    def cancel_after_first():
        calls["n"] += 1
        return calls["n"] > 1

    with pytest.raises(db_backup.VerificationCancelled):
        db_backup.package_status(str(root), deep=True,
                                 cancel=cancel_after_first)


def test_retention_outcome_is_persisted_in_the_runtime_status(tmp_path,
                                                              monkeypatch):
    data, active = workspace(tmp_path)
    policy = cfg(interval_seconds=60, backup_on_change=True)
    policy.last_success_utc = 0.0
    monkeypatch.setattr(db_backup, "load_config", lambda: policy)
    monkeypatch.setattr(db_backup, "prune",
                        lambda *a, **k: {"refusals": ["one", "two"],
                                         "kept": [], "pruned": []})
    result = db_backup.publish_scheduled(active, cfg=policy)
    assert result["state"] == db_backup.VERIFIED, result
    loaded = backup_config.load()
    assert loaded.last_retention_refusals == 2
    assert loaded.last_retention_utc > 0


def test_status_fields_round_trip_through_the_status_file(tmp_path):
    data, active = workspace(tmp_path)
    backup_config.update_status(last_retention_refusals=4,
                                last_retention_utc=123.0)
    loaded = backup_config.load()
    assert loaded.last_retention_refusals == 4
    assert loaded.last_retention_utc == 123.0
    # policy persistence never carries runtime outcome
    assert "last_retention_refusals" not in loaded.policy_dict()
