//! 1:1 port of the pure text slice of `fastprompter.core.silo_export`
//! (T-1586): `title_from` (the `_MARKERS` leading-strip + header/prose
//! title pick) and `drag_stem` (illegal-char substitution, whitespace
//! joining, `strip(" .")` and the 60-char cap).
//!
//! What stays Python by design: `drag_filename`'s timestamp formatting
//! (`datetime` arithmetic), `scratch_dir`, `_prune` and
//! `write_drag_file` (filesystem).
//!
//! Parity notes — Python semantics reproduced exactly:
//! - `_MARKERS = ^(?:[\s>#*\-•]+|\[[ xX]\]\s*)+` is a repeated group,
//!   not an alternation: handles `- [ ] buy`, `[ ][x] a`, `>[x]a`.
//!   `\s` is Python Unicode whitespace (`unicode_compat::is_space`
//!   plus ASCII whitespace and the C0 separators, as in `text_stats`).
//!   The checkbox arm is exactly `[`, one of ` space|x|X`, `]`,
//!   then `\s*`.
//! - `str.splitlines()` splits on `\n`, `\r`, `\r\n`, `\v`, `\f`,
//!   `\x1c`-`\x1e`, `\x85`, `\u2028`, `\u2029`. The port splits on the
//!   same set, with `\r\n` consumed as one break. (`\x1f` and `\x85`
//!   differ: `\x1f` is NOT a line break in Python 3.12 splitlines —
//!   verified against the canon. The set above is the exact one.)
//! - `_ILLEGAL` replaces `[\\/:*?"<>|\x00-\x1f]` with `_` (`\x7f` DEL
//!   is NOT replaced — verified against the canon).
//! - Header test is `line.lstrip().startswith("#")` on the ORIGINAL
//!   line (Python whitespace lstrip), and the returned header is the
//!   marker-stripped, `.strip()`ed line in full; a prose line yields
//!   its first three `split()` words joined by single spaces.
//! - `drag_stem` mirrors `" ".join(stem.split()).strip(" .")[:60]`:
//!   split on Python whitespace runs, join with one space, strip
//!   leading/trailing ` ` and `.` (NOT other whitespace — the join
//!   already removed it), then truncate to 60 codepoints. Empty stem
//!   falls back to `"silo"` exactly as the canon's caller does; the
//!   fallback lives here so both backends share one shape.

use crate::unicode_compat as uc;

const MAX_STEM: usize = 60;

/// Python whitespace test shared with `text_stats::word_count`:
/// ASCII whitespace + C0 separators are space; other ASCII is not;
/// everything above ASCII delegates to the Unicode tables.
fn is_py_space(c: char) -> bool {
    matches!(c, '\t'..='\r' | '\u{1c}'..=' ') || (c > '\u{7f}' && uc::is_space(c))
}

/// Python `str.strip()` (both ends) over the whitespace set above.
fn py_strip(s: &str) -> &str {
    s.trim_matches(is_py_space)
}

/// Python `str.lstrip()` equivalent.
fn py_lstrip(s: &str) -> &str {
    s.trim_start_matches(is_py_space)
}

/// One marker-group match at `chars[start..]`: either a run of
/// `[\s>#*\-•]` or a checkbox `\[[ xX]\]\s*`. Returns the end index
/// (exclusive) or `None` when neither arm matches at `start`.
fn marker_group_end(chars: &[char], start: usize) -> Option<usize> {
    let c = chars[start];
    if c == '['
        && chars
            .get(start + 1)
            .is_some_and(|&n| n == ' ' || n == 'x' || n == 'X')
        && chars.get(start + 2) == Some(&']')
    {
        let mut i = start + 3;
        while chars.get(i).is_some_and(|&n| is_py_space(n)) {
            i += 1;
        }
        return Some(i);
    }
    if is_py_space(c) || matches!(c, '>' | '#' | '*' | '-' | '\u{2022}') {
        let mut i = start;
        while chars
            .get(i)
            .is_some_and(|&n| is_py_space(n) || matches!(n, '>' | '#' | '*' | '-' | '\u{2022}'))
        {
            i += 1;
        }
        return Some(i);
    }
    None
}

/// `_MARKERS.sub("", line)`: strip zero or more marker groups from
/// the start of the line. Zero groups is an identity match (the canon
/// regex uses `+` on the group, so a non-matching line is unchanged —
/// the substitution is a no-op there, same result).
fn strip_markers(line: &str) -> String {
    let chars: Vec<char> = line.chars().collect();
    let mut i = 0;
    while i < chars.len() {
        match marker_group_end(&chars, i) {
            Some(next) if next > i => i = next,
            _ => break,
        }
    }
    chars[i..].iter().collect()
}

/// Python `str.splitlines()` boundaries: `\n`, `\r`, `\r\n` (one
/// break), `\v` (0x0B), `\f` (0x0C), `\x1c`, `\x1d`, `\x1e`, `\x85`,
/// `\u2028`, `\u2029`. Yields slices without the break characters.
fn splitlines(text: &str) -> Vec<&str> {
    let mut lines = Vec::new();
    let mut start = 0usize;
    let bytes = text.as_bytes();
    let mut i = 0usize;
    while i < bytes.len() {
        let b = bytes[i];
        let is_break = matches!(b, b'\n' | b'\r' | 0x0B | 0x0C | 0x1C..=0x1E);
        if is_break {
            lines.push(&text[start..i]);
            i += 1;
            if b == b'\r' && bytes.get(i) == Some(&b'\n') {
                i += 1;
            }
            start = i;
            continue;
        }
        // Multi-byte breaks: U+0085, U+2028, U+2029 (UTF-8 lead bytes).
        if b == 0xC2 && bytes.get(i + 1) == Some(&0x85) {
            lines.push(&text[start..i]);
            i += 2;
            start = i;
            continue;
        }
        if b == 0xE2
            && bytes.get(i + 1) == Some(&0x80)
            && matches!(bytes.get(i + 2), Some(&0xA8) | Some(&0xA9))
        {
            lines.push(&text[start..i]);
            i += 3;
            start = i;
            continue;
        }
        i += 1;
    }
    if start < text.len() {
        lines.push(&text[start..]);
    }
    lines
}

/// `_title_from(text)` (canon `text or ""` included).
pub fn title_from(text: Option<&str>) -> String {
    let text = text.unwrap_or("");
    for line in splitlines(text) {
        let owned = strip_markers(line);
        let stripped = py_strip(&owned);
        if !stripped.is_empty() {
            if py_lstrip(line).starts_with('#') {
                return stripped.to_string();
            }
            // `split()` on the Python whitespace set (Rust's
            // `split_whitespace` differs on U+001C-U+001F etc.).
            let words = py_split_words(stripped);
            return words.iter().take(3).cloned().collect::<Vec<_>>().join(" ");
        }
    }
    String::new()
}

/// `str.split()` on the Python whitespace set (runs collapsed).
fn py_split_words(s: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let mut cur = String::new();
    for c in s.chars() {
        if is_py_space(c) {
            if !cur.is_empty() {
                out.push(std::mem::take(&mut cur));
            }
        } else {
            cur.push(c);
        }
    }
    if !cur.is_empty() {
        out.push(cur);
    }
    out
}

/// Illegal-for-Windows replacement set `[\\/:*?"<>|\x00-\x1f]`.
fn is_illegal(c: char) -> bool {
    matches!(
        c,
        '\\' | '/' | ':' | '*' | '?' | '"' | '<' | '>' | '|' | '\u{0}'..='\u{1f}'
    )
}

/// `drag_filename` stem computation (timestamp stays in Python):
/// `_ILLEGAL.sub("_", title)`, whitespace-join, `strip(" ._")`,
/// `[:60]`, `"silo"` fallback.
pub fn drag_stem(text: Option<&str>) -> String {
    let title = title_from(text);
    let replaced: String = title
        .chars()
        .map(|c| if is_illegal(c) { '_' } else { c })
        .collect();
    let joined = py_split_words(&replaced).join(" ");
    let stripped = joined.trim_matches(|c| c == ' ' || c == '.' || c == '_');
    let truncated: String = stripped.chars().take(MAX_STEM).collect();
    if truncated.is_empty() {
        "silo".to_string()
    } else {
        truncated
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn header_and_prose_titles_match_canon() {
        assert_eq!(
            title_from(Some("# Fix the parser\n\nbody")),
            "Fix the parser"
        );
        assert_eq!(
            title_from(Some("alpha beta gamma delta")),
            "alpha beta gamma"
        );
        assert_eq!(title_from(Some("- [ ] buy milk today")), "buy milk today");
        assert_eq!(title_from(Some("")), "");
        assert_eq!(title_from(None), "");
        assert_eq!(title_from(Some("\n\n   \n")), "");
        assert_eq!(title_from(Some("[x] done task words")), "done task words");
        assert_eq!(
            title_from(Some("> > quoted words here")),
            "quoted words here"
        );
    }

    #[test]
    fn stem_sanitizes_and_falls_back() {
        assert_eq!(drag_stem(Some("# a/b\\c:d")), "a_b_c_d");
        assert_eq!(drag_stem(Some("")), "silo");
        assert_eq!(drag_stem(Some("...")), "silo");
    }
}
