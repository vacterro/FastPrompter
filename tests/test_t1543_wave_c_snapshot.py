"""T-1543 Wave C -- attachment snapshot consistency controls (C1-C8).

The V10 audit found that ``store_attachments`` only compared size/mtime for
the files it happened to enumerate first. A same-stat replacement (especially
through the verified-blob reuse branch) and a file created/removed/renamed
during capture could therefore leave a formally coherent inventory.

These controls prove the new boundary:

* the namespace is enumerated a second time (created/removed/renamed paths),
* every captured file is re-hashed at the end of the capture (same-stat body
  replacement), and
* the commit window re-checks namespace+stat before the set manifest.

A NEW/CHANGED source never produces a VERIFIED set or a restorable complete
package. Stored blob integrity is deliberately tested separately: a valid blob
is not proof of a coherent source snapshot.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from fastprompter.utils import backup_config, db_backup


def make_db(path, notes=("note one", "note two"), profile_id=1):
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


def notes_in(path):
    con = sqlite3.connect(str(path))
    try:
        return [row[0] for row in con.execute(
            "SELECT content FROM temp_presets_v2 ORDER BY slot")]
    finally:
        con.close()


def workspace(tmp_path, payload=b"attachment payload"):
    data = tmp_path / "data"
    data.mkdir()
    active = data / "local_data_v15.db"
    make_db(str(active))
    (data / "files").mkdir()
    (data / "files" / "a.txt").write_bytes(payload)
    return data, str(active)


def config():
    return backup_config.BackupConfig(include_attachments=True,
                                      include_audio=False)


def mutate_same_stat(path, payload: bytes):
    """Replace the body in place, same size, then put the mtime back."""
    before = os.stat(path)
    assert len(payload) == before.st_size, (len(payload), before.st_size)
    with open(path, "r+b") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = os.stat(path)
    assert after.st_size == before.st_size
    assert after.st_mtime_ns == before.st_mtime_ns
    assert (after.st_dev, after.st_ino) == (before.st_dev, before.st_ino)


def hook_hash_once(monkeypatch, predicate, action):
    """Run ``action`` once, immediately AFTER a real source hash returns."""
    real = db_backup._hash_stable
    state = {"done": False}

    def hooked(path, attempts=3):
        digest, st = real(path, attempts)
        if not state["done"] and predicate(path):
            state["done"] = True
            action(path)
        return digest, st

    monkeypatch.setattr(db_backup, "_hash_stable", hooked)
    return state


def assert_every_blob_verifies(root):
    blob_root = os.path.join(str(root), "attachments", "blobs")
    checked = 0
    for name in os.listdir(blob_root):
        if name.startswith("."):
            continue
        assert db_backup._verify_blob(os.path.join(blob_root, name), name)
        checked += 1
    return checked


def first_set(root):
    sets = db_backup.list_sets(str(root))
    return sets[0]["id"] if sets else None


def test_green_clean_capture_is_coherent_and_verifiable(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    info = db_backup.publish_set(active, cfg=config(), root=str(root))
    assert info["state"] == db_backup.VERIFIED, info
    inventory = db_backup._read_json(info["attachments"]["inventory"])
    snapshot = inventory["source_snapshot"]
    assert inventory["source_consistent"] is True
    assert snapshot["mode"] == "namespace+content"
    synthetic = 1 if inventory["capture_scope"]["generated_registry"] else 0
    assert snapshot["hashed_count"] == inventory["file_count"] - synthetic
    assert snapshot["added"] == [] and snapshot["removed"] == []
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.VERIFIED, verdict["problems"]
    target = tmp_path / "clean"
    recovered = db_backup.recover_set(str(root), info["set_id"], str(target))
    assert recovered["installation_verified"] is True
    assert notes_in(target / "local_data_v15.db") == ["note one", "note two"]
    assert (target / "files" / "a.txt").read_bytes() == b"attachment payload"


def _seed_reusable_blob(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    seeded = db_backup.publish_set(active, cfg=config(), root=str(root))
    assert seeded["state"] == db_backup.VERIFIED, seeded
    assert seeded["attachments"]["reused"] + \
        seeded["attachments"]["stored"] >= 1
    return data, active, root, seeded["set_id"]


def test_c1_same_stat_body_swap_after_hash_is_flagged_in_reuse_branch(
        tmp_path, monkeypatch):
    data, active, root, first_id = _seed_reusable_blob(tmp_path)
    target = data / "files" / "a.txt"
    hook_hash_once(
        monkeypatch, lambda p: os.path.normcase(p) == os.path.normcase(
            str(target)),
        lambda path: mutate_same_stat(path, b"X" * 18))

    info = db_backup.publish_set(active, cfg=config(), root=str(root))
    assert info["state"] != db_backup.VERIFIED, info["state"]
    inventory = db_backup._read_json(info["attachments"]["inventory"])
    assert inventory["source_consistent"] is False
    changed = {entry["path"]: entry["reasons"]
               for entry in inventory["source_snapshot"]["changed"]}
    assert "content_changed_same_stat" in changed["files/a.txt"], changed
    assert db_backup.verify_set(
        str(root), info["set_id"], deep=True)["state"] != db_backup.VERIFIED
    # The stored bodies are still intact: the failure is snapshot coherence.
    assert assert_every_blob_verifies(root) >= 1
    # The previous set was never touched and still verifies and restores.
    verdict = db_backup.verify_set(str(root), first_id, deep=True)
    assert verdict["state"] == db_backup.VERIFIED, verdict["problems"]
    target_dir = tmp_path / "restore-first"
    db_backup.recover_set(str(root), first_id, str(target_dir))
    assert notes_in(target_dir / "local_data_v15.db") == ["note one", "note two"]


def test_c2_reused_blob_that_passes_deep_verification_is_still_not_proof(
        tmp_path, monkeypatch):
    data, active, root, _first = _seed_reusable_blob(tmp_path)
    target = data / "files" / "a.txt"
    hook_hash_once(
        monkeypatch, lambda p: os.path.normcase(p) == os.path.normcase(
            str(target)),
        lambda path: mutate_same_stat(path, b"Y" * 18))
    info = db_backup.publish_set(active, cfg=config(), root=str(root))
    inventory = db_backup._read_json(info["attachments"]["inventory"])
    assert inventory["reused"] >= 1
    assert inventory["source_snapshot"]["hashed_count"] >= 1
    assert inventory["source_consistent"] is False
    assert info["state"] != db_backup.VERIFIED


def test_c3_new_attachment_after_enumeration_is_flagged(tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    hook_hash_once(
        monkeypatch, lambda p: os.path.basename(p) == "a.txt",
        lambda path: (data / "files" / "b.txt").write_bytes(b"appeared late"))
    info = db_backup.publish_set(active, cfg=config(), root=str(root))
    inventory = db_backup._read_json(info["attachments"]["inventory"])
    assert "files/b.txt" in inventory["source_added"], inventory["source_added"]
    assert inventory["source_consistent"] is False
    assert info["state"] != db_backup.VERIFIED


def test_c4_attachment_removed_during_capture_is_flagged(
        tmp_path, monkeypatch):
    data, active, root, _first = _seed_reusable_blob(tmp_path)
    target = data / "files" / "a.txt"
    hook_hash_once(
        monkeypatch, lambda p: os.path.normcase(p) == os.path.normcase(
            str(target)),
        os.remove)
    info = db_backup.publish_set(active, cfg=config(), root=str(root))
    inventory = db_backup._read_json(info["attachments"]["inventory"])
    assert "files/a.txt" in inventory["source_snapshot"]["removed"], inventory
    assert inventory["source_consistent"] is False
    assert info["state"] != db_backup.VERIFIED


def test_c5_attachment_renamed_during_capture_is_flagged(
        tmp_path, monkeypatch):
    data, active, root, _first = _seed_reusable_blob(tmp_path)
    target = data / "files" / "a.txt"
    renamed = data / "files" / "renamed.txt"

    def rename(path):
        os.replace(path, renamed)

    hook_hash_once(
        monkeypatch, lambda p: os.path.normcase(p) == os.path.normcase(
            str(target)), rename)
    info = db_backup.publish_set(active, cfg=config(), root=str(root))
    inventory = db_backup._read_json(info["attachments"]["inventory"])
    assert "files/a.txt" in inventory["source_snapshot"]["removed"]
    assert "files/renamed.txt" in inventory["source_added"]
    assert inventory["source_consistent"] is False
    assert info["state"] != db_backup.VERIFIED


def test_c6_replacement_between_hash_and_copy_records_a_straddled_revision(
        tmp_path, monkeypatch):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    target = data / "files" / "a.txt"
    hook_hash_once(
        monkeypatch, lambda p: os.path.normcase(p) == os.path.normcase(
            str(target)),
        lambda path: Path(path).write_bytes(b"changed during capture"))
    info = db_backup.publish_set(active, cfg=config(), root=str(root))
    inventory = db_backup._read_json(info["attachments"]["inventory"])
    mutations = inventory["source_snapshot"].get("mutations") or []
    assert any(entry["path"] == "files/a.txt" for entry in mutations), \
        inventory["source_snapshot"]
    assert inventory["source_consistent"] is False
    assert info["state"] != db_backup.VERIFIED
    # Whatever body was stored must match the recorded digest.
    assert assert_every_blob_verifies(root) >= 1


def test_c7_mutation_after_capture_before_commit_is_flagged(tmp_path):
    data, active = workspace(tmp_path)
    root = tmp_path / "gen"
    barrier = tmp_path / "barrier"
    barrier.mkdir()
    env = dict(os.environ)
    env["FASTPROMPTER_TEST_BARRIER_DIR"] = str(barrier)
    env["FASTPROMPTER_TEST_BARRIER_STAGE"] = "attachment_snapshot"
    for name in ("FASTPROMPTER_TEST_MODE", "FASTPROMPTER_SANDBOX_ROOT",
                 "FASTPROMPTER_SANDBOX_ID", "PYTEST_CURRENT_TEST"):
        env.pop(name, None)
    script = textwrap.dedent(f"""
        import json, sys
        sys.path.insert(0, {str(Path(__file__).resolve().parents[1] / 'src')!r})
        from fastprompter.utils import backup_config, db_backup
        cfg = backup_config.BackupConfig(include_attachments=True,
                                         include_audio=False)
        result = db_backup.publish_set(sys.argv[1], cfg=cfg, root=sys.argv[2])
        print(json.dumps(result, sort_keys=True))
    """)
    proc = subprocess.Popen(
        [sys.executable, "-c", script, str(active), str(root)],
        cwd=str(Path(__file__).resolve().parents[1]), env=env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    ready = barrier / "attachment_snapshot.ready"
    deadline = time.monotonic() + 120
    try:
        while time.monotonic() < deadline:
            if ready.is_file():
                break
            if proc.poll() is not None:
                stdout, stderr = proc.communicate()
                pytest.fail(f"publish child exited early: "
                            f"{(stderr or stdout)[-2000:]}")
            time.sleep(0.05)
        else:
            pytest.fail("publish child never reached the commit barrier")
        (data / "files" / "a.txt").write_bytes(b"changed before commit")
        (barrier / "attachment_snapshot.release").write_text(
            "go", encoding="utf-8")
        stdout, stderr = proc.communicate(timeout=120)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate(timeout=30)
    assert proc.returncode == 0, (stdout, stderr)
    result = json.loads(stdout)
    consistency = result["manifest_data"]["capture_consistency"]
    late = consistency["attachment_snapshot_after_capture"]
    assert late is not None and late["consistent"] is False, consistency
    assert consistency["attachments_consistent"] is False
    assert result["state"] != db_backup.VERIFIED, result["state"]
    assert db_backup.verify_set(
        str(root), result["set_id"], deep=True)["state"] != db_backup.VERIFIED


@pytest.mark.skipif(os.name != "nt", reason="Windows directory redirect")
def test_c8_directory_redirected_during_capture_is_flagged(
        tmp_path, monkeypatch):
    probe = tmp_path / "probe"
    probe.mkdir()
    probe_link = tmp_path / "probe-link"
    try:
        os.symlink(str(probe), str(probe_link), target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"directory symlink privilege unavailable: {exc}")
    else:
        os.remove(probe_link)
    data, active = workspace(tmp_path)
    nested = data / "files" / "sub"
    nested.mkdir()
    (nested / "a.txt").write_bytes(b"nested payload")
    root = tmp_path / "gen"
    seeded = db_backup.publish_set(active, cfg=config(), root=str(root))
    assert seeded["state"] == db_backup.VERIFIED, seeded
    target = nested / "a.txt"
    moved = data / "files" / "moved-sub"

    def redirect(path):
        os.rename(str(nested), str(moved))
        os.symlink(str(moved), str(nested), target_is_directory=True)

    hook_hash_once(
        monkeypatch, lambda p: os.path.normcase(p) == os.path.normcase(
            str(target)), redirect)
    info = db_backup.publish_set(active, cfg=config(), root=str(root))
    inventory = db_backup._read_json(info["attachments"]["inventory"])
    assert "files/sub/a.txt" in inventory["source_snapshot"]["removed"], \
        inventory["source_snapshot"]
    assert inventory["source_consistent"] is False
    assert info["state"] != db_backup.VERIFIED
