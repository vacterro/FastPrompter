"""V4 Wave D — retention is a whole-set transaction, never a per-file delete.

The campaign's reproduced defect deleted one database from a two-profile set,
kept its sibling because the set then failed verification, and retired the set
manifest and inventory anyway. Every case here uses a disposable destination;
production storage is never touched.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from fastprompter.utils import backup_config, db_backup

TIGHT = dict(keep_five_min_hours=0.0001, keep_hourly_hours=0.0001,
             keep_daily_days=0.0001, keep_weekly_weeks=0.0001,
             keep_monthly_months=0.0001)
FUTURE = 400 * 86400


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


def tight():
    return backup_config.BackupConfig(**TIGHT)


def publish_sets(active, root, count, gap=1.05):
    out = []
    for _index in range(count):
        out.append(db_backup.publish_set(active, cfg=cfg(), root=str(root)))
        time.sleep(gap)
    return out


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def snapshot(root):
    state = {}
    for base, _dirs, names in os.walk(root):
        for name in names:
            # Lock + owner stamp are rewritten on every acquisition
            # (pid + timestamp); they are diagnostics, not package content.
            if name in (".fp-package.lock", ".fp-package.owner"):
                continue
            path = os.path.join(base, name)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            state[rel] = sha(path)
    return state


def set_manifests(root):
    return sorted(name for name in os.listdir(root)
                  if name.startswith(db_backup.SET_PREFIX)
                  and name.endswith(db_backup.SET_SUFFIX))


def orphan_generations(root):
    """Generation files no readable set manifest names."""
    claimed = set()
    for name in set_manifests(root):
        data = json.loads(open(os.path.join(root, name),
                              encoding="utf-8").read())
        claimed.update(entry["generation"] for entry in data["generations"])
    return sorted(entry["id"] for entry in db_backup.list_generations(root)
                  if entry["id"] not in claimed)


def orphan_inventories(root):
    owning = set()
    for name in set_manifests(root):
        data = json.loads(open(os.path.join(root, name),
                              encoding="utf-8").read())
        att = data.get("attachments")
        if att:
            owning.add(os.path.basename(str(att.get("inventory") or "")))
    return sorted(os.path.basename(path)
                  for path in db_backup._list_inventories(str(root))
                  if os.path.basename(path) not in owning)


# --- the reproduced P0-D exploit ------------------------------------------


def test_multi_profile_expiry_retires_whole_sets_and_leaves_no_orphans(
        tmp_path):
    data, active = workspace(tmp_path, profiles=(1, 2))
    root = tmp_path / "gen"
    sets = publish_sets(active, root, 4)
    before = snapshot(root)

    result = db_backup.prune(str(root), tight(),
                             now=time.time() + FUTURE)
    assert result["recovery"]["preserved"] == 0

    # Whole sets only: every surviving set verifies, every retired set left
    # no generation, inventory or manifest behind.
    surviving = set_manifests(root)
    assert surviving, "the last complete package must survive"
    for name in surviving:
        set_id = name[len(db_backup.SET_PREFIX):-len(db_backup.SET_SUFFIX)]
        verdict = db_backup.verify_set(str(root), set_id, deep=True)
        assert verdict["state"] == db_backup.VERIFIED, (name, verdict)

    retired = [info for info in sets
               if f"db_set.{info['set_id']}.json" not in surviving]
    assert retired, "expired history must be retired"
    for info in retired:
        for generation in info["generations"]:
            assert not os.path.exists(generation["path"]), (
                "a retired set must retire every generation it named")
        assert not os.path.exists(info["attachments"]["inventory"])
        assert not os.path.exists(info["manifest"])

    assert orphan_generations(root) == []
    assert orphan_inventories(root) == []
    # No content the operator had is claimed as removed without the unit.
    for rel, digest in snapshot(root).items():
        assert rel in before or rel.startswith(".fp-package"), rel


def test_dry_run_mutates_nothing(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    publish_sets(active, root, 3)
    before = snapshot(root)
    result = db_backup.prune(str(root), tight(), now=time.time() + FUTURE,
                             dry_run=True)
    assert result.get("dry_run") is True
    assert result["recovery"]["preserved"] == 0
    assert snapshot(root) == before, "dry-run must not move, retire or GC"
    assert not os.path.isdir(os.path.join(str(root),
                                          db_backup.RETIREMENT_DIR))


def test_a_failed_move_rolls_the_whole_unit_back(tmp_path, monkeypatch):
    data, active = workspace(tmp_path, profiles=(1, 2))
    root = tmp_path / "gen"
    sets = publish_sets(active, root, 3)
    before = snapshot(root)
    calls = {"n": 0}
    real = db_backup._move_to_quarantine

    def failing(source, destination):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("simulated quarantine failure")
        return real(source, destination)

    monkeypatch.setattr(db_backup, "_move_to_quarantine", failing)
    result = db_backup.prune(str(root), tight(), now=time.time() + FUTURE)

    assert result["pruned"] == []
    assert any("retention aborted" in r for r in result["refusals"])
    assert snapshot(root) == before, (
        "every component of every selected unit is restored before returning")
    assert not os.path.isdir(os.path.join(str(root),
                                          db_backup.RETIREMENT_DIR))
    for info in sets:
        verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
        assert verdict["state"] == db_backup.VERIFIED, (info["set_id"], verdict)


def test_a_manifest_or_inventory_move_failure_rolls_back(tmp_path,
                                                         monkeypatch):
    data, active = workspace(tmp_path, profiles=(1, 2))
    root = tmp_path / "gen"
    publish_sets(active, root, 3)
    before = snapshot(root)

    def failing(source, destination):
        name = os.path.basename(destination)
        if name.startswith(db_backup.SET_PREFIX) or \
                name.startswith(db_backup.INVENTORY_PREFIX):
            raise OSError(f"simulated failure moving {name}")
        return os.replace(source, destination)

    monkeypatch.setattr(db_backup, "_move_to_quarantine", failing)
    result = db_backup.prune(str(root), tight(), now=time.time() + FUTURE)
    assert result["pruned"] == []
    assert snapshot(root) == before


def test_an_external_change_after_admission_aborts_retention(tmp_path,
                                                             monkeypatch):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    sets = publish_sets(active, root, 3)
    victim = sets[0]["generations"][0]["generation"]

    real_hashes = db_backup._unit_generation_hashes

    def tampered(root_, unit):
        hashes = real_hashes(root_, unit)
        return {name: ("0" * 64 if name == victim else value)
                for name, value in hashes.items()}

    monkeypatch.setattr(db_backup, "_unit_generation_hashes", tampered)
    result = db_backup.prune(str(root), tight(), now=time.time() + FUTURE)
    assert result["pruned"] == []
    assert any("changed after admission" in r for r in result["refusals"])
    assert os.path.exists(os.path.join(str(root), victim))
    assert not os.path.isdir(os.path.join(str(root),
                                          db_backup.RETIREMENT_DIR))


# --- crash recovery --------------------------------------------------------


def _prepare_transaction(root, set_info, state="prepared"):
    components = [set_info["generations"][0]["path"],
                  set_info["generations"][0]["path"]
                  + db_backup.MANIFEST_SUFFIX,
                  set_info["manifest"],
                  set_info["attachments"]["inventory"]]
    txn = os.path.join(str(root), db_backup.RETIREMENT_DIR, "txn-recovery")
    files = os.path.join(txn, "files")
    os.makedirs(files, exist_ok=True)
    entries = []
    for path in components:
        rel = os.path.relpath(path, str(root)).replace(os.sep, "/")
        destination = os.path.join(files, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(destination), exist_ok=True)
        os.replace(path, destination)
        entries.append({"path": rel, "size": 0, "mtime_ns": 0,
                        "dev": 0, "ino": 0})
    intent = {"schema": db_backup.RETIREMENT_SCHEMA, "txn": "txn-recovery",
              "state": state, "created_utc": "2026-12-02T00:00:00Z",
              "units": [{"id": f"set:{set_info['set_id']}", "kind": "set",
                         "components": entries,
                         "generations": [set_info["generations"][0][
                             "generation"]]}]}
    with open(os.path.join(txn, db_backup.RETIREMENT_INTENT), "w",
              encoding="utf-8") as handle:
        json.dump(intent, handle)
    return txn


def test_a_prepared_transaction_is_rolled_back_on_recovery(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    _prepare_transaction(root, info, state="prepared")

    result = db_backup.recover_retention(str(root))
    assert result["recovered"] >= 4
    assert result["preserved"] == 0
    assert not os.path.isdir(os.path.join(str(root),
                                          db_backup.RETIREMENT_DIR))
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.VERIFIED, verdict["problems"]


def test_a_committed_transaction_is_finished_on_recovery(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    _prepare_transaction(root, info, state="committed")

    result = db_backup.recover_retention(str(root))
    assert result["committed"] >= 1
    assert not os.path.isdir(os.path.join(str(root),
                                          db_backup.RETIREMENT_DIR))
    assert set_manifests(root) == []
    assert db_backup.list_generations(str(root)) == []
    assert db_backup._list_inventories(str(root)) == []


def test_prune_recovers_an_interrupted_transaction_before_planning(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    _prepare_transaction(root, info, state="prepared")

    result = db_backup.prune(str(root), tight(), now=time.time() + FUTURE,
                             dry_run=True)
    assert result["recovery"]["recovered"] >= 4
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.VERIFIED, verdict["problems"]


# --- protection boundaries -------------------------------------------------


def test_a_corrupt_selected_set_is_kept_whole(tmp_path):
    data, active = workspace(tmp_path, profiles=(1, 2))
    root = tmp_path / "gen"
    sets = publish_sets(active, root, 3)
    oldest = sets[0]
    victim = oldest["generations"][0]["path"]
    stat = os.stat(victim)
    with open(victim, "r+b") as handle:
        handle.seek(0)
        handle.write(b"X" * 64)
    os.utime(victim, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    result = db_backup.prune(str(root), tight(), now=time.time() + FUTURE)
    assert os.path.exists(oldest["manifest"]), (
        "a set whose current bytes cannot be proven is kept as a whole unit")
    assert os.path.exists(oldest["attachments"]["inventory"])
    assert os.path.exists(victim)
    assert oldest["generations"][0]["generation"] not in result["pruned"]
    assert any("verification" in r for r in result["refusals"])


def test_a_protected_generation_keeps_its_whole_set(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    sets = publish_sets(active, root, 3)
    oldest = sets[0]
    with open(oldest["generations"][0]["path"] + db_backup.PROTECTED_SUFFIX,
              "w", encoding="utf-8") as handle:
        handle.write("keep")
    result = db_backup.prune(str(root), tight(), now=time.time() + FUTURE)
    assert os.path.exists(oldest["manifest"])
    assert os.path.exists(oldest["attachments"]["inventory"])
    assert os.path.exists(oldest["generations"][0]["path"])
    assert oldest["generations"][0]["generation"] not in result["pruned"]


def test_no_healthy_anchor_refuses_the_whole_pass(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    victim = info["generations"][0]["path"]
    stat = os.stat(victim)
    with open(victim, "r+b") as handle:
        handle.seek(0)
        handle.write(b"X" * 64)
    os.utime(victim, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    result = db_backup.prune(str(root), tight(), now=time.time() + FUTURE)
    assert result["pruned"] == []
    assert any("no deep-verified recovery anchor" in r
               for r in result["refusals"])
    assert os.path.exists(info["manifest"])


def test_a_shared_blob_survives_a_retired_set(tmp_path):
    data, active = workspace(tmp_path)
    (data / "files").mkdir()
    (data / "files" / "shared.bin").write_bytes(b"shared body")
    root = tmp_path / "gen"
    first = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    time.sleep(1.05)
    (data / "files" / "other.bin").write_bytes(b"other body")
    db_backup.publish_set(active, cfg=cfg(), root=str(root))
    time.sleep(1.05)
    (data / "files" / "shared.bin").write_bytes(b"shared body")
    third = db_backup.publish_set(active, cfg=cfg(), root=str(root))

    digest = None
    inv = json.loads(open(third["attachments"]["inventory"],
                          encoding="utf-8").read())
    digest = inv["files"]["files/shared.bin"]["sha256"]
    blob = os.path.join(db_backup._blob_root(str(root)), digest)
    assert os.path.isfile(blob)

    result = db_backup.prune(str(root), tight(), now=time.time() + FUTURE)
    assert result["pruned"], "the oldest set is expected to expire"
    assert not os.path.exists(first["manifest"])
    assert os.path.isfile(blob), (
        "a blob still referenced by the surviving set is never collected")
    verdict = db_backup.verify_set(str(root), third["set_id"], deep=True)
    assert verdict["state"] == db_backup.VERIFIED, verdict["problems"]
