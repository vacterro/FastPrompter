"""Benchmark text_stats.word_count and markdown_hints.inline_mask.

Public API (dispatch included) and direct implementations, Python vs
native. Output: rust/migration/reports/text_hints_bench.json.
Synthetic corpus only; no production data is read.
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

from fastprompter.core import markdown_hints, native_backend, text_stats  # noqa: E402

REPORT = ROOT / "rust" / "migration" / "reports" / "text_hints_bench.json"
REPEAT = 7


def measure(function, repeat: int = REPEAT) -> float:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000.0)
    return round(statistics.median(samples), 3)


def corpus():
    paragraph = ("The quick brown fox jumps over the lazy dog. " * 40
                 + "See https://example.org/x and www.example.org now. " * 10)
    rich = ("# Heading **bold** _em_ ~~del~~ `code` [a](b) ![i](p.png) "
            "https://e.test www.e.test o:x " * 30)
    plain_lines = ["just prose " * 20 for _ in range(2000)]
    big = paragraph * 30
    return paragraph, rich, plain_lines, big


def main() -> int:
    paragraph, rich, plain_lines, big = corpus()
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
            "public.word_count_big_x200": measure(
                lambda: [text_stats.word_count(big) for _ in range(200)]),
            "public.word_count_paragraph_x2000": measure(
                lambda: [text_stats.word_count(paragraph) for _ in range(2000)]),
            "public.inline_mask_rich_x2000": measure(
                lambda: [markdown_hints.inline_mask(rich) for _ in range(2000)]),
            "public.inline_mask_lines_x20000": measure(
                lambda: [markdown_hints.inline_mask(line) for line in plain_lines
                         for _ in range(10)]),
        }
        results[mode] = timings
        signatures[mode] = json.dumps([
            text_stats.word_count(big),
            text_stats.word_count(paragraph),
            markdown_hints.inline_mask(rich),
            markdown_hints.inline_mask(plain_lines[0]),
        ], sort_keys=True)
        if mode == "rust":
            status = native_backend.status()
            if status["fallbacks"]:
                raise SystemExit(f"native fallback during benchmark: {status}")
            if status["mismatches"]:
                raise SystemExit(f"native mismatch during benchmark: {status}")

    os.environ[native_backend.ENV] = "python"
    direct = {
        "direct_python.word_count_big_x200": measure(
            lambda: [text_stats._python_word_count(big) for _ in range(200)]),
        "direct_native.word_count_big_x200": measure(
            lambda: [native.text_word_count(big) for _ in range(200)]),
        "direct_python.inline_mask_rich_x2000": measure(
            lambda: [markdown_hints._py_inline_mask(rich) for _ in range(2000)]),
        "direct_native.inline_mask_rich_x2000": measure(
            lambda: [native.markdown_inline_mask(rich) for _ in range(2000)]),
    }
    # The <256-char public gate is an honest dispatch-avoidance: measure it.
    gate = {
        "direct_python.inline_mask_short_x50000": measure(
            lambda: [markdown_hints._py_inline_mask("just prose.") for _ in range(50000)]),
        "direct_native.inline_mask_short_x50000": measure(
            lambda: [native.markdown_inline_mask("just prose.") for _ in range(50000)]),
    }

    speedups = {
        key.replace("public.", ""): round(
            results["python"][key] / results["rust"][key], 3)
        for key in results["python"]
    }
    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "module": "fastprompter.core.text_stats+markdown_hints",
        "corpus": {"paragraph_chars": len(paragraph), "rich_chars": len(rich),
                   "big_chars": len(big), "plain_lines": len(plain_lines)},
        "repeat": REPEAT,
        "median_ms": results,
        "direct_median_ms": direct,
        "short_gate_median_ms": gate,
        "public_speedup_rust_vs_python": speedups,
        "outputs_identical": signatures["python"] == signatures["rust"],
    }
    REPORT.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
