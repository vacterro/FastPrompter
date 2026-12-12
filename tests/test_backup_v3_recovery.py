"""V3 execution recovery — the four reproduced P0 defects and P1 drills.

Each test is a disposable negative witness. No production data is touched.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

import pytest

from fastprompter.utils import backup_config, db_backup
from fastprompter.utils.storage_context import create_sandbox, current_context, install


def make_db(path, notes, profile_id=1):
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
        make_db(str(path), [f"note {pid}"], pid)
        if pid == 1:
            active = str(path)
    return data, active


def cfg(**kw):
    base = dict(include_attachments=True, include_audio=False)
    base.update(kw)
    return backup_config.BackupConfig(**base)


def attach(data, rel, body):
    target = data / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(body)
    return target


TIGHT = dict(keep_five_min_hours=0.0001, keep_hourly_hours=0.0001,
             keep_daily_days=0.0001, keep_weekly_weeks=0.0001,
             keep_monthly_months=0.0001)


# --- P0-A: corrupt newest must not erase the last healthy copy ------------


def test_retention_keeps_the_last_healthy_anchor_when_the_newest_is_corrupt(
        tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    c = cfg()
    older = db_backup.publish_set(active, cfg=c, root=str(root))
    time.sleep(0.02)
    newer = db_backup.publish_set(active, cfg=c, root=str(root))

    victim = newer["generations"][0]["path"]
    stat = os.stat(victim)
    with open(victim, "r+b") as f:
        f.seek(0)
        f.write(b"X" * 64)
    os.utime(victim, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert os.path.getsize(victim) == stat.st_size

    assert db_backup.verify_generation(victim, deep=True)["state"] == \
        db_backup.CORRUPT
    health = db_backup.package_status(str(root), deep=True)
    assert health["healthy"] is False

    newest_ts = db_backup._generation_ts(
        db_backup.list_generations(str(root))[0])
    result = db_backup.prune(str(root), backup_config.BackupConfig(**TIGHT),
                             now=newest_ts + 400 * 86400)
    assert os.path.isfile(older["generations"][0]["path"]), (
        "the last deep-verified generation must survive a corrupt newest one")
    assert os.path.isfile(victim), (
        "a suspect generation is preserved as evidence, not deleted")
    assert older["generations"][0]["path"] not in result["pruned"]


def test_retention_refuses_when_no_anchor_can_be_verified(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    path = info["generations"][0]["path"]
    stat = os.stat(path)
    with open(path, "r+b") as f:
        f.seek(0)
        f.write(b"X" * 64)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    result = db_backup.prune(str(root), backup_config.BackupConfig(**TIGHT),
                             now=time.time() + 400 * 86400)
    assert os.path.isfile(path)
    assert result["pruned"] == []
    assert any("no deep-verified recovery anchor" in r
               for r in result["refusals"])


# --- P0-B: canonical verifier catches what structure cannot ---------------


def test_deep_package_health_detects_a_same_size_corrupt_blob(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.bin", b"0123456789")
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    inv = json.loads(open(info["attachments"]["inventory"],
                          encoding="utf-8").read())
    blob = os.path.join(inv["blob_root"],
                        inv["files"]["files/a.bin"]["sha256"])
    stat = os.stat(blob)
    with open(blob, "wb") as f:
        f.write(b"EVIL000000")           # same size
    os.utime(blob, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert any("corrupt" in p for p in verdict["problems"])
    health = db_backup.package_status(str(root), deep=True)
    assert health["healthy"] is False
    # A lightweight refresh must never claim the deep verdict.
    light = db_backup.package_status(str(root))
    assert light["deep"] is False
    assert light["healthy"] is False

    fresh = tmp_path / "restore"
    fresh.mkdir()
    result = db_backup.restore_attachments(info["attachments"]["inventory"],
                                          str(fresh))
    assert result["complete"] is False


# --- P0-C: malformed inventory cannot authorize GC -----------------------


def test_a_malformed_inventory_digest_never_deletes_blobs(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.bin", b"keep this body")
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    inv_path = info["attachments"]["inventory"]
    inv = json.loads(open(inv_path, encoding="utf-8").read())
    blob = os.path.join(inv["blob_root"],
                        inv["files"]["files/a.bin"]["sha256"])
    inv["files"]["files/a.bin"]["sha256"] = "bad-digest"
    with open(inv_path, "w", encoding="utf-8") as f:
        json.dump(inv, f)

    result = db_backup.prune_attachment_blobs(str(root))
    assert result["removed"] == 0
    assert result.get("skipped")
    assert os.path.isfile(blob), (
        "a malformed digest must not make the real body unreferenced")


def test_a_hash_shaped_foreign_blob_is_not_ours_to_delete(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.bin", b"owned")
    root = tmp_path / "gen"
    db_backup.publish_set(active, cfg=cfg(), root=str(root))
    foreign = os.path.join(db_backup._blob_root(str(root)), "a" * 64)
    with open(foreign, "wb") as f:
        f.write(b"not created by this producer")
    result = db_backup.prune_attachment_blobs(str(root))
    assert os.path.isfile(foreign)
    assert result["foreign"] >= 1


# --- P0-D: checkpoint admission is operation-specific --------------------


def test_a_database_only_checkpoint_cannot_authorize_mass_deletion(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.bin", b"would be destroyed")
    with pytest.raises(db_backup.CheckpointCoverage) as exc:
        db_backup.checkpoint(active, "mass-delete",
                             cfg=cfg(include_attachments=False))
    assert set(exc.value.missing) >= {"attachments", "local_files"}


def test_a_migration_checkpoint_accepts_a_database_only_scope(tmp_path):
    data, active = workspace(tmp_path)
    info = db_backup.checkpoint(active, "migration",
                                cfg=cfg(include_attachments=False))
    assert info["set_id"]


def test_a_refused_checkpoint_stops_the_destructive_operation(tmp_path):
    data, active = workspace(tmp_path)
    ran = []

    def destructive():
        ran.append(True)

    with pytest.raises(db_backup.CheckpointCoverage):
        db_backup.checkpoint(active, "profile-remove",
                             cfg=cfg(include_attachments=False))
        destructive()                    # unreachable: checkpoint raised first
    assert ran == []


# --- P1: complete installation recovery ----------------------------------


def test_complete_installation_recovery_from_the_primary(tmp_path):
    data, active = workspace(tmp_path, profiles=(1, 2))
    attach(data, "files/code/shot.bin", b"attachment")
    (data / "backup_config.json").write_text('{"interval_seconds": 999}',
                                             encoding="utf-8")
    (data / "profiles.json").write_text('[{"id": 1}, {"id": 2}]',
                                        encoding="utf-8")
    info = db_backup.publish_set(active, cfg=cfg(), root=str(tmp_path / "gen"))
    assert info["state"] == db_backup.VERIFIED, info

    target = tmp_path / "clean" / "data"
    result = db_backup.recover_set(str(tmp_path / "gen"), info["set_id"],
                                   str(target))
    assert result["verified"] is True
    assert len(result["profiles"]) == 2
    assert (target / "local_data_v15.db").is_file()
    assert (target / "local_data_v15_p2.db").is_file()
    assert (target / "files" / "code" / "shot.bin").read_bytes() == \
        b"attachment"
    assert (target / "backup_config.json").is_file()
    assert (target / "profiles.json").is_file()


def test_secondary_only_complete_installation_recovery(tmp_path):
    data, active = workspace(tmp_path, profiles=(1, 2))
    attach(data, "files/x.bin", b"x")
    (data / "backup_config.json").write_text("{}", encoding="utf-8")
    primary = tmp_path / "primary"
    secondary = tmp_path / "secondary"
    c = cfg(primary_dir=str(primary), secondary_dir=str(secondary))
    info = db_backup.publish_set(active, cfg=c, root=str(primary))
    assert info["mirror"]["state"] == "ok", info["mirror"]
    import shutil
    shutil.rmtree(primary)
    shutil.rmtree(data)

    sec_root = str(secondary / db_backup.GEN_DIR)
    result = db_backup.recover_set(sec_root, info["set_id"],
                                   str(tmp_path / "clean"))
    assert result["verified"] is True
    assert (tmp_path / "clean" / "files" / "x.bin").is_file()


def test_recovery_refuses_a_corrupt_package(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.bin", b"body")
    info = db_backup.publish_set(active, cfg=cfg(), root=str(tmp_path / "gen"))
    inv = json.loads(open(info["attachments"]["inventory"],
                          encoding="utf-8").read())
    blob = os.path.join(inv["blob_root"],
                        inv["files"]["files/a.bin"]["sha256"])
    with open(blob, "wb") as f:
        f.write(b"EVIL")
    with pytest.raises(db_backup.BackupRefused):
        db_backup.recover_set(str(tmp_path / "gen"), info["set_id"],
                              str(tmp_path / "clean"))


# --- P1: configuration persistence and corruption ------------------------


def test_a_corrupt_policy_is_quarantined_and_disables_maintenance(tmp_path):
    prev = current_context()
    ctx = create_sandbox("v3-config")
    install(ctx)
    try:
        cfg_path = backup_config.config_path()
        with open(cfg_path, "w", encoding="utf-8") as f:
            f.write("{not json")
        loaded = backup_config.load()
        assert loaded.enabled is False, (
            "an unreadable policy must not silently re-enable backups")
        assert "quarantined" in loaded.last_error
        assert any(name.startswith(backup_config.CONFIG_NAME + ".corrupt-")
                   for name in os.listdir(os.path.dirname(cfg_path)))
    finally:
        install(prev)


def test_policy_survives_a_reload_and_worker_completion(tmp_path):
    prev = current_context()
    ctx = create_sandbox("v3-policy-reload")
    install(ctx)
    try:
        backup_config.save(backup_config.BackupConfig(interval_seconds=777))
        assert backup_config.load().interval_seconds == 777
        backup_config.note_success(set_id="x")
        again = backup_config.load()
        assert again.interval_seconds == 777
        assert again.last_success_utc > 0
    finally:
        install(prev)


# --- P1: cross-process locking, interrupted mirror, containment -----------


def test_cross_process_lock_blocks_pruning(tmp_path):
    import subprocess

    from fastprompter.utils.storage_context import subprocess_env

    prev = current_context()
    ctx = create_sandbox("v3-xproc")
    install(ctx)
    try:
        data, active = workspace(tmp_path)
        root = tmp_path / "gen"
        db_backup.publish_set(active, cfg=cfg(), root=str(root))
        script = r"""
import sys, time
from fastprompter.utils import db_backup
with db_backup.package_lock(sys.argv[1]):
    print("READY", flush=True)
    time.sleep(10)
"""
        env = subprocess_env(sandbox=ctx)
        env["PYTHONPATH"] = os.path.join(os.path.dirname(__file__), "..", "src")
        child = subprocess.Popen(
            [sys.executable, "-c", script, str(root)],
            env=env, stdout=subprocess.PIPE, text=True,
            cwd=os.path.dirname(__file__))
        try:
            assert child.stdout.readline().strip() == "READY"
            result = db_backup.prune(str(root), cfg(), lock_timeout=0.2)
            assert result["pruned"] == []
            assert any("another process owns" in r
                       for r in result["refusals"])
        finally:
            child.kill()
            child.wait(10)
    finally:
        install(prev)


def test_an_interrupted_mirror_keeps_the_previous_secondary_anchor(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/x.bin", b"x")
    primary = tmp_path / "primary"
    secondary = tmp_path / "secondary"
    c = cfg(primary_dir=str(primary), secondary_dir=str(secondary))
    info = db_backup.publish_set(active, cfg=c, root=str(primary))
    assert info["mirror"]["state"] == "ok"
    sec_root = str(secondary / db_backup.GEN_DIR)
    good = db_backup.latest_good(sec_root)
    assert good is not None

    broken = json.loads(json.dumps(info["manifest_data"]))
    broken["set_id"] = "0" * 16
    broken["generations"][0]["generation"] = (
        "local_data_v15.20990101T000000Z.deadbeef.db")
    result = db_backup.mirror_set(str(primary), broken, c)
    assert result["state"] == "degraded"
    assert db_backup.latest_good(sec_root)["id"] == good["id"], (
        "an interrupted mirror must not damage the previous anchor")
    assert db_backup.package_status(sec_root, deep=True)["healthy"] is True


def test_a_junctioned_files_root_is_not_captured(tmp_path):
    import subprocess
    data, active = workspace(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.bin").write_bytes(b"outside the data directory")
    junction = data / "files"
    made = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(outside)],
        capture_output=True, text=True)
    if made.returncode != 0:
        pytest.skip("junction creation is unavailable")
    info = db_backup.publish_set(active, cfg=cfg(), root=str(tmp_path / "gen"))
    # The package always carries the producer registry generated inside it,
    # but nothing from the junctioned tree may be enumerated.
    with open(info["attachments"]["inventory"], encoding="utf-8") as handle:
        members = json.load(handle)["files"]
    assert "files/secret.bin" not in members
    assert all(not member.startswith("files/") for member in members)


def test_a_corrupt_policy_does_not_start_scheduled_maintenance(tmp_path):
    prev = current_context()
    ctx = create_sandbox("v3-sched-corrupt")
    install(ctx)
    try:
        data, active = workspace(tmp_path)
        with open(backup_config.config_path(), "w", encoding="utf-8") as f:
            f.write("{broken")
        assert db_backup.publish_scheduled(active) is None
        assert db_backup.list_generations(db_backup.root_for()) == []
    finally:
        install(prev)


def test_two_processes_saving_policy_leave_a_complete_document(tmp_path):
    import subprocess

    from fastprompter.utils.storage_context import subprocess_env

    prev = current_context()
    ctx = create_sandbox("v3-policy-race")
    install(ctx)
    try:
        script = r"""
import sys
from fastprompter.utils import backup_config
backup_config.save(backup_config.BackupConfig(interval_seconds=int(sys.argv[1])))
"""
        env = subprocess_env(sandbox=ctx)
        env["PYTHONPATH"] = os.path.join(os.path.dirname(__file__), "..", "src")
        procs = [subprocess.Popen(
            [sys.executable, "-c", script, str(value)], env=env,
            cwd=os.path.dirname(__file__)) for value in (777, 999)]
        for proc in procs:
            proc.wait(60)
        loaded = backup_config.load()
        assert loaded.interval_seconds in (777, 999)
        assert loaded.policy_revision >= 1
        # The document is parseable; a torn write would quarantine it and
        # disable maintenance.
        assert loaded.enabled is True
    finally:
        install(prev)
