"""Benchmark the topbar_visibility Python and native backends.

Measures the public API (including dispatch + PyO3 bridge) and the direct
implementations. Output: rust/migration/reports/topbar_bench.json.
No production data is read; the corpus is generated.
"""

from __future__ import annotations

import copy
import json
import os
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fastprompter.core import native_backend  # noqa: E402
from fastprompter.core import topbar_visibility as T  # noqa: E402

REPORT = ROOT / "rust" / "migration" / "reports" / "topbar_bench.json"
REPEAT = 7


def measure(function, repeat: int = REPEAT) -> float:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000.0)
    return round(statistics.median(samples), 3)


def corpus():
    base = T._py_default_topbar_visibility()
    custom = copy.deepcopy(base)
    custom["items"]["btn_copy"]["medium"] = "hide"
    custom["items"]["btn_copy"]["priority"] = 7
    custom["items"]["lbl_date"]["detail"]["ultra"] = "full"
    semantic = {item.token: True for item in T.TOPBAR_ITEMS}
    semantic["btn_project_run"] = False
    return base, custom, semantic


def main() -> int:
    base, custom, semantic = corpus()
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
            "public.normalize_x5000": measure(
                lambda: [T.normalize_topbar_visibility(custom)
                         for _ in range(5000)]),
            "public.requested_x5000": measure(
                lambda: [T.requested_tokens(custom, 1000, semantic)
                         for _ in range(5000)]),
            "public.range_x20000": measure(
                lambda: [T.range_for_width(custom, 1000)
                         for _ in range(20000)]),
            "public.default_x5000": measure(
                lambda: [T.default_topbar_visibility()
                         for _ in range(5000)]),
        }
        results[mode] = timings
        signatures[mode] = json.dumps([
            T.normalize_topbar_visibility(custom),
            T.requested_tokens(custom, 1000, semantic),
            T.range_for_width(custom, 700),
            T.default_topbar_visibility(),
        ], sort_keys=True, ensure_ascii=False)
        if mode == "rust":
            status = native_backend.status()
            if status["fallbacks"]:
                raise SystemExit(f"native fallback during benchmark: {status}")
            if status["mismatches"]:
                raise SystemExit(f"native mismatch during benchmark: {status}")

    os.environ[native_backend.ENV] = "python"
    direct = {
        "direct_python.normalize_x5000": measure(
            lambda: [T._py_normalize_topbar_visibility(custom)
                     for _ in range(5000)]),
        "direct_native.defaults_x5000": measure(
            lambda: [native.topbar_defaults() for _ in range(5000)]),
        "direct_native.range_x20000": measure(
            lambda: [native.topbar_range_for_width(600, 900, 1280, 1000.0)
                     for _ in range(20000)]),
    }

    speedups = {
        key.replace("public.", ""): round(
            results["python"][key] / results["rust"][key], 3)
        for key in results["python"]
    }
    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "module": "fastprompter.core.topbar_visibility",
        "corpus": {"items": len(T.TOPBAR_ITEMS)},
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
