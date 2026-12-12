"""Benchmark the Markdown-reference scanner: Python vs the native port.

Measures the public API (including dispatch and the PyO3 tuple bridge), the
direct implementations on a synthetic link-heavy document, and adversarial
shapes that used to force repeated suffix scans (T-1553 Wave D). No production
data is read. Output: rust/migration/reports/markdown_refs_bench.json.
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

from fastprompter.core import markdown_refs, native_backend  # noqa: E402

REPORT = ROOT / "rust" / "migration" / "reports" / "markdown_refs_bench.json"
REPEAT = 7
ADVERSARIAL_SIZE = 16000
LINEARITY_SIZES = (8000, 16000, 32000)
LINEARITY_LIMIT = 3.0

ADVERSARIAL_SHAPES = {
    "unmatched_brackets": lambda n: "[" * n,
    "nested_open_then_link": lambda n: "[" * n + "[x](y)",
    "escaped_brackets": lambda n: "\\[" * (n // 2),
    "malformed_links": lambda n: "[x](" * (n // 4),
    "unclosed_titles": lambda n: "[a](b \"" * (n // 8),
    "unbalanced_parens": lambda n: "[a](" + "(" * n,
    "balanced_parens": lambda n: "[a](" + "(" * n + ")" * n + ")",
    "angle_one_terminator": lambda n: "[a](<" * (n // 5) + ">",
    "non_bmp": lambda n: "😀" * (n // 2) + " [x](y)",
}


def measure(function, repeat: int = REPEAT) -> float:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000.0)
    return round(statistics.median(samples), 3)


def corpus() -> str:
    parts = []
    for index in range(2500):
        parts.append(
            f"## Section {index}\n\n"
            f"Prose with `code (x)` and an escaped \\[bracket]. "
            f"See [doc {index}](docs/%20file_{index}.md) and "
            f"![pic {index}](<media/image {index}.png>) plus "
            f"[nested](path/with_(parens)_{index}.md \"title\")\n"
        )
        if index % 7 == 0:
            parts.append("[link with a really long destination](a/" + "b/" * 40 + "c.md)\n")
    return "".join(parts)


def signature(refs):
    return [(ref.is_image, ref.link_span, ref.target_span, ref.doc_index,
             ref.raw_target, ref.clean_target) for ref in refs]


def native_signature(spans):
    return [(bool(is_image), (link_start, link_end), (target_start, target_end),
             doc_index)
            for (is_image, link_start, link_end, target_start, target_end,
                 doc_index) in spans]


def python_span_signature(refs):
    return [(ref.is_image, ref.link_span, ref.target_span, ref.doc_index)
            for ref in refs]


def adversarial(native) -> dict:
    report = {}
    for name, build in ADVERSARIAL_SHAPES.items():
        text = build(ADVERSARIAL_SIZE)
        python_refs = markdown_refs._py_find_markdown_refs(text)
        spans = native.find_markdown_refs(text)
        report[name] = {
            "chars": len(text),
            "refs": len(python_refs),
            "direct_python_median_ms": measure(
                lambda: markdown_refs._py_find_markdown_refs(text)),
            "direct_native_median_ms": measure(
                lambda: native.find_markdown_refs(text)),
            "outputs_match": (python_span_signature(python_refs)
                              == native_signature(spans)),
        }
    return report


def linearity(native) -> dict:
    timings = {}
    for size in LINEARITY_SIZES:
        text = "[" * size
        timings[f"python_{size}"] = measure(
            lambda: markdown_refs._py_find_markdown_refs(text), repeat=3)
        timings[f"native_{size}"] = measure(
            lambda: native.find_markdown_refs(text), repeat=3)
    angular = {}
    for size in LINEARITY_SIZES:
        text = "[a](<" * (size // 5) + ">"
        angular[f"python_{size}"] = measure(
            lambda: markdown_refs._py_find_markdown_refs(text), repeat=3)
        angular[f"native_{size}"] = measure(
            lambda: native.find_markdown_refs(text), repeat=3)
    python_ratio = round(
        timings[f"python_{LINEARITY_SIZES[-1]}"]
        / max(timings[f"python_{LINEARITY_SIZES[-2]}"], 1e-6), 3)
    native_ratio = round(
        timings[f"native_{LINEARITY_SIZES[-1]}"]
        / max(timings[f"native_{LINEARITY_SIZES[-2]}"], 1e-6), 3)
    angle_python_ratio = round(
        angular[f"python_{LINEARITY_SIZES[-1]}"]
        / max(angular[f"python_{LINEARITY_SIZES[-2]}"], 1e-6), 3)
    angle_native_ratio = round(
        angular[f"native_{LINEARITY_SIZES[-1]}"]
        / max(angular[f"native_{LINEARITY_SIZES[-2]}"], 1e-6), 3)
    return {
        "sizes": list(LINEARITY_SIZES),
        "median_ms": timings,
        "python_double_ratio": python_ratio,
        "native_double_ratio": native_ratio,
        "angle_python_double_ratio": angle_python_ratio,
        "angle_native_double_ratio": angle_native_ratio,
        "angle_median_ms": angular,
        "bounded": max(python_ratio, native_ratio, angle_python_ratio,
                       angle_native_ratio) < LINEARITY_LIMIT,
    }


def main() -> int:
    text = corpus()
    direct_python = measure(lambda: markdown_refs._py_find_markdown_refs(text))
    native = native_backend.load_native()
    if native is None:
        print("native module not admitted:", native_backend.status()["load_error"])
        return 1

    os.environ[native_backend.ENV] = "python"
    public_python = measure(lambda: markdown_refs.find_markdown_refs(text))
    python_signature = signature(markdown_refs.find_markdown_refs(text))

    os.environ[native_backend.ENV] = "rust"
    public_rust = measure(lambda: markdown_refs.find_markdown_refs(text))
    rust_signature = signature(markdown_refs.find_markdown_refs(text))

    os.environ[native_backend.ENV] = "shadow"
    shadow = signature(markdown_refs.find_markdown_refs(text))
    mismatches = native_backend.status()["mismatches"]
    os.environ.pop(native_backend.ENV, None)

    direct_native = measure(lambda: native.find_markdown_refs(text))
    adversarial_report = adversarial(native)
    linearity_report = linearity(native)

    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "ticket": "T-1553",
        "previous_ticket": "T-1547",
        "module": "fastprompter.core.markdown_refs",
        "corpus": {"bytes": len(text.encode("utf-8")), "chars": len(text),
                   "refs": len(python_signature)},
        "repeat": REPEAT,
        "direct_median_ms": {
            "direct_python": direct_python,
            "direct_native": direct_native,
        },
        "median_ms": {
            "python": {"public_find_markdown_refs": public_python},
            "rust": {"public_find_markdown_refs": public_rust},
        },
        "public_speedup_rust_vs_python": round(public_python / public_rust, 3),
        "output_signatures_match": python_signature == rust_signature == shadow,
        "shadow_mismatches": len(mismatches),
        "adversarial": adversarial_report,
        "linear_prefix_scan": linearity_report,
        "native_version": getattr(native, "__version__", None),
        "backend_api": getattr(native, "BACKEND_API", None),
    }
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n",
                      encoding="utf-8")
    print(json.dumps(report, indent=2, sort_keys=True))
    ok = (report["output_signatures_match"] and not mismatches
          and linearity_report["bounded"]
          and all(entry["outputs_match"]
                  for entry in adversarial_report.values()))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

