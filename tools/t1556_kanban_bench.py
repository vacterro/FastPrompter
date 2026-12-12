"""Benchmark the SiloKanban parser: Python vs the native port (T-1556).

Measures the public dispatcher, the canonical Python parser and the direct
native batch on a large board, plus a small-board workload that exposes FFI
overhead. No production data is read.
Output: rust/migration/reports/silo_kanban_bench.json.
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
from fastprompter.ui import silo_kanban  # noqa: E402

REPORT = ROOT / "rust" / "migration" / "reports" / "silo_kanban_bench.json"
REPEAT = 7


def measure(function, repeat: int = REPEAT) -> float:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000.0)
    return round(statistics.median(samples), 3)


def board(cards: int = 1500) -> list[str]:
    lines: list[str] = []
    for column in ("To Do", "Doing", "Done"):
        lines.append(f"## {column}")
        for index in range(cards):
            mark = "x" if column == "Done" else " "
            lines.append(f"- [{mark}] card {index} about work")
            lines.append("  continuation line with some detail")
        lines.append("")
    return lines


def signature(parsed) -> list[tuple]:
    return [
        (
            column.heading,
            column.name,
            column.end,
            [(card.first, card.last, card.text, card.done)
             for card in column.cards],
        )
        for column in parsed.columns
    ]


def main() -> int:
    lines = board()
    direct_python = measure(lambda: silo_kanban._py_parse(lines))
    native = native_backend.load_native()
    if native is None:
        print("native module not admitted:", native_backend.status()["load_error"])
        return 1

    os.environ[native_backend.ENV] = "python"
    public_python = measure(lambda: silo_kanban.parse(lines))
    python_signature = signature(silo_kanban.parse(lines))

    os.environ[native_backend.ENV] = "rust"
    public_rust = measure(lambda: silo_kanban.parse(lines))
    rust_signature = signature(silo_kanban.parse(lines))

    os.environ[native_backend.ENV] = "shadow"
    shadow = signature(silo_kanban.parse(lines))
    mismatches = native_backend.status()["mismatches"]
    os.environ.pop(native_backend.ENV, None)

    direct_native = measure(lambda: native.silo_kanban_parse(lines))

    small = ["## A", "- [ ] one", "  cont", "- [x] two", "## B", "- three"]
    os.environ[native_backend.ENV] = "python"
    small_python = measure(
        lambda: [silo_kanban.parse(small) for _ in range(20000)])
    os.environ[native_backend.ENV] = "rust"
    small_rust = measure(
        lambda: [silo_kanban.parse(small) for _ in range(20000)])
    os.environ.pop(native_backend.ENV, None)

    large_speedup = round(public_python / public_rust, 3)
    small_speedup = round(small_python / small_rust, 3)
    adopted = large_speedup > 1.1 and small_speedup >= 0.9
    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "ticket": "T-1556",
        "module": "fastprompter.ui.silo_kanban",
        "corpus": {"lines": len(lines), "columns": len(python_signature),
                   "cards": sum(len(column[3]) for column in python_signature)},
        "repeat": REPEAT,
        "direct_median_ms": {
            "direct_python": direct_python,
            "direct_native": direct_native,
        },
        "median_ms": {
            "python": {"public_parse": public_python},
            "rust": {"public_parse": public_rust},
        },
        "public_speedup_rust_vs_python": large_speedup,
        "small_board": {
            "calls": 20000,
            "python_ms": small_python,
            "rust_ms": small_rust,
            "speedup": small_speedup,
        },
        "output_signatures_match": python_signature == rust_signature == shadow,
        "shadow_mismatches": len(mismatches),
        "adopted": adopted,
        "decision": "ADOPTED" if adopted else "NOT_ADOPTED",
        "native_version": getattr(native, "__version__", None),
        "backend_api": getattr(native, "BACKEND_API", None),
    }
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n",
                      encoding="utf-8")
    print(json.dumps(report, indent=2, sort_keys=True))
    ok = report["output_signatures_match"] and not mismatches
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
