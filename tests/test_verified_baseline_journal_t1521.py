"""T-1521 wave C — journal schema, ownership, rollback and durability.

The audit reproduced forged/malformed journals being accepted or deleted,
a transaction-id path traversal, a rollback gap when the baseline disappeared,
and rename-only writes being described as durable. These controls pin each
defect against the real helpers.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))
import verified_baseline as vb  # noqa: E402


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def perf():
    return _load("perf_t1521_journal", "test_perf.py")


def _journal(root: Path, name: str = "a") -> Path:
    return vb.write_publication_journal(
        root, name * 32,
        previous={"state": "absent", "sha256": None, "payload": None},
        expected_baseline_sha256="1" * 64,
        tree_digest="2" * 64,
    )


def _mutate(path: Path, **changes) -> Path:
    payload = json.loads(path.read_text(encoding="utf-8"))
    for key, value in changes.items():
        if key.startswith("previous."):
            payload["previous"][key.split(".", 1)[1]] = value
        else:
            payload[key] = value
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
    return path


# ==========================================================================
# strict schema and ownership
# ==========================================================================

@pytest.mark.parametrize("field,value", [
    ("transaction_id", "evil"),
    ("target", "some/other/path.json"),
    ("expected_baseline_sha256", "not-a-digest"),
    ("tree_digest", "zzz"),
    ("previous.state", "BOGUS"),
    ("previous.sha256", "garbage"),
    ("previous.reason", 123),
    ("created_utc", 42),
])
def test_malformed_journal_fields_are_rejected(tmp_path, field, value):
    path = _mutate(_journal(tmp_path), **{field: value})
    assert vb.read_publication_journal(path) is None


def test_filename_and_embedded_transaction_identity_must_agree(tmp_path):
    path = _journal(tmp_path, "a")
    _mutate(path, transaction_id="b" * 32)
    assert vb.read_publication_journal(path) is None


@pytest.mark.parametrize("payload_b64", [12345, None])
def test_present_state_requires_a_valid_payload(tmp_path, payload_b64):
    path = _journal(tmp_path)
    _mutate(path, **{"previous.state": "present",
                     "previous.payload_b64": payload_b64,
                     "previous.sha256": "3" * 64})
    assert vb.read_publication_journal(path) is None


def test_absent_state_cannot_carry_a_payload(tmp_path):
    import base64

    payload = b"claimed but absent"
    path = _journal(tmp_path)
    _mutate(path, **{
        "previous.state": "absent",
        "previous.payload_b64": base64.b64encode(payload).decode("ascii"),
        "previous.sha256": vb._digest(payload),
    })
    assert vb.read_publication_journal(path) is None


def test_transaction_id_cannot_escape_the_journal_directory(tmp_path):
    with pytest.raises(ValueError):
        vb.journal_path(tmp_path, "../VICTIM")


def test_write_rejects_malformed_input(tmp_path):
    with pytest.raises(ValueError):
        vb.write_publication_journal(
            tmp_path, "../evil",
            previous={"state": "absent", "sha256": None, "payload": None},
            expected_baseline_sha256="1" * 64, tree_digest=None)
    with pytest.raises(ValueError):
        vb.write_publication_journal(
            tmp_path, "a" * 32,
            previous={"state": "present", "sha256": "1" * 64,
                      "payload": "not bytes"},
            expected_baseline_sha256="1" * 64, tree_digest=None)


def test_reconcile_never_deletes_an_undecidable_journal(tmp_path):
    path = _journal(tmp_path)
    _mutate(path, expected_baseline_sha256="NOT_HEX")
    with vb.publication_lock(tmp_path):
        outcomes = vb.reconcile_stale_journals(tmp_path)
    assert outcomes[0]["outcome"] == vb.JOURNAL_BLOCKED
    assert path.exists(), "undecidable rollback state was destroyed"


# ==========================================================================
# rollback and publication-state truth
# ==========================================================================

def test_withdraw_publication_restores_a_vanished_predecessor(perf, tmp_path):
    previous_payload = b"the previous baseline\n"
    journal = vb.write_publication_journal(
        tmp_path, "a" * 32,
        previous={"state": "present", "sha256": vb._digest(previous_payload),
                  "payload": previous_payload},
        expected_baseline_sha256="1" * 64, tree_digest=None)
    previous = vb.read_publication_journal(journal)
    restored = perf._withdraw_publication(
        tmp_path, journal, "1" * 64, previous)
    assert restored is True
    assert (vb.baseline_path(tmp_path)).read_bytes() == previous_payload
    assert not journal.exists()


@pytest.mark.parametrize("block", [
    {"state": "COMMITTED", "baseline_sha256": None, "written": True},
    {"state": "COMMITTED", "baseline_sha256": "1" * 64, "written": False},
    {"state": "COMMITTED", "baseline_sha256": "xyz", "written": True},
])
def test_malformed_committed_claims_are_not_current(tmp_path, block):
    block.setdefault("path", vb.BASELINE_REL)
    assert vb.publication_state(tmp_path, {"baseline": block}) != \
        vb.PUBLICATION_CURRENT


def test_atomic_write_is_fsynced(tmp_path, monkeypatch):
    calls = []
    real_fsync = os.fsync

    def counting_fsync(fd):
        calls.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(vb.os, "fsync", counting_fsync)
    vb._atomic_write_bytes(tmp_path / "payload.json", b'{"a": 1}\n')
    assert calls, "atomic write published bytes without fsync"


def test_reconcile_keeps_an_undecidable_vanished_predecessor(tmp_path):
    import base64

    payload = b"the predecessor"
    path = vb.write_publication_journal(
        tmp_path, "a" * 32,
        previous={"state": "present", "sha256": vb._digest(payload),
                  "payload": payload},
        expected_baseline_sha256="1" * 64, tree_digest=None)
    del base64
    with vb.publication_lock(tmp_path):
        outcomes = vb.reconcile_stale_journals(tmp_path)
    assert outcomes[0]["outcome"] == vb.JOURNAL_BLOCKED
    assert path.exists()
