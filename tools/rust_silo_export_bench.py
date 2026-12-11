"""Benchmark the silo_export drag-stem Python and native backends.

Measures the public API (including dispatch + PyO3 bridge) and the direct
implementations. Output: rust/migration/reports/silo_export_bench.json.
No production data is read; the corpus is generated.
"""

from __future__ import annotations

import datetime
import json
import os
import random
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fastprompter.core import native_backend  # noqa: E402
from fastprompter.core import silo_export as E  # noqa: E402

REPORT = ROOT / "rust" / "migration" / "reports" / "silo_export_bench.json"
REPEAT = 7
WHEN = datetime.datetime(2026, 8, 5, 17, 30)


def measure(function, repeat: int = REPEAT) -> float:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000.0)
    return round(statistics.median(samples), 3)


def corpus():
    rng = random.Random(1586)
    alphabet = list("ab #*>-\u2022[]xX\t") + [
        "[ ]", "[x]", "[X]", "##", "> ", "- ", "\u00a0", "\u2003",
        "\n", "\r\n", "\u2028", "\u0085", "\u00e9", "\u732b",
        "\U0001f3af", "_", ".", "/",
    ]
    texts = [
        "# Fix the parser\n\nbody", "- [ ] buy milk today please",
        "alpha beta gamma delta epsilon", "> > quoted words here now",
        "## **bold** title words and more", "[x] done task words here now",
        "word " * 200, "# " + "longtitle " * 30,
    ]
    texts += ["".join(rng.choices(alphabet, k=rng.randint(0, 400)))
              for _ in range(92)]
    return texts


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
            "public.drag_filename_x5000": measure(
                lambda: [E.drag_filename(t, WHEN) for _ in range(50)
                         for t in texts]),
            "public.title_from_x5000": measure(
                lambda: [E._title_from(t) for _ in range(50) for t in texts]),
        }
        results[mode] = timings
        signatures[mode] = json.dumps(
            [[E.drag_filename(t, WHEN), E._title_from(t)] for t in texts],
            sort_keys=True, ensure_ascii=False)
        if mode == "rust":
            status = native_backend.status()
            if status["fallbacks"]:
                raise SystemExit(f"native fallback during benchmark: {status}")
            if status["mismatches"]:
                raise SystemExit(f"native mismatch during benchmark: {status}")

    os.environ[native_backend.ENV] = "python"
    direct = {
        "direct_python.drag_stem_x5000": measure(
            lambda: [E._py_drag_stem(t) for _ in range(50) for t in texts]),
        "direct_native.drag_stem_x5000": measure(
            lambda: [native.silo_export_drag_stem(t) for _ in range(50)
                     for t in texts]),
        "direct_python.title_from_x5000": measure(
            lambda: [E._py_title_from(t) for _ in range(50) for t in texts]),
        "direct_native.title_from_x5000": measure(
            lambda: [native.silo_export_title_from(t) for _ in range(50)
                     for t in texts]),
    }

    speedups = {
        key.replace("public.", ""): round(
            results["python"][key] / results["rust"][key], 3)
        for key in results["python"]
    }
    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "module": "fastprompter.core.silo_export",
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
