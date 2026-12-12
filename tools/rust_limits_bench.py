"""Benchmark the limits scanner Python and native backends.

Measures the public API (including dispatch + PyO3 bridge) and the direct
implementations. Output: rust/migration/reports/limits_bench.json.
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

from fastprompter.core import limits as L  # noqa: E402
from fastprompter.core import native_backend  # noqa: E402

REPORT = ROOT / "rust" / "migration" / "reports" / "limits_bench.json"
REPEAT = 7
NOW = datetime.datetime(2026, 7, 22, 14, 30)


def measure(function, repeat: int = REPEAT) -> float:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000.0)
    return round(statistics.median(samples), 3)


def corpus():
    hit = ("Daily free limit reached for some-model. "
           "Come back after the daily reset at 9:00, try again in 2h 15m. ")
    plain = "ordinary working text with no limit language at all " * 4
    transcript = ("log line of normal agent output\n" * 60
                  + "5-hour limit reached \u2219 resets 3pm\n"
                  + "trailing output\n" * 10)
    return [hit, plain, transcript, "usage limit reached \u2014 "
            "available again at 21:05"]


def _sig(state):
    return (state.reached, repr(state.resets_at), state.matched,
            state.source)


def main() -> int:
    texts = corpus()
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
            "public.scan_text_x10000": measure(
                lambda: [L.scan_text(t, NOW) for _ in range(2500)
                         for t in texts]),
        }
        results[mode] = timings
        signatures[mode] = json.dumps(
            [_sig(L.scan_text(t, NOW)) for t in texts],
            sort_keys=True, ensure_ascii=False)
        if mode == "rust":
            status = native_backend.status()
            if status["fallbacks"]:
                raise SystemExit(f"native fallback during benchmark: {status}")
            if status["mismatches"]:
                raise SystemExit(f"native mismatch during benchmark: {status}")

    os.environ[native_backend.ENV] = "python"
    now_parts = (NOW.year, NOW.month, NOW.day, NOW.hour, NOW.minute, NOW.second)
    direct = {
        "direct_python.scan_text_x10000": measure(
            lambda: [L._py_scan_text(t, NOW) for _ in range(2500)
                     for t in texts]),
        "direct_native.scan_text_x10000": measure(
            lambda: [native.limits_scan(t, now_parts)
                     for _ in range(2500) for t in texts]),
    }

    speedups = {
        key.replace("public.", ""): round(
            results["python"][key] / results["rust"][key], 3)
        for key in results["python"]
    }
    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "module": "fastprompter.core.limits",
        "corpus": {"texts": len(texts)},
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
