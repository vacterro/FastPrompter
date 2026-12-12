"""V5 Wave B -- a cached verdict must bind the identity it was earned for.

The independent audit reproduced a stale ``_blob_current`` verdict surviving a
same-size/same-mtime in-place rewrite, and showed that the expected digest and
size were absent from the cache key. These are disposable witnesses: every
case owns its files, and the destructive-authority cases never touch a real
installation.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from fastprompter.utils import backup_config, db_backup

TIGHT = dict(keep_five_min_hours=0.0001, keep_hourly_hours=0.0001,
             keep_daily_days=0.0001, keep_weekly_weeks=0.0001,
             keep_monthly_months=0.0001)


def make_db(path, profile_id=1):
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE temp_presets_v2 (category TEXT, slot "
                    "INTEGER, content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE archive_temp_presets_v2 (category TEXT, "
                    "slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("INSERT INTO temp_presets_v2 VALUES ('Code',0,'note')")
        con.execute("INSERT INTO settings VALUES ('profile_id',?)",
                    (str(profile_id),))
        con.commit()
    finally:
        con.close()


def publish_one(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    active = data / "local_data_v15.db"
    make_db(str(active))
    (data / "files").mkdir()
    (data / "files" / "a.txt").write_bytes(b"attachment body")
    root = tmp_path / "gen"
    info = db_backup.publish_set(
        str(active),
        cfg=backup_config.BackupConfig(include_attachments=True,
                                       include_audio=False),
        root=str(root))
    assert info["state"] == db_backup.VERIFIED, info
    return data, root, info


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def rewrite_same_stat(path, payload: bytes):
    stat = os.stat(path)
    with open(path, "wb") as handle:
        handle.write(payload)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))


# --- the audit reproductions ------------------------------------------------


def test_a_same_stat_in_place_rewrite_is_never_answered_from_cache(tmp_path):
    blob = tmp_path / "blob"
    blob.write_bytes(b"AAAA")
    expected = sha(b"AAAA")
    evidence = {}

    assert db_backup._blob_current(str(blob), expected, 4, evidence)

    stat = os.stat(blob)
    blob.write_bytes(b"BBBB")
    os.utime(blob, ns=(stat.st_atime_ns, stat.st_mtime_ns))

    assert not db_backup._blob_current(str(blob), expected, 4, evidence)


def test_a_different_expected_digest_is_not_answered_from_cache(tmp_path):
    blob = tmp_path / "blob"
    blob.write_bytes(b"AAAA")
    evidence = {}
    assert db_backup._blob_current(str(blob), sha(b"AAAA"), 4, evidence)
    assert not db_backup._blob_current(str(blob), sha(b"CCCC"), 4, evidence)


def test_a_different_expected_size_is_not_answered_from_cache(tmp_path):
    blob = tmp_path / "blob"
    blob.write_bytes(b"AAAA")
    evidence = {}
    assert db_backup._blob_current(str(blob), sha(b"AAAA"), 4, evidence)
    assert not db_backup._blob_current(str(blob), sha(b"AAAA"), 5, evidence)


def test_hardlink_aliasing_cannot_launder_a_rewrite(tmp_path):
    blob = tmp_path / "blob"
    blob.write_bytes(b"AAAA")
    alias = tmp_path / "alias"
    try:
        os.link(blob, alias)
    except OSError:
        import pytest
        pytest.skip("hardlinks are not available on this filesystem")
    expected = sha(b"AAAA")
    evidence = {}
    assert db_backup._blob_current(str(blob), expected, 4, evidence)
    with open(alias, "wb") as handle:
        handle.write(b"BBBB")
    assert not db_backup._blob_current(str(blob), expected, 4, evidence)


# --- cache identity ---------------------------------------------------------


def test_a_cached_verdict_never_claims_to_be_current(tmp_path):
    data, root, info = publish_one(tmp_path)
    gens = [name for name in os.listdir(root)
            if db_backup.GEN_RE.match(name)]
    assert gens
    gen = os.path.join(root, gens[0])
    evidence = {}
    first = db_backup._generation_verdict(gen, evidence)
    assert first["state"] == db_backup.VERIFIED
    second = db_backup._generation_verdict(gen, evidence)
    assert second["verification_basis"] == "transaction-cache"
    assert second["evidence_reused"] is True


def test_a_cached_set_verdict_is_bound_to_manifest_content(tmp_path):
    data, root, info = publish_one(tmp_path)
    evidence = {}
    first = db_backup._set_verdict(root, info["set_id"], evidence)
    assert first["state"] == db_backup.VERIFIED
    manifest_path = root / f"db_set.{info['set_id']}.json"
    before = db_backup._set_evidence_key(
        str(root), info["set_id"], json.loads(manifest_path.read_text()))
    # A whitespace-only edit keeps the JSON valid but changes its content.
    manifest_path.write_text(manifest_path.read_text() + "\n")
    after = db_backup._set_evidence_key(
        str(root), info["set_id"], json.loads(manifest_path.read_text()))
    assert before != after


def test_a_cached_set_verdict_is_bound_to_inventory_content(tmp_path):
    data, root, info = publish_one(tmp_path)
    manifest = json.loads(
        (root / f"db_set.{info['set_id']}.json").read_text())
    inv_name = os.path.basename(str(manifest["attachments"]["inventory"]))
    inv_path = root / "attachments" / inv_name
    before = db_backup._set_evidence_key(str(root), info["set_id"], manifest)
    inv_path.write_text(inv_path.read_text() + "\n")
    after = db_backup._set_evidence_key(str(root), info["set_id"], manifest)
    assert before != after


# --- destructive authority --------------------------------------------------


def test_retention_refuses_a_same_stat_corrupt_anchor(tmp_path):
    data, root, info = publish_one(tmp_path)
    # Populate the transaction cache while the package is honest.
    cached = db_backup._set_verdict(root, info["set_id"], {})
    assert cached["state"] == db_backup.VERIFIED

    gens = [os.path.join(root, name) for name in os.listdir(root)
            if db_backup.GEN_RE.match(name)]
    assert gens
    body = bytearray(open(gens[0], "rb").read())
    body[0] = ord("X") if body[0] != ord("X") else ord("S")
    rewrite_same_stat(gens[0], bytes(body))

    cfg = backup_config.BackupConfig(**TIGHT,
                                     include_attachments=True,
                                     include_audio=False)
    result = db_backup.prune(str(root), cfg)

    assert result["pruned"] == []
    assert result["kept"]
    assert any("suspect" in reason or "failed" in reason
               for reason in result["refusals"]), result["refusals"]
    assert os.path.isfile(gens[0])


def test_a_current_good_package_still_verifies(tmp_path):
    data, root, info = publish_one(tmp_path)
    verdict = db_backup.verify_set(str(root), info["set_id"], deep=True)
    assert verdict["state"] == db_backup.VERIFIED, verdict["problems"]
    assert verdict["database_ready"] is True
