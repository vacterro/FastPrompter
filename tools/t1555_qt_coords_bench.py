"""T-1555 Wave E — Qt-coordinate eligibility overhead benchmark.

Measures the canonical Python path, the public dispatcher in python and rust
mode, and the eager eligibility scan the previous wrapper performed on every
python-only call. No production data is read.
Output: rust/migration/reports/qt_coords_eligibility_bench.json.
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
from fastprompter.ui import qt_text_coords  # noqa: E402

REPORT = (ROOT / "rust" / "migration" / "reports"
          / "qt_coords_eligibility_bench.json")
REPEAT = 7


def measure(function, repeat: int = REPEAT) -> float:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000.0)
    return round(statistics.median(samples), 3)


def old_eager_scan(spans) -> bool:
    """The eligibility walk the previous wrapper did on every call."""
    if not isinstance(spans, (list, tuple)):
        return False
    for item in spans:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            return False
        if not all(isinstance(value, int) for value in item):
            return False
    return True


def main() -> int:
    text = ("😀a" * 20000) + ("x" * 600000)
    spans = [(index, index + 1) for index in range(0, 60000, 6)]
    direct = measure(
        lambda: qt_text_coords._py_convert_spans_py_to_qt(text, spans))

    os.environ[native_backend.ENV] = "python"
    public_python = measure(
        lambda: qt_text_coords.convert_spans_py_to_qt(text, spans))
    probe_scan = measure(lambda: old_eager_scan(spans))

    os.environ[native_backend.ENV] = "rust"
    public_rust = measure(
        lambda: qt_text_coords.convert_spans_py_to_qt(text, spans))
    os.environ.pop(native_backend.ENV, None)

    single_direct = measure(lambda: qt_text_coords._py_qt_to_py(text, 12345))
    os.environ[native_backend.ENV] = "python"
    single_public = measure(lambda: qt_text_coords.qt_to_py(text, 12345))
    os.environ.pop(native_backend.ENV, None)

    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "ticket": "T-1555",
        "module": "fastprompter.ui.qt_text_coords",
        "corpus": {"chars": len(text), "spans": len(spans)},
        "median_ms": {
            "direct_python_spans": direct,
            "public_python_spans": public_python,
            "public_rust_spans": public_rust,
            "old_eager_eligibility_scan": probe_scan,
            "direct_python_single": single_direct,
            "public_python_single": single_public,
        },
        "python_dispatch_overhead_ms": round(public_python - direct, 3),
        "removed_eager_scan_ratio": round(probe_scan / max(direct, 1e-6), 3),
        "outputs_match": (
            qt_text_coords._py_convert_spans_py_to_qt(text, spans)
            == qt_text_coords.convert_spans_py_to_qt(text, spans)),
    }
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n",
                      encoding="utf-8")
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if report["outputs_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
