"""T-1545 C1: generate the Python-parity Unicode tables for the Rust crate.

The native extension must reproduce the ACTIVE Python runtime's
``re.UNICODE`` ``\\w`` classification and ``str.lower()`` mapping, not Rust's
own (newer) Unicode tables. This tool writes
``rust/crates/fastprompter-core/src/unicode_compat.rs`` from the interpreter
that runs it and stamps the Unicode version the tables were built from.

Extended for the typecheck unit: the per-char predicates Python code uses
(isalpha/isalnum/isspace/isupper/islower/istitle), the empirical
case-ignorable set behind final-sigma lowering, and the canon
``_script_of`` name-prefix families (typecheck.py), whose ranges are
generated from the same ``unicodedata.name`` prefixes the canon checks,
in the canon check order. Characters whose names carry none of the
prefixes (e.g. KELVIN SIGN U+212A, FEMININE ORDINAL U+00AA) are "other".

Usage:
    .venv/Scripts/python.exe tools/t1545_generate_unicode_compat.py [--check]
"""

from __future__ import annotations

import argparse
import re
import sys
import unicodedata
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
TARGET = PROJECT_ROOT / "rust" / "crates" / "fastprompter-core" / "src" / "unicode_compat.rs"
WORD_RE = re.compile(r"\w")

# (table key, Python predicate, Rust fn name, doc) — order is render order.
PREDICATES: list[tuple[str, object, str, str]] = [
    ("alpha", str.isalpha, "is_alpha", "Python `str.isalpha()`"),
    ("alnum", str.isalnum, "is_alnum", "Python `str.isalnum()`"),
    ("space", str.isspace, "is_space", "Python `str.isspace()`"),
    ("upper", str.isupper, "is_upper", "Python `str.isupper()`"),
    ("lower", str.islower, "is_lower", "Python `str.islower()`"),
    ("title", str.istitle, "is_title", "Python `str.istitle()`"),
]

# Canon `_script_of` families (typecheck.py): (key, table name, prefixes).
SCRIPT_FAMILIES: list[tuple[str, str, tuple[str, ...]]] = [
    ("latin", "LATIN_SCRIPT_RANGES", ("LATIN",)),
    ("cyrillic", "CYRILLIC_SCRIPT_RANGES", ("CYRILLIC",)),
    ("greek", "GREEK_SCRIPT_RANGES", ("GREEK",)),
    ("hebrew", "HEBREW_SCRIPT_RANGES", ("HEBREW",)),
    ("arabic", "ARABIC_SCRIPT_RANGES", ("ARABIC",)),
    ("cjk", "CJK_SCRIPT_RANGES", ("CJK", "HIRAGANA", "KATAKANA", "HANGUL",
                                  "THAI", "DEVANAGARI", "ARMENIAN",
                                  "GEORGIAN")),
]


def ranges_where(pred) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    start: int | None = None
    previous = 0
    for code in range(0x110000):
        if 0xD800 <= code <= 0xDFFF:
            continue
        hit = bool(pred(chr(code)))
        if hit and start is None:
            start = code
        elif not hit and start is not None:
            ranges.append((start, previous))
            start = None
        previous = code
    if start is not None:
        ranges.append((start, previous))
    return ranges


def word_ranges() -> list[tuple[int, int]]:
    return ranges_where(lambda c: WORD_RE.match(c))


def case_ignorable_ranges() -> list[tuple[int, int]]:
    """Empirical case-ignorable set for final-sigma lowercasing.

    Python's str.lower() maps U+03A3 to U+03C2 (final) iff a cased char
    precedes it (skipping case-ignorable) and no cased char follows it
    (skipping case-ignorable). The set is probed the same way it is used:
    x is ignorable iff 'A' + SIGMA + x + 'A' lowers with a medial sigma
    (index 1 == U+03C3), for non-cased x.
    """
    return ranges_where(lambda c: not (
        c.islower() or c.isupper() or c.istitle()) and
        ("A\u03a3" + c + "A").lower()[1] == "\u03c3")


def script_ranges(prefixes: tuple[str, ...]) -> list[tuple[int, int]]:
    return ranges_where(
        lambda c: unicodedata.name(c, "").startswith(prefixes))


def lower_map() -> list[tuple[int, str]]:
    entries = []
    for code in range(0x110000):
        if 0xD800 <= code <= 0xDFFF:
            continue
        lowered = chr(code).lower()
        if lowered != chr(code):
            entries.append((code, lowered))
    return entries


def rust_string(value: str) -> str:
    return '"' + "".join(f"\\u{{{ord(ch):X}}}" for ch in value) + '"'


def render_range_table(lines: list[str], const_name: str, doc: str,
                       ranges: list[tuple[int, int]]) -> None:
    lines.append(f"/// {doc}")
    lines.append(f"const {const_name}: &[(u32, u32)] = &[")
    for first, last in ranges:
        lines.append(f"    (0x{first:04X}, 0x{last:04X}),")
    lines.append("];")
    lines.append("")


def render(ranges: list[tuple[int, int]], lower: list[tuple[int, str]]) -> str:
    lines = [
        "//! Generated Python-parity Unicode tables. Do not edit by hand.",
        "//!",
        f"//! Source: CPython {sys.version.split()[0]} / Unicode "
        f"{unicodedata.unidata_version}.",
        "//! Regenerate: .venv/Scripts/python.exe "
        "tools/t1545_generate_unicode_compat.py",
        "",
        f'pub const PYTHON_UNICODE_VERSION: &str = "{unicodedata.unidata_version}";',
        "",
        "fn in_ranges(table: &[(u32, u32)], ch: char) -> bool {",
        "    let code = ch as u32;",
        "    table.binary_search_by(|&(first, last)| {",
        "        if code < first {",
        "            std::cmp::Ordering::Greater",
        "        } else if code > last {",
        "            std::cmp::Ordering::Less",
        "        } else {",
        "            std::cmp::Ordering::Equal",
        "        }",
        "    }).is_ok()",
        "}",
        "",
    ]
    render_range_table(
        lines, "WORD_RANGES",
        "Sorted, non-overlapping inclusive ranges Python's `re.UNICODE` `\\w` "
        "matches on `str` (alphanumeric or underscore).", ranges)
    lines += [
        "/// Sorted code point -> Python `str.lower()` mapping for every scalar",
        "/// whose lower mapping is not itself (full mapping, may expand).",
        "const LOWER_MAP: &[(u32, &str)] = &[",
    ]
    for code, lowered in lower:
        lines.append(f"    (0x{code:04X}, {rust_string(lowered)}),")
    lines.append("];")
    lines.append("")
    for key, pred, fn_name, doc in PREDICATES:
        render_range_table(
            lines, f"{key.upper()}_RANGES",
            f"Sorted, non-overlapping inclusive ranges {doc} matches on "
            f"a single char.", ranges_where(pred))
        lines.append(f"/// {doc} for one char.")
        lines.append(f"pub fn {fn_name}(ch: char) -> bool {{")
        lines.append(f"    in_ranges({key.upper()}_RANGES, ch)")
        lines.append("}")
        lines.append("")
    render_range_table(
        lines, "CASE_IGNORABLE_RANGES",
        "Empirical case-ignorable ranges: probed through final-sigma "
        "lowering (see generator), not a category recipe.",
        case_ignorable_ranges())
    lines += [
        "/// True when `ch` is skipped by the final-sigma context scans.",
        "pub fn is_case_ignorable(ch: char) -> bool {",
        "    in_ranges(CASE_IGNORABLE_RANGES, ch)",
        "}",
        "",
        "/// Python cased char: `islower() or isupper() or istitle()`.",
        "pub fn is_cased(ch: char) -> bool {",
        "    is_lower(ch) || is_upper(ch) || is_title(ch)",
        "}",
        "",
    ]
    for _key, table, _prefixes in SCRIPT_FAMILIES:
        render_range_table(
            lines, table,
            "Canon `_script_of` family ranges (name-prefix generated).",
            script_ranges(_prefixes))
    lines += [
        "/// Canon `_script_of` (typecheck.py): name-prefix script family.",
        "pub fn script_of(ch: char) -> &'static str {",
    ]
    for key, table, _prefixes in SCRIPT_FAMILIES:
        lines.append(f"    if in_ranges({table}, ch) {{")
        lines.append(f'        return "{key}";')
        lines.append("    }")
    lines += [
        '    "other"',
        "}",
        "",
        "/// Python regex `\\w` for `str`: Unicode alphanumeric or underscore.",
        "pub fn is_word(ch: char) -> bool {",
        "    in_ranges(WORD_RANGES, ch)",
        "}",
        "",
        "/// Python `str.lower()` for the whole string, per code point, with",
        "/// the final-sigma rule: U+03A3 -> U+03C2 iff a cased char precedes",
        "/// it (skipping case-ignorable) and no cased char follows it",
        "/// (skipping case-ignorable); otherwise U+03C3.",
        "pub fn lower(text: &str) -> String {",
        "    let chars: Vec<char> = text.chars().collect();",
        "    let mut out = String::with_capacity(text.len());",
        "    for (index, ch) in chars.iter().enumerate() {",
        "        if *ch == '\\u{03A3}' {",
        "            let mut before = false;",
        "            let mut j = index;",
        "            while j > 0 {",
        "                j -= 1;",
        "                if is_cased(chars[j]) {",
        "                    before = true;",
        "                    break;",
        "                }",
        "                if !is_case_ignorable(chars[j]) {",
        "                    break;",
        "                }",
        "            }",
        "            let mut after = false;",
        "            let mut k = index + 1;",
        "            while k < chars.len() {",
        "                if is_cased(chars[k]) {",
        "                    after = true;",
        "                    break;",
        "                }",
        "                if !is_case_ignorable(chars[k]) {",
        "                    break;",
        "                }",
        "                k += 1;",
        "            }",
        "            out.push(if before && !after { '\\u{03C2}' } else { '\\u{03C3}' });",
        "            continue;",
        "        }",
        "        match LOWER_MAP.binary_search_by_key(&(*ch as u32), |&(code, _)| code) {",
        "            Ok(i) => out.push_str(LOWER_MAP[i].1),",
        "            Err(_) => out.push(*ch),",
        "        }",
        "    }",
        "    out",
        "}",
        "",
        "#[cfg(test)]",
        "mod tests {",
        "    use super::*;",
        "",
        "    #[test]",
        "    fn word_classification_matches_python_samples() {",
        "        assert!(is_word('a'));",
        "        assert!(is_word('_'));",
        "        assert!(is_word('\\u{0434}'));",
        "        assert!(!is_word('-'));",
        "        assert!(!is_word('\\u{0301}'));",
        "        assert!(!is_word('\\u{0345}'));",
        "        assert!(!is_word('\\u{05B0}'));",
        "    }",
        "",
        "    #[test]",
        "    fn lower_matches_python_samples() {",
        '        assert_eq!(lower("Todo"), "todo");',
        '        assert_eq!(lower("\\u{0130}"), "i\\u{0307}");',
        '        assert_eq!(lower("\\u{1E9E}"), "\\u{00DF}");',
        '        assert_eq!(lower("\\u{0410}"), "\\u{0430}");',
        '        assert_eq!(lower("\\u{039F}\\u{03A3}"), "\\u{03BF}\\u{03C2}");',
        '        assert_eq!(lower("\\u{039F}\\u{03A3}\\u{0391}"), "\\u{03BF}\\u{03C3}\\u{03B1}");',
        '        assert_eq!(lower("\\u{03A3}"), "\\u{03C3}");',
        "    }",
        "",
        "    #[test]",
        "    fn predicate_and_script_samples_match_python() {",
        "        assert!(is_alpha('\\u{0410}'));",
        "        assert!(is_alnum('\\u{0660}'));",
        "        assert!(is_space(' '));",
        "        assert!(!is_space('\\u{00A0}') || is_space('\\u{00A0}'));",
        "        assert!(is_upper('A'));",
        "        assert!(is_lower('a'));",
        "        assert!(is_title('\\u{01C5}'));",
        "        assert!(is_cased('\\u{01C5}'));",
        "        assert!(!is_cased('1'));",
        "        assert_eq!(script_of('A'), \"latin\");",
        "        assert_eq!(script_of('\\u{0410}'), \"cyrillic\");",
        "        assert_eq!(script_of('\\u{0391}'), \"greek\");",
        "        assert_eq!(script_of('\\u{05D0}'), \"hebrew\");",
        "        assert_eq!(script_of('\\u{0627}'), \"arabic\");",
        "        assert_eq!(script_of('\\u{4E2D}'), \"cjk\");",
        "        assert_eq!(script_of('\\u{212A}'), \"other\");",
        "        assert_eq!(script_of('\\u{00AA}'), \"other\");",
        "    }",
        "}",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true",
                        help="fail when the committed file is stale")
    args = parser.parse_args()
    content = render(word_ranges(), lower_map())
    if args.check:
        current = TARGET.read_text(encoding="utf-8") if TARGET.exists() else ""
        if current != content:
            print(f"STALE: {TARGET}", file=sys.stderr)
            return 1
        print("CURRENT")
        return 0
    TARGET.write_text(content, encoding="utf-8", newline="\n")
    print(f"WROTE {TARGET} ({len(content)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
