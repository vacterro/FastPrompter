"""T-1545 C1: quantify Rust-vs-Python Unicode word/lower differences.

Runs the `unicode_probe` cargo example, parses its table, and compares it with
the ACTIVE interpreter's regex `\\w` membership and `str.lower()` mappings.
Writes a JSON report (default: .saipen/evidence/t1545/unicode_diff.json) and
exits non-zero when a difference exists, so the pre-repair state is a RED gate.

This tool never reads user documents: the corpus is the full Unicode scalar
space plus synthetic strings.

Usage:
    .venv/Scripts/python.exe tools/t1545_unicode_diff.py [--probe PATH] [--json PATH]
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_JSON = PROJECT_ROOT / ".saipen" / "evidence" / "t1545" / "unicode_diff.json"
WORD_RE = re.compile(r"\w")


def rust_probe() -> str:
    result = subprocess.run(
        ["cargo", "run", "--quiet", "--manifest-path",
         str(PROJECT_ROOT / "rust" / "Cargo.toml"),
         "-p", "fastprompter-core", "--example", "unicode_probe"],
        cwd=PROJECT_ROOT, check=True, capture_output=True, text=True,
        encoding="utf-8")
    return result.stdout


def parse_probe(output: str) -> tuple[set[int], dict[int, str], str]:
    words: set[int] = set()
    lower: dict[int, str] = {}
    rustc = ""
    for line in output.splitlines():
        if line.startswith("rustc="):
            rustc = line.split("=", 1)[1]
        elif line.startswith("W "):
            _, first, last = line.split()
            words.update(range(int(first, 16), int(last, 16) + 1))
        elif line.startswith("L "):
            _, code, mapped = line.split()
            lower[int(code, 16)] = "".join(chr(int(v, 16)) for v in mapped.split(","))
    return words, lower, rustc


def python_word(code: int) -> bool:
    return bool(WORD_RE.match(chr(code)))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--probe", help="read raw probe output from a file")
    parser.add_argument("--json", default=str(DEFAULT_JSON))
    args = parser.parse_args()

    raw = Path(args.probe).read_text(encoding="utf-8") if args.probe else rust_probe()
    rust_words, rust_lower, rustc = parse_probe(raw)

    missing: list[int] = []   # Python says word, Rust does not
    extra: list[int] = []     # Rust says word, Python does not
    for code in range(0x110000):
        if 0xD800 <= code <= 0xDFFF:
            continue
        py = python_word(code)
        rs = code in rust_words
        if py and not rs:
            missing.append(code)
        elif rs and not py:
            extra.append(code)

    lower_diff: dict[int, dict[str, str]] = {}
    for code in range(0x110000):
        if 0xD800 <= code <= 0xDFFF:
            continue
        ch = chr(code)
        py = ch.lower()
        rs = rust_lower.get(code, ch)
        if py != rs:
            lower_diff[code] = {"python": py, "rust": rs}

    report = {
        "schema_version": 1,
        "ticket": "T-1545",
        "wave": "C1-unicode-differential",
        "python_version": sys.version.split()[0],
        "python_unicode_version": unicodedata.unidata_version,
        "rustc": rustc,
        "counts": {
            "python_word": len([c for c in range(0x110000)
                                if not 0xD800 <= c <= 0xDFFF and python_word(c)]),
            "rust_word": len(rust_words),
            "word_missing_in_rust": len(missing),
            "word_extra_in_rust": len(extra),
            "lower_mapping_differences": len(lower_diff),
        },
        "word_missing_samples": [f"U+{c:04X}" for c in missing[:40]],
        "word_extra_samples": [f"U+{c:04X}" for c in extra[:40]],
        "lower_diff_samples": [
            {"code": f"U+{c:04X}",
             "python": [f"U+{ord(x):04X}" for x in value["python"]],
             "rust": [f"U+{ord(x):04X}" for x in value["rust"]]}
            for c, value in list(lower_diff.items())[:20]
        ],
    }
    out = Path(args.json)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report["counts"], sort_keys=True))
    return 0 if not (missing or extra or lower_diff) else 1


if __name__ == "__main__":
    raise SystemExit(main())
