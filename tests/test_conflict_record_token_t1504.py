"""T-1504 -- one conflict-generation token covers the whole durable record.

The immutable snapshot built by ``snapshot_from_record`` must stop matching as
soon as ANY material field of the persisted conflict record changes. T-1503
covered coords, identity, profile, remote/local text, revision, digest and
artifact path; ``base_text`` was carried by the record (and used for
restoration) but never entered the fingerprint.

TOKEN01..TOKEN10 are pure-core cases (no Qt): they drive ``record_token`` and
``ConflictReviewSnapshot.matches_record`` directly. The controller-level
refusal path and the fresh-process durable flow stay covered by the T-1503
module, which must keep passing unchanged (TOKEN11/TOKEN12).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from fastprompter.core.conflict_snapshot import (
    file_fingerprint,
    record_token,
    snapshot_from_record,
)

KEY = "conflict-key"


def _record(**overrides):
    record = {
        "schema_version": 1,
        "coords": ["cat", False, 7],
        "identity": [1, ["cat", False, "sid1"]],
        "profile_id": 1,
        "base_text": "ORIGINAL_BASE",
        "local_text": "LOCAL",
        "remote_text": "REMOTE",
        "base_revision": 4,
        "artifact": "",
        "digest": "abc",
    }
    record.update(overrides)
    return record


def _snapshot(record=None, profile_id=1):
    record = _record() if record is None else record
    snapshot = snapshot_from_record(
        KEY, record, profile_id=profile_id, accepted_revision=5)
    assert snapshot is not None
    return snapshot


def test_token01_changed_base_text_invalidates_confirmation():
    record = _record()
    snapshot = _snapshot(record)
    assert snapshot.matches_record(record) is True

    record["base_text"] = "DIFFERENT_BASE"
    assert record_token(KEY, record) != snapshot.record_token
    assert snapshot.matches_record(record) is False


def test_token02_changed_base_revision_invalidates_confirmation():
    record = _record()
    snapshot = _snapshot(record)
    record["base_revision"] = 5
    assert snapshot.matches_record(record) is False


@pytest.mark.parametrize("field", ["remote_text", "local_text"])
def test_token03_changed_side_content_invalidates_confirmation(field):
    record = _record()
    snapshot = _snapshot(record)
    record[field] = record[field] + "_NEW"
    assert snapshot.matches_record(record) is False


def test_token04_changed_artifact_identity_invalidates_confirmation(tmp_path):
    artifact = tmp_path / "recovery.json"
    artifact.write_text("{}", encoding="utf-8")
    record = _record(artifact=str(artifact))
    snapshot = _snapshot(record)
    assert snapshot.matches_record(record) is True
    assert snapshot.artifact_matches() is True

    other = tmp_path / "other-recovery.json"
    other.write_text("{}", encoding="utf-8")
    moved = dict(record, artifact=str(other))
    assert snapshot.matches_record(moved) is False
    assert snapshot.artifact_matches() is True, (
        "the reviewed artifact still exists at the reviewed path")

    redigested = dict(record, digest="d" * 64)
    assert snapshot.matches_record(redigested) is False

    artifact.write_text('{"tampered": true}', encoding="utf-8")
    assert snapshot.matches_record(record) is True, (
        "token is the record identity; the artifact is checked separately")
    assert file_fingerprint(str(artifact)) != (
        snapshot.artifact_size, snapshot.artifact_sha256)
    assert snapshot.artifact_matches() is False


def test_token05_fresh_process_reload_reproduces_the_same_token():
    record = _record()
    expected = record_token(KEY, record)
    payload = json.dumps({"key": KEY, "record": record})
    code = (
        "import json, sys\n"
        "from fastprompter.core.conflict_snapshot import record_token\n"
        "data = json.load(sys.stdin)\n"
        "sys.stdout.write(record_token(data['key'], data['record']))\n"
    )
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    result = subprocess.run(
        [sys.executable, "-c", code], input=payload, capture_output=True,
        text=True, encoding="utf-8", env=env, timeout=120)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected
    assert _snapshot(record).matches_record(json.loads(payload)["record"]) is True


def test_token06_dictionary_key_order_does_not_change_the_token():
    record = _record()
    reordered = {name: record[name] for name in reversed(list(record))}
    assert reordered == record
    assert record_token(KEY, reordered) == record_token(KEY, record)


def test_token07_stable_silo_id_change_fails_closed():
    record = _record()
    snapshot = _snapshot(record)
    record["identity"] = [1, ["cat", False, "sid2"]]
    assert snapshot.matches_record(record) is False


def test_token08_same_slot_reused_by_another_silo_fails_closed():
    record = _record()
    snapshot = _snapshot(record)
    reused = _record(identity=[1, ["cat", False, "someone-else"]])
    assert reused["coords"] == record["coords"]
    assert reused["profile_id"] == record["profile_id"]
    assert snapshot.matches_record(reused) is False


def test_token09_other_profile_fails_closed():
    record = _record()
    snapshot = _snapshot(record, profile_id=1)
    assert snapshot.matches_record(_record(profile_id=2)) is False
    assert record_token(KEY, _record(profile_id=2)) != snapshot.record_token


def test_token10_unchanged_confirmation_succeeds():
    record = _record()
    snapshot = _snapshot(record)
    assert record_token(KEY, record) == snapshot.record_token
    assert snapshot.matches_record(record) is True


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema_version", 2),
        ("coords", ["cat", False, 8]),
        ("identity", [1, ["cat", False, "sid-other"]]),
        ("profile_id", 2),
        ("base_text", "OTHER_BASE"),
        ("local_text", "OTHER_LOCAL"),
        ("remote_text", "OTHER_REMOTE"),
        ("base_revision", 9),
        ("artifact", "C:/elsewhere/recovery.json"),
        ("digest", "e" * 64),
    ],
)
def test_token_material_fields_are_all_in_the_generation_fingerprint(
        field, value):
    """Guard the schema: a new material field must invalidate the token."""
    record = _record()
    baseline = record_token(KEY, record)
    mutated = dict(record)
    mutated[field] = value
    assert mutated[field] != record[field]
    assert record_token(KEY, mutated) != baseline
