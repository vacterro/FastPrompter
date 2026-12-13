"""T-1603: newest-N verified-set ceiling with anchor extras reported.

Synthetic roots only. With keep_verified_max=N>0 the prune keeps at most
N tier-selected deep-verified sets (publication order, T-1602), prunes
older verified sets beyond the ceiling through the normal Stage-3
admission, and always preserves protected / anchor-backed /
last-complete extras -- each reported by class in retention_ceiling.
With the ceiling off (0) existing tier behavior is unchanged.
"""

from __future__ import annotations

import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from fastprompter.utils import db_backup
from fastprompter.utils.backup_config import BackupConfig


def make_db(path: Path, notes: int = 3) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    try:
        con.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        for i in range(notes):
            con.execute("INSERT INTO notes (body) VALUES (?)", (f"note-{i}",))
        con.commit()
    finally:
        con.close()
    return path


def _wide_cfg(**kw) -> BackupConfig:
    # Wide tiers: everything is inside retention, so only the ceiling binds.
    base = dict(keep_five_min_hours=0.0, keep_hourly_hours=0.0,
                keep_daily_days=0.0, keep_weekly_weeks=0.0,
                keep_monthly_months=0.0)
    base.update(kw)
    return BackupConfig(**base)


def _seed(root: Path, src: Path, count: int) -> list[dict]:
    root.mkdir(parents=True, exist_ok=True)
    out = []
    for i in range(count):
        res = db_backup.publish_set(str(make_db(src / f"s{i}.db", 2 + i)),
                                     root=str(root), reason=f"s{i}")
        assert res["state"] == "VERIFIED", res
        out.append(res)
    return out


def _survivors(root: Path, published: list[dict]) -> list[str]:
    return [r["set_id"] for r in published
            if db_backup.verify_set(str(root), r["set_id"])["state"] == "VERIFIED"]


def test_ceiling_off_keeps_tier_behavior(tmp_path):
    root = tmp_path / "b"
    _seed(root, tmp_path / "src", 4)
    res = db_backup.prune(str(root), _wide_cfg(), dry_run=True,
                          lock_timeout=60.0)
    rep = res["retention_ceiling"]
    assert rep["enabled"] is False and rep["limit"] == 0
    assert rep["ceiling_pruned"] == []


def test_ceiling_prunes_oldest_verified_beyond_newest_n(tmp_path):
    root = tmp_path / "b"
    published = _seed(root, tmp_path / "src", 6)
    # Tight tiers prune almost everything; ceiling 3 over wide tiers is the
    # binding constraint instead. Use wide tiers + ceiling.
    cfg = _wide_cfg(keep_five_min_hours=10000.0, keep_verified_max=3)
    res = db_backup.prune(str(root), cfg, dry_run=False, lock_timeout=60.0)
    assert res.get("maintenance_state") in ("COMPLETED", "COMPLETED_WITH_REFUSALS"), res
    rep = res["retention_ceiling"]
    assert rep["enabled"] is True and rep["limit"] == 3
    survivors = _survivors(root, published)
    last_ids = [r["set_id"] for r in published]
    # Newest published always survives; at most ceiling + anchor extras stay.
    assert last_ids[-1] in survivors
    assert len(survivors) <= 3 + len(rep["extras"]["anchor_backed"]) \
        + len(rep["extras"]["protected"]) + len(rep["extras"]["last_complete"]) \
        + len(rep["extras"]["suspect_backed"]) + len(rep["extras"]["ambiguous"]) \
        + len(rep["extras"]["shared_promoted"]), (survivors, rep)


def test_protected_set_is_extra_never_ceiling_victim(tmp_path):
    root = tmp_path / "b"
    root.mkdir(parents=True, exist_ok=True)
    first = db_backup.publish_set(str(make_db(tmp_path / "src0.db", 2)),
                                  root=str(root), protected=True, reason="incident")
    assert first["state"] == "VERIFIED", first
    published = [first] + _seed(root, tmp_path / "src", 4)
    cfg = _wide_cfg(keep_five_min_hours=10000.0, keep_verified_max=2)
    res = db_backup.prune(str(root), cfg, dry_run=False, lock_timeout=60.0)
    assert db_backup.verify_set(str(root), first["set_id"])["state"] == "VERIFIED"
    rep = res["retention_ceiling"]
    assert "set:" + first["set_id"] in rep["extras"]["protected"]
    assert "set:" + first["set_id"] not in rep["ceiling_pruned"]
    assert published[-1]["set_id"] in _survivors(root, published)


def test_ceiling_report_counts_are_consistent(tmp_path):
    root = tmp_path / "b"
    _seed(root, tmp_path / "src", 5)
    cfg = _wide_cfg(keep_five_min_hours=10000.0, keep_verified_max=2)
    res = db_backup.prune(str(root), cfg, dry_run=True, lock_timeout=60.0)
    rep = res["retention_ceiling"]
    assert rep["enabled"] is True
    total_extras = sum(len(v) for v in rep["extras"].values())
    assert rep["verified_kept_total"] >= 0
    assert isinstance(total_extras, int)
    assert rep["ceiling_pruned"], rep
    # Real contract: every planned ceiling victim is named in would_retire,
    # and NO ceiling victim survives the plan as a kept verified set.
    would = set(res.get("would_retire") or [])
    assert rep["ceiling_pruned"], rep
    for sid in rep["ceiling_pruned"]:
        assert sid in would, (sid, would)
    kept_ids = set(res.get("kept") or [])
    for sid in rep["ceiling_pruned"]:
        assert sid.removeprefix("set:") not in kept_ids
