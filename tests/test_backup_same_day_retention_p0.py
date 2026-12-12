"""P0: same-day corruption must be recoverable from the Markdown export.

The incident exposed this defect concretely: the only surviving automated copy
of a damaged store was a ``.bak`` that already carried the damage. The export
worker published one canonical ``YYYY-MM-DD`` directory and deleted the
generation it superseded, so a store corrupted at 13:41 had no backup older
than 13:41 — the next five-minute export destroyed the last good copy.

Controls here:
  * a publish retains the superseded generation as a first-class ``.keep-``
    sibling that still validates as a complete generation;
  * the retained copies are bounded per day;
  * age-based retention retires them, and never while the canonical successor
    is missing (then it is the only copy);
  * generation recovery can promote a retained copy back to the canonical day.
"""

from __future__ import annotations

import json
import os
import sys
import time

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

import fastprompter.utils.portable_backup as pb


def make_generation(path, marker: str, ns: int | None = None) -> None:
    """A directory shaped like a finished snapshot build."""
    os.makedirs(path, exist_ok=True)
    with open(os.path.join(path, "note.md"), "w", encoding="utf-8") as f:
        f.write(f"# {marker}\n\n{marker}\n")
    with open(os.path.join(path, pb._COMPLETE_MARKER), "w", encoding="utf-8") as f:
        f.write(marker)
    meta = {
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "generation_ns": ns if ns is not None else time.time_ns(),
        "generation_id": marker,
        "complete": True,
        "silo_count": 1,
    }
    with open(os.path.join(path, "_meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f)


def read_note(path) -> str:
    with open(os.path.join(path, "note.md"), encoding="utf-8") as f:
        return f.read()


def test_publish_retains_the_superseded_generation(tmp_path):
    """RED before the fix: the rollback sibling was rmtree'd on success."""
    backup = tmp_path / "backup"
    backup.mkdir()
    day_dir = backup / "2026-11-30"
    tmp_dir = backup / "2026-11-30.partial-abc"

    make_generation(str(day_dir), "BEFORE", ns=1_000_000_000)
    make_generation(str(tmp_dir), "AFTER", ns=2_000_000_000)

    pb._publish_snapshot(str(tmp_dir), str(day_dir))

    assert "AFTER" in read_note(str(day_dir)), "the new generation is canonical"
    keeps = sorted(backup.glob("2026-11-30.keep-*"))
    assert len(keeps) == 1, "exactly one superseded generation is retained"
    assert "BEFORE" in read_note(str(keeps[0])), (
        "the retained copy is the pre-corruption generation, which is the "
        "whole point of retention")
    # and it is a usable recovery candidate, not a leftover
    assert pb._is_valid_complete_generation(str(keeps[0]))
    assert pb._backup_sibling_kind(keeps[0].name, "2026-11-30") == "keep"


def test_retained_generations_are_bounded_per_day(tmp_path):
    backup = tmp_path / "backup"
    backup.mkdir()
    day_dir = backup / "2026-11-30"

    for i in range(pb._RETAINED_PER_DAY + 4):
        tmp_dir = backup / f"2026-11-30.partial-{i}"
        make_generation(str(tmp_dir), f"GEN{i}", ns=(i + 1) * 1_000_000_000)
        pb._publish_snapshot(str(tmp_dir), str(day_dir))

    keeps = sorted(backup.glob("2026-11-30.keep-*"))
    assert len(keeps) <= pb._RETAINED_PER_DAY, (
        f"retention must bound disk growth, got {len(keeps)}")
    assert keeps, "the newest superseded generations are kept"


def test_age_retention_retires_retained_generations(tmp_path):
    backup = tmp_path / "backup"
    backup.mkdir()
    day_dir = backup / "2020-01-01"          # far older than max_days
    make_generation(str(day_dir), "CANONICAL")
    keep = backup / "2020-01-01.keep-deadbeef"
    make_generation(str(keep), "RETAINED")

    pb._cleanup_old_backups(str(backup), max_days=7)

    assert not day_dir.exists(), "an old canonical day follows age retention"
    assert not keep.exists(), "an old retained copy is retired with the age"


def test_retained_copy_survives_while_canonical_is_missing(tmp_path):
    """If the canonical day is gone, the retained copy is the only backup."""
    backup = tmp_path / "backup"
    backup.mkdir()
    keep = backup / "2020-01-01.keep-deadbeef"
    make_generation(str(keep), "ONLY-COPY")

    pb._cleanup_old_backups(str(backup), max_days=7)

    assert keep.exists(), "the only remaining valid generation is never pruned"


def test_retained_generation_can_be_promoted_back(tmp_path):
    """Recovery must be able to restore the canonical day from a retained copy."""
    backup = tmp_path / "backup"
    backup.mkdir()
    keep = backup / "2026-11-30.keep-abc123"
    make_generation(str(keep), "RECOVER-ME", ns=5_000_000_000)

    pb._recover_canonical_day(str(backup), str(backup / "2026-11-30"),
                              "2026-11-30")

    restored = backup / "2026-11-30"
    assert restored.is_dir(), "the retained generation was promoted"
    assert "RECOVER-ME" in read_note(str(restored))
