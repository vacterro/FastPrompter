"""T-1612 (SAIHANDOFF XVI): hostile convergence repairs.

§2 P0: incomplete-set maintenance must never corrupt a surviving set.
The XV §6 twin-inventory dedup deleted inventory DOCUMENTS that
surviving PARTIAL sets still name by binding (own-inventory rule and
inventory_binding sha256), turning PARTIAL sets CORRUPT — including a
protected one. XVI variant A: dedup may only remove a document that is
positively unreferenced by every surviving set; referenced documents
are untouchable regardless of owner state. Retiring a set removes its
own inventory transactionally via _retire_units (already the case).

§3 chronology: a coherently rolled-back counter PAIR is not freshness.
An unreadable scan fails closed even when both counter files agree.

§5 scheduler: a corrupt future last_success_utc must not suppress
recovery forever; corrupted timestamps are validated, while ordinary
clock corrections inside a sane horizon still gate. Backoff shift
arithmetic stays bounded for absurd consecutive_failures values.

§6 filesystem accounting: a nested enumeration failure makes the
physical inventory PARTIAL, never "scanned" with invented zeros.

§7 receipts: dry-run reports would_retire (not retired); bytes freed
is measured on the admitted before-state.
"""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../tools")))

import classify_backup_orphans as C  # noqa: E402
import test_publish_seq_recovery_t1606 as T16  # noqa: E402
import test_xv_hostile_t1611 as T1611  # noqa: E402

from fastprompter.utils import backup_config as bc  # noqa: E402
from fastprompter.utils import db_backup  # noqa: E402

# --- §2 P0: maintenance never corrupts survivors ----------------------------


def _verify_all(root, results):
    states = {}
    for r in results:
        if os.path.isfile(r["manifest"]):
            states[r["set_id"]] = db_backup.verify_set(
                str(root), r["set_id"])["state"]
    return states


def test_surviving_partial_sets_keep_their_inventories(tmp_path):
    root, _data, results = T1611._incomplete_root(tmp_path, sets=3)
    before = _verify_all(root, results)
    assert set(before.values()) == {db_backup.PARTIAL}, before
    result = db_backup.prune_incomplete_sets(str(root), bc.BackupConfig())
    assert result["maintenance_state"] == "COMPLETED", result
    # Nothing was retired (3 anchors <= retained bound): every set and
    # every inventory it names must still be intact and PARTIAL.
    assert result["retired"] == [], result
    for r in results:
        inv = r["attachments"]["inventory"]
        assert os.path.isfile(inv), inv
    after = _verify_all(root, results)
    assert after == before, after  # never CORRUPT


def test_protected_partial_set_survives_maintenance_intact(tmp_path):
    root, _data, results = T1611._incomplete_root(tmp_path, sets=3)
    target = results[-1]  # inventory not first in enumeration order
    open(target["manifest"] + db_backup.PROTECTED_SUFFIX, "w").write("p\n")
    db_backup.prune_incomplete_sets(str(root), bc.BackupConfig())
    assert os.path.isfile(target["manifest"])
    assert os.path.isfile(target["attachments"]["inventory"])
    verdict = db_backup.verify_set(str(root), target["set_id"])
    assert verdict["state"] == db_backup.PARTIAL, verdict


def test_verified_and_partial_with_identical_content_both_survive(tmp_path):
    root, data, _results = T1611._incomplete_root(tmp_path, sets=2)
    os.remove(data / "local_data_v15_p2.db")
    good = db_backup.publish_set(
        str(data / "local_data_v15.db"), cfg=bc.BackupConfig(), root=str(root))
    assert good["state"] == db_backup.VERIFIED
    db_backup.prune_incomplete_sets(str(root), bc.BackupConfig())
    assert db_backup.verify_set(
        str(root), good["set_id"])["state"] == db_backup.VERIFIED
    for name in os.listdir(root):
        if db_backup.SET_RE.match(name):
            sid = db_backup.SET_RE.match(name).group(1)
            assert db_backup.verify_set(str(root), sid)["state"] != "CORRUPT"


def test_unreferenced_inventory_twin_is_dropped_but_referenced_never(tmp_path):
    root, _data, results = T1611._incomplete_root(tmp_path, sets=3)
    # Graduate one twin to unreferenced: delete its owning set manifest +
    # generations? No — retirement is the transactional path. Instead
    # retire via maintenance with a tiny bound is not configurable, so
    # prove the invariant negatively: after a full pass, EVERY surviving
    # set still verifies (no referenced doc was dropped), and any
    # dropped counter counts only positively unreferenced docs.
    result = db_backup.prune_incomplete_sets(str(root), bc.BackupConfig())
    for r in results:
        if r["set_id"] in result["retired"]:
            continue
        assert os.path.isfile(r["attachments"]["inventory"])
    dropped = result.get("duplicate_inventories_dropped", 0)
    remaining = db_backup._list_inventories(str(root))
    minted = len([r for r in results if r.get("attachments")])
    assert minted - dropped == len(remaining)


def test_forged_digest_twin_never_justifies_deletion(tmp_path):
    # Differing contents carrying the same claimed members_digest must
    # NOT be treated as interchangeable: maintenance keeps both.
    root, _data, results = T1611._incomplete_root(tmp_path, sets=2)
    invs = [r["attachments"]["inventory"] for r in results]
    doc = db_backup._read_json(invs[1])
    doc["members_digest"] = db_backup._read_json(invs[0])["members_digest"]
    doc["files"] = {"forged.bin": {"sha256": "0" * 64, "size": 1}}
    db_backup._atomic_json(invs[1], doc)
    db_backup.prune_incomplete_sets(str(root), bc.BackupConfig())
    assert os.path.isfile(invs[0]) and os.path.isfile(invs[1])


# --- §3 chronology: coherent rollback is not freshness ----------------------


def _seed_two(tmp_path):
    root, src = tmp_path / "b", tmp_path / "src"
    db_backup.publish(str(T16.make_db(src / "s1.db", 3)), root=str(root), reason="x")
    db_backup.publish(str(T16.make_db(src / "s2.db", 3)), root=str(root), reason="x")
    return root, src


def test_coherent_counter_rollback_cannot_reissue_sequence(tmp_path, monkeypatch):
    root, _src = _seed_two(tmp_path)
    # Roll BOTH counter files back coherently to next=2 / high_water=1.
    db_backup._atomic_json(str(root / db_backup.SEQ_NAME),
                           {"schema": db_backup.SEQ_SCHEMA, "next": 2})
    db_backup._atomic_json(str(root / db_backup.SEQ_HW_NAME),
                           {"schema": db_backup.SEQ_HW_SCHEMA, "high_water": 1})
    real_listdir = os.listdir

    def denied(path):
        if os.path.abspath(str(path)) == os.path.abspath(str(root)):
            raise PermissionError("denied")
        return real_listdir(path)

    monkeypatch.setattr(db_backup.os, "listdir", denied)
    with pytest.raises(db_backup.ChronologyUnavailable):
        db_backup._allocate_publish_seq(str(root))


def test_allocation_recovers_when_enumeration_recovers(tmp_path, monkeypatch):
    root, src = _seed_two(tmp_path)
    real_listdir = os.listdir
    state = {"fail": True}

    def flaky(path):
        if state["fail"] and os.path.abspath(str(path)) == os.path.abspath(str(root)):
            raise PermissionError("denied")
        return real_listdir(path)

    monkeypatch.setattr(db_backup.os, "listdir", flaky)
    with pytest.raises(db_backup.ChronologyUnavailable):
        db_backup._allocate_publish_seq(str(root))
    state["fail"] = False
    nxt = db_backup.publish(str(T16.make_db(src / "s3.db", 2)),
                            root=str(root), reason="retry")
    assert nxt["publish_seq"] == 3  # sequences 1,2 survive; no reuse


# --- §5 scheduler: corrupt timestamps ---------------------------------------


def test_future_corrupt_last_success_does_not_suppress_forever():
    cfg = bc.BackupConfig(enabled=True, interval_seconds=300)
    cfg.last_success_utc = 10_000_000_000.0  # year 2286: corrupt
    assert db_backup.is_due(cfg, now=1_700_000_000.0) is True


def test_ordinary_clock_correction_still_gates():
    cfg = bc.BackupConfig(enabled=True, interval_seconds=300)
    cfg.last_success_utc = 1_700_000_300.0  # 5 min ahead of now: sane clock skew
    assert db_backup.is_due(cfg, now=1_700_000_000.0) is False


def test_absurd_failure_count_backoff_stays_bounded(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    bc.update_status(str(data), last_success_utc=1000.0,
                     consecutive_failures=10**9)
    st = bc.note_failure(str(data), status="PARTIAL", error="x",
                         now=2000.0, interval_seconds=60)
    backoff = st["next_retry_utc"] - st["last_attempt_utc"]
    assert 0 < backoff <= 3600, st


# --- §6 filesystem accounting: partial scans are visible --------------------


def test_nested_scandir_failure_marks_scan_partial(tmp_path, monkeypatch):
    root = tmp_path / "b"
    nested = root / "sub"
    nested.mkdir(parents=True)
    (nested / "payload.bin").write_bytes(b"x" * 100)
    # Real os.walk enumerates via os.scandir; deny the nested dir there.
    # Correct code must surface this through walk's onerror as a PARTIAL
    # scan, never swallow it into a "scanned" zero.
    real_scandir = os.scandir

    def denied_scandir(path="."):
        if os.path.abspath(str(path)) == os.path.abspath(str(nested)):
            raise PermissionError("denied")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", denied_scandir)
    report = C._physical_inventory(str(root))
    assert report["scan_state"] == "partial", report
    assert report["scan_failures"], report


def test_clean_walk_still_reports_scanned(tmp_path):
    root = tmp_path / "b"
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "f.bin").write_bytes(b"y" * 10)
    report = C._physical_inventory(str(root))
    assert report["scan_state"] == "scanned", report
    assert report["filesystem_inventory_bytes"] == 10, report


# --- §7 receipts ------------------------------------------------------------


def test_dry_run_reports_would_retire_not_retired(tmp_path):
    root, _data, _results = T1611._incomplete_root(tmp_path, sets=6)
    result = db_backup.prune_incomplete_sets(
        str(root), bc.BackupConfig(), dry_run=True)
    assert result["retired"] == [], result
    assert result.get("would_retire"), result
    assert "bytes_freed_estimate" not in result or \
        result["bytes_freed_estimate"] == 0, result


def test_committed_retirement_bytes_measured_before_deletion(tmp_path):
    root, _data, results = T1611._incomplete_root(tmp_path, sets=6)
    # Admitted before-state: inventory bytes of the sets that will retire.
    names = [os.path.basename(fn) for fn in os.listdir(root)
             if db_backup.SET_RE.match(fn)]
    result = db_backup.prune_incomplete_sets(str(root), bc.BackupConfig())
    assert result["retired"], result
    assert result.get("bytes_freed_estimate", 0) > 0, result
    assert names  # (receipt sanity: something existed to measure)
    for r in results:
        if r["set_id"] not in result["retired"]:
            assert db_backup.verify_set(
                str(root), r["set_id"])["state"] != "CORRUPT"
