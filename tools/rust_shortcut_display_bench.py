"""Benchmark the shortcut_display Python and native backends.

Measures the public API (including dispatch + PyO3 bridge) and the direct
implementations. Output: rust/migration/reports/shortcut_display_bench.json.
No production data is read; the corpus is generated.
"""

from __future__ import annotations

import json
import os
import statistics
import sys
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fastprompter.core import native_backend  # noqa: E402
from fastprompter.ui import shortcut_display as SD  # noqa: E402

REPORT = ROOT / "rust" / "migration" / "reports" / "shortcut_display_bench.json"
REPEAT = 7


def measure(function, repeat: int = REPEAT) -> float:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000.0)
    return round(statistics.median(samples), 3)


def corpus():
    owners = [
        SimpleNamespace(data={}),
        SimpleNamespace(data={"hk_new_snippet": "  Alt+N  "}),
        SimpleNamespace(data={"hk_find": "Ctrl+F"}),
        SimpleNamespace(data={"toggle_sidebar_hotkey": "F6"}),
    ]
    keys = ["hk_new_snippet", "hk_find", "toggle_sidebar_hotkey",
            "always_on_top_hotkey", "strike"]
    descs = [
        "New ({})", "Save ({})", "Plain description without placeholder",
        "Multi\nline\ndescription ({})", "Long tooltip text " * 8,
    ]
    chords = ["Ctrl+N", "Alt+Shift+F", "F6", ""]
    return owners, keys, descs, chords


def main() -> int:
    owners, keys, descs, chords = corpus()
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
            "public.tooltip_x20000": measure(
                lambda: [SD.tooltip_with_shortcut(d, c)
                         for _ in range(1000) for d in descs for c in chords]),
            "public.value_x20000": measure(
                lambda: [SD.shortcut_display(o, k)
                         for _ in range(1000) for o in owners for k in keys]),
        }
        results[mode] = timings
        signatures[mode] = json.dumps([
            [SD.tooltip_with_shortcut(d, c) for d in descs for c in chords],
            [SD.shortcut_display(o, k) for o in owners for k in keys],
        ], sort_keys=True, ensure_ascii=False)
        if mode == "rust":
            status = native_backend.status()
            if status["fallbacks"]:
                raise SystemExit(f"native fallback during benchmark: {status}")
            if status["mismatches"]:
                raise SystemExit(f"native mismatch during benchmark: {status}")

    os.environ[native_backend.ENV] = "python"
    from fastprompter.core.translations import tr
    template = tr("Shortcut: {0}", "EN")
    direct = {
        "direct_python.tooltip_x20000": measure(
            lambda: [SD._py_tooltip_with_shortcut(d, c)
                     for _ in range(1000) for d in descs for c in chords]),
        "direct_native.tooltip_x20000": measure(
            lambda: [native.shortcut_display_tooltip(d, c, template)
                     for _ in range(1000) for d in descs for c in chords]),
        "direct_python.value_strip_x20000": measure(
            lambda: [x.strip() for _ in range(1000) for x in
                     ["  Alt+N  ", "Ctrl+F", "  x  "]]),
        "direct_native.value_x20000": measure(
            lambda: [native.shortcut_display_value(x)
                     for _ in range(1000) for x in
                     ["  Alt+N  ", "Ctrl+F", "  x  "]]),
    }

    speedups = {
        key.replace("public.", ""): round(
            results["python"][key] / results["rust"][key], 3)
        for key in results["python"]
    }
    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "module": "fastprompter.ui.shortcut_display",
        "corpus": {"owners": len(owners), "keys": len(keys),
                   "descs": len(descs), "chords": len(chords)},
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
