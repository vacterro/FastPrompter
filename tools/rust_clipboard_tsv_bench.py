"""Benchmark the clipboard TSV Python and native backends.

Synthetic grids only; no production data. Output:
rust/migration/reports/clipboard_tsv_bench.json.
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
from fastprompter.ui import clipboard_tsv as codec  # noqa: E402

REPORT = ROOT / "rust" / "migration" / "reports" / "clipboard_tsv_bench.json"
REPEAT = 7


def measure(function, repeat: int = REPEAT) -> float:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000.0)
    return round(statistics.median(samples), 3)


def corpus() -> tuple[list[list[str]], str, str]:
    tokens = ["", "x", "hello world", "tab\there", "nl\nhere",
              'quote"here', "日本語", "emoji🙂", "pipe|here"]
    grid = [[tokens[(row * 13 + col * 7) % len(tokens)]
             for col in range(10)] for row in range(1000)]
    payload = codec.encode_grid(grid)
    large = ("x" * 100 + "\t") * 100000
    return grid, payload, large


def main() -> int:
    grid, payload, large = corpus()
    native = native_backend.load_native()
    if native is None or not hasattr(native, "decode_grid"):
        print("native clipboard TSV extension is not installed")
        return 1

    results: dict[str, dict] = {}
    signatures: dict[str, str] = {}
    for selected in ("python", "rust"):
        os.environ[native_backend.ENV] = selected
        native_backend.reset_diagnostics()
        codec.decode_grid(payload)
        timings = {
            "public.encode_grid_1000x10": measure(
                lambda: codec.encode_grid(grid)),
            "public.decode_grid_1000x10": measure(
                lambda: codec.decode_grid(payload)),
            "public.scan_shape_10MB": measure(
                lambda: codec.scan_shape(large)),
            "public.has_multiline_1000x10": measure(
                lambda: codec.has_multiline_cell(grid)),
        }
        results[selected] = timings
        signatures[selected] = json.dumps([
            len(codec.encode_grid(grid)),
            len(codec.decode_grid(payload)),
            codec.scan_shape(large),
            codec.has_multiline_cell(grid),
        ])
        if selected == "rust":
            status = native_backend.status()
            if status["fallbacks"] or status["mismatches"]:
                raise SystemExit(f"native backend problem: {status}")

    os.environ[native_backend.ENV] = "python"
    direct = {
        "direct_python.encode_grid_1000x10": measure(
            lambda: codec._py_encode_grid(grid)),
        "direct_native.encode_grid_1000x10": measure(
            lambda: native.encode_grid(grid)),
        "direct_python.decode_grid_1000x10": measure(
            lambda: codec._py_decode_grid(payload)),
        "direct_native.decode_grid_1000x10": measure(
            lambda: native.decode_grid(payload)),
    }
    speedups = {
        key.replace("public.", ""): round(
            results["python"][key] / results["rust"][key], 3)
        for key in results["python"]
    }
    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "module": "fastprompter.ui.clipboard_tsv",
        "corpus": {"grid_rows": len(grid),
                   "grid_cols": len(grid[0]),
                   "payload_bytes": len(payload.encode("utf-8")),
                   "large_scan_bytes": len(large.encode("utf-8"))},
        "repeat": REPEAT,
        "median_ms": results,
        "direct_median_ms": direct,
        "public_speedup_rust_vs_python": speedups,
        "output_signatures_match": signatures["python"] == signatures["rust"],
        "native_version": getattr(native, "__version__", None),
        "backend_api": getattr(native, "BACKEND_API", None),
    }
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2, sort_keys=True),
                      encoding="utf-8")
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["output_signatures_match"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
