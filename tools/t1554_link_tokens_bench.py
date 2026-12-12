"""Benchmark the link tokenizer: Python vs the native port (T-1554).

Measures the public API (dispatch + PyO3 bridge), the direct implementations on
a synthetic link-heavy document, and a small-block workload that exposes FFI
overhead. No production data is read.
Output: rust/migration/reports/link_tokens_bench.json.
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

from fastprompter.core import link_tokens, native_backend  # noqa: E402

REPORT = ROOT / "rust" / "migration" / "reports" / "link_tokens_bench.json"
REPEAT = 7
SMALL_BLOCKS = 20000
SMALL_REPEAT = 3


def measure(function, repeat: int = REPEAT) -> float:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000.0)
    return round(statistics.median(samples), 3)


def corpus() -> str:
    parts = []
    for index in range(2000):
        parts.append(
            f"# Section {index}\n"
            f"See [doc](docs/file_{index}.md) and ![pic](media/pic_{index}.png) "
            f"plus https://example.com/a/{index}?q=1, www.site{index}.org and "
            f"[url=mailto:a{index}@x.y]mail[/url] and `[code](no)` and "
            f"[url]ftp://h/{index}[/url].\n"
        )
    return "".join(parts)


def signature(tokens):
    return [(token.kind, token.label, token.destination, token.span,
             token.target_span, token.action, token.normalized)
            for token in tokens]


def main() -> int:
    text = corpus()
    direct_python = measure(lambda: link_tokens._py_tokenize_block(text))
    native = native_backend.load_native()
    if native is None:
        print("native module not admitted:", native_backend.status()["load_error"])
        return 1

    os.environ[native_backend.ENV] = "python"
    public_python = measure(lambda: link_tokens.tokenize_block(text))
    python_signature = signature(link_tokens.tokenize_block(text))

    os.environ[native_backend.ENV] = "rust"
    public_rust = measure(lambda: link_tokens.tokenize_block(text))
    rust_signature = signature(link_tokens.tokenize_block(text))

    os.environ[native_backend.ENV] = "shadow"
    shadow = signature(link_tokens.tokenize_block(text))
    mismatches = native_backend.status()["mismatches"]
    os.environ.pop(native_backend.ENV, None)

    direct_native = measure(
        lambda: native.link_tokens_tokenize_block(text, False))

    block = "see [a](https://x.test) and www.y.org plus `code`"
    os.environ[native_backend.ENV] = "python"
    small_python = measure(
        lambda: [link_tokens.tokenize_block(block)
                 for _ in range(SMALL_BLOCKS)], repeat=SMALL_REPEAT)
    os.environ[native_backend.ENV] = "rust"
    small_rust = measure(
        lambda: [link_tokens.tokenize_block(block)
                 for _ in range(SMALL_BLOCKS)], repeat=SMALL_REPEAT)
    os.environ.pop(native_backend.ENV, None)

    large_speedup = round(public_python / public_rust, 3)
    small_speedup = round(small_python / small_rust, 3)
    adopted = large_speedup > 1.1 and small_speedup >= 0.9
    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "ticket": "T-1554",
        "module": "fastprompter.core.link_tokens",
        "corpus": {"bytes": len(text.encode("utf-8")), "chars": len(text),
                   "tokens": len(python_signature)},
        "repeat": REPEAT,
        "direct_median_ms": {
            "direct_python": direct_python,
            "direct_native": direct_native,
        },
        "median_ms": {
            "python": {"public_tokenize_block": public_python},
            "rust": {"public_tokenize_block": public_rust},
        },
        "public_speedup_rust_vs_python": large_speedup,
        "small_blocks": {
            "blocks": SMALL_BLOCKS,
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
