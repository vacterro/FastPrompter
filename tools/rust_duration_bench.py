"""Benchmark the duration Python and native backends.

Measures the public API (including dispatch + PyO3 bridge) and the direct
implementations. Output: rust/migration/reports/duration_bench.json.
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

from fastprompter.core import duration as D  # noqa: E402
from fastprompter.core import native_backend  # noqa: E402

REPORT = ROOT / "rust" / "migration" / "reports" / "duration_bench.json"
REPEAT = 7
NOW = datetime.datetime(2026, 7, 21, 10, 0, 0)


def measure(function, repeat: int = REPEAT) -> float:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000.0)
    return round(statistics.median(samples), 3)


def corpus():
    texts = [
        "4 days 11 hours 30 minutes", "4d 11h", "1.5h", "90m", "45",
        "1h30", "2 \u043d\u0435\u0434\u0435\u043b\u0438 3 \u0434\u043d\u044f",
        "18:30", "tomorrow 9:00", "2026-08-10 11:00", "nonsense",
        "1d, 2h and 30m", "4 \u0434\u043d\u044f 11 \u0447\u0430\u0441\u043e\u0432",
    ]
    secs = [0, 45, 90.0, 2 * 3600 + 5 * 60, 4 * 86400 + 11 * 3600,
            86399.9, 10 * 86400 + 3600]
    return texts, secs


def _sig(fn):
    try:
        return repr(fn())
    except Exception as exc:  # noqa: BLE001
        return f"raise:{type(exc).__name__}"


def main() -> int:
    texts, secs = corpus()
    native = native_backend.load_native()
    if native is None:
        print("native extension is not installed; only Python was measured")
        return 1

    results: dict[str, dict] = {}
    signatures: dict[str, str] = {}
    for mode in ("python", "rust"):
        os.environ[native_backend.ENV] = mode
        native_backend.reset_diagnostics()
        timings = {
            "public.parse_duration_x20000": measure(
                lambda: [D.parse_duration(t) for _ in range(1250)
                         for t in texts]),
            "public.parse_when_x20000": measure(
                lambda: [D.parse_when(t, NOW) for _ in range(1250)
                         for t in texts]),
            "public.format_remaining_x50000": measure(
                lambda: [D.format_remaining(s) for _ in range(7142)
                         for s in secs]),
            "public.resolve_target_x10000": measure(
                lambda: [D.resolve_target(t, NOW) for _ in range(625)
                         for t in texts]),
        }
        results[mode] = timings
        signatures[mode] = json.dumps([
            [_sig(lambda: D.parse_duration(t)) for t in texts],
            [_sig(lambda: D.parse_when(t, NOW)) for t in texts],
            [_sig(lambda: D.format_remaining(s)) for s in secs],
            [_sig(lambda: D.resolve_target(t, NOW)) for t in texts],
        ], sort_keys=True, ensure_ascii=False)
        if mode == "rust":
            status = native_backend.status()
            if status["fallbacks"]:
                raise SystemExit(f"native fallback during benchmark: {status}")
            if status["mismatches"]:
                raise SystemExit(f"native mismatch during benchmark: {status}")

    os.environ[native_backend.ENV] = "python"
    now_parts = (NOW.year, NOW.month, NOW.day, NOW.hour, NOW.minute, NOW.second)
    direct = {
        "direct_python.parse_duration_x20000": measure(
            lambda: [D._py_parse_duration(t) for _ in range(1250)
                     for t in texts]),
        "direct_native.parse_duration_x20000": measure(
            lambda: [native.duration_parse_duration_secs(t)
                     for _ in range(1250) for t in texts]),
        "direct_python.parse_when_x20000": measure(
            lambda: [D._py_parse_when(t, NOW) for _ in range(1250)
                     for t in texts]),
        "direct_native.parse_when_x20000": measure(
            lambda: [native.duration_parse_when_parts(t, now_parts)
                     for _ in range(1250) for t in texts]),
        "direct_python.format_remaining_x50000": measure(
            lambda: [D._py_format_remaining(s) for _ in range(7142)
                     for s in secs]),
        "direct_native.format_remaining_x50000": measure(
            lambda: [native.duration_format_remaining(float(s), False, False)
                     for _ in range(7142) for s in secs]),
    }

    speedups = {
        key.replace("public.", ""): round(
            results["python"][key] / results["rust"][key], 3)
        for key in results["python"]
    }
    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "module": "fastprompter.core.duration",
        "corpus": {"texts": len(texts), "secs": len(secs)},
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
