//! 1:1 port of the `fastprompter.core.silo_index` text helpers:
//! `extract_plain_text`, `extract_priority`, `contains_absolute_local_path`.
//!
//! Python `re` semantics are replicated with the `regex` crate: leftmost
//! match, greedy/lazy quantifiers. Backreferences are NOT supported by the
//! crate, so the one canon pattern that uses a backreference
//! (`(\*{1,3}|_{1,3})([^\*\n]+?)\1`) is expanded into the six literal
//! alternatives it can match, enumerated in the same order the Python
//! engine tries them (greedy `{1,3}`: length 3, 2, 1; `*` before `_`).
//! `re.sub` replacement strings used by the canon are plain group
//! references (`\1`, `\2`) or literal text, so `Regex::replace_all` with
//! `$1` matches byte for byte.

use crate::unicode_compat as uc;
use regex::Regex;
use std::sync::OnceLock;

fn bullet_prefix_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^\s*(?:[•⁃‣\-\*\+]|\d{1,4}[.)])\s+(?:\[[ xX]\]\s+)?").unwrap())
}

fn image_token_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"!\[[^\]\n]*\]\(\s*(?:[^()\s]|\([^()\s]*\))*\s*\)").unwrap())
}

fn link_token_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\[([^\]\n]*)\]\(\s*(?:[^()\s]|\([^()\s]*\))*\s*\)").unwrap())
}

/// The canon `(\*{1,3}|_{1,3})([^\*\n]+?)\1`, expanded: the text group may
/// contain `_` (it only excludes `*` and newline), and the closing run must
/// equal the opening run. Alternatives in Python enumeration order.
fn bold_italic_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(\*\*\*)([^\*\n]+?)\*\*\*|(\*\*)([^\*\n]+?)\*\*|(\*)([^\*\n]+?)\*|(___)([^\*\n]+?)___|(__)([^\*\n]+?)__|(_)([^\*\n]+?)_",
        )
        .unwrap()
    })
}

fn inline_code_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"`+([^`\n]+?)`+").unwrap())
}

fn priority_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)(?:^|[\s\[(\*])(P[0-3])(?::|[\s\]\)\*]|$)").unwrap())
}

fn remote_url_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"(?i)https?://[^\s\)\]>"'`]+"#).unwrap())
}

/// Python `re.sub` on the bold/italic pattern, expanded: group 2 of the
/// canon is the text; here the text lives in groups 2, 4, 6, 8, 10, 12.
fn bold_italic_sub(line: &str) -> String {
    let mut out = String::with_capacity(line.len());
    let mut last = 0usize;
    for caps in bold_italic_re().captures_iter(line) {
        let whole = caps.get(0).unwrap();
        let inner = (1..=12).step_by(2).find_map(|i| caps.get(i + 1));
        out.push_str(&line[last..whole.start()]);
        if let Some(g) = inner {
            out.push_str(g.as_str());
        }
        last = whole.end();
    }
    out.push_str(&line[last..]);
    out
}

/// Port of `extract_plain_text` (canon `silo_index.py`).
pub fn extract_plain_text(text: &str) -> String {
    if text.is_empty() {
        return String::new();
    }
    let mut cleaned: Vec<String> = Vec::new();
    for line in splitlines(text) {
        let cur = bullet_prefix_re().replace(line, "");
        let cur = image_token_re().replace_all(&cur, "");
        let cur = link_token_re().replace_all(&cur, "$1");
        let cur = bold_italic_sub(&cur);
        let cur = inline_code_re().replace_all(&cur, "$1");
        cleaned.push(cur.into_owned());
    }
    // Canon: " ".join(" ".join(cleaned).split()) — Python whitespace runs
    // collapse (str.split() semantics, via unicode_compat::is_space).
    let joined = cleaned.join(" ");
    let mut words: Vec<&str> = Vec::new();
    let mut start: Option<usize> = None;
    for (i, c) in joined.char_indices() {
        if uc::is_space(c) {
            if let Some(s) = start.take() {
                words.push(&joined[s..i]);
            }
        } else if start.is_none() {
            start = Some(i);
        }
    }
    if let Some(s) = start {
        words.push(&joined[s..]);
    }
    words.join(" ")
}

/// Python `str.splitlines()` boundaries: \n, \r, \r\n, \v, \f, \x1c-\x1e,
/// \x85, \u2028, \u2029.
fn splitlines(text: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let mut start = 0usize;
    let bytes = text.as_bytes();
    let mut i = 0usize;
    while i < bytes.len() {
        let c = text[i..].chars().next().unwrap();
        let is_break = matches!(
            c,
            '\n' | '\r'
                | '\u{b}'
                | '\u{c}'
                | '\u{1c}'
                | '\u{1d}'
                | '\u{1e}'
                | '\u{85}'
                | '\u{2028}'
                | '\u{2029}'
        );
        if is_break {
            out.push(&text[start..i]);
            // \r\n is one break.
            let adv = if c == '\r' && text[i + 1..].starts_with('\n') {
                2
            } else {
                c.len_utf8()
            };
            i += adv;
            start = i;
        } else {
            i += c.len_utf8();
        }
    }
    if start < text.len() {
        out.push(&text[start..]);
    }
    out
}

/// Port of `extract_priority` (canon `silo_index.py`).
pub fn extract_priority(text: &str) -> Option<String> {
    let caps = priority_re().captures(text)?;
    Some(caps.get(1).unwrap().as_str().to_uppercase())
}

/// Manual equivalent of the canon leak regex
/// `(?:(?<![A-Za-z0-9])[A-Za-z]:[\\/]|file:///|\\\\[A-Za-z0-9_.]+[\\/])`
/// (case-insensitive) — the `regex` crate has no lookbehind, so the
/// negative lookbehind is checked by hand against the preceding byte.
/// Byte-wise scan: all needles are ASCII, and ASCII bytes never occur
/// inside a multi-byte UTF-8 sequence, so no slicing/panic is possible.
fn leak_scan(masked: &str) -> bool {
    let b = masked.as_bytes();
    let n = b.len();
    let mut i = 0usize;
    while i < n {
        // [A-Za-z]:[\\/] with prev not [A-Za-z0-9]
        if i + 2 < n
            && b[i].is_ascii_alphabetic()
            && b[i + 1] == b':'
            && (b[i + 2] == b'\\' || b[i + 2] == b'/')
            && (i == 0 || !b[i - 1].is_ascii_alphanumeric())
        {
            return true;
        }
        // file:/// case-insensitive (ASCII needle, byte compare)
        if i + 8 <= n && b[i..i + 8].eq_ignore_ascii_case(b"file:///") {
            return true;
        }
        // \\[A-Za-z0-9_.]+[\\/]
        if i + 1 < n && b[i] == b'\\' && b[i + 1] == b'\\' {
            let mut j = i + 2;
            while j < n && (b[j].is_ascii_alphanumeric() || b[j] == b'_' || b[j] == b'.') {
                j += 1;
            }
            if j > i + 2 && j < n && (b[j] == b'\\' || b[j] == b'/') {
                return true;
            }
        }
        i += 1;
    }
    false
}

/// Port of `contains_absolute_local_path` (canon `silo_index.py`).
pub fn contains_absolute_local_path(text: &str) -> bool {
    if text.is_empty() {
        return false;
    }
    let masked = remote_url_re().replace_all(text, "");
    leak_scan(&masked)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn plain_text_strips_markdown() {
        assert_eq!(
            extract_plain_text("- **Bold** and [a link](https://x.co) plus `code`"),
            "Bold and a link plus code"
        );
        assert_eq!(extract_plain_text("1. ![img](a.png) done"), "done");
        assert_eq!(extract_plain_text(""), "");
        assert_eq!(
            extract_plain_text("plain   text\nnext\tline"),
            "plain text next line"
        );
        assert_eq!(extract_plain_text("- [ ] task item"), "task item");
        assert_eq!(extract_plain_text("_em_ and __strong__"), "em and strong");
    }

    #[test]
    fn bold_italic_expansion() {
        assert_eq!(bold_italic_sub("***x***"), "x");
        assert_eq!(bold_italic_sub("**x**"), "x");
        assert_eq!(bold_italic_sub("*x*"), "x");
        assert_eq!(bold_italic_sub("a *b* c"), "a b c");
        // `*` + `x*` : at index 0 no opener+text+closer works (`**` needs a
        // second closer star), but from index 1 `*x*` matches — same as
        // Python backtracking finds.
        assert_eq!(bold_italic_sub("**x*"), "*x");
    }

    #[test]
    fn priority_markers() {
        assert_eq!(extract_priority("do P1 now").as_deref(), Some("P1"));
        assert_eq!(extract_priority("[p0]").as_deref(), Some("P0"));
        assert_eq!(extract_priority("**P2**").as_deref(), Some("P2"));
        assert_eq!(extract_priority("(P3)").as_deref(), Some("P3"));
        assert_eq!(extract_priority("nothing here"), None);
        assert_eq!(extract_priority("P4 nope"), None);
        // leading letter glues: 'xP1' has no valid opener before P (x is not
        // in the class and not start) -> no match
        assert_eq!(extract_priority("xP1"), None);
    }

    #[test]
    fn absolute_path_leak() {
        assert!(contains_absolute_local_path(r"see C:\Users\x\file.txt"));
        assert!(contains_absolute_local_path("see D:/data/x"));
        assert!(contains_absolute_local_path(r"\\server\share\f"));
        assert!(contains_absolute_local_path("file:///etc/passwd"));
        assert!(!contains_absolute_local_path("https://example.com/C:/x"));
        assert!(!contains_absolute_local_path("relative/path/file.md"));
        assert!(!contains_absolute_local_path(""));
    }
}
