"""V4 Wave C — the attachment inventory is bound to the set commit.

Every case edits a disposable package and proves the canonical verifier
detects a silently removed, added, substituted or aliased member. Positive
controls cover the complete recovery and the mirror.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

import pytest

from fastprompter.utils import backup_config, db_backup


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


def workspace(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    active = str(data / "local_data_v15.db")
    make_db(active, ["note"])
    return data, active


def attach(data, rel, body):
    target = data / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(body)
    return target


def cfg(**kw):
    base = dict(include_attachments=True, include_audio=False)
    base.update(kw)
    return backup_config.BackupConfig(**base)


def manifest_of(info):
    with open(info["manifest"], encoding="utf-8") as f:
        return json.load(f)


def write_manifest(info, manifest):
    with open(info["manifest"], "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)


def load_inventory(info):
    with open(info["attachments"]["inventory"], encoding="utf-8") as f:
        return json.load(f)


def save_inventory(info, inv):
    with open(info["attachments"]["inventory"], "w", encoding="utf-8") as f:
        json.dump(inv, f, indent=2)


def refresh_inventory_identity(inv):
    inv["file_count"] = len(inv["files"])
    inv["members_digest"] = db_backup._members_digest(inv["files"])


def rebind_set(info):
    """Update the set's binding to the CURRENT inventory bytes."""
    path = info["attachments"]["inventory"]
    with open(path, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    inv = load_inventory(info)
    manifest = manifest_of(info)
    binding = manifest["inventory_binding"]
    binding["sha256"] = digest
    binding["member_count"] = len(inv["files"])
    binding["members_digest"] = db_backup._members_digest(inv["files"])
    write_manifest(info, manifest)


def refusal(callable_, *args, **kwargs):
    with pytest.raises(db_backup.BackupRefused):
        callable_(*args, **kwargs)


# --- the reproduced P0-C exploit ------------------------------------------


def test_a_removed_inventory_member_invalidates_completeness(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"attachment body")
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    assert info["state"] == db_backup.VERIFIED, info

    inv = load_inventory(info)
    assert "files/a.txt" in inv["files"]
    inv["files"].pop("files/a.txt")
    save_inventory(info, inv)
    # The attacker also rewrites the declared count, so the only remaining
    # evidence of the removed member is the canonical member identity.
    manifest = manifest_of(info)
    manifest["attachments"]["file_count"] = len(inv["files"])
    write_manifest(info, manifest)

    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] != db_backup.VERIFIED
    assert any("digest" in p or "binding" in p or "members" in p
               for p in verdict["problems"])
    target = tmp_path / "clean" / "data"
    refusal(db_backup.recover_set, str(root), info["set_id"], str(target))


def test_an_added_undeclared_member_is_refused(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"attachment body")
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    inv = load_inventory(info)
    inv["files"]["files/extra.txt"] = dict(inv["files"]["files/a.txt"])
    inv["file_count"] = len(inv["files"])
    save_inventory(info, inv)
    manifest = manifest_of(info)
    manifest["attachments"]["file_count"] = len(inv["files"])
    write_manifest(info, manifest)
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert any("digest" in p or "binding" in p or "members" in p
               or "attachment" in p for p in verdict["problems"])


def test_a_substituted_inventory_from_another_set_is_refused(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"attachment body")
    root = tmp_path / "gen"
    first = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    attach(data, "files/b.txt", b"second body")
    second = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    assert first["attachments"]["inventory"] != second["attachments"]["inventory"]

    with open(first["attachments"]["inventory"], "rb") as source:
        stolen = source.read()
    with open(second["attachments"]["inventory"], "wb") as target:
        target.write(stolen)             # a stale inventory from another set

    verdict = db_backup.verify_set(str(root), second["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert any("binding" in p or "inventory bytes" in p
               for p in verdict["problems"])


def test_a_same_size_inventory_edit_breaks_the_commit_binding(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/aaaa.txt", b"attachment body")
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    inv = load_inventory(info)
    # Same-length member rename: the file stays internally consistent, so the
    # only remaining evidence is the set-level commit binding.
    inv["files"]["files/bbbb.txt"] = inv["files"].pop("files/aaaa.txt")
    refresh_inventory_identity(inv)
    save_inventory(info, inv)

    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert any("inventory bytes" in p for p in verdict["problems"])


def test_a_removed_configuration_member_is_refused(tmp_path):
    data, active = workspace(tmp_path)
    (data / "backup_config.json").write_text("{}", encoding="utf-8")
    attach(data, "files/a.txt", b"body")
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    assert info["state"] == db_backup.VERIFIED, info

    inv = load_inventory(info)
    inv["files"].pop("backup_config.json")
    refresh_inventory_identity(inv)
    save_inventory(info, inv)
    rebind_set(info)                     # even a fully re-bound inventory

    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert any("backup_config.json existed at the source" in p
               for p in verdict["problems"])


def test_case_colliding_member_paths_are_refused(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"body")
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    inv = load_inventory(info)
    inv["files"]["FILES/A.TXT"] = dict(inv["files"]["files/a.txt"])
    refresh_inventory_identity(inv)
    save_inventory(info, inv)
    rebind_set(info)

    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert any("aliases" in p for p in verdict["problems"])
    target = tmp_path / "clean" / "data"
    refusal(db_backup.recover_set, str(root), info["set_id"], str(target))


@pytest.mark.parametrize("member", [
    "files/a.txt:stream",
    "C:/escape.txt",
    "../escape.txt",
    "CON",
])
def test_unsafe_member_names_are_refused(tmp_path, member):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"body")
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    inv = load_inventory(info)
    inv["files"][member] = dict(inv["files"]["files/a.txt"])
    refresh_inventory_identity(inv)
    save_inventory(info, inv)

    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert verdict["problems"]
    dest = tmp_path / "dest"
    dest.mkdir()
    result = db_backup.restore_attachments(info["attachments"]["inventory"],
                                           str(dest))
    assert result["complete"] is False


def test_a_symlinked_blob_escaping_the_package_is_refused(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"body")
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    inv = load_inventory(info)
    digest = inv["files"]["files/a.txt"]["sha256"]
    blob = os.path.join(db_backup._blob_root(str(root)), digest)
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"body")
    os.remove(blob)
    try:
        os.symlink(str(outside), blob)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation is not permitted in this environment")

    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert any("escapes the blob root" in p for p in verdict["problems"])


def test_an_inventory_self_digest_mismatch_is_refused(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"body")
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    inv = load_inventory(info)
    inv["files"]["files/a.txt"]["size"] = 999
    save_inventory(info, inv)            # members_digest left stale

    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.CORRUPT
    assert any("member digest does not match its own members" in p
               for p in verdict["problems"])


def test_an_unbound_inventory_is_only_limited_confidence(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"body")
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    manifest = manifest_of(info)
    manifest.pop("inventory_binding")
    write_manifest(info, manifest)

    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.PARTIAL
    assert any("not bound to the set commit" in p for p in verdict["problems"])
    assert verdict["database_ready"] is True
    target = tmp_path / "clean" / "data"
    refusal(db_backup.recover_set, str(root), info["set_id"], str(target))


def test_blob_gc_refuses_an_unbound_inventory(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"body")
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    manifest = manifest_of(info)
    manifest.pop("inventory_binding")
    write_manifest(info, manifest)
    result = db_backup.prune_attachment_blobs(str(root))
    assert result["removed"] == 0
    assert "not bound" in (result.get("skipped") or "")


# --- honest positive controls ---------------------------------------------


def test_a_correct_complete_recovery_preserves_every_byte(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/code/shot.bin", b"attachment payload")
    (data / "backup_config.json").write_text('{"interval_seconds": 9}',
                                             encoding="utf-8")
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=cfg(), root=str(root))
    assert info["state"] == db_backup.VERIFIED, info
    manifest = manifest_of(info)
    # A complete set carries the two source files plus the producer registry
    # generated inside the package (the app has no profiles.json writer).
    inv_name = os.path.basename(str(manifest["attachments"]["inventory"]))
    inv = json.loads(open(os.path.join(str(root), "attachments", inv_name),
                          encoding="utf-8").read())
    assert sorted(inv["files"]) == [
        "backup_config.json", "files/code/shot.bin", "profiles.json"]
    assert manifest["inventory_binding"]["member_count"] == 3

    target = tmp_path / "clean" / "data"
    result = db_backup.recover_set(str(root), info["set_id"], str(target))
    assert result["verified"] is True
    assert (target / "files" / "code" / "shot.bin").read_bytes() == \
        b"attachment payload"
    assert (target / "backup_config.json").read_bytes() == \
        b'{"interval_seconds": 9}'


def test_the_mirror_preserves_a_verifying_binding(tmp_path):
    data, active = workspace(tmp_path)
    attach(data, "files/a.txt", b"mirrored body")
    (data / "backup_config.json").write_text("{}", encoding="utf-8")
    primary = tmp_path / "primary"
    secondary = tmp_path / "secondary"
    config = cfg(primary_dir=str(primary), secondary_dir=str(secondary))
    info = db_backup.publish_set(active, cfg=config, root=str(primary))
    assert info["mirror"]["state"] == "ok", info["mirror"]

    secondary_root = os.path.join(str(secondary), db_backup.GEN_DIR)
    verdict = db_backup.verify_set(secondary_root, info["set_id"], deep=True)
    assert verdict["state"] == db_backup.VERIFIED, verdict["problems"]

    mirrored = json.loads(open(
        os.path.join(secondary_root, f"db_set.{info['set_id']}.json"),
        encoding="utf-8").read())
    inv_path = os.path.join(secondary_root,
                            mirrored["attachments"]["inventory"])
    inv = json.loads(open(inv_path, encoding="utf-8").read())
    assert inv["blob_root"] == "attachments/blobs"
    binding = mirrored["inventory_binding"]
    assert binding["sha256"] == hashlib.sha256(
        open(inv_path, "rb").read()).hexdigest()
    assert binding["members_digest"] == inv["members_digest"]
