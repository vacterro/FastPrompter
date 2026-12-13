"""T-1608 (XIII Wave B): ownership-graph lifecycle regression.

History: the live backup root accumulated 866 set manifests referencing
2,571 generation bodies that no longer exist, while only the newest
anchors survived. The producing retention deleted generation bodies
without retiring their owning sets. The current tree retires WHOLE
units transactionally; these tests lock that contract so no supported
path can reintroduce the orphan shape:

* prune never leaves a surviving set manifest naming a missing body
  (whole-unit retirement: set manifest + generations + inventory go
  together, or everything stays);
* a generation shared by two sets is never deleted under a surviving
  co-owner (promotion-by-sharing keeps the group whole);
* the legacy per-inventory age deleter refuses outright instead of
  deleting inventories out from under their sets;
* attachment blobs referenced by a retained set survive every pass.
"""

from __future__ import annotations

import json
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


def _tight_cfg() -> BackupConfig:
    return BackupConfig(keep_five_min_hours=0.0, keep_hourly_hours=0.0,
                        keep_daily_days=0.0, keep_weekly_weeks=0.0,
                        keep_monthly_months=0.0)


def _seed(root: Path, src: Path, count: int) -> list[dict]:
    root.mkdir(parents=True, exist_ok=True)
    out = []
    for i in range(count):
        res = db_backup.publish_set(str(make_db(src / f"s{i}.db", 2 + i)),
                                    root=str(root), reason=f"s{i}")
        assert res["state"] == "VERIFIED", res
        out.append(res)
    return out


def _assert_no_orphans(root: Path) -> list[str]:
    """Every surviving set manifest must still own all of its bodies."""
    orphans = []
    for s in db_backup.list_sets(str(root)):
        for name in s["generations"]:
            if not os.path.isfile(str(root) + "/" + name):
                orphans.append(f"{s['id']} -> missing {name}")
    return orphans


def test_prune_never_orphans_surviving_sets(tmp_path):
    root, src = tmp_path / "b", tmp_path / "src"
    published = _seed(root, src, 6)
    res = db_backup.prune(str(root), _tight_cfg(), dry_run=False,
                          lock_timeout=60.0)
    assert res.get("maintenance_state") in (
        "COMPLETED", "COMPLETED_WITH_REFUSALS"), res
    orphans = _assert_no_orphans(root)
    assert orphans == [], orphans
    # The newest published set is still a live recovery point.
    last = published[-1]
    assert db_backup.verify_set(str(root), last["set_id"])["state"] \
        == "VERIFIED"


def test_shared_generation_never_deleted_under_survivor(tmp_path):
    root, src = tmp_path / "b", tmp_path / "src"
    published = _seed(root, src, 3)
    # Make set-2 share set-1's generation: append the same generation
    # entry to set-1's manifest is not the production shape; the real
    # shape is publish_set reusing one generation across sets, which the
    # engine only produces via the shared-generation preservation path.
    # Exercise it directly: two sets naming one generation body.
    shared = published[0]["generations"][0]["generation"]
    ghost_path = root / f"db_set.{'ab' * 8}.json"
    manifest = json.loads(
        (root / f"db_set.{published[2]['set_id']}.json").read_text(
            encoding="utf-8"))
    ghost = dict(manifest)
    ghost["set_id"] = "ab" * 8
    ghost["generations"] = [dict(manifest["generations"][0],
                                 generation=shared)]
    ghost["publish_seq"] = published[0]["manifest_data"]["publish_seq"]
    ghost_path.write_text(json.dumps(ghost), encoding="utf-8")

    res = db_backup.prune(str(root), _tight_cfg(), dry_run=False,
                          lock_timeout=60.0)
    assert res.get("maintenance_state") in (
        "COMPLETED", "COMPLETED_WITH_REFUSALS"), res
    assert _assert_no_orphans(root) == []
    # The shared body survives while any owner survives it.
    if db_backup.verify_set(str(root), published[2]["set_id"])["state"] \
            == "VERIFIED":
        assert os.path.isfile(str(root / shared))


def test_legacy_inventory_deleter_refuses(tmp_path):
    root, src = tmp_path / "b", tmp_path / "src"
    published = _seed(root, src, 2)
    assert published
    before = sorted(p.name for p in
                    (root / db_backup.ATTACH_DIR).glob("inventory.*.json"))
    assert before, "seed produced no attachment inventory"
    removed = db_backup._prune_attachment_inventories(
        str(root), _tight_cfg(), now=10 ** 12)
    assert removed == [], removed
    after = sorted(p.name for p in
                   (root / db_backup.ATTACH_DIR).glob("inventory.*.json"))
    assert after == before
    assert _assert_no_orphans(root) == []


def test_retained_set_blobs_survive_prune(tmp_path):
    root, src = tmp_path / "b", tmp_path / "src"
    # Source profile with real attachment files so inventories bind blobs.
    data_dir = src / "profile"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "notes.txt").write_text("hello attachment", encoding="utf-8")
    db = make_db(data_dir / "local_data_v15.db", 3)
    root.mkdir(parents=True, exist_ok=True)
    res = db_backup.publish_set(str(db), root=str(root), reason="attach")
    assert res["state"] == "VERIFIED", res
    blobs_before = sorted(p.name for p in
                          (root / db_backup.ATTACH_DIR / "blobs").iterdir()
                          if p.is_file())
    db_backup.prune(str(root), _tight_cfg(), dry_run=False,
                    lock_timeout=60.0)
    if db_backup.verify_set(str(root), res["set_id"])["state"] == "VERIFIED":
        blobs_after = sorted(
            p.name for p in (root / db_backup.ATTACH_DIR / "blobs").iterdir()
            if p.is_file())
        assert blobs_before == blobs_after, (blobs_before, blobs_after)
    assert _assert_no_orphans(root) == []
