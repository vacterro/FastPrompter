"""P0: versioned disaster-recovery generations (Backup & Recovery Center, B).

These controls cover the guarantees the incident requires of concept B:
a generation is transaction-consistent, verified before publication, uniquely
named, never overwritten, and retention can never remove the only good copy or
a protected one.

They also pin the concept boundary: only B is a database generation, so an
operator recovering one note never has to reason about Markdown exports, disk
mirrors or Silo bundle packages.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

import pytest

from fastprompter.utils import backup_config, db_backup
from fastprompter.utils.storage_context import (
    create_sandbox,
    install,
    is_within,
    reset,
)


def make_db(path: str, notes: list[str]) -> None:
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE temp_presets_v2 (category TEXT, slot INTEGER,"
                    " content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        for slot, text in enumerate(notes):
            con.execute("INSERT INTO temp_presets_v2 VALUES ('Code',?,?)",
                        (slot, text))
        con.execute("INSERT INTO settings VALUES ('profile_id','1')")
        con.commit()
    finally:
        con.close()


@pytest.fixture
def live_db(tmp_path):
    path = str(tmp_path / "local_data_v15.db")
    make_db(path, ["first note", "second note"])
    return path


def test_publish_creates_a_verified_generation_with_manifest(live_db, tmp_path):
    root = str(tmp_path / "gen")
    info = db_backup.publish(live_db, root=root)

    assert os.path.isfile(info["path"])
    assert db_backup.GEN_RE.match(os.path.basename(info["path"]))
    manifest = db_backup.read_manifest(info["path"])
    assert manifest["kind"] == "fastprompter-db-generation"
    assert manifest["sha256"] == info["sha256"]
    assert manifest["verified"] is True
    assert manifest["profile_id"] == "1"
    # §12: the history row must answer "how many notes" without opening the file
    assert manifest["silo_count"] == 2
    assert manifest["archive_count"] == 0

    ok, detail = db_backup.verify(info["path"])
    assert ok, detail

    con = sqlite3.connect(info["path"])
    try:
        rows = con.execute(
            "SELECT content FROM temp_presets_v2 ORDER BY slot").fetchall()
    finally:
        con.close()
    assert [r[0] for r in rows] == ["first note", "second note"]


def test_publish_never_overwrites_an_existing_generation(live_db, tmp_path,
                                                        monkeypatch):
    """Two publishes must produce two generations, never one clobbered name."""
    root = str(tmp_path / "gen")
    monkeypatch.setattr(db_backup.time, "strftime",
                        lambda *a, **k: "20260101T000000Z")
    monkeypatch.setattr(db_backup.time, "time_ns", lambda: 42)

    first = db_backup.publish(live_db, root=root)
    with pytest.raises(FileExistsError):
        db_backup.publish(live_db, root=root)

    assert db_backup.verify(first["path"])[0]
    assert len(db_backup.list_generations(root)) == 1


def test_verify_rejects_a_corrupt_generation(tmp_path):
    broken = str(tmp_path / "broken.db")
    with open(broken, "wb") as f:
        f.write(b"not a database at all")
    ok, detail = db_backup.verify(broken)
    assert ok is False
    assert detail


def test_list_generations_ignores_foreign_files(live_db, tmp_path):
    root = str(tmp_path / "gen")
    os.makedirs(root)
    db_backup.publish(live_db, root=root)
    with open(os.path.join(root, "someone-elses-backup.db"), "wb") as f:
        f.write(b"x")
    with open(os.path.join(root, "notes.txt"), "w", encoding="utf-8") as f:
        f.write("x")
    gens = db_backup.list_generations(root)
    assert len(gens) == 1
    assert all(db_backup.GEN_RE.match(g["id"]) for g in gens)


def test_retention_never_prunes_the_only_generation(live_db, tmp_path):
    root = str(tmp_path / "gen")
    info = db_backup.publish(live_db, root=root)
    cfg = backup_config.BackupConfig(keep_daily_days=0.0001,
                                     keep_monthly_months=0.0001)
    result = db_backup.prune(root, cfg)
    assert os.path.isfile(info["path"]), "the only generation must survive"
    assert result["pruned"] == []


def test_retention_never_prunes_a_protected_generation(live_db, tmp_path,
                                                       monkeypatch):
    """A protected generation is exempt even when it is the OLDEST one."""
    root = str(tmp_path / "gen")
    real_strftime = db_backup.time.strftime
    counter = {"n": 0}

    def staged_strftime(fmt, *a, **k):
        if fmt == "%Y%m%dT%H%M%SZ":
            counter["n"] += 1
            return f"2026010{counter['n']}T000000Z"
        return real_strftime(fmt, *a, **k)

    monkeypatch.setattr(db_backup.time, "strftime", staged_strftime)

    protected = db_backup.publish(live_db, root=root, protected=True)
    newer = db_backup.publish(live_db, root=root)
    assert protected["id"] != newer["id"]
    assert protected["id"] < newer["id"], "the protected one is the older one"

    cfg = backup_config.BackupConfig(keep_daily_days=0.0001,
                                     keep_monthly_months=0.0001)
    newest_ts = db_backup._generation_ts(db_backup.list_generations(root)[0])
    result = db_backup.prune(root, cfg, now=newest_ts + 400 * 86400)

    assert os.path.isfile(protected["path"]), "protected generation is exempt"
    assert protected["id"] not in result["pruned"]
    assert any("protected" in r for r in result["refusals"])


def test_latest_good_requires_a_manifest(live_db, tmp_path):
    root = str(tmp_path / "gen")
    good = db_backup.publish(live_db, root=root)
    # forge a newer-looking file with no manifest: it is not a generation
    forged = os.path.join(root, "local_data_v15.20991231T235959Z.deadbeef.db")
    with open(forged, "wb") as f:
        f.write(b"nope")
    latest = db_backup.latest_good(root)
    assert latest is not None
    assert latest["id"] == good["id"]
    assert latest["has_manifest"] is True


def test_export_verifies_the_recorded_hash(live_db, tmp_path):
    root = str(tmp_path / "gen")
    info = db_backup.publish(live_db, root=root)
    dest = str(tmp_path / "share.db")
    got = db_backup.export_generation(info["path"], dest)
    assert got == info["sha256"]


def test_generations_live_inside_the_sandbox(live_db):
    ctx = create_sandbox("db-backup-center")
    install(ctx)
    try:
        root = db_backup.root_for()
        assert is_within(root, ctx.root), root
        info = db_backup.publish(live_db)
        assert is_within(info["path"], ctx.root)
    finally:
        reset()


def test_free_space_and_total_size_are_reported(live_db, tmp_path):
    root = str(tmp_path / "gen")
    db_backup.publish(live_db, root=root)
    assert db_backup.total_size(root) > 0
    assert db_backup.free_space(root) and db_backup.free_space(root) > 0


# --- multi-profile coverage (§7) ------------------------------------------


def make_profile_set(data_dir, profiles: list[int]) -> None:
    for pid in profiles:
        name = "local_data_v15.db" if pid == 1 else f"local_data_v15_p{pid}.db"
        make_db(os.path.join(data_dir, name), [f"note for profile {pid}"])


def test_every_profile_store_is_discovered(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1, 2, 3, 998])
    found = db_backup.discover_profile_databases(str(data))
    assert [pid for pid, _ in found] == [1, 2, 3, 998]
    # unrelated files are not profiles
    (data / "local_data_v15_backup.db").write_bytes(b"x")
    (data / "audio.db").write_bytes(b"x")
    assert len(db_backup.discover_profile_databases(str(data))) == 4


def test_a_backup_set_covers_every_profile_not_just_the_active_one(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1, 2, 3])
    active = os.path.join(str(data), "local_data_v15.db")
    root = str(tmp_path / "gen")

    info = db_backup.publish_set(active, root=root)
    assert info["failures"] == []
    published = {g["profile_id"] for g in info["generations"]}
    assert published == {1, 2, 3}, "every profile must be covered"
    for gen in info["generations"]:
        ok, detail = db_backup.verify(gen["path"])
        assert ok, detail
    # the set manifest names all of them
    with open(info["manifest"], encoding="utf-8") as f:
        manifest = json.load(f)
    assert manifest["kind"] == "fastprompter-db-generation-set"
    assert manifest["profile_count"] == 3


def test_one_unreadable_profile_does_not_lose_the_others(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1, 2])
    (data / "local_data_v15_p3.db").write_bytes(b"not a database")
    active = os.path.join(str(data), "local_data_v15.db")
    root = str(tmp_path / "gen")

    info = db_backup.publish_set(active, root=root)
    assert {g["profile_id"] for g in info["generations"]} == {1, 2}
    assert [f["profile_id"] for f in info["failures"]] == [3]


# --- secondary destination (§6) -------------------------------------------


def test_secondary_destination_actually_receives_the_generation(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1])
    active = os.path.join(str(data), "local_data_v15.db")
    primary = str(tmp_path / "primary")
    secondary = str(tmp_path / "secondary")
    cfg = backup_config.BackupConfig(primary_dir=primary,
                                     secondary_dir=secondary)

    info = db_backup.publish_set(active, cfg=cfg, root=primary)
    assert info["mirror"]["state"] == "ok"
    assert info["mirror"]["copied"] == 1

    copies = db_backup.list_generations(os.path.join(secondary,
                                                     db_backup.GEN_DIR))
    assert len(copies) == 1
    ok, detail = db_backup.verify(copies[0]["path"])
    assert ok, detail


def test_missing_secondary_degrades_without_failing_the_backup(tmp_path,
                                                               monkeypatch):
    """A disk that is not there must not break backups or editing."""
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1])
    active = os.path.join(str(data), "local_data_v15.db")
    primary = str(tmp_path / "primary")

    def boom(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(db_backup.shutil, "copy2", boom)
    cfg = backup_config.BackupConfig(primary_dir=primary,
                                     secondary_dir=str(tmp_path / "offline"))

    info = db_backup.publish_set(active, cfg=cfg, root=primary)
    assert info["mirror"]["state"] == "degraded"
    assert info["failures"] == [], "the primary backup still succeeded"
    assert len(db_backup.list_generations(primary)) == 1


# --- attachments and audio (§7) -------------------------------------------


def test_attachments_are_stored_once_and_listed_per_generation(tmp_path):
    """A database generation alone silently omits the files notes point at."""
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1])
    attach = data / "files" / "code" / "audapack"
    attach.mkdir(parents=True)
    (attach / "shot.png").write_bytes(b"\x89PNG-not-really")
    (data / "audio.db").write_bytes(b"audio-db")
    (data / "personal_audio.json").write_text("{}", encoding="utf-8")

    active = str(data / "local_data_v15.db")
    root = str(tmp_path / "gen")
    cfg = backup_config.BackupConfig(include_attachments=True,
                                     include_audio=True)
    info = db_backup.publish_set(active, cfg=cfg, root=root)

    att = info["attachments"]
    assert att is not None, "attachments must be covered when configured"
    assert att["file_count"] == 4
    assert os.path.isfile(att["inventory"])

    with open(att["inventory"], encoding="utf-8") as f:
        inventory = json.load(f)
    assert "files/code/audapack/shot.png" in inventory["files"]
    assert "audio.db" in inventory["files"]
    assert "personal_audio.json" in inventory["files"]
    # every listed body really exists, addressed by its own hash
    for rel, meta in inventory["files"].items():
        blob = os.path.join(inventory["blob_root"], meta["sha256"])
        assert os.path.isfile(blob), rel
        assert db_backup.sha256_file(blob) == meta["sha256"], rel


def test_unchanged_attachments_are_not_copied_again(tmp_path):
    """§4: a five-minute interval must not re-store the whole tree each time."""
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1])
    attach = data / "files" / "code"
    attach.mkdir(parents=True)
    for i in range(20):
        (attach / f"f{i}.bin").write_bytes(f"distinct body {i}".encode() * 64)
    active = str(data / "local_data_v15.db")
    root = str(tmp_path / "gen")
    cfg = backup_config.BackupConfig(include_attachments=True)

    first = db_backup.publish_set(active, cfg=cfg, root=root)
    # The package also carries the producer registry generated inside it.
    assert first["attachments"]["stored"] == 20
    assert first["attachments"]["reused"] == 0
    assert first["attachments"]["file_count"] == 21

    second = db_backup.publish_set(active, cfg=cfg, root=root)
    assert second["attachments"]["stored"] == 0, (
        "unchanged bodies must be reused, not copied again")
    assert second["attachments"]["reused"] == 20

    blobs = os.listdir(db_backup._blob_root(root))
    assert len(blobs) == 21, "each body is stored exactly once"


def test_identical_attachment_bodies_are_stored_once(tmp_path):
    """Content addressing: N copies of one file cost one body."""
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1])
    attach = data / "files" / "code"
    attach.mkdir(parents=True)
    for i in range(8):
        (attach / f"copy{i}.bin").write_bytes(b"exactly the same bytes")
    cfg = backup_config.BackupConfig(include_attachments=True)
    info = db_backup.publish_set(str(data / "local_data_v15.db"), cfg=cfg,
                                 root=str(tmp_path / "gen"))
    assert info["attachments"]["file_count"] == 9
    assert info["attachments"]["stored"] == 1, (
        "one body for the eight copies; the generated registry is written "
        "without a reuse counter")
    assert len(os.listdir(db_backup._blob_root(str(tmp_path / "gen")))) == 2


def test_a_changed_attachment_is_stored_again(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1])
    attach = data / "files"
    attach.mkdir(parents=True)
    target = attach / "note.png"
    target.write_bytes(b"first version")
    active = str(data / "local_data_v15.db")
    root = str(tmp_path / "gen")
    cfg = backup_config.BackupConfig(include_attachments=True)

    db_backup.publish_set(active, cfg=cfg, root=root)
    target.write_bytes(b"second version, different bytes")
    info = db_backup.publish_set(active, cfg=cfg, root=root)
    assert info["attachments"]["stored"] == 1, (
        "a changed body must never be served from the old blob")

    blobs_root = db_backup._blob_root(root)
    blobs = os.listdir(blobs_root)
    assert len(blobs) == 3, (
        "both versions are kept; the old one is referenced, and the "
        "generated registry is a third body")


def test_attachments_restore_into_a_clean_directory(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1])
    attach = data / "files" / "code"
    attach.mkdir(parents=True)
    (attach / "deep.png").write_bytes(b"attachment payload")
    active = str(data / "local_data_v15.db")
    root = str(tmp_path / "gen")
    cfg = backup_config.BackupConfig(include_attachments=True)

    info = db_backup.publish_set(active, cfg=cfg, root=root)
    fresh = tmp_path / "clean" / "data"
    fresh.mkdir(parents=True)
    result = db_backup.restore_attachments(info["attachments"]["inventory"],
                                          str(fresh))
    assert result["complete"] is True
    assert result["written"] == 2
    restored = fresh / "files" / "code" / "deep.png"
    assert restored.is_file()
    assert restored.read_bytes() == b"attachment payload"
    assert (fresh / "profiles.json").is_file()


def test_blob_pruning_keeps_bodies_a_retained_generation_needs(tmp_path):
    """§4: pruning must never break a generation that is still retained."""
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1])
    (data / "files").mkdir()
    (data / "files" / "keep.png").write_bytes(b"shared body")
    active = str(data / "local_data_v15.db")
    root = str(tmp_path / "gen")
    cfg = backup_config.BackupConfig(include_attachments=True)

    first = db_backup.publish_set(active, cfg=cfg, root=root)
    (data / "files" / "extra.png").write_bytes(b"only in the second set")
    second = db_backup.publish_set(active, cfg=cfg, root=root)

    # prune with a policy that retires nothing yet
    db_backup.prune(root, cfg)
    blobs_root = db_backup._blob_root(root)
    names = os.listdir(blobs_root)
    assert len(names) >= 2
    # the body both generations reference still resolves from the FIRST one
    fresh = tmp_path / "restore1"
    fresh.mkdir()
    out = db_backup.restore_attachments(first["attachments"]["inventory"],
                                        str(fresh))
    assert out["complete"] is True
    fresh2 = tmp_path / "restore2"
    fresh2.mkdir()
    out2 = db_backup.restore_attachments(second["attachments"]["inventory"],
                                         str(fresh2))
    assert out2["complete"] is True


def test_attachments_are_omitted_when_not_configured(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1])
    (data / "files").mkdir()
    (data / "files" / "x.txt").write_text("x", encoding="utf-8")

    info = db_backup.publish_set(
        str(data / "local_data_v15.db"),
        cfg=backup_config.BackupConfig(include_attachments=False),
        root=str(tmp_path / "gen"))
    assert info["attachments"] is None


def test_the_set_manifest_states_its_consistency_boundary(tmp_path):
    """§7: report the real boundary instead of implying global consistency."""
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1, 2])
    info = db_backup.publish_set(str(data / "local_data_v15.db"),
                                 root=str(tmp_path / "gen"))
    with open(info["manifest"], encoding="utf-8") as f:
        manifest = json.load(f)
    boundary = manifest["consistency_boundary"].lower()
    assert "transaction-consistent" in boundary
    assert "attachment" in boundary


# --- coverage and clean-install recovery (§3) -----------------------------


def test_a_database_only_package_is_not_advertised_as_complete(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1])
    (data / "files").mkdir()

    with_attachments = db_backup.coverage_inventory(
        str(data), include_attachments=True, include_audio=False)
    assert with_attachments["complete"] is True
    assert with_attachments["mandatory_missing"] == []

    db_only = db_backup.coverage_inventory(
        str(data), include_attachments=False, include_audio=False)
    assert db_only["complete"] is False, (
        "a SQLite-only backup must never be advertised as complete")
    assert "attachments" in db_only["mandatory_missing"]
    assert "local_files" in db_only["mandatory_missing"]
    # the disclaimer is part of the artifact, not just a comment in the code
    assert "NOT a complete application backup" in db_only["note"]
    # audio is optional, so its absence is not a completeness failure
    audio = [i for i in db_only["items"] if i["item"] == "user_audio"][0]
    assert audio["mandatory"] is False


def test_a_published_set_carries_its_coverage_statement(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1])
    (data / "files").mkdir()
    (data / "files" / "a.txt").write_text("a", encoding="utf-8")

    info = db_backup.publish_set(str(data / "local_data_v15.db"),
                                 root=str(tmp_path / "gen"))
    with open(info["manifest"], encoding="utf-8") as f:
        manifest = json.load(f)
    coverage = manifest["coverage"]
    assert coverage["schema"] == db_backup.COVERAGE_SCHEMA
    assert coverage["complete"] is True
    names = {i["item"] for i in coverage["items"]}
    # every category the handoff names has a row, present or not
    for required in ("profile_databases", "normal_silos", "archived_silos",
                     "snippets", "settings", "colors_and_tags", "ordering",
                     "revision_history", "stable_identities",
                     "nested_hierarchy", "sync_configuration",
                     "backup_configuration", "attachments", "user_audio",
                     "recovery_metadata"):
        assert required in names, required


def test_recovery_into_a_clean_installation_needs_no_production_directory(
        tmp_path):
    """§3: prove a generation restores somewhere the source never existed."""
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1, 2])
    root = str(tmp_path / "gen")
    info = db_backup.publish_set(str(data / "local_data_v15.db"), root=root)

    by_profile = {g["profile_id"]: g for g in info["generations"]}
    fresh = tmp_path / "clean-install" / "data"
    result = db_backup.recover_into_clean_installation(
        by_profile[2]["path"], str(fresh), profile_id=2)

    assert result["verified"] is True
    assert result["silo_count"] == 1
    assert result["archive_count"] == 0
    assert result["identity_rows"] >= 0
    assert result["preexisting_entries"] == [], "the target started empty"
    # the restored store is addressed the way a clean install expects
    assert os.path.basename(result["target"]) == "local_data_v15_p2.db"


def test_recovery_into_clean_installation_refuses_a_corrupt_generation(
        tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1])
    db_backup.publish_set(str(data / "local_data_v15.db"),
                          root=str(tmp_path / "gen"))
    broken = str(tmp_path / "broken.db")
    with open(broken, "wb") as f:
        f.write(b"not a database")
    with pytest.raises(RuntimeError):
        db_backup.recover_into_clean_installation(
            broken, str(tmp_path / "target"), profile_id=1)
    assert not os.path.exists(os.path.join(str(tmp_path / "target"),
                                           "local_data_v15.db"))


# --- emergency checkpoints (§8) -------------------------------------------

def test_checkpoint_publishes_a_protected_generation(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1])
    active = os.path.join(str(data), "local_data_v15.db")

    info = db_backup.checkpoint(active, "migration")
    assert info["failures"] == []
    for gen in info["generations"]:
        published = db_backup.list_generations(os.path.dirname(gen["path"]))
        mine = [g for g in published if g["id"] == gen["generation"]]
        assert mine, "the checkpoint generation must be on disk"
        assert mine[0]["protected"] is True, (
            "ordinary retention must never be able to retire a checkpoint")


def test_checkpoint_refuses_an_unknown_reason(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1])
    with pytest.raises(ValueError):
        db_backup.checkpoint(os.path.join(str(data), "local_data_v15.db"),
                             "just-because")


def test_checkpoint_raises_when_it_cannot_be_created(tmp_path, monkeypatch):
    """A destructive operation must be told to stop, not given a fake all-clear."""
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1])
    active = os.path.join(str(data), "local_data_v15.db")

    def boom(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(db_backup, "publish", boom)
    with pytest.raises(RuntimeError):
        db_backup.checkpoint(active, "import")


# --- automatic backup scheduling ------------------------------------------


def test_automatic_backup_respects_the_configured_interval(live_db):
    ctx = create_sandbox("scheduler")
    install(ctx)
    try:
        cfg = backup_config.BackupConfig(interval_seconds=300,
                                         last_success_utc=0.0, enabled=True)
        assert db_backup.is_due(cfg) is True

        first = db_backup.publish_scheduled(live_db, cfg)
        assert first and first["generations"], (
            "an automatic backup publishes one generation per profile store")

        # immediately afterwards the interval has not elapsed
        assert db_backup.publish_scheduled(live_db) is None
        stored = backup_config.load()
        assert stored.last_success_utc > 0
        assert stored.last_error == ""
    finally:
        reset()


def test_automatic_backup_disabled_publishes_nothing(live_db):
    ctx = create_sandbox("scheduler-off")
    install(ctx)
    try:
        backup_config.save(backup_config.BackupConfig(enabled=False))
        assert db_backup.is_due(backup_config.load()) is False
        assert db_backup.publish_scheduled(live_db) is None
        assert db_backup.list_generations(db_backup.root_for()) == []
    finally:
        reset()


def test_automatic_backup_failure_is_recorded_not_raised(live_db, monkeypatch):
    ctx = create_sandbox("scheduler-fail")
    install(ctx)
    try:
        backup_config.save(backup_config.BackupConfig(
            interval_seconds=300, last_success_utc=0.0, enabled=True))

        def boom(*a, **k):
            raise OSError("disk full")

        monkeypatch.setattr(db_backup, "publish", boom)
        result = db_backup.publish_scheduled(live_db)
        assert result and "error" in result, "a failure is returned, not raised"
        assert "disk full" in backup_config.load().last_error
        # a failed set must not advance the throttle, or the retry is
        # suppressed for a whole interval and the Center reports a backup
        # that does not exist
        assert backup_config.load().last_success_utc == 0.0
        assert db_backup.list_generations(db_backup.root_for()) == []
    finally:
        reset()


def test_scheduling_returns_immediately(live_db, monkeypatch):
    """The commit path must not wait for a 70 MB backup."""
    import threading

    # the suite normally disables the background scheduler; this control is
    # about the scheduler itself, so it opts back in
    monkeypatch.delenv(db_backup.ENV_DISABLE_AUTO, raising=False)

    ctx = create_sandbox("scheduler-async")
    install(ctx)
    try:
        backup_config.save(backup_config.BackupConfig(
            interval_seconds=300, last_success_utc=0.0, enabled=True))
        before = threading.active_count()
        db_backup.maybe_publish_scheduled(live_db)
        # a worker was started (or one was already inflight) and the call returned
        assert threading.active_count() >= before
        for _ in range(200):
            if db_backup.list_generations(db_backup.root_for()):
                break
            __import__("time").sleep(0.02)
        assert db_backup.list_generations(db_backup.root_for()), (
            "the background worker publishes a generation")
    finally:
        reset()


def test_blob_pruning_refuses_when_an_inventory_is_unreadable(tmp_path):
    """Fail closed: a damaged inventory must not cost its generation's bodies.

    Skipping an unreadable inventory and carrying on would treat every body it
    lists as unreferenced and delete them, leaving a generation that names
    files it can no longer restore.
    """
    data = tmp_path / "data"
    data.mkdir()
    make_profile_set(str(data), [1])
    (data / "files").mkdir()
    (data / "files" / "keep.png").write_bytes(b"body referenced by the record")
    cfg = backup_config.BackupConfig(include_attachments=True)
    info = db_backup.publish_set(str(data / "local_data_v15.db"), cfg=cfg,
                                 root=str(tmp_path / "gen"))
    root = str(tmp_path / "gen")
    blobs_before = sorted(os.listdir(db_backup._blob_root(root)))
    assert blobs_before

    # damage the only inventory
    with open(info["attachments"]["inventory"], "w", encoding="utf-8") as f:
        f.write("{ truncated")

    result = db_backup.prune_attachment_blobs(root)
    assert result["removed"] == 0
    assert "skipped" in result
    assert sorted(os.listdir(db_backup._blob_root(root))) == blobs_before
