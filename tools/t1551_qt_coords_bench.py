"""T-1551 / RUST-001 pilot 4 — Qt/Python coordinate bridge benchmark.

Compares, for all four public functions on a synthetic mixed BMP/astral text:

* ``public_python`` — the public wrapper with FASTPROMPTER_RUST_BACKEND=python
* ``public_rust``   — the public wrapper with FASTPROMPTER_RUST_BACKEND=rust
* ``direct_python`` — the `_py_` canonical implementation, called directly
* ``direct_native`` — the PyO3 function, bypassing Python dispatch

Every variant must return the same output signature, otherwise the report
fails. Bridge overhead is ``public_rust - direct_native``.

Usage:
    .venv/Scripts/python.exe tools/t1551_qt_coords_bench.py [--out PATH]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = PROJECT_ROOT / ".saipen" / "evidence" / "t1551" / "qt_coords_bench.json"
MIRROR = PROJECT_ROOT / "rust" / "migration" / "reports" / "qt_text_coords_bench.json"
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from fastprompter.core import native_backend  # noqa: E402
from fastprompter.ui import qt_text_coords as q  # noqa: E402

REPEAT = 7
SPAN_COUNT = 500
CALL_COUNT = 200
#: Functions whose public wrapper dispatches to the native module.
ADOPTED = ("qt_to_py", "convert_spans_py_to_qt")


def corpus() -> tuple[str, list[int], list[int], list[tuple[int, int]]]:
    """A synthetic 200k-char text with BMP, astral and CJK characters."""
    unit = "ab😀日本cd😀e" * 4
    text = (unit * (200_000 // len(unit)))[:200_000]
    length = len(text)
    units = q._py_qt_units(text)
    py_positions = [(-7 + (index * 997) % (length + 13)) for index in range(CALL_COUNT)]
    qt_positions = [(-7 + (index * 997) % (units + 13)) for index in range(CALL_COUNT)]
    spans = []
    for index in range(SPAN_COUNT):
        start = (index * 389) % max(1, length - 2)
        spans.append((start, min(length, start + 1 + index % 13)))
    return text, py_positions, qt_positions, spans


def signature(value) -> str:
    return hashlib.sha256(repr(value).encode("utf-8")).hexdigest()


def measure(function, repeat: int = REPEAT) -> float:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000.0)
    return statistics.median(samples)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    args = parser.parse_args()

    native = native_backend.load_native()
    if native is None:
        print("FAIL the optional native extension is not installed")
        return 2

    text, py_positions, qt_positions, spans = corpus()
    units = q._py_qt_units(text)

    def calls(module) -> dict:
        return {
            "qt_units": lambda: module.qt_units(text),
            "py_to_qt": lambda: [module.py_to_qt(text, i) for i in py_positions],
            "qt_to_py": lambda: [module.qt_to_py(text, i) for i in qt_positions],
            "convert_spans_py_to_qt": lambda: module.convert_spans_py_to_qt(text, spans),
        }

    variants = {
        "direct_python": calls(q),
        "direct_native": calls(native),
    }

    def public_calls() -> dict:
        return {
            "qt_units": lambda: q.qt_units(text),
            "py_to_qt": lambda: [q.py_to_qt(text, i) for i in py_positions],
            "qt_to_py": lambda: [q.qt_to_py(text, i) for i in qt_positions],
            "convert_spans_py_to_qt": lambda: q.convert_spans_py_to_qt(text, spans),
        }

    previous = os.environ.get(native_backend.ENV)
    timings: dict[str, dict[str, float]] = {"public_python": {}, "public_rust": {}}
    signatures: dict[str, dict[str, str]] = {"public_python": {}, "public_rust": {}}
    try:
        for mode in ("python", "rust"):
            os.environ[native_backend.ENV] = mode
            for name, function in public_calls().items():
                value = function()
                signatures[f"public_{mode}"][name] = signature(value)
                timings[f"public_{mode}"][name] = measure(function)
    finally:
        if previous is None:
            os.environ.pop(native_backend.ENV, None)
        else:
            os.environ[native_backend.ENV] = previous

    direct_timings: dict[str, dict[str, float]] = {}
    direct_signatures: dict[str, dict[str, str]] = {}
    for variant, functions in variants.items():
        direct_timings[variant] = {}
        direct_signatures[variant] = {}
        for name, function in functions.items():
            direct_signatures[variant][name] = signature(function())
            direct_timings[variant][name] = measure(function)

    names = list(signatures["public_python"])
    identical = all(
        len(
            {
                signatures["public_python"][name],
                signatures["public_rust"][name],
                direct_signatures["direct_python"][name],
                direct_signatures["direct_native"][name],
            }
        )
        == 1
        for name in names
    )
    mismatches = native_backend.status()["mismatches"]

    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "ticket": "T-1551",
        "module": "fastprompter.ui.qt_text_coords",
        "backend_api": native_backend.BACKEND_API,
        "native_version": getattr(native, "__version__", None),
        "corpus": {"chars": len(text), "utf16_units": units, "spans": len(spans)},
        "repeat": REPEAT,
        "median_ms": {
            "python": timings["public_python"],
            "rust": timings["public_rust"],
            "direct_python": direct_timings["direct_python"],
            "direct_native": direct_timings["direct_native"],
        },
        "public_speedup_rust_vs_python": {
            name: round(timings["public_python"][name] / timings["public_rust"][name], 3)
            for name in ADOPTED
            if timings["public_rust"][name]
        },
        "reference_only_reason": (
            "the single-endpoint native path measured slower than Python's "
            "C-speed prefix encode, so the public getters stay Python"
        ),
        "bridge_overhead_ms": {
            "qt_units": round(
                timings["public_rust"]["qt_units"]
                - direct_timings["direct_native"]["qt_units"],
                4,
            ),
            "py_to_qt": round(
                timings["public_rust"]["py_to_qt"]
                - direct_timings["direct_native"]["py_to_qt"],
                4,
            ),
            "qt_to_py": round(
                timings["public_rust"]["qt_to_py"]
                - direct_timings["direct_native"]["qt_to_py"],
                4,
            ),
            "convert_spans_py_to_qt": round(
                timings["public_rust"]["convert_spans_py_to_qt"]
                - direct_timings["direct_native"]["convert_spans_py_to_qt"],
                4,
            ),
        },
        "adopted_functions": ["qt_to_py", "convert_spans_py_to_qt"],
        "reference_only_functions": ["qt_units", "py_to_qt"],
        "output_signatures_match": identical,
        "shadow_mismatches": len(mismatches),
    }

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    MIRROR.parent.mkdir(parents=True, exist_ok=True)
    MIRROR.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=1))
    return 0 if identical and not mismatches else 1


if __name__ == "__main__":
    raise SystemExit(main())
