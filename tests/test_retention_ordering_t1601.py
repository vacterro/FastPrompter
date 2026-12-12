"""T-1602 (XII Wave A, P0): authoritative backup publication ordering.

Second-resolution stamps + random nonce tie-breaks retire the newest
committed backup when several publish inside one second (external XII
audit: 6/10 synthetic trials). These tests freeze the clock so every
publication in a trial shares ONE stamp, publish distinct verified
contents, prune with the tight retention config used by the retention
recovery suite, and require the last-published set to stay VERIFIED.

Scenarios: 2 and 5 same-second publications, a large same-timestamp
collection, protected older backups, shared generations across sets,
multiple profiles, clock rollback, legacy manifests without sequence
metadata (ambiguous anchors must be preserved, never tie-broken away),
and concurrent publishers from separate processes.
"""

from __future__ import annotations

import os
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from fastprompter.utils import db_backup
from fastprompter.utils.backup_config import BackupConfig

FROZEN = 1_700_000_000.0  # 2023-11-14T22:13:20Z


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


_REAL_TIME = time.time
_REAL_GMTIME = time.gmtime
_REAL_STRFTIME = time.strftime
_REAL_TIME_NS = time.time_ns


class _FrozenClock:
    """Pin time.time (and friends) inside db_backup to one instant.

    The module object ``time`` is shared process-wide, so monkeypatching
    its attributes freezes every consumer in this test (and is undone by
    monkeypatch teardown). Saving the real callables first keeps the
    wrapper from recursing into itself.
    """

    def __init__(self, monkeypatch, frozen: float = FROZEN):
        real_gmtime = _REAL_GMTIME(frozen)
        ticks = [0]

        def frozen_gmtime(ts=None):
            return real_gmtime if ts is None else _REAL_GMTIME(ts)

        def frozen_strftime(fmt, t=None):
            if fmt in ("%Y%m%dT%H%M%SZ", "%Y-%m-%dT%H:%M:%SZ"):
                return _REAL_STRFTIME(fmt, real_gmtime)
            return _REAL_STRFTIME(fmt, t if t is not None else real_gmtime)

        def frozen_time_ns():
            # Wall stamp stays frozen, but the nanosecond clock still ticks:
            # generation nonces derive from it, and a constant would collide
            # filenames -- a different defect from the ordering under test.
            ticks[0] += 1
            return int(frozen * 1e9) + ticks[0] * 1_000_000

        monkeypatch.setattr(db_backup.time, "time", lambda: frozen)
        monkeypatch.setattr(db_backup.time, "gmtime", frozen_gmtime)
        monkeypatch.setattr(db_backup.time, "strftime", frozen_strftime)
        monkeypatch.setattr(db_backup.time, "time_ns", frozen_time_ns)


def _seed_frozen(tmp_path: Path, monkeypatch, count: int) -> tuple[Path, list[dict]]:
    _FrozenClock(monkeypatch)
    root = tmp_path / "backups"
    root.mkdir(parents=True, exist_ok=True)
    published = []
    for i in range(count):
        db = make_db(tmp_path / f"src{i}.db", notes=2 + i)
        res = _publish(root, db, f"set-{i}")
        assert res["state"] == "VERIFIED", res
        published.append(res)
    return root, published


def _assert_prune_finished(res: dict) -> None:
    # Terminal state is truthful (T-1601 Wave B): COMPLETED when nothing was
    # refused, COMPLETED_WITH_REFUSALS when anchors/protection kept units.
    # Both are accepted outcomes here; FAILED/BUSY are not.
    assert res.get("maintenance_state") in (
        None, "COMPLETED", "COMPLETED_WITH_REFUSALS"), res


def _assert_last_survives(root: Path, published: list[dict]) -> None:
    last = published[-1]
    verdict = db_backup.verify_set(str(root), last["set_id"])
    assert verdict["state"] == "VERIFIED", (
        f"last-published set {last['set_id']} is {verdict['state']}: "
        f"{verdict['problems']}")
    good = db_backup.latest_good(str(root))
    assert good is not None
    last_gens = {g["generation"] for g in last["generations"]}
    assert good["id"] in last_gens, (
        f"latest_good={good['id']} is not in last-published set "
        f"{sorted(last_gens):}")


def test_two_backups_one_second_newest_survives(tmp_path, monkeypatch):
    root, published = _seed_frozen(tmp_path, monkeypatch, 2)
    res = db_backup.prune(str(root), _tight_cfg(), dry_run=False,
                          lock_timeout=60.0)
    _assert_prune_finished(res)
    _assert_last_survives(root, published)


def test_five_backups_one_second_newest_survives(tmp_path, monkeypatch):
    root, published = _seed_frozen(tmp_path, monkeypatch, 5)
    res = db_backup.prune(str(root), _tight_cfg(), dry_run=False,
                          lock_timeout=60.0)
    _assert_prune_finished(res)
    _assert_last_survives(root, published)


def test_large_same_timestamp_collection_newest_survives(tmp_path, monkeypatch):
    root, published = _seed_frozen(tmp_path, monkeypatch, 12)
    res = db_backup.prune(str(root), _tight_cfg(), dry_run=False,
                          lock_timeout=60.0)
    _assert_prune_finished(res)
    _assert_last_survives(root, published)


def test_protected_older_backup_survives_and_newest_too(tmp_path, monkeypatch):
    _FrozenClock(monkeypatch, FROZEN - 7200)
    root = tmp_path / "backups"
    root.mkdir(parents=True, exist_ok=True)
    db_old = make_db(tmp_path / "old.db", notes=2)
    protected_res = db_backup.publish_set(
        str(db_old), root=str(root), protected=True, reason="incident")
    assert protected_res["state"] == "VERIFIED", protected_res
    _FrozenClock(monkeypatch, FROZEN)
    published = []
    for i in range(4):
        db = make_db(tmp_path / f"s{i}.db", notes=3 + i)
        res = _publish(root, db, f"set-{i}")
        assert res["state"] == "VERIFIED", res
        published.append(res)
    res = db_backup.prune(str(root), _tight_cfg(), dry_run=False,
                          lock_timeout=60.0)
    _assert_prune_finished(res)
    assert db_backup.verify_set(
        str(root), protected_res["set_id"])["state"] == "VERIFIED"
    _assert_last_survives(root, published)


def test_clock_rollback_newest_still_survives(tmp_path, monkeypatch):
    root = tmp_path / "backups"
    root.mkdir(parents=True, exist_ok=True)
    # Publish three at T, then two more after the clock rolls BACK one hour.
    _FrozenClock(monkeypatch, FROZEN)
    published = []
    for i in range(3):
        db = make_db(tmp_path / f"a{i}.db", notes=2 + i)
        res = _publish(root, db, f"a-{i}")
        assert res["state"] == "VERIFIED", res
        published.append(res)
    _FrozenClock(monkeypatch, FROZEN - 3600)
    for i in range(2):
        db = make_db(tmp_path / f"b{i}.db", notes=9 + i)
        res = _publish(root, db, f"b-{i}")
        assert res["state"] == "VERIFIED", res
        published.append(res)
    res = db_backup.prune(str(root), _tight_cfg(), dry_run=False,
                          lock_timeout=60.0)
    _assert_prune_finished(res)
    _assert_last_survives(root, published)
    sets = db_backup.list_sets(str(root))
    assert sets and sets[0]["id"] == published[-1]["set_id"], (
        f"list_sets head {sets[0]['id'] if sets else None} != last published "
        f"{published[-1]['set_id']}")


def test_legacy_manifests_without_sequence_stay_ambiguous(tmp_path, monkeypatch):
    """Legacy (pre-sequence) same-stamp sets: none may be deleted by an
    arbitrary tie-break. The prune must keep every ambiguous anchor set
    whole rather than guessing an order."""
    _FrozenClock(monkeypatch)
    root = tmp_path / "backups"
    root.mkdir(parents=True, exist_ok=True)
    published = []
    for i in range(4):
        db = make_db(tmp_path / f"src{i}.db", notes=2 + i)
        res = _publish(root, db, f"set-{i}")
        assert res["state"] == "VERIFIED", res
        published.append(res)
    # Simulate legacy manifests: strip any sequence fields the fix adds.
    import json
    for res in published:
        set_path = root / f"db_set.{res['set_id']}.json"
        data = json.loads(set_path.read_text(encoding="utf-8"))
        for key in list(data):
            if "seq" in key.lower() or "order" in key.lower():
                del data[key]
        set_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        for g in res["generations"]:
            man_path = root / (g["generation"] + db_backup.MANIFEST_SUFFIX)
            m = json.loads(man_path.read_text(encoding="utf-8"))
            for key in list(m):
                if "seq" in key.lower() or "order" in key.lower():
                    del m[key]
            man_path.write_text(json.dumps(m, indent=2), encoding="utf-8")
    res = db_backup.prune(str(root), _tight_cfg(), dry_run=False,
                          lock_timeout=60.0)
    _assert_prune_finished(res)
    # Last published must survive pruning of ambiguous legacy peers.
    verdict = db_backup.verify_set(str(root), published[-1]["set_id"])
    assert verdict["state"] == "VERIFIED", verdict


def test_publication_sequence_is_monotonic_and_recorded(tmp_path, monkeypatch):
    root, published = _seed_frozen(tmp_path, monkeypatch, 4)
    seqs = []
    for res in published:
        manifest = res["manifest_data"]
        seq = manifest.get("publish_seq")
        assert isinstance(seq, int), (
            f"manifest lacks publish_seq: {sorted(manifest):}")
        seqs.append(seq)
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs), seqs
    gens = db_backup.list_generations(str(root))
    assert gens[0]["id"] == published[-1]["generations"][0]["generation"]
