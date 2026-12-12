"""Benchmark the hashtags Python and native backends on synthetic text.

Measures the public API (including dispatch + PyO3 bridge) and the direct
implementations. Output: rust/migration/reports/hashtags_bench.json.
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

from fastprompter.core import hashtags, native_backend  # noqa: E402

REPORT = ROOT / "rust" / "migration" / "reports" / "hashtags_bench.json"
REPEAT = 7


def measure(function, repeat: int = REPEAT) -> float:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000.0)
    return round(statistics.median(samples), 3)


def corpus() -> tuple[str, str, list[str], list[str]]:
    tags = ["todo", "urgent", "idea", "дела", "日本語", "in-progress"]
    lines = []
    for index in range(12000):
        tag = tags[index % len(tags)]
        lines.append(
            f"line {index} with ordinary prose and #{tag} plus "
            f"#Common and some trailing words {index % 17}")
    text = "\n".join(lines)
    silos = ["\n".join(lines[i:i + 240]) for i in range(0, 12000, 240)]
    names = [f"Silo {i}" for i in range(len(silos))]
    sample_line = "buy milk #todo and #urgent later"
    return text, sample_line, silos, names


def main() -> int:
    text, line, silos, names = corpus()
    native = native_backend.load_native()
    if native is None:
        print("native extension is not installed; only Python was measured")
        return 1

    results: dict[str, dict] = {}
    signatures: dict[str, str] = {}
    for mode in ("python", "rust"):
        os.environ[native_backend.ENV] = mode
        native_backend.reset_diagnostics()
        # Warm caches / imports outside the timed region.
        hashtags.extract_tags(text)
        timings = {
            "public.extract_tags_1MB": measure(
                lambda: hashtags.extract_tags(text)),
            "public.tags_in_line_x20000": measure(
                lambda: [hashtags.tags_in_line(line) for _ in range(20000)]),
            "public.collect_all_50_silos": measure(
                lambda: hashtags.collect_all(silos)),
            "public.find_occurrences_50_silos": measure(
                lambda: hashtags.find_occurrences("todo", silos, names)),
            "public.tag_at_x20000": measure(
                lambda: [hashtags.tag_at(line, 9) for _ in range(20000)]),
        }
        results[mode] = timings
        signatures[mode] = json.dumps([
            len(hashtags.extract_tags(text)),
            len(hashtags.collect_all(silos)),
            len(hashtags.find_occurrences("todo", silos, names)),
        ])
        if mode == "rust":
            status = native_backend.status()
            if status["fallbacks"]:
                raise SystemExit(f"native fallback during benchmark: {status}")
            if status["mismatches"]:
                raise SystemExit(f"native mismatch during benchmark: {status}")

    os.environ[native_backend.ENV] = "python"
    direct = {
        "direct_python.extract_tags_1MB": measure(
            lambda: hashtags._py_extract_tags(text)),
        "direct_native.extract_tags_1MB": measure(
            lambda: native.extract_tags(text)),
        "direct_python.collect_all_50_silos": measure(
            lambda: hashtags._py_collect_all(silos)),
        "direct_native.collect_all_50_silos": measure(
            lambda: native.collect_all(silos)),
        "direct_python.tags_in_line_x20000": measure(
            lambda: [hashtags._py_tags_in_line(line) for _ in range(20000)]),
        "direct_native.tags_in_line_x20000": measure(
            lambda: [native.tags_in_line(line) for _ in range(20000)]),
    }

    speedups = {
        key.replace("public.", ""): round(
            results["python"][key] / results["rust"][key], 3)
        for key in results["python"]
    }
    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "module": "fastprompter.core.hashtags",
        "corpus": {"bytes": len(text.encode("utf-8")),
                   "lines": text.count("\n") + 1,
                   "silos": len(silos)},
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
