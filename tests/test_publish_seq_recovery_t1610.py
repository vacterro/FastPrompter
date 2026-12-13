"""T-1610 (XIV): chronology evidence, classification truth, retry bound.

Wave A - sidecar chronology: a surviving generation manifest sidecar is
publication-order evidence even when its body is gone. Deleting the
newest body plus both counter files must never reuse its sequence.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

import test_publish_seq_recovery_t1606 as T16  # noqa: E402
from fastprompter.utils import db_backup  # noqa: E402


def test_surviving_sidecar_prevents_sequence_reuse(tmp_path):
    root, src = tmp_path / "b", tmp_path / "src"
    gen = db_backup.publish(str(T16.make_db(src / "s.db", 3)),
                            root=str(root), reason="x")
    assert gen["publish_seq"] == 1
    os.remove(gen["path"])
    for name in (db_backup.SEQ_NAME, db_backup.SEQ_HW_NAME):
        p = root / name
        if p.exists():
            p.unlink()
    assert db_backup._manifest_seq_high_water(str(root)) == 1
    assert db_backup._allocate_publish_seq(str(root)) == 2


def test_sidecar_and_body_deduplicate_to_one_owner(tmp_path):
    root, src = tmp_path / "b", tmp_path / "src"
    gen = db_backup.publish(str(T16.make_db(src / "s.db", 3)),
                            root=str(root), reason="x")
    owners, high = db_backup._seq_owners_high_water(str(root))
    assert high == 1
    assert owners[1] == {gen["id"]}


def test_nonexistent_root_is_not_empty_history(tmp_path):
    # Enumeration failure must not read as "no history": allocation on a
    # missing root has no evidence and must stay at the floor without
    # claiming reconciliation happened. The scan returns no owners, but
    # _manifest_seq_high_water must not crash and allocate must remain
    # monotonic from the counter files alone.
    missing = tmp_path / "does-not-exist"
    assert db_backup._manifest_seq_high_water(str(missing)) == 0
    owners, high = db_backup._seq_owners_high_water(str(missing))
    assert owners == {} and high is None


# --- Wave B: layered classification (XIV §3/4/5) ---------------------------

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../tools")))
import classify_backup_orphans as C  # noqa: E402
import sqlite3  # noqa: E402


def _one_set(tmp_path):
    root, src = tmp_path / "b", tmp_path / "src"
    published = T16._seed(root, src, 1)
    return root, src, published[0]


def test_quick_mode_never_labels_healthy_set_corrupt(tmp_path):
    root, _src, pub = _one_set(tmp_path)
    quick = C.classify(str(root), deep=False)
    row = quick["sets"][0]
    assert row["class"] == "structurally_present", row
    assert row["deep_state"] is None
    deep = C.classify(str(root), deep=True)
    assert deep["sets"][0]["class"] == "recoverable"


def test_same_size_corruption_is_per_component_corrupt(tmp_path):
    root, _src, pub = _one_set(tmp_path)
    gname = pub["generations"][0]["generation"]
    p = root / gname
    data = bytearray(p.read_bytes())
    data[100] ^= 0xFF
    p.write_bytes(bytes(data))
    row = C.classify(str(root), deep=True)["sets"][0]
    assert row["class"] == "corrupt_body", row
    assert gname in row["generations"]["present_but_corrupt"]
    comp = row["components"][0]
    assert comp["presence"] == "present"
    assert comp["content"] == "CORRUPT"
    assert comp["recoverable"] is False


def test_missing_and_healthy_components_classify_per_component(tmp_path):
    root, src, pub = _one_set(tmp_path)
    gname = pub["generations"][0]["generation"]
    os.remove(root / gname)
    row = C.classify(str(root), deep=True)["sets"][0]
    assert row["components"][0]["presence"] == "missing"
    assert row["class"] == "missing_bodies"


def test_storage_scopes_are_explicit_and_zero_authorized(tmp_path):
    root, _src, _pub = _one_set(tmp_path)
    report = C.classify(str(root), deep=True)
    st = report["storage"]
    assert st["authorized_retirement_bytes"] == 0
    assert st["actually_reclaimed_bytes"] == 0
    assert st["manifest_bytes"] > 0
    assert report["total_observed_bytes"] >= st["manifest_bytes"]
    assert "potentially_reclaimable_bytes" in st


# --- Wave C: bounded retry admission (XIV §6) -----------------------------

from fastprompter.utils import backup_config as bc  # noqa: E402


def test_failure_backoff_bounds_attempts_and_preserves_last_success(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    bc.update_status(str(data), last_success_utc=1000.0)
    t = 2000.0
    bc.note_failure(str(data), status="PARTIAL", error="x", now=t)
    st = bc.load_status(str(data))
    assert st["last_success_utc"] == 1000.0
    assert st["consecutive_failures"] == 1
    assert st["next_retry_utc"] == t + 300
    bc.note_failure(str(data), status="PARTIAL", error="x", now=t + 300)
    st = bc.load_status(str(data))
    assert st["consecutive_failures"] == 2
    assert st["next_retry_utc"] == t + 300 + 600
    for _ in range(6):
        bc.note_failure(str(data), status="FAILED", error="x",
                        now=st["next_retry_utc"])
        st = bc.load_status(str(data))
    # Backoff capped at one hour: growth stays bounded forever.
    assert st["next_retry_utc"] - st["last_attempt_utc"] <= 3600
    bc.note_success(str(data), set_id="s1")
    st = bc.load_status(str(data))
    assert st["consecutive_failures"] == 0 and st["next_retry_utc"] == 0.0


def test_is_due_respects_retry_gate_without_touching_success(tmp_path):
    cfg = bc.BackupConfig(enabled=True, interval_seconds=300)
    cfg.last_success_utc = 1000.0
    cfg.next_retry_utc = 5000.0
    assert db_backup.is_due(cfg, now=2000.0) is False
    assert db_backup.is_due(cfg, now=5000.0) is True
    cfg.next_retry_utc = 0.0
    assert db_backup.is_due(cfg, now=2000.0) is True
    assert db_backup.is_due(cfg, now=1100.0) is False
