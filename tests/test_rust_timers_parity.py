"""Timers native parity (Python canon vs Rust stage, T-1583).

Exact heal/temperature/calendar results in python/shadow/rust/strict_rust
modes. The ``Timer`` class, load/save and advance/collect paths stay
Python by design; what is proven here is the pure scheduling slice
feeding them. Lone-surrogate text is classified unsupported, never
counted as native coverage.
"""

from __future__ import annotations

import datetime
import math

import pytest

from fastprompter.core import native_backend
from fastprompter.core import timers as T

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")


def _mode(name):
    native_backend.set_mode(name)


@pytest.fixture(autouse=True)
def _restore_mode():
    yield
    native_backend.set_mode("python")
    native_backend.reset_diagnostics()


HEAL_INT_CASES = [
    "12", " 12 ", "+12", "-3", "1_000", "0x10", "12.9", "", "inf", "NaN",
    "1_0_0", "_12", "12_", "  ",
    12.9, -12.9, 0, 1, 1439, 2000, -5, 1e30, float("inf"), float("-inf"),
    float("nan"), True, False, None, [1], {"a": 1},
]

HEAL_BOOL_CASES = [
    True, False, "True", " false ", "1", "0", "yes", "", "TRUE", "FaLsE",
    1, 0, 2, -1, 1.0, 0.0, 0.5, 2.0, float("nan"), float("inf"), None, [1],
]

HEAL_VOLUME_CASES = [
    "5", " 3 ", "10", "11", "0", "0.5", "5.0", "abc", "  ", "+5", "-1",
    "1_0", 5, 0, 10, 11, -1, 100, 0.5, 3.0, 10.0, 10.5, 1.5, -0.5, 0.999,
    True, False, None, float("inf"), float("-inf"), float("nan"), [1],
]

TEMP_CASES = [
    90000, 86400, 43200, 21600, 10800, 7200, 3600, 1800, 900, 60, 1, 0, -5,
    86399.5, 21599.9, 1799.5, float("inf"),
]


def _same(a, b):
    if isinstance(a, float) and isinstance(b, float) and math.isnan(a) \
            and math.isnan(b):
        return True
    return a == b


@requires_native
@pytest.mark.parametrize("raw", [pytest.param(v, id=f"int{i}")
                                   for i, v in enumerate(HEAL_INT_CASES)])
@pytest.mark.parametrize("lo,hi,default", [(0, 1439, 7), (1, 525600, 300)])
def test_heal_int_shadow_and_strict_match_python(raw, lo, hi, default):
    _mode("python")
    expected = T._heal_int(raw, lo, hi, default)
    _mode("shadow")
    assert _same(T._heal_int(raw, lo, hi, default), expected)
    _mode("strict_rust")
    assert _same(T._heal_int(raw, lo, hi, default), expected)


@requires_native
@pytest.mark.parametrize("raw", [12, -5, 2000])
def test_heal_int_unbounded_shadow_and_strict_match_python(raw):
    # hi=None keeps the canon's arbitrary precision; the binding
    # carries i64, which covers every value a persisted field can hold
    # after clamping elsewhere. Out-of-i64 values stay Python-side.
    _mode("python")
    expected = T._py_heal_int(raw, 0, None, 7)
    _mode("shadow")
    assert T._heal_int(raw, 0, None, 7) == expected
    _mode("strict_rust")
    assert T._heal_int(raw, 0, None, 7) == expected


@requires_native
@pytest.mark.parametrize("raw", [pytest.param(v, id=f"bool{i}")
                                   for i, v in enumerate(HEAL_BOOL_CASES)])
@pytest.mark.parametrize("default", [True, False])
def test_heal_bool_shadow_and_strict_match_python(raw, default):
    _mode("python")
    expected = T._py_heal_bool(raw, default)
    _mode("shadow")
    assert T._heal_bool(raw, default) == expected
    _mode("strict_rust")
    assert T._heal_bool(raw, default) == expected


@requires_native
@pytest.mark.parametrize("raw", [pytest.param(v, id=f"vol{i}")
                                   for i, v in enumerate(HEAL_VOLUME_CASES)])
def test_heal_volume_shadow_and_strict_match_python(raw):
    _mode("python")
    expected = T._py_heal_volume(raw)
    _mode("shadow")
    assert _same(T._heal_volume(raw), expected)
    _mode("strict_rust")
    assert _same(T._heal_volume(raw), expected)


@requires_native
@pytest.mark.parametrize("rem", TEMP_CASES)
def test_temperature_color_shadow_and_strict_match_python(rem):
    _mode("python")
    expected = T._py_temperature_color(rem)
    _mode("shadow")
    assert T.temperature_color(rem) == expected
    _mode("strict_rust")
    assert T.temperature_color(rem) == expected


SOUND_RULE_CASES = [
    None,
    "notalist",
    [],
    [{"sound": "a.wav"}],
    [{"sound": "a.wav", "enabled": "False", "all_day": 0,
      "start_minute": 60, "end_minute": 120, "volume": "5"}],
    [{"sound": ""}, {"sound": 5}, "junk", {"nouser": 1},
     {"sound": "b.wav", "volume": None}],
    [{"sound": f"s{i}.wav", "start_minute": "inf", "end_minute": float("nan")}
     for i in range(15)],
    [{"sound": "a.wav", "volume": float("inf")},
     {"sound": "b.wav", "volume": float("nan")}],
    [{"sound": "a.wav", "volume": True}],
]


@requires_native
@pytest.mark.parametrize("raw", [pytest.param(v, id=f"rules{i}")
                                   for i, v in enumerate(SOUND_RULE_CASES)])
def test_heal_sound_rules_shadow_and_strict_match_python(raw):
    _mode("python")
    expected = T._py_heal_sound_rules(raw)
    _mode("shadow")
    assert T._heal_sound_rules(raw) == expected
    _mode("strict_rust")
    assert T._heal_sound_rules(raw) == expected


def _sample_timers():
    base = datetime.datetime(2026, 1, 31, 9, 30)
    return [
        T.Timer("once", base, repeat=T.REPEAT_NONE),
        T.Timer("daily", base, repeat=T.REPEAT_DAILY),
        T.Timer("weekly", base, repeat=T.REPEAT_WEEKLY),
        T.Timer("monthly31", base, repeat=T.REPEAT_MONTHLY),
        T.Timer("yearly29", datetime.datetime(2024, 2, 29, 8, 0),
                repeat=T.REPEAT_YEARLY),
        T.Timer("interval", base, repeat=T.REPEAT_INTERVAL),
    ]


DATES = [
    datetime.date(2026, 1, 30), datetime.date(2026, 1, 31),
    datetime.date(2026, 2, 7), datetime.date(2026, 2, 28),
    datetime.date(2026, 3, 31), datetime.date(2025, 2, 28),
    datetime.date(2028, 2, 29), datetime.date(2030, 12, 31),
]


@requires_native
def test_alarm_batch_matches_individual_countdown_and_color():
    from fastprompter.core.duration import format_remaining

    _mode("python")
    now = datetime.datetime(2027, 1, 1)
    seconds = [-1, 0, 0.999, 1, 59.999, 60, 3599.999, 3600, 86399.999, 86400, 90000]
    timers = [T.Timer(str(s), now + datetime.timedelta(seconds=s)) for s in seconds]
    timers.insert(2, T.Timer("paused", now, enabled=False))
    timers.insert(4, T.Timer("static", now, color_mode=T.COLOR_STATIC, color="#123456"))
    expected = []
    for timer in timers:
        remaining = timer.remaining(now)
        if not timer.enabled:
            expected.append(("пауза", None))
        else:
            expected.append(("готово" if remaining <= 0 else format_remaining(remaining),
                             timer.display_color(now)))
    for mode in ("python", "shadow", "rust", "strict_rust"):
        _mode(mode)
        native_backend.reset_diagnostics()
        assert T.alarm_display(timers, now, "пауза", "готово") == expected
        if mode == "strict_rust":
            assert native_backend.receipts()["timers.alarm_display"]["native"] == 1


@requires_native
def test_native_calendar_rows_follow_mutations():
    _mode("strict_rust")
    event = T.Timer("changing", datetime.datetime(2027, 3, 10), repeat="weekly")
    selected = datetime.date(2027, 3, 17)
    assert T.timers_on_date([event], selected) == [event]
    assert T.month_markers([event], 2027, 3)[17] is True
    event.enabled = False
    assert T.month_markers([event], 2027, 3)[17] is False
    event.repeat_anchor = "2027-03-11"
    assert not T.timers_on_date([event], selected)
    event.repeat_anchor = "invalid"
    assert T.timers_on_date([event], selected) == [event]
    event.repeat = "once"
    assert not T.timers_on_date([event], selected)
    event.target = event.target.replace(day=17)
    assert T.timers_on_date([event], selected) == [event]


@requires_native
@pytest.mark.parametrize("date", DATES)
def test_day_batch_preserves_identity_and_order(date):
    _mode("python")
    timers = _sample_timers()
    paused = T.Timer("paused", datetime.datetime.combine(date, datetime.time()),
                     id=timers[1].id, enabled=False)
    timers.extend([paused, timers[1]])
    expected = [t for t in timers if T._py_occurs_on_date(t, date)]
    for mode in ("python", "shadow", "rust", "strict_rust"):
        _mode(mode)
        native_backend.reset_diagnostics()
        assert T.timers_on_date(iter(timers), date) == expected
        if mode == "strict_rust":
            assert native_backend.receipts()["timers.day_indices"]["native"] == 1


@requires_native
@pytest.mark.parametrize("date", DATES)
def test_occurs_on_date_shadow_and_strict_match_python(date):
    for timer in _sample_timers():
        _mode("python")
        expected = T._py_occurs_on_date(timer, date)
        _mode("shadow")
        assert T.occurs_on_date(timer, date) == expected
        _mode("strict_rust")
        assert T.occurs_on_date(timer, date) == expected


@requires_native
@pytest.mark.parametrize("year,month", [(2026, 2), (2026, 1), (2024, 2),
                                         (2026, 13), (2026, 0)])
def test_occurrences_in_month_shadow_and_strict_match_python(year, month):
    for timer in _sample_timers():
        _mode("python")
        expected = T._py_occurrences_in_month(timer, year, month)
        _mode("shadow")
        assert T.occurrences_in_month(timer, year, month) == expected
        _mode("strict_rust")
        assert T.occurrences_in_month(timer, year, month) == expected


RULE_CASES = [
    ({"all_day": True, "start_minute": 0, "end_minute": 0}, 700),
    ({"all_day": False, "start_minute": 100, "end_minute": 100}, 100),
    ({"all_day": False, "start_minute": 60, "end_minute": 120}, 60),
    ({"all_day": False, "start_minute": 60, "end_minute": 120}, 120),
    ({"all_day": False, "start_minute": 1380, "end_minute": 120}, 30),
    ({"all_day": False, "start_minute": 1380, "end_minute": 120}, 600),
    ({}, 0),
]


@requires_native
@pytest.mark.parametrize("rule,minute", RULE_CASES)
def test_rule_matches_window_shadow_and_strict_match_python(rule, minute):
    _mode("python")
    expected = T._py_rule_matches_window(rule, minute)
    _mode("shadow")
    assert T._rule_matches_window(rule, minute) == expected
    _mode("strict_rust")
    assert T._rule_matches_window(rule, minute) == expected


@requires_native
def test_fractional_rule_window_is_not_truncated():
    rule = {"start_minute": 60.5, "end_minute": 120}
    _mode("rust")
    assert not T._rule_matches_window(rule, 60)
    _mode("strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported):
        T._rule_matches_window(rule, 60)


@requires_native
def test_out_of_i64_int_is_unsupported_not_native():
    # Python ints are arbitrary precision; the binding carries i64.
    # canon clamps every bounded caller, so the value heals to the
    # bound on the Python path -- strict mode must refuse, not count
    # it as native coverage.
    huge = "9999999999999999999999999"
    _mode("shadow")
    assert T._heal_int(huge, 0, 1439, 7) == 1439
    _mode("strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported):
        T._heal_int(huge, 0, 1439, 7)


@requires_native
def test_timer_construction_and_round_trip_in_strict_mode():
    _mode("strict_rust")
    timer = T.Timer(
        "strict", datetime.datetime(2026, 5, 1, 12, 0),
        repeat=T.REPEAT_INTERVAL, volume="7", enabled="False",
        interval_minutes=float("inf"),
        sound_rules=[{"sound": "a.wav", "volume": 5}])
    _mode("python")
    expected = T._py_heal_volume("7")
    assert timer.volume == expected
    assert timer.enabled is False
    assert timer.interval_minutes == T.DEFAULT_INTERVAL_MINUTES
    data = T.Timer.from_dict(timer.to_dict())
    assert data is not None and data.to_dict() == timer.to_dict()


@requires_native
def test_native_receipts_record_timers_execution():
    _mode("strict_rust")
    native_backend.reset_diagnostics()
    T._heal_int("42", 0, 1439, 7)
    T.temperature_color(3600)
    counts = native_backend.receipts()
    assert counts["timers.heal_int"]["native"] >= 1
    assert counts["timers.temperature_color"]["native"] >= 1


@requires_native
@pytest.mark.parametrize("year, month", [(2024, 2), (2025, 2), (2025, 4), (2026, 1)])
def test_month_marker_batch_matches_individual_queries(year, month):
    _mode("python")
    timers = [
        T.Timer("monthly", datetime.datetime(2024, 1, 31), repeat="monthly", enabled=False),
        T.Timer("leap", datetime.datetime(2024, 2, 29), repeat="yearly"),
        T.Timer("weekly", datetime.datetime(2024, 2, 12), repeat="weekly"),
        T.Timer("paused", datetime.datetime(2025, 2, 1), enabled=False),
        T.Timer("future", datetime.datetime(2026, 1, 15), repeat="daily"),
    ]
    expected = {}
    for timer in timers:
        for date in T.occurrences_in_month(timer, year, month):
            expected[date.day] = expected.get(date.day, False) or timer.enabled
    for mode in ("python", "shadow", "rust", "strict_rust"):
        _mode(mode)
        native_backend.reset_diagnostics()
        assert T.month_markers(reversed(timers), year, month) == expected
        if mode == "strict_rust":
            assert native_backend.receipts()["timers.month_markers"]["native"] == 1


def test_lone_surrogate_is_unsupported_not_native():
    text = "12\ud800"
    _mode("shadow")
    assert T._heal_int(text, 0, 1439, 7) == 7
    _mode("strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported):
        T._heal_int(text, 0, 1439, 7)


def test_admission_reports_no_missing_exports():
    if NATIVE is None:
        pytest.skip("no native module")
    status = native_backend.status()
    assert status["native_available"]
    assert status["load_error"] is None
