"""Backup engine hardening V2 — the ten reproduced defects, as contracts.

Each test here is a NEGATIVE WITNESS: it fails against the audited pre-fix
implementation and passes only when the authoritative mechanism is repaired.
None of them touches operator data; every workspace is disposable.

Covered:
  P0-A same-size/same-mtime attachment replacement and mid-capture mutation
  P0-B corrupted payload / poisoned inventory refused, destination preserved
  P0-C protected set keeps its inventory and blobs through retention
  P0-D the secondary destination independently recovers the declared package
  P0-E foreign and orphan files are never deleted by pruning
  P1-F customized backup configuration is actually captured and covered
  P0-G a sandbox cannot be pointed at (fake) production storage
  P0-H inventory path traversal, ADS, reserved names and blob_root are untrusted
  P0-I the last generation of every profile survives pruning
  P1-J a worker cannot revert newer operator policy
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

import pytest

from fastprompter.utils import backup_config, db_backup, storage_context
from fastprompter.utils.storage_context import (
    StorageViolation,
    create_sandbox,
    current_context,
    install,
)


def make_db(path: str, notes: list[str], profile_id: int = 1) -> None:
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE temp_presets_v2 (category TEXT, slot INTEGER,"
                    " content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE archive_temp_presets_v2 (category TEXT,"
                    " slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("CREATE TABLE presets (category TEXT, slot INTEGER,"
                    " name TEXT, content TEXT)")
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
        make_db(str(path), [f"note for profile {pid}"], profile_id=pid)
        if pid == 1:
            active = str(path)
    return data, active or str(data / "local_data_v15.db")


def attach(data, rel: str, body: bytes):
    target = data / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(body)
    return target


def cfg_with(**kw):
    base = dict(include_attachments=True, include_audio=False)
    base.update(kw)
    return backup_config.BackupConfig(**base)


# --- P0-A: reuse must be content-identity, not a stat hint -----------------


def test_same_size_same_mtime_replacement_is_not_restored_stale(tmp_path):
    data, active = workspace(tmp_path)
    target = attach(data, "files/a.txt", b"AAAA")
    root = str(tmp_path / "gen")
    cfg = cfg_with()

    db_backup.publish_set(active, cfg=cfg, root=root)
    before = os.stat(target)

    # The exact audited witness: same size, same mtime_ns, different bytes.
    target.write_bytes(b"BBBB")
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert os.stat(target).st_size == before.st_size
    assert os.stat(target).st_mtime_ns == before.st_mtime_ns

    second = db_backup.publish_set(active, cfg=cfg, root=root)
    fresh = tmp_path / "restore"
    fresh.mkdir()
    result = db_backup.restore_attachments(second["attachments"]["inventory"],
                                          str(fresh))
    assert result["complete"] is True, result
    assert (fresh / "files" / "a.txt").read_bytes() == b"BBBB", (
        "a same-size/same-mtime replacement must never be served from the "
        "old blob")


def test_capture_refuses_a_source_that_changes_under_it(tmp_path, monkeypatch):
    data, _active = workspace(tmp_path)
    attach(data, "files/churn.bin", b"start")
    root = str(tmp_path / "gen")

    real = db_backup.sha256_file

    def churn(path):
        digest = real(path)
        if os.path.basename(str(path)) == "churn.bin":
            with open(path, "ab") as f:
                f.write(b"x")
        return digest

    monkeypatch.setattr(db_backup, "sha256_file", churn)
    with pytest.raises(RuntimeError):
        db_backup.store_attachments(str(data), root)


def test_a_corrupt_existing_blob_is_repaired_from_the_source(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"body")
    root = str(tmp_path / "gen")
    cfg = cfg_with()
    first = db_backup.publish_set(active, cfg=cfg, root=root)
    inv = json.loads(open(first["attachments"]["inventory"],
                          encoding="utf-8").read())
    digest = inv["files"]["files/a.txt"]["sha256"]
    blob = os.path.join(inv["blob_root"], digest)
    assert db_backup.sha256_file(blob) == digest
    with open(blob, "wb") as f:
        f.write(b"EVIL")

    second = db_backup.publish_set(active, cfg=cfg, root=root)
    assert second["attachments"]["repaired"] == 1
    assert db_backup.sha256_file(blob) == digest, (
        "an authoritative blob must be re-verified and repaired before reuse")


# --- P0-B: restore validates identity, refuses corruption ------------------


def test_restore_refuses_a_corrupted_payload(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"good body")
    root = str(tmp_path / "gen")
    info = db_backup.publish_set(active, cfg=cfg_with(), root=root)
    inv_path = info["attachments"]["inventory"]
    inv = json.loads(open(inv_path, encoding="utf-8").read())
    digest = inv["files"]["files/a.txt"]["sha256"]
    with open(os.path.join(inv["blob_root"], digest), "wb") as f:
        f.write(b"EVIL")

    fresh = tmp_path / "restore"
    fresh.mkdir()
    result = db_backup.restore_attachments(inv_path, str(fresh))
    assert result["complete"] is False
    assert result["written"] == 0
    assert any(r["code"] == "corrupt_blob" for r in result["reasons"])
    assert not (fresh / "files" / "a.txt").exists(), (
        "a corrupted body must never be materialised")


def test_failed_restore_preserves_the_existing_destination(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"good body")
    root = str(tmp_path / "gen")
    info = db_backup.publish_set(active, cfg=cfg_with(), root=root)
    inv_path = info["attachments"]["inventory"]
    inv = json.loads(open(inv_path, encoding="utf-8").read())
    digest = inv["files"]["files/a.txt"]["sha256"]
    with open(os.path.join(inv["blob_root"], digest), "wb") as f:
        f.write(b"EVIL")

    dest = tmp_path / "dest"
    (dest / "files").mkdir(parents=True)
    existing = dest / "files" / "a.txt"
    existing.write_bytes(b"ORIGINAL")
    result = db_backup.restore_attachments(inv_path, str(dest))
    assert result["complete"] is False
    assert existing.read_bytes() == b"ORIGINAL", (
        "a refused restore must leave every destination file untouched")


def test_a_wrong_manifested_hash_is_refused(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"good body")
    info = db_backup.publish_set(active, cfg=cfg_with(),
                                 root=str(tmp_path / "gen"))
    inv_path = info["attachments"]["inventory"]
    inv = json.loads(open(inv_path, encoding="utf-8").read())
    inv["files"]["files/a.txt"]["sha256"] = "0" * 64
    with open(inv_path, "w", encoding="utf-8") as f:
        json.dump(inv, f)
    fresh = tmp_path / "restore"
    fresh.mkdir()
    result = db_backup.restore_attachments(inv_path, str(fresh))
    assert result["complete"] is False
    assert not (fresh / "files" / "a.txt").exists()


# --- P0-C: protection propagates to inventory and blobs --------------------


def test_a_protected_set_keeps_its_inventory_and_blobs(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/keep.bin", b"protected body")
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg_with(), root=str(root),
                                 protected=True)
    inv_path = info["attachments"]["inventory"]
    inv = json.loads(open(inv_path, encoding="utf-8").read())
    blob = os.path.join(inv["blob_root"],
                        inv["files"]["files/keep.bin"]["sha256"])
    assert os.path.isfile(blob)

    # Age the whole component family beyond every tier.
    old = time.time() - 2 * 365 * 86400
    os.utime(inv_path, (old, old))
    os.utime(blob, (old, old))
    for gen in info["generations"]:
        os.utime(gen["path"], (old, old))

    newest_ts = db_backup._generation_ts(
        db_backup.list_generations(str(root))[0])
    tight = backup_config.BackupConfig(keep_five_min_hours=0.0001,
                                       keep_hourly_hours=0.0001,
                                       keep_daily_days=0.0001,
                                       keep_weekly_weeks=0.0001,
                                       keep_monthly_months=0.0001)
    db_backup.prune(str(root), tight, now=newest_ts + 400 * 86400)

    assert os.path.isfile(info["generations"][0]["path"]), (
        "the protected generation must survive")
    assert os.path.isfile(inv_path), (
        "a protected set must keep the inventory it owns")
    assert os.path.isfile(blob), (
        "a protected set must keep every blob its inventory references")


# --- P0-D: the secondary destination is a recoverable package --------------


def test_secondary_package_recovers_after_primary_is_deleted(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/code/audapack/shot.bin", b"attachment payload")
    (data / "backup_config.json").write_text(
        json.dumps({"schema": 2, "interval_seconds": 999}), encoding="utf-8")
    (data / "profiles.json").write_text(
        json.dumps([{"id": 1, "name": "Default"}]), encoding="utf-8")
    primary = tmp_path / "primary"
    secondary = tmp_path / "secondary"
    cfg = cfg_with(primary_dir=str(primary), secondary_dir=str(secondary))
    info = db_backup.publish_set(active, cfg=cfg, root=str(primary))
    assert info["mirror"]["state"] == "ok", info["mirror"]

    sec_root = str(secondary / db_backup.GEN_DIR)
    # The primary destination and the original source are GONE.
    shutil.rmtree(primary)
    shutil.rmtree(data)

    gens = db_backup.list_generations(sec_root)
    assert gens and all(g["owned"] for g in gens)
    assert db_backup.latest_good(sec_root) is not None
    assert db_backup.package_status(sec_root, deep=True)["healthy"] is True

    fresh = tmp_path / "clean-install" / "data"
    recovered = db_backup.recover_into_clean_installation(
        gens[0]["path"], str(fresh), profile_id=1)
    assert recovered["verified"] is True
    inventories = db_backup._list_inventories(sec_root)
    assert inventories, "the secondary package must carry the inventory"
    restored = db_backup.restore_attachments(inventories[0], str(fresh))
    assert restored["complete"] is True, restored
    assert (fresh / "files" / "code" / "audapack" / "shot.bin").read_bytes() \
        == b"attachment payload"
    assert (fresh / "backup_config.json").read_text(encoding="utf-8") == \
        json.dumps({"schema": 2, "interval_seconds": 999})
    assert (fresh / "profiles.json").is_file()


# --- P0-E: positive ownership before deletion ------------------------------


def test_foreign_and_orphan_generation_files_are_never_deleted(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    root.mkdir()
    foreign = root / "local_data_v15.20000101T000000Z.12345678.db"
    foreign.write_bytes(b"not sqlite")
    orphan = root / "local_data_v15.20991231T235959Z.deadbeef.db"
    orphan.write_bytes(b"no manifest either")
    real = db_backup.publish(active, root=str(root))
    assert db_backup.latest_good(str(root))["id"] == real["id"], (
        "an orphan must never count toward last-good protection")

    newest_ts = db_backup._generation_ts(db_backup.list_generations(str(root))[0])
    tight = backup_config.BackupConfig(keep_monthly_months=0.0001,
                                       keep_daily_days=0.0001)
    result = db_backup.prune(str(root), tight, now=newest_ts + 400 * 86400)
    assert foreign.is_file(), "a foreign file is never ours to delete"
    assert orphan.is_file(), "an orphan generation is never ours to delete"
    assert result["pruned"] == []


# --- P1-F: coverage comes from published artifacts -------------------------


def test_customized_backup_configuration_is_captured_and_covered(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/x.bin", b"x")
    policy = {"schema": 2, "enabled": True, "interval_seconds": 777,
              "secondary_dir": "D:/mirror"}
    (data / "backup_config.json").write_text(json.dumps(policy),
                                             encoding="utf-8")
    (data / "profiles.json").write_text("[]", encoding="utf-8")
    info = db_backup.publish_set(active, cfg=cfg_with(),
                                 root=str(tmp_path / "gen"))
    assert info["state"] == db_backup.VERIFIED, info
    assert info["coverage"]["complete"] is True
    inv = json.loads(open(info["attachments"]["inventory"],
                          encoding="utf-8").read())
    assert "backup_config.json" in inv["files"]
    assert "profiles.json" in inv["files"]

    fresh = tmp_path / "restore"
    fresh.mkdir()
    db_backup.restore_attachments(info["attachments"]["inventory"], str(fresh))
    assert json.loads((fresh / "backup_config.json").read_text(
        encoding="utf-8")) == policy


def test_an_uncaptured_configuration_makes_coverage_incomplete(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/x.bin", b"x")
    (data / "backup_config.json").write_text("{}", encoding="utf-8")

    def boom(*a, **k):
        raise OSError("cannot read attachments")

    import fastprompter.utils.db_backup as mod
    original = mod.store_attachments
    try:
        mod.store_attachments = boom
        info = db_backup.publish_set(active, cfg=cfg_with(),
                                     root=str(tmp_path / "gen"))
    finally:
        mod.store_attachments = original
    assert info["state"] == db_backup.PARTIAL
    assert "backup_configuration" in info["coverage"]["mandatory_missing"]


# --- P0-G: storage authority on every destination --------------------------


def test_a_sandbox_cannot_write_to_a_fake_production_secondary(tmp_path,
                                                               monkeypatch):
    prev = current_context()
    ctx = create_sandbox("hardening-escape")
    install(ctx)
    try:
        fake_prod = tmp_path / "fake-production"
        fake_prod.mkdir()
        monkeypatch.setattr(storage_context, "production_roots",
                            lambda: [str(fake_prod)])
        data, active = workspace(tmp_path)
        attach(data, "files/x.bin", b"x")
        cfg = cfg_with(secondary_dir=str(fake_prod))
        info = db_backup.publish_set(
            active, cfg=cfg,
            root=os.path.join(ctx.full_backup_root, db_backup.GEN_DIR))
        assert info["mirror"]["state"] == "degraded"
        assert list(fake_prod.rglob("*")) == [], (
            "a copied settings destination must not be written by a sandbox")
        assert info["generations"], "the primary backup still succeeded"

        with pytest.raises(StorageViolation):
            db_backup.publish(active, root=str(fake_prod))
    finally:
        install(prev)


# --- P0-H: restore treats the inventory as untrusted input -----------------


def _rewrite_inventory(inv_path: str, mutate) -> None:
    inv = json.loads(open(inv_path, encoding="utf-8").read())
    mutate(inv)
    with open(inv_path, "w", encoding="utf-8") as f:
        json.dump(inv, f)


@pytest.mark.parametrize("bad_member", [
    "../outside.txt",
    "C:/evil.txt",
    "//server/share/evil.txt",
    "files/a.txt:stream",
    "files/CON",
    "files/../../escape.txt",
])
def test_restore_refuses_unsafe_members(tmp_path, bad_member):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"body")
    info = db_backup.publish_set(active, cfg=cfg_with(),
                                 root=str(tmp_path / "gen"))
    inv_path = info["attachments"]["inventory"]

    def mutate(inv):
        meta = dict(inv["files"]["files/a.txt"])
        inv["files"][bad_member] = meta

    _rewrite_inventory(inv_path, mutate)
    fresh = tmp_path / "dest"
    fresh.mkdir()
    result = db_backup.restore_attachments(inv_path, str(fresh))
    assert result["complete"] is False
    assert result["written"] == 0
    assert any(r["code"] == "unsafe_member" for r in result["reasons"])
    assert not (tmp_path / "outside.txt").exists()
    assert not (tmp_path / "escape.txt").exists()


def test_inventory_blob_root_claim_is_not_trusted(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"real body")
    info = db_backup.publish_set(active, cfg=cfg_with(),
                                 root=str(tmp_path / "gen"))
    inv_path = info["attachments"]["inventory"]
    inv = json.loads(open(inv_path, encoding="utf-8").read())
    digest = inv["files"]["files/a.txt"]["sha256"]
    fake = tmp_path / "fake-blobs"
    fake.mkdir()
    (fake / digest).write_bytes(b"EVIL")
    inv["blob_root"] = str(fake)
    with open(inv_path, "w", encoding="utf-8") as f:
        json.dump(inv, f)

    fresh = tmp_path / "restore"
    fresh.mkdir()
    result = db_backup.restore_attachments(inv_path, str(fresh))
    assert result["complete"] is True, result
    assert (fresh / "files" / "a.txt").read_bytes() == b"real body", (
        "blob location must be derived from the admitted package root")


# --- P0-I: last-good per profile ------------------------------------------


def test_the_last_generation_of_every_profile_survives(tmp_path):
    data, _active = workspace(tmp_path, profiles=(1, 2))
    p1 = str(data / "local_data_v15.db")
    p2 = str(data / "local_data_v15_p2.db")
    root = tmp_path / "gen"
    real_strftime = db_backup.time.strftime
    counter = {"n": 0}

    def staged_strftime(fmt, *a, **k):
        if fmt == "%Y%m%dT%H%M%SZ":
            counter["n"] += 1
            return f"2026010{counter['n']}T000000Z"
        return real_strftime(fmt, *a, **k)

    try:
        db_backup.time.strftime = staged_strftime
        only_p2 = db_backup.publish(p2, root=str(root), profile_id=2)
        newer_p1 = db_backup.publish(p1, root=str(root), profile_id=1)
    finally:
        db_backup.time.strftime = real_strftime

    tight = backup_config.BackupConfig(keep_five_min_hours=0.0001,
                                       keep_hourly_hours=0.0001,
                                       keep_daily_days=0.0001,
                                       keep_weekly_weeks=0.0001,
                                       keep_monthly_months=0.0001)
    newest_ts = db_backup._generation_ts(
        db_backup.list_generations(str(root))[0])
    result = db_backup.prune(str(root), tight, now=newest_ts + 400 * 86400)

    assert os.path.isfile(newer_p1["path"]), "newest survives"
    assert os.path.isfile(only_p2["path"]), (
        "the only recoverable generation of profile 2 must survive even when "
        "a newer generation of profile 1 exists")
    assert only_p2["id"] not in result["pruned"]


# --- P1-J: workers cannot revert newer operator policy --------------------


def test_a_finishing_worker_cannot_revert_newer_policy(tmp_path):
    prev = current_context()
    ctx = create_sandbox("hardening-policy")
    install(ctx)
    try:
        data, active = workspace(tmp_path)
        backup_config.save(backup_config.BackupConfig(interval_seconds=300))
        stale = backup_config.load()
        assert stale.last_success_utc == 0.0

        backup_config.save(backup_config.BackupConfig(
            interval_seconds=999, secondary_dir=str(tmp_path / "later")))
        db_backup.publish_scheduled(active, stale)

        fresh = backup_config.load()
        assert fresh.interval_seconds == 999, (
            "the worker must not restore an obsolete interval")
        assert fresh.secondary_dir == str(tmp_path / "later"), (
            "the worker must not clear a newer secondary destination")
        assert fresh.last_success_utc > 0.0
    finally:
        install(prev)


def test_status_updates_never_touch_the_policy_file(tmp_path):
    prev = current_context()
    ctx = create_sandbox("hardening-status")
    install(ctx)
    try:
        backup_config.save(backup_config.BackupConfig(interval_seconds=321))
        path = backup_config.config_path()
        before = open(path, "rb").read()
        backup_config.update_status(last_success_utc=time.time(),
                                    last_status="VERIFIED", last_error="")
        after = open(path, "rb").read()
        assert before == after, "runtime outcome must not rewrite policy"
        assert backup_config.load().interval_seconds == 321
    finally:
        install(prev)


def test_a_worker_prunes_with_the_current_policy_not_an_old_snapshot(tmp_path):
    prev = current_context()
    ctx = create_sandbox("hardening-prune-policy")
    install(ctx)
    try:
        data, active = workspace(tmp_path)
        root = db_backup.root_for(backup_config.BackupConfig())
        old_stamp = time.strftime("%Y%m%dT%H%M%SZ",
                                  time.gmtime(time.time() - 40 * 86400))
        real_strftime = db_backup.time.strftime

        def staged_strftime(fmt, *a, **k):
            if fmt == "%Y%m%dT%H%M%SZ":
                return old_stamp
            return real_strftime(fmt, *a, **k)

        try:
            db_backup.time.strftime = staged_strftime
            old = db_backup.publish(active, root=root)
        finally:
            db_backup.time.strftime = real_strftime

        tight = backup_config.BackupConfig(
            interval_seconds=60, last_success_utc=0.0,
            keep_five_min_hours=0.0001, keep_hourly_hours=0.0001,
            keep_daily_days=0.0001, keep_weekly_weeks=0.0001,
            keep_monthly_months=0.0001)
        backup_config.save(backup_config.BackupConfig())
        db_backup.publish_scheduled(active, tight)
        assert os.path.isfile(old["path"]), (
            "pruning must use the CURRENT operator policy, not the worker's "
            "obsolete destructive snapshot")
    finally:
        install(prev)


def test_a_last_good_generation_keeps_its_whole_set(tmp_path):
    """Retention must not strand a needed database without its package."""
    first = tmp_path / "install-one" / "data"
    first.mkdir(parents=True)
    make_db(str(first / "local_data_v15_p2.db"), ["only profile two"],
            profile_id=2)
    attach(first, "files/p2.bin", b"p2 body")
    second = tmp_path / "install-two" / "data"
    second.mkdir(parents=True)
    make_db(str(second / "local_data_v15.db"), ["only profile one"],
            profile_id=1)

    root = tmp_path / "gen"
    cfg = cfg_with()
    older = db_backup.publish_set(
        str(first / "local_data_v15_p2.db"), cfg=cfg, root=str(root))
    newer = db_backup.publish_set(
        str(second / "local_data_v15.db"), cfg=cfg, root=str(root))
    assert older["set_id"] != newer["set_id"]

    tight = backup_config.BackupConfig(keep_five_min_hours=0.0001,
                                       keep_hourly_hours=0.0001,
                                       keep_daily_days=0.0001,
                                       keep_weekly_weeks=0.0001,
                                       keep_monthly_months=0.0001)
    newest_ts = db_backup._generation_ts(
        db_backup.list_generations(str(root))[0])
    db_backup.prune(str(root), tight, now=newest_ts + 400 * 86400)

    assert os.path.isfile(older["manifest"]), (
        "the set that owns profile 2's only recovery point must be retained")
    inv = older["attachments"]["inventory"]
    assert os.path.isfile(inv)
    data = json.loads(open(inv, encoding="utf-8").read())
    blob = os.path.join(data["blob_root"],
                        data["files"]["files/p2.bin"]["sha256"])
    assert os.path.isfile(blob), (
        "a retained set keeps the blobs its inventory references")


def test_retention_buckets_recent_dense_and_representatives():
    """Dense recent coverage, then one representative per hour/day/month."""
    cfg = backup_config.BackupConfig()
    now = 2_000_000_000.0
    gens = [
        ("dense-a", now - 600),
        ("dense-b", now - 1200),
        ("dense-c", now - 1800),
        ("hour-a", now - 2 * 3600),
        ("hour-b", now - 2 * 3600 - 300),
        ("day-a", now - 5 * 86400),
        ("day-b", now - 5 * 86400 - 600),
        ("month-a", now - 400 * 86400),
    ]
    keep, prune = backup_config.plan_prune(gens, cfg, now=now)
    # every snapshot inside the dense window survives
    assert {"dense-a", "dense-b", "dense-c"} <= set(keep)
    # one representative per hourly bucket
    assert len([g for g in keep if g.startswith("hour-")]) == 1
    # one representative per daily bucket
    assert len([g for g in keep if g.startswith("day-")]) == 1
    # older than the monthly window
    assert "month-a" in prune


def test_a_protected_generation_is_exempt_from_every_bucket():
    cfg = backup_config.BackupConfig(keep_five_min_hours=0.0001,
                                     keep_hourly_hours=0.0001,
                                     keep_daily_days=0.0001,
                                     keep_weekly_weeks=0.0001,
                                     keep_monthly_months=0.0001)
    now = 2_000_000_000.0
    gens = [("newest", now), ("old-protected", now - 999 * 86400)]
    keep, prune = backup_config.plan_prune(gens, cfg, now=now,
                                           protected={"old-protected"})
    assert "old-protected" in keep
    assert "old-protected" not in prune


def test_restore_generation_uses_the_authoritative_transaction(tmp_path):
    prev = current_context()
    ctx = create_sandbox("hardening-restore")
    install(ctx)
    try:
        data, active = workspace(tmp_path)
        root = str(tmp_path / "gen")
        candidate = db_backup.publish(active, root=root)
        con = sqlite3.connect(active)
        try:
            con.execute("UPDATE temp_presets_v2 SET content='CHANGED'")
            con.commit()
        finally:
            con.close()

        result = db_backup.restore_generation(candidate["path"], active)
        con = sqlite3.connect(active)
        try:
            rows = con.execute(
                "SELECT content FROM temp_presets_v2 ORDER BY slot").fetchall()
        finally:
            con.close()
        assert [r[0] for r in rows] == ["note for profile 1"]
        assert result["scope"] == "database-only"
        assert os.path.isfile(result["checkpoint"]), (
            "a verified pre-restore checkpoint must exist")
        assert db_backup.read_manifest(result["checkpoint"])["protected"] is True
    finally:
        install(prev)


def test_maintenance_ownership_is_exclusive(tmp_path):
    prev = current_context()
    ctx = create_sandbox("hardening-maintenance")
    install(ctx)
    try:
        _data, active = workspace(tmp_path)
        with db_backup.maintenance(active):
            with pytest.raises(db_backup.RestoreBusy):
                with db_backup.maintenance(active):
                    pass
        with db_backup.maintenance(active):
            pass
    finally:
        install(prev)


def test_pruning_a_set_without_attachments_retires_its_manifest(tmp_path,
                                                               monkeypatch):
    """A pruned set must not leave a manifest naming deleted generations."""
    first = tmp_path / "one" / "data"
    first.mkdir(parents=True)
    make_db(str(first / "local_data_v15.db"), ["first"], profile_id=1)
    second = tmp_path / "two" / "data"
    second.mkdir(parents=True)
    make_db(str(second / "local_data_v15.db"), ["second"], profile_id=1)
    third = tmp_path / "three" / "data"
    third.mkdir(parents=True)
    make_db(str(third / "local_data_v15.db"), ["third"], profile_id=1)
    root = tmp_path / "gen"
    cfg = cfg_with()
    real_strftime = db_backup.time.strftime

    def staged(fmt, *a, **k):
        if fmt == "%Y%m%dT%H%M%SZ":
            return "20260101T000000Z"
        return real_strftime(fmt, *a, **k)

    monkeypatch.setattr(db_backup.time, "strftime", staged)
    older = db_backup.publish_set(str(first / "local_data_v15.db"), cfg=cfg,
                                  root=str(root))
    monkeypatch.setattr(db_backup.time, "strftime", real_strftime)
    newer = db_backup.publish_set(str(second / "local_data_v15.db"), cfg=cfg,
                                  root=str(root))
    newest = db_backup.publish_set(str(third / "local_data_v15.db"), cfg=cfg,
                                   root=str(root))
    assert len({older["set_id"], newer["set_id"], newest["set_id"]}) == 3
    assert older["state"] == db_backup.VERIFIED, older["state"]

    # Age the older SET itself: both were published in the same second, so its
    # created_utc is what retention selects on.
    manifest = json.loads(open(older["manifest"], encoding="utf-8").read())
    manifest["created_utc"] = time.strftime(
        "%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 400 * 86400))
    with open(older["manifest"], "w", encoding="utf-8") as f:
        json.dump(manifest, f)

    tight = backup_config.BackupConfig(
        include_attachments=False,
        keep_five_min_hours=0.0001, keep_hourly_hours=0.0001,
        keep_daily_days=0.0001, keep_weekly_weeks=0.0001,
        keep_monthly_months=0.0001)
    db_backup.prune(str(root), tight, now=time.time())

    assert not os.path.exists(older["manifest"]), (
        "a retired set must not keep a manifest that names deleted generations")
    assert os.path.isfile(newer["manifest"])
    health = db_backup.package_status(str(root), deep=True)
    assert health["healthy"] is True, health["problems"]


# --- review round 2: protected set propagation ---------------------------


def test_a_protected_generation_keeps_its_unprotected_set(tmp_path):
    """Protection added at the generation level must promote its whole set."""
    first = tmp_path / "one" / "data"
    first.mkdir(parents=True)
    make_db(str(first / "local_data_v15_p2.db"), ["two"], profile_id=2)
    attach(first, "files/p2.bin", b"p2 body")
    second = tmp_path / "two" / "data"
    second.mkdir(parents=True)
    make_db(str(second / "local_data_v15.db"), ["one"], profile_id=1)

    root = tmp_path / "gen"
    cfg = cfg_with()
    older = db_backup.publish_set(
        str(first / "local_data_v15_p2.db"), cfg=cfg, root=str(root))
    db_backup.publish_set(
        str(second / "local_data_v15.db"), cfg=cfg, root=str(root))

    # An anomaly protector marks only the generation, not the set.
    gen_path = older["generations"][0]["path"]
    with open(gen_path + db_backup.PROTECTED_SUFFIX, "w",
              encoding="utf-8") as f:
        f.write("protected")

    tight = backup_config.BackupConfig(keep_five_min_hours=0.0001,
                                       keep_hourly_hours=0.0001,
                                       keep_daily_days=0.0001,
                                       keep_weekly_weeks=0.0001,
                                       keep_monthly_months=0.0001)
    newest_ts = db_backup._generation_ts(
        db_backup.list_generations(str(root))[0])
    db_backup.prune(str(root), tight, now=newest_ts + 400 * 86400)

    assert os.path.isfile(gen_path)
    assert os.path.isfile(older["manifest"]), (
        "a protected generation must promote the set that owns it")
    inv = older["attachments"]["inventory"]
    assert os.path.isfile(inv)
    data = json.loads(open(inv, encoding="utf-8").read())
    blob = os.path.join(data["blob_root"],
                        data["files"]["files/p2.bin"]["sha256"])
    assert os.path.isfile(blob), "the promoted set keeps its blobs"


# --- review round 2: package lock ----------------------------------------


def test_the_package_lock_is_exclusive(tmp_path):
    import threading

    root = tmp_path / "gen"
    root.mkdir()
    errors = []

    def second():
        try:
            with db_backup.package_lock(str(root), timeout=0.2):
                errors.append("entered")
        except db_backup.RestoreBusy:
            errors.append("busy")

    with db_backup.package_lock(str(root)):
        thread = threading.Thread(target=second)
        thread.start()
        thread.join(5)
    assert errors == ["busy"]
    with db_backup.package_lock(str(root)):
        pass


# --- review round 2: restore rollback isolation --------------------------


def test_restore_rollback_restores_originals_when_publication_fails(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"new a")
    attach(data, "files/z.txt", b"new z")
    info = db_backup.publish_set(active, cfg=cfg_with(),
                                 root=str(tmp_path / "gen"))
    inv_path = info["attachments"]["inventory"]

    dest = tmp_path / "dest"
    (dest / "files").mkdir(parents=True)
    (dest / "files" / "a.txt").write_bytes(b"OLD A")
    # A non-empty DIRECTORY at the second destination makes os.replace fail
    # after the first member was already swapped.
    (dest / "files" / "z.txt").mkdir()
    (dest / "files" / "z.txt" / "keep").write_bytes(b"x")

    result = db_backup.restore_attachments(inv_path, str(dest))
    assert result["complete"] is False
    assert any(r["code"] == "publication_failed" for r in result["reasons"])
    assert (dest / "files" / "a.txt").read_bytes() == b"OLD A", (
        "the member published before the failure must be rolled back")
    assert (dest / "files" / "z.txt" / "keep").is_file()


def test_restore_member_cannot_collide_with_rollback_storage(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"body")
    info = db_backup.publish_set(active, cfg=cfg_with(),
                                 root=str(tmp_path / "gen"))
    inv_path = info["attachments"]["inventory"]
    inv = json.loads(open(inv_path, encoding="utf-8").read())
    meta = dict(inv["files"]["files/a.txt"])
    # T-1529: the inventory is self-verifying, so a hand-added member must
    # also update its canonical identity; the rollback-collision contract is
    # what this test measures.
    inv["files"][".rollback-0"] = meta
    inv["file_count"] = len(inv["files"])
    inv["members_digest"] = db_backup._members_digest(inv["files"])
    with open(inv_path, "w", encoding="utf-8") as f:
        json.dump(inv, f)

    dest = tmp_path / "dest"
    dest.mkdir()
    result = db_backup.restore_attachments(inv_path, str(dest))
    assert result["complete"] is True, result
    assert (dest / ".rollback-0").read_bytes() == b"body"


# --- review round 2: mirror references are package-relative ---------------


def test_the_mirrored_manifest_references_only_package_names(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/x.bin", b"x")
    (data / "backup_config.json").write_text("{}", encoding="utf-8")
    primary = tmp_path / "primary"
    secondary = tmp_path / "secondary"
    cfg = cfg_with(primary_dir=str(primary), secondary_dir=str(secondary))
    info = db_backup.publish_set(active, cfg=cfg, root=str(primary))
    assert info["mirror"]["state"] == "ok", info["mirror"]

    sec_root = secondary / db_backup.GEN_DIR
    set_manifest = next(sec_root.glob("db_set.*.json"))
    mirrored = json.loads(set_manifest.read_text(encoding="utf-8"))
    for gen in mirrored["generations"]:
        assert not os.path.isabs(gen["path"]), gen["path"]
        assert gen["path"] == gen["generation"]
        assert not os.path.isabs(gen.get("source") or ""), gen.get("source")
    inv_abs = mirrored["attachments"]["inventory"]
    assert not os.path.isabs(inv_abs), inv_abs
    inv = json.loads((sec_root / inv_abs).read_text(encoding="utf-8"))
    assert inv["blob_root"] == "attachments/blobs"
    assert not os.path.isabs(inv["blob_root"])


# --- review round 2: health and coverage truth ----------------------------


def test_a_partial_set_is_not_reported_healthy(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/x.bin", b"x")
    (data / "backup_config.json").write_text("{}", encoding="utf-8")

    import fastprompter.utils.db_backup as mod
    original = mod.store_attachments
    try:
        mod.store_attachments = lambda *a, **k: (_ for _ in ()).throw(
            OSError("cannot read attachments"))
        info = db_backup.publish_set(active, cfg=cfg_with(),
                                     root=str(tmp_path / "gen"))
    finally:
        mod.store_attachments = original
    assert info["state"] == db_backup.PARTIAL
    health = db_backup.package_status(str(tmp_path / "gen"))
    assert health["healthy"] is False
    assert any("PARTIAL" in p or "coverage" in p for p in health["problems"])


def test_a_failed_profile_makes_coverage_incomplete(tmp_path):
    data, active = workspace(tmp_path, profiles=(1, 2))
    (data / "local_data_v15_p2.db").write_bytes(b"not sqlite")
    info = db_backup.publish_set(active, cfg=cfg_with(),
                                 root=str(tmp_path / "gen"))
    assert info["state"] == db_backup.PARTIAL
    assert "profile_databases" in info["coverage"]["mandatory_missing"]


def test_a_manifest_with_an_unknown_schema_is_refused(tmp_path):
    data, active = workspace(tmp_path)
    info = db_backup.publish_set(active, cfg=cfg_with(),
                                 root=str(tmp_path / "gen"))
    path = info["generations"][0]["path"]
    manifest = json.loads(open(path + db_backup.MANIFEST_SUFFIX,
                               encoding="utf-8").read())
    manifest["schema"] = 99
    with open(path + db_backup.MANIFEST_SUFFIX, "w", encoding="utf-8") as f:
        json.dump(manifest, f)
    with pytest.raises(db_backup.BackupRefused):
        db_backup.admit_generation(path)
