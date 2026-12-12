"""Benchmark the themes Python and native backends on synthetic palettes.

Measures the public API (including dispatch + PyO3 bridge) and the direct
implementations. Output: rust/migration/reports/themes_bench.json.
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
from fastprompter.theme import themes  # noqa: E402

REPORT = ROOT / "rust" / "migration" / "reports" / "themes_bench.json"
REPEAT = 7


def measure(function, repeat: int = REPEAT) -> float:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000.0)
    return round(statistics.median(samples), 3)


def corpus():
    palettes = []
    for index in range(200):
        base = dict(themes.THEMES["Default"]["raw_colors"])
        base["accent"] = f"#{index % 256:02x}{(index * 7) % 256:02x}{(index * 13) % 256:02x}"
        base["bg_main"] = f"#{(index * 31) % 256:02x}{(index * 17) % 256:02x}{(index * 3) % 256:02x}"
        palettes.append(base)
    custom = {"accent": "#123456", "bg_main": "#101010", "text_main": "#c0c0c0"}
    return palettes, custom


def main() -> int:
    palettes, custom = corpus()
    native = native_backend.load_native()
    if native is None:
        print("native extension is not installed; only Python was measured")
        return 1

    results: dict[str, dict] = {}
    signatures: dict[str, str] = {}
    for mode in ("python", "rust"):
        os.environ[native_backend.ENV] = mode
        native_backend.reset_diagnostics()
        themes.generate_custom_theme(custom)
        timings = {
            "public.generate_custom_theme_x2000": measure(
                lambda: [themes.generate_custom_theme(p) for p in palettes for _ in range(10)]),
            "public.scrollbar_qss_x20000": measure(
                lambda: [themes.scrollbar_qss(p) for p in palettes for _ in range(100)]),
            "public.blend_hex_x50000": measure(
                lambda: [themes.blend_hex("#102030", "#ffffff", 0.37)] * 50000),
            "public.generate_custom_theme_default_x2000": measure(
                lambda: [themes.generate_custom_theme(custom)] * 2000),
        }
        results[mode] = timings
        signatures[mode] = json.dumps(
            [len(themes.generate_custom_theme(custom)["stylesheet"]),
             len(themes.scrollbar_qss(palettes[0])),
             themes.blend_hex("#102030", "#ffffff", 0.37)],
            sort_keys=True)
        if mode == "rust":
            status = native_backend.status()
            if status["fallbacks"]:
                raise SystemExit(f"native fallback during benchmark: {status}")
            if status["mismatches"]:
                raise SystemExit(f"native mismatch during benchmark: {status}")

    os.environ[native_backend.ENV] = "python"
    rows = [(k, v) for k, v in custom.items()]
    direct = {
        "direct_python.generate_custom_theme_x2000": measure(
            lambda: [themes._py_generate_custom_theme(custom)] * 2000),
        "direct_native.generate_custom_theme_x2000": measure(
            lambda: [native.themes_generate_custom_theme(rows)] * 2000),
        "direct_python.blend_hex_x50000": measure(
            lambda: [themes._py_blend_hex("#102030", "#ffffff", 0.37)] * 50000),
        "direct_native.blend_hex_x50000": measure(
            lambda: [native.themes_blend_hex("#102030", "#ffffff", 0.37)] * 50000),
    }

    speedups = {
        key.replace("public.", ""): round(
            results["python"][key] / results["rust"][key], 3)
        for key in results["python"]
    }
    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "module": "fastprompter.theme.themes",
        "corpus": {"palettes": len(palettes), "custom_keys": len(custom)},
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
