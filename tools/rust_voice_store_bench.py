"""Benchmark the voice_store parse_thresholds Python/native backends.

Measures the public API (including dispatch + PyO3 bridge) and the direct
implementations. Output: rust/migration/reports/voice_store_bench.json.
No production data is read; the corpus is generated.
"""

from __future__ import annotations

import json
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fastprompter.core import native_backend  # noqa: E402
from fastprompter.core import voice_store as V  # noqa: E402

REPORT = ROOT / "rust" / "migration" / "reports" / "voice_store_bench.json"
REPEAT = 7


def measure(function, repeat: int = REPEAT) -> float:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000.0)
    return round(statistics.median(samples), 3)


def corpus():
    texts = [
        "3600,1800,900,600,300", "1800,7,300,notanumber",
        " 900 , 600 ", "300,300,1800",
        ",".join(str((i * 37) % 4000) for i in range(200)),
    ]
    lists = [
        [3600, 1800, 900, 600, 300],
        ["1800", "300", 7.5, True, None, 900],
        list(range(0, 2000, 7)),
    ]
    return texts, lists


def main() -> int:
    texts, lists = corpus()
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
            "public.parse_text_x20000": measure(
                lambda: [V.parse_thresholds(t) for _ in range(4000)
                         for t in texts]),
            "public.parse_list_x20000": measure(
                lambda: [V.parse_thresholds(v) for _ in range(6666)
                         for v in lists]),
        }
        results[mode] = timings
        signatures[mode] = json.dumps([
            [V.parse_thresholds(t) for t in texts],
            [V.parse_thresholds(v) for v in lists],
        ], sort_keys=True)
        if mode == "rust":
            status = native_backend.status()
            if status["fallbacks"]:
                raise SystemExit(f"native fallback during benchmark: {status}")
            if status["mismatches"]:
                raise SystemExit(f"native mismatch during benchmark: {status}")

    os.environ[native_backend.ENV] = "python"
    rows = [V._heal_row(v) for v in lists[1]]
    direct = {
        "direct_python.parse_text_x20000": measure(
            lambda: [V._py_parse_thresholds(t) for _ in range(4000)
                     for t in texts]),
        "direct_native.parse_elems_x20000": measure(
            lambda: [native.voice_store_parse_thresholds(rows, None)
                     for _ in range(20000)]),
        "direct_native.parse_scalar_x20000": measure(
            lambda: [native.voice_store_parse_thresholds(
                [], texts[4]) for _ in range(20000)]),
    }

    speedups = {
        key.replace("public.", ""): round(
            results["python"][key] / results["rust"][key], 3)
        for key in results["python"]
    }
    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "module": "fastprompter.core.voice_store",
        "corpus": {"texts": len(texts), "lists": len(lists)},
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
