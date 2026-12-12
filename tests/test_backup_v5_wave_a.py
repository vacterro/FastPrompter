"""V5 Wave A -- recovery intents must prove ownership before any mutation.

The independent audit reproduced an unrelated directory being deleted by a
forged intent. These controls are disposable: every case builds its own
parent, staging tree and intent, and asserts that a malformed, forged, legacy
or contradictory intent can never authorize a deletion.
"""

from __future__ import annotations

import json
import os
import sys
import threading

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from fastprompter.utils import db_backup


def _target(parent):
    return parent / "data"


def _staging(parent):
    return parent / ".data.fp-recovery-4242-abcd"


def _intent_path(parent):
    return parent / (db_backup.RECOVERY_INTENT_PREFIX + "data.json")


def _marker(staging, target, txn="0123456789abcdef"):
    stat = os.stat(staging)
    return {
        "schema": db_backup.RECOVERY_OWNERSHIP_SCHEMA,
        "producer": "fastprompter",
        "kind": db_backup.RECOVERY_KIND,
        "txn": txn,
        "staging": str(staging),
        "target": str(target),
        "dev": stat.st_dev,
        "ino": stat.st_ino,
        "created_utc": "2026-12-02T00:00:00Z",
    }


def _write_intent(parent, **overrides):
    target = _target(parent)
    staging = _staging(parent)
    payload = {
        "schema": db_backup.RECOVERY_INTENT_SCHEMA,
        "producer": "fastprompter",
        "kind": db_backup.RECOVERY_KIND,
        "txn": "0123456789abcdef",
        "state": "prepared",
        "staging": str(staging),
        "target": str(target),
        "target_preexisted": True,
        "created_utc": "2026-12-02T00:00:00Z",
    }
    payload.update(overrides)
    _intent_path(parent).write_text(json.dumps(payload), encoding="utf-8")
    return staging, target


def _make_staging(parent, *, owned=True, txn="0123456789abcdef"):
    staging = _staging(parent)
    staging.mkdir(parents=True)
    (staging / "local_data_v15.db").write_bytes(b"partial")
    (staging / "partial.db").write_bytes(b"partial")
    if owned:
        (staging / db_backup.RECOVERY_OWNERSHIP).write_text(
            json.dumps(_marker(staging, _target(parent), txn)),
            encoding="utf-8")
    return staging


# --- the audit reproduction -------------------------------------------------


def test_a_forged_intent_cannot_delete_an_unrelated_directory(tmp_path):
    parent = tmp_path / "clean"
    parent.mkdir()
    unrelated = parent / "unrelated"
    unrelated.mkdir()
    (unrelated / "important.txt").write_text("synthetic sentinel")
    intent = _intent_path(parent)
    intent.write_text(json.dumps({
        "state": "committed",
        "staging": str(unrelated),
        "target": str(parent / "missing"),
    }), encoding="utf-8")

    result = db_backup.recover_installations(str(parent))

    assert unrelated.exists()
    assert (unrelated / "important.txt").read_text() == "synthetic sentinel"
    assert result["resolved"] == []
    assert result["preserved"]
    assert intent.exists()


# --- admission matrix -------------------------------------------------------


@pytest.mark.parametrize("overrides", [
    {"schema": None},
    {"schema": 2},
    {"producer": "someone-else"},
    {"kind": "other"},
    {"txn": "not-hex"},
    {"txn": None},
    {"state": "halfway"},
])
def test_an_intent_without_a_valid_schema_producer_or_txn_is_preserved(
        tmp_path, overrides):
    parent = tmp_path / "clean"
    parent.mkdir()
    _make_staging(parent)
    _write_intent(parent, **overrides)

    result = db_backup.recover_installations(str(parent))

    assert _staging(parent).exists()
    assert result["resolved"] == []
    assert result["preserved"]


def test_a_missing_ownership_marker_is_preserved(tmp_path):
    parent = tmp_path / "clean"
    parent.mkdir()
    _make_staging(parent, owned=False)
    _write_intent(parent)

    result = db_backup.recover_installations(str(parent))

    assert _staging(parent).exists()
    assert (parent / "data").exists() is False
    assert result["preserved"]


def test_a_replaced_staging_identity_is_preserved(tmp_path):
    parent = tmp_path / "clean"
    parent.mkdir()
    staging = _make_staging(parent)
    _write_intent(parent)
    replaced = tmp_path / "old-staging"
    staging.rename(replaced)
    staging.mkdir()
    (staging / "foreign.txt").write_text("foreign")

    result = db_backup.recover_installations(str(parent))

    assert staging.exists() and (staging / "foreign.txt").exists()
    assert result["preserved"]


def test_a_reparse_point_staging_is_preserved(tmp_path, monkeypatch):
    parent = tmp_path / "clean"
    parent.mkdir()
    staging = _make_staging(parent)
    _write_intent(parent)
    real_islink = os.path.islink
    monkeypatch.setattr(
        db_backup.os.path, "islink",
        lambda path: True if os.path.normcase(str(path)) ==
        os.path.normcase(str(staging)) else real_islink(path))

    result = db_backup.recover_installations(str(parent))

    assert staging.exists()
    assert result["preserved"]


def test_staging_equal_to_target_is_preserved(tmp_path):
    parent = tmp_path / "clean"
    parent.mkdir()
    target = _target(parent)
    target.mkdir()
    _write_intent(parent, staging=str(target))

    result = db_backup.recover_installations(str(parent))

    assert target.exists()
    assert result["preserved"]


def test_staging_equal_to_parent_is_preserved(tmp_path):
    parent = tmp_path / "clean"
    parent.mkdir()
    _write_intent(parent, staging=str(parent))

    result = db_backup.recover_installations(str(parent))

    assert parent.exists()
    assert result["preserved"]


def test_a_committed_intent_without_its_target_is_preserved(tmp_path):
    parent = tmp_path / "clean"
    parent.mkdir()
    _make_staging(parent)
    _write_intent(parent, state="committed")

    result = db_backup.recover_installations(str(parent))

    assert _staging(parent).exists()
    assert result["preserved"]


def test_malformed_json_is_preserved(tmp_path):
    parent = tmp_path / "clean"
    parent.mkdir()
    _intent_path(parent).write_text("{not json", encoding="utf-8")

    result = db_backup.recover_installations(str(parent))

    assert _intent_path(parent).exists()
    assert result["preserved"]


def test_a_legacy_intent_without_producer_is_preserved(tmp_path):
    parent = tmp_path / "clean"
    parent.mkdir()
    staging = _staging(parent)
    staging.mkdir()
    _intent_path(parent).write_text(json.dumps({
        "schema": 1,
        "state": "prepared",
        "staging": str(staging),
        "target": str(_target(parent)),
    }), encoding="utf-8")

    result = db_backup.recover_installations(str(parent))

    assert staging.exists()
    assert result["preserved"]


# --- legitimate crash recovery ---------------------------------------------


def test_a_crash_before_rename_rolls_back(tmp_path):
    parent = tmp_path / "clean"
    parent.mkdir()
    _make_staging(parent)
    _write_intent(parent, target_preexisted=True)

    result = db_backup.recover_installations(str(parent))

    assert result["preserved"] == []
    assert result["resolved"][0]["state"] == "rolled_back"
    assert not _staging(parent).exists()
    assert _target(parent).is_dir()
    assert os.listdir(_target(parent)) == []
    assert not _intent_path(parent).exists()


def test_a_crash_after_rename_is_kept_as_published(tmp_path):
    parent = tmp_path / "clean"
    parent.mkdir()
    target = _target(parent)
    target.mkdir()
    (target / "local_data_v15.db").write_bytes(b"recovered")
    _write_intent(parent, target_preexisted=True)

    result = db_backup.recover_installations(str(parent))

    assert result["preserved"] == []
    assert result["resolved"][0]["state"] == "published"
    assert (target / "local_data_v15.db").read_bytes() == b"recovered"
    assert not _intent_path(parent).exists()


def test_a_failed_committed_marker_leaves_a_resolvable_journal(
        tmp_path, monkeypatch):
    parent = tmp_path / "clean"
    parent.mkdir()
    staging = _make_staging(parent)
    target = _target(parent)
    real_atomic = db_backup._atomic_json

    def flaky(path, payload):
        if payload.get("state") == "committed":
            raise OSError("simulated journal failure")
        return real_atomic(path, payload)

    monkeypatch.setattr(db_backup, "_atomic_json", flaky)
    db_backup._publish_recovered_installation(str(staging), str(target))
    monkeypatch.setattr(db_backup, "_atomic_json", real_atomic)

    assert target.is_dir() and os.listdir(target)
    assert _intent_path(parent).exists()
    result = db_backup.recover_installations(str(parent))
    assert result["resolved"][0]["state"] == "published"
    assert not _intent_path(parent).exists()


def test_a_staging_removal_failure_keeps_the_journal(tmp_path, monkeypatch):
    parent = tmp_path / "clean"
    parent.mkdir()
    _make_staging(parent)
    _write_intent(parent)

    def failing(path, *a, **kw):
        raise OSError("simulated rmtree failure")

    monkeypatch.setattr(db_backup.shutil, "rmtree", failing)
    result = db_backup.recover_installations(str(parent))

    assert _staging(parent).exists()
    assert _intent_path(parent).exists()
    assert result["preserved"]


def test_an_intent_removal_failure_keeps_the_journal(tmp_path, monkeypatch):
    parent = tmp_path / "clean"
    parent.mkdir()
    _make_staging(parent)
    _write_intent(parent)
    real_remove = os.remove

    def failing(path, *a, **kw):
        if str(path).endswith(".json"):
            raise OSError("simulated remove failure")
        return real_remove(path, *a, **kw)

    monkeypatch.setattr(db_backup.os, "remove", failing)
    result = db_backup.recover_installations(str(parent))

    assert not _staging(parent).exists()
    assert _intent_path(parent).exists()
    assert result["preserved"]


def test_concurrent_recovery_is_serialized(tmp_path):
    parent = tmp_path / "clean"
    parent.mkdir()
    _make_staging(parent)
    _write_intent(parent)
    results = []
    errors = []

    def run():
        try:
            results.append(db_backup.recover_installations(str(parent)))
        except Exception as exc:                       # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert not _staging(parent).exists()
    assert not _intent_path(parent).exists()
    assert sum(len(r["resolved"]) for r in results) == 1


# --- publication ------------------------------------------------------------


def test_publication_writes_and_clears_its_journal(tmp_path):
    parent = tmp_path / "clean"
    parent.mkdir()
    staging = _make_staging(parent)
    target = _target(parent)

    db_backup._publish_recovered_installation(str(staging), str(target))

    assert target.is_dir()
    assert (target / "partial.db").exists()
    assert not (target / db_backup.RECOVERY_OWNERSHIP).exists()
    assert not _intent_path(parent).exists()
    assert not staging.exists()


def test_publication_refuses_a_foreign_staging_name(tmp_path):
    parent = tmp_path / "clean"
    parent.mkdir()
    staging = parent / "unrelated"
    staging.mkdir()
    with pytest.raises(db_backup.BackupRefused):
        db_backup._publish_recovered_installation(
            str(staging), str(_target(parent)))
    assert staging.exists()
