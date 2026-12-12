"""T-1555 Wave D — adversarial link-tokenizer scaling (Python vs native).

Measures the shapes named by the V16 handoff at three input sizes, verifies
that the token records are identical, and separates an inherited Python-regex
cost from a Rust regression. No production data is read.
Output: rust/migration/reports/link_tokens_adversarial_bench.json.
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import fastprompter_native as native  # noqa: E402

from fastprompter.core import link_tokens  # noqa: E402

REPORT = (ROOT / "rust" / "migration" / "reports"
          / "link_tokens_adversarial_bench.json")
BT = chr(96)
BASE = 2000
FACTORS = (1, 2, 4)
REPEAT = 3
NATIVE_BOUND = 4.0


def _shape(name: str, size: int) -> str:
    if name == "unmatched_parens":
        return "https://x.test/" + "a" * size + ")" * size
    if name == "unmatched_square":
        return "https://x.test/" + "a" * size + "]" * size
    if name == "mixed_punctuation":
        return "https://x.test/" + "a" * size + ")].," * (size // 4)
    if name == "long_backticks":
        return BT * size
    if name == "alternating_widths":
        width = int((2 * size) ** 0.5)
        return "".join(BT * w + "|" for w in range(width, 0, -1))
    if name == "incomplete_inline_code":
        return (BT + "a" * 40 + "\n") * max(1, size // 42)
    if name == "malformed_bbcode":
        return ("[url]" + "a" * size + "[/url") * max(1, size // 80)
    if name == "nested_markdown_bbcode":
        unit = "[a](https://x.test/(b)) [url=https://y.test]L[/url] "
        return unit * max(1, size // len(unit))
    if name == "link_free":
        return ("plain text with no links " *
                max(1, size // len("plain text with no links ")))
    if name == "unicode_whitespace":
        return "https://x.test\u001c" * max(1, size // 17)
    if name == "non_bmp":
        return ("😀 https://x.test/😀 " * max(1, size // 20))
    raise KeyError(name)


SHAPES = (
    "unmatched_parens",
    "unmatched_square",
    "mixed_punctuation",
    "long_backticks",
    "alternating_widths",
    "incomplete_inline_code",
    "malformed_bbcode",
    "nested_markdown_bbcode",
    "link_free",
    "unicode_whitespace",
    "non_bmp",
)


def measure(function, repeat: int = REPEAT) -> float:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000.0)
    return round(statistics.median(samples), 4)


def signature(tokens):
    return [(token.kind, token.label, token.destination, token.span,
             token.target_span, token.action, token.normalized)
            for token in tokens]


def main() -> int:
    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "ticket": "T-1555",
        "module": "fastprompter.core.link_tokens",
        "base_size": BASE,
        "factors": list(FACTORS),
        "native_bound": NATIVE_BOUND,
        "shapes": {},
    }
    ok = True
    for name in SHAPES:
        rows = {}
        for factor in FACTORS:
            text = _shape(name, BASE * factor)
            python_tokens = link_tokens._py_tokenize_block(text)
            python_ms = measure(
                lambda: link_tokens._py_tokenize_block(text))
            spans = native.link_tokens_tokenize_block(text, False)
            native_tokens = link_tokens._tokens_from_spans(spans)
            native_ms = measure(
                lambda: native.link_tokens_tokenize_block(text, False))
            rows[factor] = {
                "chars": len(text),
                "tokens": len(python_tokens),
                "python_ms": python_ms,
                "native_ms": native_ms,
                "outputs_match": python_tokens == native_tokens,
            }
            ok = ok and python_tokens == native_tokens
        python_ratio = round(
            rows[FACTORS[-1]]["python_ms"]
            / max(rows[FACTORS[-2]]["python_ms"], 1e-6), 3)
        native_ratio = round(
            rows[FACTORS[-1]]["native_ms"]
            / max(rows[FACTORS[-2]]["native_ms"], 1e-6), 3)
        report["shapes"][name] = {
            "sizes": rows,
            "python_last_double_ratio": python_ratio,
            "native_last_double_ratio": native_ratio,
            "native_bounded": native_ratio < NATIVE_BOUND,
            "classification": (
                "inherited_python" if python_ratio >= NATIVE_BOUND
                and native_ratio < NATIVE_BOUND else
                "native_regression" if native_ratio >= NATIVE_BOUND else
                "bounded_both"),
        }
        ok = ok and report["shapes"][name]["native_bounded"]
    report["verdict"] = "PASS" if ok else "REVIEW"
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n",
                      encoding="utf-8")
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
