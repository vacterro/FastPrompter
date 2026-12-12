"""Benchmark the timers Python and native backends on synthetic timers.

Measures the public API (including dispatch + PyO3 bridge) and the direct
implementations. Output: rust/migration/reports/timers_bench.json.
No production data is read; the corpus is generated.
"""

from __future__ import annotations

import datetime
import json
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fastprompter.core import native_backend  # noqa: E402
from fastprompter.core import timers as T  # noqa: E402

REPORT = ROOT / "rust" / "migration" / "reports" / "timers_bench.json"
REPEAT = 7


def measure(function, repeat: int = REPEAT) -> float:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000.0)
    return round(statistics.median(samples), 3)


def corpus():
    base = datetime.datetime(2026, 1, 31, 9, 30)
    repeats = [T.REPEAT_NONE, T.REPEAT_DAILY, T.REPEAT_WEEKLY,
               T.REPEAT_MONTHLY, T.REPEAT_YEARLY, T.REPEAT_INTERVAL]
    pool = []
    for index in range(500):
        target = base + datetime.timedelta(days=index % 61,
                                           hours=index % 24,
                                           minutes=index % 60)
        if index % 17 == 0:
            target = datetime.datetime(2024, 2, 29, 8, 0)
        pool.append(T.Timer(str(index), target,
                            repeat=repeats[index % len(repeats)],
                            enabled=index % 11 != 0))
    now = datetime.datetime(2027, 1, 1)
    alarms = [T.Timer(str(s), now + datetime.timedelta(seconds=s * 37))
              for s in range(-1, 500)]
    raw_rules = [
        {"sound": f"s{i}.wav", "enabled": i % 3 != 0,
         "all_day": i % 4 == 0, "start_minute": (i * 37) % 1440,
         "end_minute": (i * 91) % 1440, "volume": (i % 10) / 10.0}
        for i in range(200)
    ]
    return pool, alarms, now, raw_rules


def main() -> int:
    pool, alarms, now, raw_rules = corpus()
    native = native_backend.load_native()
    if native is None:
        print("native extension is not installed; only Python was measured")
        return 1

    probe_date = datetime.date(2027, 3, 14)
    results: dict[str, dict] = {}
    signatures: dict[str, str] = {}
    for mode in ("python", "rust"):
        os.environ[native_backend.ENV] = mode
        native_backend.reset_diagnostics()
        timings = {
            "public.timers_on_date_x1000": measure(
                lambda: [T.timers_on_date(pool, probe_date) for _ in range(1000)]),
            "public.month_markers_x1000": measure(
                lambda: [T.month_markers(pool, 2027, 3) for _ in range(1000)]),
            "public.alarm_display_x1000": measure(
                lambda: [T.alarm_display(alarms, now, "paused", "done")
                         for _ in range(1000)]),
            "public.heal_sound_rules_x2000": measure(
                lambda: [T._heal_sound_rules(raw_rules) for _ in range(2000)]),
            "public.temperature_color_x50000": measure(
                lambda: [T.temperature_color(43200.0 - i) for i in range(50000)]),
        }
        results[mode] = timings
        signatures[mode] = json.dumps([
            [t.name for t in T.timers_on_date(pool, probe_date)],
            T.month_markers(pool, 2027, 3),
            T.alarm_display(alarms, now, "paused", "done")[:5],
            len(T._heal_sound_rules(raw_rules)),
            T.temperature_color(43200.0),
        ], sort_keys=True, default=str)
        if mode == "rust":
            status = native_backend.status()
            if status["fallbacks"]:
                raise SystemExit(f"native fallback during benchmark: {status}")
            if status["mismatches"]:
                raise SystemExit(f"native mismatch during benchmark: {status}")

    os.environ[native_backend.ENV] = "python"
    rows_cache = T._calendar_rows(pool)
    direct = {
        "direct_python.temperature_color_x50000": measure(
            lambda: [T._py_temperature_color(43200.0 - i) for i in range(50000)]),
        "direct_native.temperature_color_x50000": measure(
            lambda: [native.timers_temperature_color(43200.0 - i)
                     for i in range(50000)]),
        "direct_python.day_indices_x1000": measure(
            lambda: [[i for i, t in enumerate(pool)
                      if T._py_occurs_on_date(t, probe_date)]
                     for _ in range(1000)]),
        "direct_native.day_indices_x1000": measure(
            lambda: [native.timers_day_indices(rows_cache,
                                               T._date_triple(probe_date))
                     for _ in range(1000)]),
    }

    speedups = {
        key.replace("public.", ""): round(
            results["python"][key] / results["rust"][key], 3)
        for key in results["python"]
    }
    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "module": "fastprompter.core.timers",
        "corpus": {"timers": len(pool), "alarms": len(alarms),
                   "sound_rules": len(raw_rules)},
        "repeat": REPEAT,
        "median_ms": results,
        "direct_median_ms": direct,
        "public_speedup_rust_vs_python": speedups,
        "outputs_identical": signatures["python"] == signatures["rust"],
    }
    REPORT.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
