"""Benchmark the path_safety codec Python and native backends.

Measures the public API (including dispatch + PyO3 bridge) and the direct
implementations. Output: rust/migration/reports/path_safety_bench.json.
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
from fastprompter.utils import path_safety as P  # noqa: E402

REPORT = ROOT / "rust" / "migration" / "reports" / "path_safety_bench.json"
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
        "note.txt", "просто заметка.txt", "my notes.txt", "CON", "con.txt",
        "C:\\evil.txt", "a/b", "..", "...", "trailing. ", "COM1",
        "Ülesanne", "日本語 🎯 ok", "A" * 200 + " one", "x" * 200 + "2",
        "  padded  ", "a:b:c", "name\x00ctrl", "\\\\server\\share",
        "lpt9.dat", "aux.bin", "emoji 🎯 file", "y" * 61,
    ]
    big_set = [f"Cat {i:03d} Ünïcödé" for i in range(400)] + [
        "Project", "project", "CON", "A:B", ".."]
    return names, big_set


def main() -> int:
    names, big_set = corpus()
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
            "public.validate_component_x20000": measure(
                lambda: [P.validate_component(n) for _ in range(1000)
                         for n in names]),
            "public.fs_component_x20000": measure(
                lambda: [P.fs_component(n) for _ in range(1000)
                         for n in names]),
            "public.alloc_fs_names_405_x200": measure(
                lambda: [P.alloc_fs_names(big_set) for _ in range(200)]),
        }
        results[mode] = timings
        signatures[mode] = json.dumps([
            [P.validate_component(n) for n in names],
            [P.fs_component(n) for n in names],
            P.alloc_fs_names(big_set),
        ], sort_keys=True, ensure_ascii=False)
        if mode == "rust":
            status = native_backend.status()
            if status["fallbacks"]:
                raise SystemExit(f"native fallback during benchmark: {status}")
            if status["mismatches"]:
                raise SystemExit(f"native mismatch during benchmark: {status}")

    os.environ[native_backend.ENV] = "python"
    direct = {
        "direct_python.validate_component_x20000": measure(
            lambda: [P._py_validate_component(n) for _ in range(1000)
                     for n in names]),
        "direct_native.validate_component_x20000": measure(
            lambda: [native.path_safety_validate_component(n)
                     for _ in range(1000) for n in names]),
        "direct_python.fs_component_x20000": measure(
            lambda: [P._py_fs_component(n) for _ in range(1000)
                     for n in names]),
        "direct_native.fs_component_x20000": measure(
            lambda: [native.path_safety_fs_component(n, "unnamed", 8)
                     for _ in range(1000) for n in names]),
        "direct_python.alloc_fs_names_405_x200": measure(
            lambda: [P._py_alloc_fs_names(big_set) for _ in range(200)]),
        "direct_native.alloc_fs_names_405_x200": measure(
            lambda: [native.path_safety_alloc_fs_names(
                big_set, "unnamed", 8) for _ in range(200)]),
    }

    speedups = {
        key.replace("public.", ""): round(
            results["python"][key] / results["rust"][key], 3)
        for key in results["python"]
    }
    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "module": "fastprompter.utils.path_safety",
        "corpus": {"names": len(names), "big_set": len(big_set)},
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
