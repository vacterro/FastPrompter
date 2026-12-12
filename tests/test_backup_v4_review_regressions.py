"""Independent-review regressions: GC reachability, custom Files Folder,
intent containment, walk errors, profile registry, status truth, marker rollback."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

import pytest

from fastprompter.utils import backup_config, db_backup

TIGHT = dict(keep_five_min_hours=0.0001, keep_hourly_hours=0.0001,
             keep_daily_days=0.0001, keep_weekly_weeks=0.0001,
             keep_monthly_months=0.0001)


def make_db(path, profile_id=1):
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE temp_presets_v2 (category TEXT, slot INTEGER,"
                    " content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE archive_temp_presets_v2 (category TEXT,"
                    " slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("INSERT INTO temp_presets_v2 VALUES ('Code',0,'note')")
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
        make_db(str(path), pid)
        if pid == 1:
            active = str(path)
    return data, active


def cfg(**kw):
    base = dict(include_attachments=True, include_audio=False)
    base.update(kw)
    return backup_config.BackupConfig(**base)


def publish(active, root):
    return db_backup.publish_set(active, cfg=cfg(), root=str(root))


def tight():
    return backup_config.BackupConfig(**TIGHT)


def attach(data, rel, body):
    target = data / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(body)
    return target


def inventory_of(info):
    with open(info["attachments"]["inventory"], encoding="utf-8") as handle:
        return json.load(handle)


def make_directory_junction(link: str, target: str) -> bool:
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except (OSError, NotImplementedError):
        pass
    proc = subprocess.run(["cmd", "/c", "mklink", "/J", link, target],
                          capture_output=True, text=True)
    return proc.returncode == 0 and os.path.isdir(link)


# --- A-P0-2 / B-P1-1: GC never deletes a retained set's bodies ------------


def test_gc_keeps_the_blobs_of_a_set_retained_after_failed_admission(
        tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/unique.bin", b"irreplaceable")
    root = tmp_path / "gen"
    first = publish(active, root)
    blob = os.path.join(
        db_backup._blob_root(str(root)),
        inventory_of(first)["files"]["files/unique.bin"]["sha256"])
    assert os.path.isfile(blob)

    attach(data, "files/second.bin", b"second")
    time.sleep(1.05)
    publish(active, root)
    attach(data, "files/third.bin", b"third")
    time.sleep(1.05)
    publish(active, root)

    victim = first["generations"][0]["path"]
    stat = os.stat(victim)
    with open(victim, "r+b") as handle:
        handle.seek(0)
        handle.write(b"X" * 64)
    os.utime(victim, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    result = db_backup.prune(str(root), tight(),
                             now=time.time() + 400 * 86400)
    assert os.path.exists(first["manifest"]), (
        "a set retained after failed admission keeps its commit")
    assert os.path.exists(first["attachments"]["inventory"])
    assert os.path.isfile(blob), (
        "a blob referenced by a retained set is never collected")
    assert any("failed complete verification; kept" in r
               for r in result["refusals"])


# --- A-P0-1: the operator's custom Files Folder is captured ---------------


def test_a_custom_files_root_is_captured_and_recovered(tmp_path):
    data, active = workspace(tmp_path)
    custom = tmp_path / "custom-files"
    payload = custom / "Code" / "project" / "important.bin"
    payload.parent.mkdir(parents=True)
    payload.write_bytes(b"CUSTOM-ROOT-PAYLOAD")
    con = sqlite3.connect(active)
    try:
        con.execute("INSERT INTO settings VALUES ('files_root',?)",
                    (str(custom),))
        con.commit()
    finally:
        con.close()

    root = tmp_path / "gen"
    info = publish(active, root)
    assert info["state"] == db_backup.VERIFIED, info
    inventory = inventory_of(info)
    assert "files/Code/project/important.bin" in inventory["files"]
    assert inventory["capture_scope"]["custom_files_root"] is True
    assert inventory["capture_scope"]["files_scan"] == "complete"

    target = tmp_path / "clean" / "data"
    result = db_backup.recover_set(str(root), info["set_id"], str(target))
    assert result["installation_verified"] is True
    assert (target / "files" / "Code" / "project" /
            "important.bin").read_bytes() == b"CUSTOM-ROOT-PAYLOAD"


# --- A-P1-1 / B-P1-2: recovery intents are contained ----------------------


def test_an_intent_whose_paths_escape_the_parent_is_preserved(tmp_path):
    parent = tmp_path / "parent"
    parent.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep", encoding="utf-8")
    intent = {"schema": db_backup.RECOVERY_INTENT_SCHEMA,
              "state": "prepared", "staging": str(outside),
              "target": str(parent / "data"), "target_preexisted": False,
              "created_utc": "2026-12-02T00:00:00Z"}
    path = parent / (db_backup.RECOVERY_INTENT_PREFIX + "data.json")
    path.write_text(json.dumps(intent), encoding="utf-8")

    result = db_backup.recover_installations(str(parent))
    assert result["preserved"]
    assert (outside / "keep.txt").is_file()
    assert path.is_file()


# --- C-P1-1: an unreadable subtree is never "complete" --------------------


def test_an_unreadable_subdirectory_is_not_complete(tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"a")
    attach(data, "files/locked/secret.bin", b"secret")
    real_scandir = os.scandir

    def failing(path):
        if os.path.basename(os.path.normpath(str(path))) == "locked":
            raise PermissionError("denied")
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", failing)
    root = tmp_path / "gen"
    info = publish(active, root)
    assert info["state"] == db_backup.PARTIAL
    scope = inventory_of(info)["capture_scope"]
    assert scope["files_scan"] in ("inaccessible", "skipped_unsafe")
    assert scope["skipped_count"] >= 1


# --- A-P1-2: the generated registry binds the profile set ------------------


def test_a_generated_registry_binds_the_profile_identity(tmp_path):
    data, active = workspace(tmp_path, profiles=(1, 2))
    (data / "files").mkdir()
    root = tmp_path / "gen"
    info = publish(active, root)
    assert info["state"] == db_backup.VERIFIED, info
    inventory = inventory_of(info)
    assert "profiles.json" in inventory["files"]
    assert inventory["capture_scope"]["generated_registry"] is True
    registry_digest = inventory["files"]["profiles.json"]["sha256"]
    blob = os.path.join(db_backup._blob_root(str(root)), registry_digest)
    declared = json.loads(open(blob, encoding="utf-8").read())
    assert declared == [{"id": 1}, {"id": 2}]

    target = tmp_path / "clean" / "data"
    db_backup.recover_set(str(root), info["set_id"], str(target))
    restored = json.loads((target / "profiles.json").read_text(
        encoding="utf-8"))
    assert restored == [{"id": 1}, {"id": 2}]


# --- C-P2-1: an unreadable sibling manifest makes deep status unhealthy ---


def test_package_status_is_unhealthy_with_an_unreadable_sibling_manifest(
        tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    publish(active, root)
    with open(os.path.join(str(root), "db_set." + "a" * 16 + ".json"),
              "w", encoding="utf-8") as handle:
        handle.write("{not json")
    health = db_backup.package_status(str(root), deep=True)
    assert health["healthy"] is False
    assert health["state"] == db_backup.CORRUPT
    assert any("unreadable" in p for p in health["problems"])


# --- C-P2-5: verify_after_write=False cannot advance the throttle ---------


def test_a_scheduled_success_requires_a_current_deep_verdict(tmp_path,
                                                             monkeypatch):
    data, active = workspace(tmp_path)
    policy = cfg(interval_seconds=60)
    policy.last_success_utc = 0.0
    # The shared test sandbox may carry a success recorded by an earlier test;
    # what this proves is that THIS failed run did not advance it.
    before = backup_config.load().last_success_utc
    monkeypatch.setattr(db_backup, "load_config", lambda: policy)
    monkeypatch.setattr(
        db_backup, "publish_set",
        lambda *a, **k: {"state": db_backup.VERIFIED, "set_id": "s" * 16,
                         "failures": [], "manifest_data": {"deep_verified": False}})
    monkeypatch.setattr(
        db_backup, "verify_set",
        lambda *a, **k: {"state": db_backup.PARTIAL, "problems": ["corrupt"]})
    result = db_backup.publish_scheduled(active, cfg=policy)
    assert result.get("error")
    assert backup_config.load().last_success_utc == before


# --- B-P2-7: a linked blob root is not a package ---------------------------


def test_a_junctioned_blob_root_is_refused(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"a")
    root = tmp_path / "gen"
    info = publish(active, root)
    blobs = db_backup._blob_root(str(root))
    moved = str(root / "blobs-real")
    os.replace(blobs, moved)
    if not make_directory_junction(blobs, moved):
        pytest.skip("directory junctions are not available here")
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert any("blob root escapes" in p for p in verdict["problems"])


# --- B-P2-11: an empty attachment package has no spurious GC refusal -----


def test_an_empty_attachment_package_has_no_gc_refusal(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    for _ in range(3):
        publish(active, root)
        time.sleep(1.05)
    assert db_backup._load_blob_index(str(root)) is not None
    result = db_backup.prune(str(root), tight(),
                             now=time.time() + 400 * 86400)
    assert not any("blob ownership index is missing" in r
                   for r in result["refusals"])


# --- B-P2-2 / B-P2-3: transaction intents never strand the package --------


def test_a_commit_marker_failure_rolls_back_in_process(tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    sets = []
    for _ in range(3):
        sets.append(publish(active, root))
        time.sleep(1.05)
    real = db_backup._atomic_json

    def failing(path, payload):
        if str(path).endswith(db_backup.RETIREMENT_INTENT) and \
                payload.get("state") == "committed":
            raise OSError("simulated marker failure")
        return real(path, payload)

    monkeypatch.setattr(db_backup, "_atomic_json", failing)
    result = db_backup.prune(str(root), tight(),
                             now=time.time() + 400 * 86400)
    assert result["pruned"] == []
    for info in sets:
        assert os.path.exists(info["manifest"])
        verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
        assert verdict["state"] == db_backup.VERIFIED, verdict["problems"]
    assert not os.path.isdir(os.path.join(str(root), db_backup.RETIREMENT_DIR))


def test_an_initial_intent_failure_leaves_no_orphan_quarantine(
        tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    for _ in range(3):
        publish(active, root)
        time.sleep(1.05)
    real = db_backup._atomic_json

    def failing(path, payload):
        if str(path).endswith(db_backup.RETIREMENT_INTENT):
            raise OSError("simulated intent failure")
        return real(path, payload)

    monkeypatch.setattr(db_backup, "_atomic_json", failing)
    result = db_backup.prune(str(root), tight(),
                             now=time.time() + 400 * 86400)
    assert result["pruned"] == []
    assert not os.path.isdir(os.path.join(str(root), db_backup.RETIREMENT_DIR))
