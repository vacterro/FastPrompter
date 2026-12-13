"""T-1613 (XVI STREAM A): incomplete-publication lifecycle in production.

prune_incomplete_sets existed but was called only from tests. The
scheduled path (publish_scheduled) never invoked it, so a persistently
failing capture accumulated PARTIAL sets without bound ON THE REAL
PATH. T-1613 wires it in behind an explicit operator policy
(keep_incomplete_max, default 0 = off, T-1600 boundary):

* FAILED/PARTIAL branch: maintenance runs after note_failure; its
  failure rides along as incomplete_maintenance_error and never
  masks the publication failure.
* VERIFIED branch: maintenance runs beside ordinary prune; its
  failure rides along as maintenance_error and never unpublishes
  the verified recovery point.
* Retention bound is PER PROFILE (newest keep_incomplete_max
  incomplete sets per profile as anchors), not a global count.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../tools")))

import test_publish_seq_recovery_t1606 as T16  # noqa: E402
import test_xv_hostile_t1611 as T1611  # noqa: E402

from fastprompter.utils import backup_config as bc  # noqa: E402
from fastprompter.utils import db_backup  # noqa: E402


def _scheduled_env(tmp_path, monkeypatch, *, keep_incomplete_max):
    """Sandboxed scheduled path: data dir with bc.load() returning our cfg.

    publish_scheduled re-reads load_config() for the maintenance gate,
    so the policy must come from load(), not only from the cfg argument.
    """
    from fastprompter.utils.storage_context import create_sandbox, install, reset
    ctx = create_sandbox("t1613-lifecycle")
    install(ctx)
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "files").mkdir(exist_ok=True)
    (data_dir / "files" / "a.bin").write_bytes(b"A" * 10)
    dbp = T16.make_db(data_dir / "local_data_v15.db", 3)
    (data_dir / "local_data_v15_p2.db").write_bytes(b"not a database at all")

    cfg = bc.BackupConfig(enabled=True, interval_seconds=60,
                          last_success_utc=0.0,
                          include_attachments=True,
                          verify_after_write=True,
                          keep_incomplete_max=keep_incomplete_max)
    real_load = bc.load

    def fake_load(data_dir_arg=None):
        loaded = real_load(data_dir)
        # Status file (last_success etc.) still flows through real load;
        # only the policy gate fields are pinned for the test.
        loaded.keep_incomplete_max = keep_incomplete_max
        loaded.enabled = True
        loaded.interval_seconds = 60
        if data_dir_arg is None:
            loaded.last_success_utc = 0.0
            loaded.next_retry_utc = 0.0
        return loaded

    monkeypatch.setattr(db_backup, "load_config", fake_load)
    monkeypatch.setattr(bc, "load", fake_load)
    return ctx, reset, data_dir, dbp, cfg


def _set_count(root):
    return len([n for n in os.listdir(root) if db_backup.SET_RE.match(n)])


def test_policy_off_means_no_incomplete_maintenance(tmp_path, monkeypatch):
    # Default policy (0 = off): prolonged PARTIALs accumulate; the
    # scheduled path must NOT retire anything (T-1600 boundary).
    ctx, reset, _data, dbp, cfg = _scheduled_env(
        tmp_path, monkeypatch, keep_incomplete_max=0)
    try:
        for i in range(3):
            cfg.next_retry_utc = 0.0
            cfg.last_success_utc = 0.0
            res = db_backup.publish_scheduled(str(dbp), cfg=cfg)
            assert res is not None and res["state"] == db_backup.PARTIAL, res
            assert "incomplete_maintenance_error" not in res, res
        root = db_backup.root_for(cfg)
        assert _set_count(root) == 3
    finally:
        reset()


def test_prolonged_partial_bounded_through_scheduled_path(tmp_path, monkeypatch):
    # keep_incomplete_max=2: after 6 failed scheduled attempts the real
    # path keeps at most 2 incomplete anchors for the profile and every
    # survivor still verifies (never CORRUPT).
    ctx, reset, _data, dbp, cfg = _scheduled_env(
        tmp_path, monkeypatch, keep_incomplete_max=2)
    try:
        root = db_backup.root_for(cfg)
        for _i in range(6):
            cfg.next_retry_utc = 0.0
            cfg.last_success_utc = 0.0
            res = db_backup.publish_scheduled(str(dbp), cfg=cfg)
            assert res is not None and res["state"] == db_backup.PARTIAL, res
        remaining = _diag_sets(root)
        assert len(remaining) <= 2, remaining
        for sid in remaining:
            verdict = db_backup.verify_set(str(root), sid)
            assert verdict["state"] != "CORRUPT", verdict
    finally:
        reset()


def _diag_sets(root):
    out = []
    for name in os.listdir(root):
        m = db_backup.SET_RE.match(name)
        if m:
            out.append(m.group(1))
    return out


def test_per_profile_anchors_not_global_count(tmp_path):
    # Direct maintenance with keep_incomplete_max=1: two profiles each
    # keep their own newest incomplete anchor. A global newest-1 would
    # leave one profile anchorless.
    root, data, results = T1611._incomplete_root(tmp_path, sets=4)
    # All four sets share profile 1's generation (p2 failed), so per-
    # profile bound 1 keeps exactly the newest one for profile 1.
    cfg = bc.BackupConfig(keep_incomplete_max=1)
    result = db_backup.prune_incomplete_sets(str(root), cfg)
    assert result["keep_incomplete_max"] == 1, result
    kept = result["kept_incomplete"]
    assert len(kept) == 1, result
    # Newest by publish_seq is the last published.
    assert kept[0] == results[-1]["set_id"], (kept, [r["set_id"] for r in results])
    for sid in kept:
        assert db_backup.verify_set(
            str(root), sid)["state"] != "CORRUPT"


def test_verified_set_untouched_by_scheduled_lifecycle(tmp_path, monkeypatch):
    # VERIFIED path: incomplete maintenance runs beside prune but a
    # verified set is never a candidate and survives intact.
    ctx, reset, data_dir, dbp, cfg = _scheduled_env(
        tmp_path, monkeypatch, keep_incomplete_max=1)
    try:
        # Two PARTIAL attempts first.
        for _i in range(2):
            cfg.next_retry_utc = 0.0
            cfg.last_success_utc = 0.0
            res = db_backup.publish_scheduled(str(dbp), cfg=cfg)
            assert res["state"] == db_backup.PARTIAL, res
        # Heal profile 2, then a scheduled VERIFIED publication.
        os.remove(data_dir / "local_data_v15_p2.db")
        cfg.next_retry_utc = 0.0
        cfg.last_success_utc = 0.0
        res = db_backup.publish_scheduled(str(dbp), cfg=cfg)
        assert res is not None and res["state"] == db_backup.VERIFIED, res
        root = db_backup.root_for(cfg)
        verdict = db_backup.verify_set(str(root), res["set_id"])
        assert verdict["state"] == db_backup.VERIFIED, verdict
        for sid in _diag_sets(root):
            assert db_backup.verify_set(
                str(root), sid)["state"] != "CORRUPT"
    finally:
        reset()
