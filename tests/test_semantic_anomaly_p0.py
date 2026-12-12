"""P0 §7: semantic anomaly detection.

A structurally valid SQLite database can carry destroyed notes — the November
incident proved it. `quick_check` was clean while the Code project had lost 49
notes, because the damage was a whole-list REPLACEMENT: the damaged slots
became empty rows, which is an UPDATE, not a DELETE. A key-based delta cannot
see that.

These controls cover the detector, the cheap protective action, and the exact
failure pattern from the incident.
"""

from __future__ import annotations

import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

import fastprompter.core.state as state_mod
from fastprompter.core.state import CURRENT_SCHEMA_VERSION
from fastprompter.utils import backup_config, db_backup

# --- the decision ---------------------------------------------------------


def test_a_whole_list_wipe_is_suspicious():
    verdict = db_backup.assess_mass_change(removed=6, remaining=0)
    assert verdict["suspicious"] is True
    assert verdict["share"] == 1.0


def test_the_incident_shape_is_suspicious():
    """31 notes became 11: 20 gone, 11 left."""
    verdict = db_backup.assess_mass_change(removed=20, remaining=11)
    assert verdict["suspicious"] is True
    assert 0.5 <= verdict["share"] < 1.0


def test_a_single_note_deletion_is_not_suspicious():
    assert db_backup.assess_mass_change(1, 30)["suspicious"] is False


def test_a_small_bulk_cleanup_is_not_suspicious():
    """Three empties out of thirty is normal editing, not corruption."""
    assert db_backup.assess_mass_change(3, 27)["suspicious"] is False


def test_many_removals_are_not_suspicious_when_the_store_is_large():
    """Six of two hundred is not a structural collapse."""
    assert db_backup.assess_mass_change(6, 194)["suspicious"] is False


def test_thresholds_are_reported_so_a_verdict_can_be_audited():
    verdict = db_backup.assess_mass_change(6, 0)
    assert verdict["thresholds"]["min_count"] == db_backup.MASS_CLEAR_MIN_COUNT
    assert verdict["thresholds"]["fraction"] == db_backup.MASS_CLEAR_FRACTION


# --- the second signal: replacement without a count drop -------------------


def test_mass_replacement_is_detected_even_when_the_count_is_unchanged():
    """The incident's fingerprint: survivors were overwritten with one text."""
    old = {("Code", i): f"distinct note {i}" for i in range(10)}
    new = {("Code", i): "IDENTICAL FIXTURE BODY" for i in range(10)}
    verdict = db_backup.assess_content_collapse(old, new)
    assert verdict["suspicious"] is True
    assert verdict["changed"] == 10
    assert verdict["distinct_new_contents"] == 1


def test_two_distinct_replacement_bodies_are_still_a_collapse():
    """The fixture wrote LONG and LONG2 — two shapes, not one."""
    old = {("Code", i): f"note {i}" for i in range(10)}
    new = {("Code", i): ("line 0 xxxx" if i % 2 else "other 0 yyyy")
           for i in range(10)}
    verdict = db_backup.assess_content_collapse(old, new)
    assert verdict["suspicious"] is True
    assert verdict["distinct_new_contents"] == 2


def test_distinct_rewrites_are_not_a_collapse():
    old = {("Code", i): f"draft {i}" for i in range(10)}
    new = {("Code", i): f"finished {i} with different words" for i in range(10)}
    verdict = db_backup.assess_content_collapse(old, new)
    assert verdict["suspicious"] is False, (
        "rewriting ten notes with ten distinct texts is editing, not a wipe")


def test_a_few_slots_replaced_is_not_a_collapse():
    old = {("Code", i): f"note {i}" for i in range(10)}
    new = dict(old)
    new[("Code", 0)] = "same"
    new[("Code", 1)] = "same"
    verdict = db_backup.assess_content_collapse(old, new)
    assert verdict["suspicious"] is False


# --- the protective action ------------------------------------------------


def make_db(path: str, notes: list[str]) -> None:
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE temp_presets_v2 (category TEXT, slot INTEGER,"
                    " content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE archive_temp_presets_v2 (category TEXT,"
                    " slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
        for slot, text in enumerate(notes):
            con.execute("INSERT INTO temp_presets_v2 VALUES ('Code',?,?)",
                        (slot, text))
        con.commit()
    finally:
        con.close()


def test_protecting_the_newest_generation_is_idempotent(tmp_path):
    live = str(tmp_path / "local_data_v15.db")
    make_db(live, ["a", "b"])
    root = str(tmp_path / "gen")
    db_backup.publish(live, root=root)

    first = db_backup.protect_newest_generation(root)
    assert first and first["protected"] is True
    gens = db_backup.list_generations(root)
    assert gens[0]["protected"] is True

    second = db_backup.protect_newest_generation(root)
    assert second and second["protected"] is True
    assert len(db_backup.list_generations(root)) == 1


def test_protecting_does_nothing_when_no_generation_exists(tmp_path):
    assert db_backup.protect_newest_generation(str(tmp_path)) is None


def test_a_protected_by_anomaly_generation_survives_pruning(tmp_path):
    live = str(tmp_path / "local_data_v15.db")
    make_db(live, ["a"])
    root = str(tmp_path / "gen")
    old = db_backup.publish(live, root=root)
    db_backup.protect_newest_generation(root)
    newer = db_backup.publish(live, root=root)
    assert newer["id"] != old["id"]

    tight = backup_config.BackupConfig(keep_daily_days=0.0001,
                                      keep_monthly_months=0.0001)
    newest_ts = db_backup._generation_ts(db_backup.list_generations(root)[0])
    result = db_backup.prune(root, tight, now=newest_ts + 400 * 86400)
    assert os.path.isfile(old["path"]), (
        "an anomaly-protected generation must never be pruned")
    assert old["id"] not in result["pruned"]


# --- the exact incident pattern, end to end -------------------------------


@pytest.fixture
def state(tmp_path, monkeypatch):
    db_path = str(tmp_path / "state.db")
    monkeypatch.setattr(state_mod, "get_db_path", lambda profile_id=1: db_path)
    monkeypatch.setattr(
        "fastprompter.utils.portable_backup.run_portable_backup",
        lambda data, profile_id=1, **kw: None)
    ctx = state_mod.FastPrompterState(profile_id=1)
    yield ctx
    try:
        ctx.conn.close()
    except Exception:
        pass


def test_whole_list_replacement_is_detected_and_protected(state):
    """The November fixture, replayed against the detection layer."""
    code = "Code"
    notes = [f"very important note {i}" for i in range(12)] + [""] * 88
    state.data["temp_presets_all"][code] = list(notes)
    state.mark_dirty()
    assert state.save_data_to_db("", force=True) is not False

    # a backup generation exists from before the damage
    root = db_backup.root_for(backup_config.load())
    db_backup.publish(state.db_path, root=root, reason="scheduled")
    assert db_backup.list_generations(root)

    # THE INCIDENT: replace the whole list with a couple of entries
    state.data["temp_presets_all"][code] = (
        ["synthetic A", "synthetic B"] + [""] * 98)
    state.mark_dirty()
    assert state.save_data_to_db("", force=True) is not False, (
        "detection must not veto the save")

    anomaly = getattr(state, "_last_semantic_anomaly", None)
    assert anomaly, "the mass wipe was not detected"
    report = anomaly["reports"][0]
    assert report["plane"] == "normal silos"
    # 12 notes existed, 2 remain: ten notes vanished (the two survivors kept
    # their slots but were replaced, so they are not counted as removals)
    assert report["removed"] == 10
    assert report["remaining"] == 2
    assert report["suspicious"] is True

    protected = anomaly["protected"]
    assert protected and protected["protected"] is True
    gens = db_backup.list_generations(root)
    assert any(g["protected"] for g in gens), (
        "the pre-change generation must be protected so it cannot be pruned")


def test_ordinary_editing_raises_no_anomaly(state):
    code = "Code"
    state.data["temp_presets_all"][code] = [f"note {i}" for i in range(10)] \
        + [""] * 90
    state.mark_dirty()
    state.save_data_to_db("", force=True)

    state.data["temp_presets_all"][code][0] = "note 0 edited"
    state.data["temp_presets_all"][code][1] = ""
    state.mark_dirty()
    state.save_data_to_db("", force=True)

    assert getattr(state, "_last_semantic_anomaly", None) is None, (
        "a one-note edit and a one-note clear must not be treated as "
        "corruption")


def test_the_schema_is_untouched_by_detection(state):
    """Detection must not change what is stored, only what is protected."""
    assert state.conn.execute("PRAGMA user_version").fetchone()[0] == \
        CURRENT_SCHEMA_VERSION
    code = "Code"
    state.data["temp_presets_all"][code] = ["keep me"] + [""] * 99
    state.mark_dirty()
    state.save_data_to_db("", force=True)
    row = state.conn.execute(
        "SELECT content FROM temp_presets_v2 WHERE category=? AND slot=0",
        (code,)).fetchone()
    assert row[0] == "keep me"
