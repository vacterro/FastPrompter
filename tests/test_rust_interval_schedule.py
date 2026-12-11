"""Compare calendar-window jumps with a literal boundary-by-boundary scan."""

import datetime
import random

import pytest

from fastprompter.core import interval_schedule as schedule
from fastprompter.core import native_backend


def _scan(first, period, start, end, limit):
    for index in range(limit):
        minute = (first + index * period) % 1440
        if schedule.in_active_window(minute, start, end):
            return index
    return None


@pytest.mark.parametrize("mode", ["python", "shadow", "rust", "strict_rust"])
def test_clock_window_search_against_linear_scan(monkeypatch, mode):
    monkeypatch.setenv(native_backend.ENV, mode)
    if mode != "python" and native_backend.load_native() is None:
        pytest.skip("optional extension unavailable")
    native_backend.reset_diagnostics()
    rng = random.Random(1583)
    for _ in range(600):
        step = rng.choice([1, 7, 17, 60, 100, 1439, 1440, 1441, 2880, 525600])
        start = rng.randrange(1440)
        end = rng.choice([start, rng.randrange(1440)])
        rule = dict(minutes=step, all_day=False, start_minute=start, end_minute=end)
        minute = rng.randrange(-600_000, 600_000)
        inclusive = rng.choice([True, False])
        moment = schedule.ANCHOR + datetime.timedelta(minutes=minute, seconds=17)
        first = minute + (not inclusive)
        first += (-first) % step
        index = _scan(first, step, start, end, schedule.MAX_PROBES)
        expected = None
        if index is not None:
            target = first + index * step
            if target - minute <= schedule.HORIZON_DAYS * 1440:
                expected = schedule.ANCHOR + datetime.timedelta(minutes=target)
        assert schedule.next_clock_occurrence(rule, moment, inclusive=inclusive) == expected
    if mode == "strict_rust":
        assert native_backend.receipts()["interval_schedule.window_probe"]["native"] > 100


def test_window_includes_last_allowed_probe_and_horizon(monkeypatch):
    rule = dict(minutes=1, all_day=False, start_minute=10, end_minute=10)
    monkeypatch.setattr(schedule, "MAX_PROBES", 10)
    assert schedule.next_clock_occurrence(rule, schedule.ANCHOR, inclusive=True) is None
    assert schedule.next_clock_occurrence(rule, schedule.ANCHOR, inclusive=False) == (
        schedule.ANCHOR + datetime.timedelta(minutes=10))
    rule.update(minutes=400 * 1440, start_minute=0, end_minute=0)
    assert schedule.next_clock_occurrence(rule, schedule.ANCHOR, inclusive=False) == (
        schedule.ANCHOR + datetime.timedelta(days=400))
