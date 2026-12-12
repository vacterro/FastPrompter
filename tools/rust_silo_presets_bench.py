"""Benchmark the silo_presets label_for Python and native backends.

Measures the public API (including dispatch + PyO3 bridge) and the direct
implementations. Output: rust/migration/reports/silo_presets_bench.json.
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
from fastprompter.core import silo_presets as P  # noqa: E402

REPORT = ROOT / "rust" / "migration" / "reports" / "silo_presets_bench.json"
REPEAT = 7


def measure(function, repeat: int = REPEAT) -> float:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000.0)
    return round(statistics.median(samples), 3)


def corpus():
    names = [
        "01_TODO.md", "02_thoughts.md", "03_Bullet list.md",
        "04_Checklist.md", "05_Daily log.md", "06_Meeting notes.md",
        "07_Bug report.md", "08_Decision.md", "09_Kanban.md",
        "10_Table.md", "11_Prompt.md", "plain.md", "03_.md",
        "\u0663_x.md", "A" * 120 + ".md", "x" * 200 + " two.md",
    ]
    big = [f"{i:02d}_Template number {i} with words.md" for i in range(500)]
    big += ["plain.md", "CON.txt", "a/b/c.md"]
    return names, big


def main() -> int:
    names, big = corpus()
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
            "public.label_for_small_x20000": measure(
                lambda: [P.label_for(n) for _ in range(1250) for n in names]),
            "public.label_for_big_x200": measure(
                lambda: [P.label_for(n) for _ in range(200)
                         for n in big]),
        }
        results[mode] = timings
        signatures[mode] = json.dumps(
            [[P.label_for(n) for n in names], [P.label_for(n) for n in big]],
            sort_keys=True, ensure_ascii=False)
        if mode == "rust":
            status = native_backend.status()
            if status["fallbacks"]:
                raise SystemExit(f"native fallback during benchmark: {status}")
            if status["mismatches"]:
                raise SystemExit(f"native mismatch during benchmark: {status}")

    os.environ[native_backend.ENV] = "python"
    direct = {
        "direct_python.label_for_small_x20000": measure(
            lambda: [P._py_label_for(n) for _ in range(1250) for n in names]),
        "direct_native.label_for_small_x20000": measure(
            lambda: [native.silo_presets_label_for(n) for _ in range(1250)
                     for n in names]),
        "direct_python.label_for_big_x200": measure(
            lambda: [P._py_label_for(n) for _ in range(200) for n in big]),
        "direct_native.label_for_big_x200": measure(
            lambda: [native.silo_presets_label_for(n) for _ in range(200)
                     for n in big]),
    }

    speedups = {
        key.replace("public.", ""): round(
            results["python"][key] / results["rust"][key], 3)
        for key in results["python"]
    }
    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "module": "fastprompter.core.silo_presets",
        "corpus": {"names": len(names), "big": len(big)},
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
