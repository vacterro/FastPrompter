"""V4 Wave B — empty or truncated sets must never be verified or recovered.

Every case edits a disposable published package and proves the canonical
admission refuses it. Positive controls keep the single-profile, multi-profile
and explicit database-only contracts honest.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

import pytest

from fastprompter.utils import backup_config, db_backup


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


def manifest_of(info):
    with open(info["manifest"], encoding="utf-8") as f:
        return json.load(f)


def write_manifest(info, manifest):
    with open(info["manifest"], "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)


def refusal(callable_, *args, **kwargs):
    with pytest.raises(db_backup.BackupRefused):
        callable_(*args, **kwargs)


# --- the reproduced P0-B exploit ------------------------------------------


def test_an_empty_generation_list_is_not_a_recoverable_set(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    assert info["state"] == db_backup.VERIFIED
    manifest = manifest_of(info)
    manifest["generations"] = []
    manifest["attachments"] = None
    # The stale declarations are exactly what the exploit preserves.
    assert manifest["coverage"]["complete"] is True
    write_manifest(info, manifest)

    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] != db_backup.VERIFIED
    assert any("names no profile generation" in p for p in verdict["problems"])
    assert verdict["database_ready"] is False

    target = tmp_path / "clean" / "data"
    refusal(db_backup.recover_set, str(root), info["set_id"], str(target))
    assert not target.exists() or not os.listdir(target)

    health = db_backup.package_status(str(root), deep=True)
    assert health["healthy"] is False


def test_a_missing_generation_list_is_refused(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    manifest = manifest_of(info)
    manifest.pop("generations")
    write_manifest(info, manifest)
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert any("no generation list" in p for p in verdict["problems"])


def test_a_removed_profile_is_refused_even_when_the_count_is_adjusted(
        tmp_path):
    data, active = workspace(tmp_path, profiles=(1, 2))
    (data / "profiles.json").write_text('[{"id": 1}, {"id": 2}]',
                                        encoding="utf-8")
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    assert info["state"] == db_backup.VERIFIED, info

    manifest = manifest_of(info)
    manifest["generations"] = manifest["generations"][:1]
    manifest["profile_count"] = 1
    manifest["profile_ids"] = [1]
    write_manifest(info, manifest)

    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] != db_backup.VERIFIED
    assert any("mandatory_missing disagrees" in p
               or "coverage" in p for p in verdict["problems"])
    target = tmp_path / "clean" / "data"
    refusal(db_backup.recover_set, str(root), info["set_id"], str(target))


def test_a_profile_count_disagreement_is_structurally_refused(tmp_path):
    data, active = workspace(tmp_path, profiles=(1, 2))
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    manifest = manifest_of(info)
    manifest["generations"] = manifest["generations"][:1]
    write_manifest(info, manifest)          # profile_count stays 2
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert any("declares profile_count" in p for p in verdict["problems"])


def test_a_duplicate_profile_is_refused(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    manifest = manifest_of(info)
    duplicate = dict(manifest["generations"][0])
    manifest["generations"].append(duplicate)
    manifest["profile_count"] = 2
    write_manifest(info, manifest)
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert any("more than once" in p or "twice" in p
               for p in verdict["problems"])


def test_a_wrong_profile_identity_is_refused(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    manifest = manifest_of(info)
    assert manifest["generations"][0]["profile_id"] == 1
    manifest["generations"][0]["profile_id"] = 2
    manifest["profile_ids"] = [2]
    write_manifest(info, manifest)
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert any("is profile 1 but the set names profile 2" in p
               for p in verdict["problems"])


def test_a_missing_attachment_inventory_is_refused(tmp_path):
    data, active = workspace(tmp_path)
    (data / "files").mkdir()
    (data / "files" / "a.txt").write_text("a", encoding="utf-8")
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    os.remove(info["attachments"]["inventory"])
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert any("inventory" in p and "missing" in p
               for p in verdict["problems"])
    target = tmp_path / "clean" / "data"
    refusal(db_backup.recover_set, str(root), info["set_id"], str(target))


def test_a_malformed_attachment_object_is_refused(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    manifest = manifest_of(info)
    manifest["attachments"] = "not-an-object"
    write_manifest(info, manifest)
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert any("attachment" in p for p in verdict["problems"])


def test_a_missing_coverage_statement_is_limited_confidence_not_complete(
        tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    manifest = manifest_of(info)
    manifest.pop("coverage")
    write_manifest(info, manifest)

    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.PARTIAL
    assert any("limited confidence" in p for p in verdict["problems"])
    assert verdict["database_ready"] is True
    target = tmp_path / "clean" / "data"
    refusal(db_backup.recover_set, str(root), info["set_id"], str(target))
    health = db_backup.package_status(str(root), deep=True)
    assert health["healthy"] is False


def test_a_forged_complete_coverage_is_refused(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    # A deliberately database-only package: no attachment inventory exists.
    info = db_backup.publish_set(active, cfg=cfg(include_attachments=False),
                                 root=str(root))
    manifest = manifest_of(info)
    assert manifest["scope"] == db_backup.SCOPE_DATABASE
    manifest["scope"] = db_backup.SCOPE_COMPLETE
    manifest["coverage"]["complete"] = True
    manifest["coverage"]["mandatory_missing"] = []
    for item in manifest["coverage"]["items"]:
        if item["item"] in ("attachments", "local_files", "profile_registry",
                            "backup_configuration"):
            item["included"] = True
    write_manifest(info, manifest)

    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert any("complete=" in p or "mandatory_missing" in p or "scope" in p
               for p in verdict["problems"])
    target = tmp_path / "clean" / "data"
    refusal(db_backup.recover_set, str(root), info["set_id"], str(target))


def test_an_invalid_coverage_schema_is_refused(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    manifest = manifest_of(info)
    manifest["coverage"]["schema"] = 99
    write_manifest(info, manifest)
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert any("coverage schema" in p for p in verdict["problems"])


def test_a_mixed_legacy_manifest_gets_limited_confidence(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    manifest = manifest_of(info)
    manifest["schema"] = 1
    manifest.pop("coverage")
    manifest.pop("profile_ids")
    manifest.pop("scope")
    manifest.pop("source_registry_present", None)
    manifest.pop("source_config_present", None)
    write_manifest(info, manifest)

    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.PARTIAL
    assert any("profile id set" in p or "limited confidence" in p
               for p in verdict["problems"])
    target = tmp_path / "clean" / "data"
    refusal(db_backup.recover_set, str(root), info["set_id"], str(target))


def test_a_verified_state_with_recorded_failures_is_refused(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    manifest = manifest_of(info)
    manifest["failures"] = [{"profile_id": 2, "error": "did not publish"}]
    write_manifest(info, manifest)
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert any("VERIFIED while naming publication failures" in p
               for p in verdict["problems"])


def test_a_missing_configuration_makes_a_database_only_set_incomplete(
        tmp_path):
    data, active = workspace(tmp_path)
    (data / "backup_config.json").write_text("{}", encoding="utf-8")
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(include_attachments=False),
                                 root=str(root))
    assert info["state"] == db_backup.PARTIAL
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.PARTIAL
    assert any("backup_configuration" in p for p in verdict["problems"])
    assert verdict["database_ready"] is False
    target = tmp_path / "clean" / "data"
    refusal(db_backup.recover_set, str(root), info["set_id"], str(target))
    refusal(db_backup.recover_set, str(root), info["set_id"], str(target),
            scope=db_backup.SCOPE_DATABASE)


# --- honest positive controls ---------------------------------------------


def test_a_valid_single_profile_package_completes(tmp_path):
    data, active = workspace(tmp_path)
    (data / "files").mkdir()
    (data / "files" / "a.txt").write_text("a", encoding="utf-8")
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    assert info["state"] == db_backup.VERIFIED, info
    assert info["manifest_data"]["scope"] == db_backup.SCOPE_COMPLETE
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.VERIFIED
    assert verdict["scope"] == db_backup.SCOPE_COMPLETE
    assert verdict["database_ready"] is True
    target = tmp_path / "clean" / "data"
    result = db_backup.recover_set(str(root), info["set_id"], str(target))
    assert result["scope"] == db_backup.SCOPE_COMPLETE
    assert result["verified"] is True
    assert len(result["profiles"]) == 1
    assert (target / "files" / "a.txt").read_text(encoding="utf-8") == "a"


def test_a_valid_multi_profile_package_completes(tmp_path):
    data, active = workspace(tmp_path, profiles=(1, 2))
    (data / "profiles.json").write_text('[{"id": 1}, {"id": 2}]',
                                        encoding="utf-8")
    (data / "files").mkdir()
    (data / "files" / "b.txt").write_text("b", encoding="utf-8")
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    assert info["state"] == db_backup.VERIFIED, info
    target = tmp_path / "clean" / "data"
    result = db_backup.recover_set(str(root), info["set_id"], str(target))
    assert result["verified"] is True
    assert len(result["profiles"]) == 2
    assert (target / "local_data_v15.db").is_file()
    assert (target / "local_data_v15_p2.db").is_file()
    assert (target / "profiles.json").is_file()


def test_a_legitimate_database_only_recovery_is_explicit(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(include_attachments=False),
                                 root=str(root))
    assert info["manifest_data"]["scope"] == db_backup.SCOPE_DATABASE
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.PARTIAL
    assert verdict["database_ready"] is True

    target = tmp_path / "clean" / "data"
    refusal(db_backup.recover_set, str(root), info["set_id"], str(target))
    result = db_backup.recover_set(str(root), info["set_id"], str(target),
                                   scope=db_backup.SCOPE_DATABASE)
    assert result["scope"] == db_backup.SCOPE_DATABASE
    assert result["verified"] is True
    assert result["attachments"] is None
    assert (target / "local_data_v15.db").is_file()


def test_a_failed_empty_package_is_readable_but_never_recoverable(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    os.makedirs(root)
    set_id = "a" * 16
    manifest = {
        "schema": db_backup.SET_SCHEMA,
        "kind": db_backup.KIND_SET,
        "state": db_backup.FAILED,
        "set_id": set_id,
        "created_utc": "2026-12-02T00:00:00Z",
        "reason": "scheduled",
        "protected": False,
        "profile_count": 0,
        "profile_ids": [],
        "expected_profile_count": 1,
        "generations": [],
        "failures": [{"profile_id": 1, "error": "capture failed"}],
        "attachments": None,
        "coverage": None,
        "scope": db_backup.SCOPE_INCOMPLETE,
        "include_audio": False,
    }
    with open(os.path.join(root, f"db_set.{set_id}.json"), "w",
              encoding="utf-8") as f:
        json.dump(manifest, f)
    verdict = db_backup.verify_set(str(root), set_id, deep=True)
    assert verdict["state"] != db_backup.VERIFIED
    assert verdict["database_ready"] is False
    target = tmp_path / "clean" / "data"
    refusal(db_backup.recover_set, str(root), set_id, str(target))
