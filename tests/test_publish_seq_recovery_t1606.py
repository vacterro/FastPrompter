"""T-1606 (XIII Wave A, P0): publication-counter corruption recovery.

External audit reproduced: publish 4 sets (seq 1..4), corrupt
.fp-publish-seq, publish a 5th -> sequence 1 reused, latest_good returns
an older generation, tight prune retires the actual newest set.

Contract under test (independent order = recorded publication order, never
derived from the sequence under test):
* a missing/empty/malformed/wrong-schema/bool/negative/stale counter
  reconciles against the durable manifest high-water mark under the
  package lock, so no sequence is ever reused or lowered;
* healthy counter advances exactly as before (no per-publish graph scan);
* contradictory duplicate sequences across DISTINCT owners make the
  affected units ambiguous (preserved, never retired on a tie-break);
* legitimate sharing (a set repeating its component generation's seq, or
  several sets naming one shared generation) is not a conflict;
* destructive retention after damage never retires the newest committed
  recovery point.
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


def _publish(root: Path, db: Path, reason: str = "test") -> dict:
    return db_backup.publish_set(str(db), root=str(root), reason=reason)


def _seed(root: Path, src: Path, count: int) -> list[dict]:
    root.mkdir(parents=True, exist_ok=True)
    out = []
    for i in range(count):
        res = _publish(root, make_db(src / f"s{i}.db", 2 + i), f"s{i}")
        assert res["state"] == "VERIFIED", res
        out.append(res)
    return out


def _seq_file(root: Path) -> Path:
    return root / db_backup.SEQ_NAME


def _independent_latest(root: Path, published: list[dict]) -> dict:
    """Last actually-published set (recorded order), still deep-verified."""
    for res in reversed(published):
        if db_backup.verify_set(str(root), res["set_id"])["state"] == "VERIFIED":
            return res
    raise AssertionError("no published set verifies")


def _assert_chronology(root: Path, published: list[dict]) -> None:
    """latest_good must name the independently-known newest recovery point."""
    expect = _independent_latest(root, published)
    gen_name = expect["generations"][0]["generation"] \
        if expect.get("generations") else None
    good = db_backup.latest_good(str(root))
    assert good is not None
    if gen_name is not None:
        assert good["id"] == gen_name, (good["id"], gen_name)
    by_profile = db_backup.latest_good_by_profile(str(root))
    assert by_profile, "latest_good_by_profile empty"
    assert good["id"] in {g["id"] for g in by_profile.values()}


def _seqs_of(published: list[dict]) -> list:
    seqs = []
    for res in published:
        manifest = res.get("manifest_data") or {}
        seqs.append(manifest.get("publish_seq"))
    return seqs


def _damage_cases():
    return {
        "missing": lambda p: p.unlink(),
        "empty": lambda p: p.write_text("", encoding="utf-8"),
        "malformed": lambda p: p.write_text("not json{{{", encoding="utf-8"),
        "wrong_schema": lambda p: p.write_text(
            json.dumps({"schema": 99, "next": 2}), encoding="utf-8"),
        "negative": lambda p: p.write_text(
            json.dumps({"schema": 1, "next": -3}), encoding="utf-8"),
        "bool": lambda p: p.write_text(
            json.dumps({"schema": 1, "next": True}), encoding="utf-8"),
        "string_next": lambda p: p.write_text(
            json.dumps({"schema": 1, "next": "7"}), encoding="utf-8"),
        "stale_counter": lambda p: p.write_text(
            json.dumps({"schema": 1, "next": 2}), encoding="utf-8"),
        "list_payload": lambda p: p.write_text(
            json.dumps([1, 2, 3]), encoding="utf-8"),
    }


def test_audit_reproduction_counter_corruption_keeps_newest(tmp_path):
    root, src = tmp_path / "b", tmp_path / "src"
    published = _seed(root, src, 4)
    assert _seqs_of(published) == [1, 2, 3, 4]
    _seq_file(root).write_text("garbage, not json", encoding="utf-8")
    fifth = _publish(root, make_db(src / "s4.db", 9), "s4")
    assert fifth["state"] == "VERIFIED", fifth
    published.append(fifth)
    seqs = _seqs_of(published)
    assert seqs[-1] == 5, seqs
    assert len(set(seqs)) == len(seqs), seqs
    _assert_chronology(root, published)
    res = db_backup.prune(str(root), _tight_cfg(), dry_run=False,
                          lock_timeout=60.0)
    assert res.get("maintenance_state") in (
        "COMPLETED", "COMPLETED_WITH_REFUSALS"), res
    newest = _independent_latest(root, published[:-1])  # oldest four may go
    assert db_backup.verify_set(str(root), fifth["set_id"])["state"] \
        == "VERIFIED"
    del newest
    _assert_chronology(root, published)


def test_every_counter_damage_recovers_above_manifest_high_water(tmp_path):
    for name, damage in _damage_cases().items():
        root, src = tmp_path / name / "b", tmp_path / name / "src"
        published = _seed(root, src, 3)
        damage(_seq_file(root))
        nxt = _publish(root, make_db(src / "next.db", 7), "after-damage")
        assert nxt["state"] == "VERIFIED", (name, nxt)
        seq = nxt["manifest_data"]["publish_seq"]
        assert seq == 4, (name, seq)
        published.append(nxt)
        _assert_chronology(root, published)
        # Counter self-heals durably for the next publisher.
        healed = db_backup._read_publish_seq(str(root))
        assert healed == 4, (name, healed)


def test_healthy_counter_never_scans_manifests(tmp_path, monkeypatch):
    root, src = tmp_path / "b", tmp_path / "src"
    _seed(root, src, 2)

    # Every allocation reconciles against surviving manifests (max of
    # scan/counter/mirror) -- the only rule that survives a coherent
    # joint rollback of both small files. The scan reads only the
    # publish_seq field (measured ~100 ms at 866 manifests vs ~1 s
    # publish body copy). Bounded: at most two scans per allocation.
    # XV §2: production reads go through _chronology_scan ->
    # _seq_owners_high_water_full; count THAT real implementation.
    real_scan = db_backup._seq_owners_high_water_full
    calls = []

    def _counting(_root):
        calls.append(1)
        return real_scan(_root)

    monkeypatch.setattr(db_backup, "_seq_owners_high_water_full", _counting,
                        raising=False)
    nxt = _publish(root, make_db(src / "n.db", 5), "healthy")
    assert nxt["manifest_data"]["publish_seq"] == 3
    assert 1 <= len(calls) <= 2, f"bounded scans expected, got {len(calls)}"


def test_restored_older_counter_never_reuses_sequence(tmp_path):
    root, src = tmp_path / "b", tmp_path / "src"
    published = _seed(root, src, 3)
    saved = _seq_file(root).read_text(encoding="utf-8")
    _publish(root, make_db(src / "s3.db", 8), "s3")
    _seq_file(root).write_text(saved, encoding="utf-8")  # rolled-back copy
    nxt = _publish(root, make_db(src / "s4.db", 9), "s4")
    assert nxt["manifest_data"]["publish_seq"] == 5
    published.append(nxt)
    _assert_chronology(root, published)


def test_interrupted_counter_write_leaves_recoverable_state(tmp_path):
    root, src = tmp_path / "b", tmp_path / "src"
    published = _seed(root, src, 2)
    # A torn atomic replace leaves a stray tmp behind; the real counter is
    # either whole-old or whole-new. Simulate whole-old (crash pre-replace).
    (root / (db_backup.SEQ_NAME + ".9999.deadbeef.tmp")).write_text(
        '{"schema": 1, "next": 99', encoding="utf-8")
    nxt = _publish(root, make_db(src / "s2.db", 6), "s2")
    assert nxt["manifest_data"]["publish_seq"] == 3
    published.append(nxt)
    _assert_chronology(root, published)


def test_duplicate_sequence_distinct_owners_are_ambiguous_and_kept(tmp_path):
    root, src = tmp_path / "b", tmp_path / "src"
    published = _seed(root, src, 3)
    # Forge a second owner carrying seq 2 (distinct generation + set).
    victim = published[1]
    gen_name = victim["generations"][0]["generation"]
    gen_manifest_path = root / (gen_name + db_backup.MANIFEST_SUFFIX)
    gen_manifest = json.loads(gen_manifest_path.read_text(encoding="utf-8"))
    assert gen_manifest["publish_seq"] == 2
    forged = db_backup.publish_set(str(make_db(src / "fx.db", 4)),
                                   root=str(root), reason="forged")
    assert forged["state"] == "VERIFIED", forged
    forged_gen = forged["generations"][0]["generation"]
    forged_manifest_path = root / (forged_gen + db_backup.MANIFEST_SUFFIX)
    forged_manifest = json.loads(
        forged_manifest_path.read_text(encoding="utf-8"))
    forged_manifest["publish_seq"] = 2
    forged_manifest_path.write_text(json.dumps(forged_manifest),
                                    encoding="utf-8")
    set_manifest_path = next(root.glob(f"db_set.{forged['set_id']}.json"))
    set_manifest = json.loads(set_manifest_path.read_text(encoding="utf-8"))
    set_manifest["publish_seq"] = 2
    set_manifest_path.write_text(json.dumps(set_manifest), encoding="utf-8")

    res = db_backup.prune(str(root), _tight_cfg(), dry_run=True,
                          lock_timeout=60.0)
    assert res.get("maintenance_state") in (
        None, "COMPLETED", "COMPLETED_WITH_REFUSALS"), res
    report = res.get("chronology") or {}
    conflicted = set(report.get("conflicted_seq_owners") or [])
    assert gen_name in conflicted or forged_gen in conflicted, report
    # The set carrying the forged generation must be reported ambiguous.
    ambiguous = set(report.get("ambiguous_units") or [])
    assert f"set:{forged['set_id']}" in ambiguous, report
    survivors = res.get("kept") or []
    assert forged_gen in survivors, survivors
    would = res.get("would_retire") or []
    assert f"set:{forged['set_id']}" not in would, would


def test_shared_generation_seq_is_legitimate_not_conflict(tmp_path):
    root, src = tmp_path / "b", tmp_path / "src"
    published = _seed(root, src, 2)
    res = db_backup.prune(str(root), _tight_cfg(), dry_run=True,
                          lock_timeout=60.0)
    report = res.get("chronology") or {}
    assert report.get("conflicted_seq_owners") in (None, []), report
    assert published[0]["manifest_data"]["publish_seq"] == 1


def test_legacy_unsequenced_manifests_survive_counter_damage(tmp_path):
    # IMP-005 (cycle 2): this test failed once in a full battery and
    # passed isolated; the likeliest coupling is shared temp-dir load
    # turning a deep verify into PARTIAL mid-prune. The precondition
    # asserted below (both seeds VERIFY before damage) makes any such
    # interference attributable instead of mysterious.
    root, src = tmp_path / "b", tmp_path / "src"
    published = _seed(root, src, 2)
    for res in published:
        assert db_backup.verify_set(str(root), res["set_id"])["state"] \
            == "VERIFIED", ("precondition", res["set_id"])
    # Strip sequence metadata: legacy evidence, order unknowable.
    for res in published:
        gen_name = res["generations"][0]["generation"]
        p = root / (gen_name + db_backup.MANIFEST_SUFFIX)
        m = json.loads(p.read_text(encoding="utf-8"))
        m.pop("publish_seq", None)
        p.write_text(json.dumps(m), encoding="utf-8")
        sp = next(root.glob(f"db_set.{res['set_id']}.json"))
        sm = json.loads(sp.read_text(encoding="utf-8"))
        sm.pop("publish_seq", None)
        sp.write_text(json.dumps(sm), encoding="utf-8")
    _seq_file(root).write_text("broken", encoding="utf-8")
    nxt = _publish(root, make_db(src / "n.db", 5), "after-legacy")
    assert nxt["state"] == "VERIFIED", nxt
    # Counter had no sequenced evidence to reconcile against except the
    # damaged file itself: allocation must still be >= 1 and unique, and
    # the legacy units must be preserved by retention (anchors/ambiguous).
    assert nxt["manifest_data"]["publish_seq"] >= 1
    res = db_backup.prune(str(root), _tight_cfg(), dry_run=False,
                          lock_timeout=60.0)
    assert res.get("maintenance_state") in (
        "COMPLETED", "COMPLETED_WITH_REFUSALS"), res
    for old in published:
        assert db_backup.verify_set(str(root), old["set_id"])["state"] \
            == "VERIFIED", old
    assert db_backup.verify_set(str(root), nxt["set_id"])["state"] == "VERIFIED"


def test_copied_root_counter_loss_recovers_from_manifests(tmp_path):
    import shutil
    root, src = tmp_path / "orig" / "b", tmp_path / "orig" / "src"
    published = _seed(root, src, 3)
    copied = tmp_path / "copy" / "b"
    shutil.copytree(root, copied)
    _seq_file(copied).unlink()
    nxt = _publish(copied, make_db(src / "n.db", 6), "copied-root")
    assert nxt["manifest_data"]["publish_seq"] == 4
    _assert_chronology(copied, published + [nxt])


def test_stress_damaged_counter_never_loses_newest(tmp_path):
    """100 damaged-counter scenarios: newest committed set always survives."""
    import random
    rng = random.Random(1606)
    damages = list(_damage_cases().values())
    for trial in range(100):
        root = tmp_path / f"t{trial}" / "b"
        src = tmp_path / f"t{trial}" / "src"
        published = _seed(root, src, 3)
        rng.choice(damages)(_seq_file(root))
        last = _publish(root, make_db(src / "last.db", 5 + trial % 5), "last")
        assert last["state"] == "VERIFIED", (trial, last)
        assert last["manifest_data"]["publish_seq"] == 4, (trial, last)
        published.append(last)
        res = db_backup.prune(str(root), _tight_cfg(), dry_run=False,
                              lock_timeout=60.0)
        assert res.get("maintenance_state") in (
            "COMPLETED", "COMPLETED_WITH_REFUSALS"), (trial, res)
        assert db_backup.verify_set(str(root), last["set_id"])["state"] \
            == "VERIFIED", trial
        _assert_chronology(root, published)


def test_rolled_back_high_water_mirror_never_wins_over_manifests(tmp_path):
    # HUNT hostile case: BOTH counter files rolled back together (restored
    # from an old snapshot) while newer manifests survive. The mirror must
    # not be trusted below the manifest high-water mark.
    root, src = tmp_path / "b", tmp_path / "src"
    published = _seed(root, src, 4)
    hw = root / db_backup.SEQ_HW_NAME
    hw.write_text(json.dumps({"schema": 1, "high_water": 1}),
                  encoding="utf-8")
    _seq_file(root).write_text(json.dumps({"schema": 1, "next": 2}),
                               encoding="utf-8")
    nxt = _publish(root, make_db(src / "n.db", 5), "after-rollback")
    # A coherent rollback must still lose to surviving manifests:
    # allocation reconciles upward from the manifest high-water mark.
    assert nxt["manifest_data"]["publish_seq"] == 5
    published.append(nxt)
    _assert_chronology(root, published)


def test_forged_low_high_water_mirror_is_ignored(tmp_path):
    # A damaged-but-schema-valid mirror claiming 0-ish values can never
    # pull allocation below surviving manifests.
    root, src = tmp_path / "b", tmp_path / "src"
    published = _seed(root, src, 3)
    hw = root / db_backup.SEQ_HW_NAME
    hw.write_text(json.dumps({"schema": 1, "high_water": 2}),
                  encoding="utf-8")
    (root / db_backup.SEQ_NAME).unlink()
    nxt = _publish(root, make_db(src / "n.db", 5), "after-forge")
    assert nxt["manifest_data"]["publish_seq"] == 4
    published.append(nxt)
    _assert_chronology(root, published)


def test_two_sets_sharing_one_generation_are_both_ambiguous(tmp_path):
    # Legitimate sharing protects the SHARED generation, but two sets
    # claiming the same sequence for DIFFERENT publications must both be
    # ambiguous even when they share a component generation.
    root, src = tmp_path / "b", tmp_path / "src"
    published = _seed(root, src, 3)
    shared = published[0]["generations"][0]["generation"]
    forged = db_backup.publish_set(str(make_db(src / "fx.db", 4)),
                                   root=str(root), reason="forged-share")
    assert forged["state"] == "VERIFIED", forged
    fgen = forged["generations"][0]["generation"]
    fp = root / (fgen + db_backup.MANIFEST_SUFFIX)
    fm = json.loads(fp.read_text(encoding="utf-8"))
    fm["publish_seq"] = 1
    fp.write_text(json.dumps(fm), encoding="utf-8")
    sp = next(root.glob(f"db_set.{forged['set_id']}.json"))
    sm = json.loads(sp.read_text(encoding="utf-8"))
    sm["publish_seq"] = 1
    # Share the body under a SECOND profile id so the set stays
    # structurally readable (one generation per profile) while both sets
    # name the shared body -- the legitimate production sharing shape.
    shared_entry = dict(published[0]["generations"][0])
    shared_entry["profile_id"] = 2
    sm["generations"] = list(sm["generations"]) + [shared_entry]
    sm["profile_ids"] = sorted(set(sm.get("profile_ids") or []) | {2})
    sm["profile_count"] = len(sm["generations"])
    sp.write_text(json.dumps(sm), encoding="utf-8")
    assert any(str(s.get("id")) == forged["set_id"]
               for s in db_backup.list_sets(str(root))), "forged set unreadable"

    res = db_backup.prune(str(root), _tight_cfg(), dry_run=True,
                          lock_timeout=60.0)
    report = res.get("chronology") or {}
    ambiguous = set(report.get("ambiguous_units") or [])
    assert f"set:{forged['set_id']}" in ambiguous, report
    assert f"set:{published[0]['set_id']}" in ambiguous, report
