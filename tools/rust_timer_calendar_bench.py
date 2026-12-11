"""Measure synchronous Qt date selection and alarm ticks, excluding screen paint.

Run with the project venv and a release native build. Uses the offscreen
dialog test fixture and synthetic events in a disposable storage sandbox.
"""

import datetime
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def measure(dialog, mode, dates):
    from fastprompter.core import native_backend

    native_backend.set_mode(mode)
    native_backend.reset_diagnostics()
    samples = []
    names = {}
    for i in range(110):
        day = dates[i % 2]
        start = time.perf_counter_ns()
        dialog.cal.setSelectedDate(day)
        elapsed = (time.perf_counter_ns() - start) / 1e6
        if i >= 10:
            samples.append(elapsed)
        if i in (108, 109):
            tree = dialog.cal_list
            names[day.day()] = [tree.topLevelItem(j).text(1)
                                for j in range(tree.topLevelItemCount())]
    if mode == "strict_rust":
        assert native_backend.receipts()["timers.day_indices"]["native"] == 110
    return names, {"median_ms": round(statistics.median(samples), 3),
                   "p95_ms": round(sorted(samples)[94], 3)}


def measure_alarms(dialog, mode, start_time):
    from fastprompter.core import native_backend

    native_backend.set_mode(mode)
    native_backend.reset_diagnostics()
    samples = []
    for i in range(110):
        now = start_time + datetime.timedelta(seconds=i)
        start = time.perf_counter_ns()
        dialog._refresh_alarms(now=now)
        elapsed = (time.perf_counter_ns() - start) / 1e6
        if i >= 10:
            samples.append(elapsed)
    if mode == "strict_rust":
        assert native_backend.receipts()["timers.alarm_display"]["native"] == 110
    tree = dialog.list
    assert tree.topLevelItemCount() == 500
    output = [(tree.topLevelItem(i).text(2), tree.topLevelItem(i).foreground(0).color().name())
              for i in range(tree.topLevelItemCount())]
    return output, {"median_ms": round(statistics.median(samples), 3),
                    "p95_ms": round(sorted(samples)[94], 3)}


def benchmark():
    from test_timer_dialog_wave import KIND_CALENDAR, QDate, Timer, _dlg

    from fastprompter.core import native_backend

    dialog = _dlg()
    dates = (QDate(2027, 3, 14), QDate(2027, 3, 15))
    dialog.cal.setSelectedDate(dates[1])
    results = {}
    try:
        for pattern in ("monthly", "daily", "mixed"):
            native_backend.set_mode("python")
            repeats = ("monthly", "daily", "weekly", "yearly") if pattern == "mixed" else (pattern,)
            dialog.main_win.timers = [
                Timer(str(i), datetime.datetime(2025, 1, 1 + i % 28, i % 24),
                      kind=KIND_CALENDAR, repeat=repeats[i % len(repeats)])
                for i in range(500)
            ]
            dialog._cal_refresh_if_changed()
            expected, python = measure(dialog, "python", dates)
            actual, rust = measure(dialog, "strict_rust", dates)
            assert actual == expected and all(expected.values())
            results[pattern] = {"python": python, "strict_rust": rust}
        native_backend.set_mode("python")
        start = datetime.datetime(2027, 1, 1)
        dialog.main_win.timers = [
            Timer(str(i), start + datetime.timedelta(seconds=125 + i * 13))
            for i in range(500)
        ]
        expected, python = measure_alarms(dialog, "python", start)
        actual, rust = measure_alarms(dialog, "strict_rust", start)
        assert actual == expected
        results["alarm_tick"] = {"python": python, "strict_rust": rust}
    finally:
        dialog.close()
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    os.environ["FASTPROMPTER_DISABLE_SCHEDULED_BACKUP"] = "1"
    os.environ["FASTPROMPTER_TEST_MODE"] = "1"
    sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
    from fastprompter.utils.storage_context import create_sandbox, install

    with tempfile.TemporaryDirectory() as base:
        install(create_sandbox("timer-bench", base_dir=base))
        benchmark()
