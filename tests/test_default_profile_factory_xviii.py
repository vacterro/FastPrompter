"""XVIII Wave E: the shipped default profile is a factory profile, not a
serialized live profile.

The measured defect: an uncommitted edit of ``default_profile.py`` carried
eight enabled interval records for four schedules -- the operator's live
rules (``interval_d482b96b`` ...) baked beside the factory four under fresh
ids, so a fresh install would have been notified twice per hour.  It also
flipped 26 other keys (splitter sizes, dock widths, sync mode, gauges) to
live values, including keys the module docstring bans: window geometry.

These controls pin the factory contract on the COMMITTED defaults; the
live-profile edit stays preserved in evidence, never shipped.
"""

from __future__ import annotations

import copy
from collections import Counter

from fastprompter.core.default_profile import DEFAULT_PROFILE
from fastprompter.core.interval_presets import DAYPART_CHIME_RULES


def _schedule_key(rule):
    return (rule.get("minutes"), rule.get("align_mode"),
            rule.get("all_day"), rule.get("start_minute"),
            rule.get("end_minute"), rule.get("sound"))


def test_factory_intervals_have_no_semantic_duplicates():
    rules = [r for r in DEFAULT_PROFILE["interval_notifs"] if r.get("enabled")]
    assert len(rules) == 4
    keys = [_schedule_key(r) for r in rules]
    dupes = [k for k, c in Counter(keys).items() if c > 1]
    assert dupes == []


def test_factory_intervals_are_the_canonical_four():
    assert DEFAULT_PROFILE["interval_notifs"] == DAYPART_CHIME_RULES


def test_factory_geometry_keys_carry_factory_values():
    # default_profile.py's docstring bans user CONTENT (silos, timers, editor
    # text, geometry-as-state).  The committed factory does carry layout
    # DEFAULTS (splitter sizes, dock width) -- those are factory values, and
    # the XVIII defect was their live-profile replacements.  Pin the factory
    # values so a live serialization cannot silently re-freeze them.
    assert DEFAULT_PROFILE["splitter_sizes"] == [178, 1257]
    assert DEFAULT_PROFILE["splitter_sizes_right"] == [0, 768, 258]
    assert DEFAULT_PROFILE["saved_sidebar_size"] == "258"
    assert DEFAULT_PROFILE["sidebar_last_expanded_width"] == 258
    assert DEFAULT_PROFILE["files_dock_width"] == "180"
    names = [p.get("name") for p in DEFAULT_PROFILE["window_presets"]]
    assert names == ["Preset 4", "Preset 2", "Preset 3"]
    assert len(names) == len(set(names))


def test_repeated_default_merge_is_idempotent():
    merged = copy.deepcopy(DEFAULT_PROFILE)
    for _ in range(3):
        merged.update(copy.deepcopy(DEFAULT_PROFILE))
    assert merged["interval_notifs"] == DAYPART_CHIME_RULES
    assert len(merged["interval_notifs"]) == 4


def test_factory_sounds_are_shipped_names():
    shipped = {"file:menu1.wav", "file:newday.wav", "file:success_levelup.wav"}
    for rule in DAYPART_CHIME_RULES:
        assert rule["sound"] in shipped


def test_midnight_crossing_schedule_is_well_formed():
    night = [r for r in DAYPART_CHIME_RULES
             if r["start_minute"] > r["end_minute"]]
    assert len(night) == 1
    covering = 0
    for minute in (1320, 1400, 1439, 0, 200, 419):
        if minute >= night[0]["start_minute"] or minute <= night[0]["end_minute"]:
            covering += 1
    assert covering == 6
