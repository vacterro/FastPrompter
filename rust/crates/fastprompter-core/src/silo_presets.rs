//! 1:1 port of the pure naming slice of `fastprompter.core.silo_presets`
//! (T-1587): `label_for`.
//!
//! What stays Python by design: `presets_dir`, `load_presets` and the
//! `_CACHE` (resource-path lookup, directory listing, file reads).
//!
//! Parity notes — `os.path` (ntpath, the supported host) and `re`
//! semantics reproduced exactly:
//! - `os.path.basename`: everything after the last `/` or `\`.
//! - `os.path.splitext`: root is everything before the LAST `.` in
//!   the basename, except leading dots of the basename never start
//!   an extension (`.hidden.md` -> root `.hidden`; `..md` -> `..md`;
//!   `.md` -> `.md`). The extension is dropped; the root is kept.
//! - `_ORDER_PREFIX = ^\d+[_\-. ]+` with `re`: `\d` on a `str` pattern
//!   is exactly Unicode category Nd (verified against
//!   `unicodedata.category` for CPython 3.12 / Unicode 15.0.0 — the
//!   same version `unicode_compat` pins). The trailing class is
//!   `_`, `-`, `.`, and the ASCII space U+0020 ONLY (not `\s`).
//!   The substitution is anchored and runs once.
//! - `replace("_", " ")` then `.strip()` — Python whitespace strip
//!   (`unicode_compat::is_space` plus ASCII whitespace and the C0
//!   separators), matching `text_stats`/`silo_export`.
//! - Empty result falls back to the full basename (canon `or
//!   os.path.basename(filename)`).

use crate::unicode_compat as uc;

const DECIMAL_DIGIT_RANGES: &[(u32, u32)] = &[
    (0x30, 0x39),
    (0x660, 0x669),
    (0x6F0, 0x6F9),
    (0x7C0, 0x7C9),
    (0x966, 0x96F),
    (0x9E6, 0x9EF),
    (0xA66, 0xA6F),
    (0xAE6, 0xAEF),
    (0xB66, 0xB6F),
    (0xBE6, 0xBEF),
    (0xC66, 0xC6F),
    (0xCE6, 0xCEF),
    (0xD66, 0xD6F),
    (0xDE6, 0xDEF),
    (0xE50, 0xE59),
    (0xED0, 0xED9),
    (0xF20, 0xF29),
    (0x1040, 0x1049),
    (0x1090, 0x1099),
    (0x17E0, 0x17E9),
    (0x1810, 0x1819),
    (0x1946, 0x194F),
    (0x19D0, 0x19D9),
    (0x1A80, 0x1A89),
    (0x1A90, 0x1A99),
    (0x1B50, 0x1B59),
    (0x1BB0, 0x1BB9),
    (0x1C40, 0x1C49),
    (0x1C50, 0x1C59),
    (0xA620, 0xA629),
    (0xA8D0, 0xA8D9),
    (0xA900, 0xA909),
    (0xA9D0, 0xA9D9),
    (0xA9F0, 0xA9F9),
    (0xAA50, 0xAA59),
    (0xABF0, 0xABF9),
    (0xFF10, 0xFF19),
    (0x104A0, 0x104A9),
    (0x10D30, 0x10D39),
    (0x11066, 0x1106F),
    (0x110F0, 0x110F9),
    (0x11136, 0x1113F),
    (0x111D0, 0x111D9),
    (0x112F0, 0x112F9),
    (0x11450, 0x11459),
    (0x114D0, 0x114D9),
    (0x11650, 0x11659),
    (0x116C0, 0x116C9),
    (0x11730, 0x11739),
    (0x118E0, 0x118E9),
    (0x11950, 0x11959),
    (0x11C50, 0x11C59),
    (0x11D50, 0x11D59),
    (0x11DA0, 0x11DA9),
    (0x11F50, 0x11F59),
    (0x16A60, 0x16A69),
    (0x16AC0, 0x16AC9),
    (0x16B50, 0x16B59),
    (0x1D7CE, 0x1D7FF),
    (0x1E140, 0x1E149),
    (0x1E2F0, 0x1E2F9),
    (0x1E4F0, 0x1E4F9),
    (0x1E950, 0x1E959),
    (0x1FBF0, 0x1FBF9),
];

fn is_decimal_digit(c: char) -> bool {
    let cp = c as u32;
    DECIMAL_DIGIT_RANGES
        .binary_search_by(|&(lo, hi)| {
            if cp < lo {
                std::cmp::Ordering::Greater
            } else if cp > hi {
                std::cmp::Ordering::Less
            } else {
                std::cmp::Ordering::Equal
            }
        })
        .is_ok()
}

fn is_py_space(c: char) -> bool {
    matches!(c, '\t'..='\r' | '\u{1c}'..=' ') || (c > '\u{7f}' && uc::is_space(c))
}

/// ntpath `splitdrive` length: `X:` (any single char) at the start,
/// or the UNC prefix `sep sep server sep share` (both separator
/// kinds; `\\?\C:` included). Mirrors the path_safety drive rule.
fn drive_len(path: &str) -> usize {
    let mut chars = path.char_indices();
    let Some((_, first)) = chars.next() else {
        return 0;
    };
    let Some((second_idx, second)) = chars.next() else {
        return 0;
    };
    let sep = |c: char| c == '\\' || c == '/';
    if sep(first) {
        if !sep(second) {
            return 0;
        }
        // UNC: consume server up to next sep, then share up to next sep.
        let rest_start = second_idx + second.len_utf8();
        let rest = &path[rest_start..];
        let Some(srv_end) = rest.find(|c| c == '/' || c == '\\') else {
            return path.len();
        };
        let share_start = rest_start + srv_end + 1;
        let share = &path[share_start..];
        return match share.find(|c| c == '/' || c == '\\') {
            Some(end) => share_start + end,
            None => path.len(),
        };
    }
    if second == ':' {
        return second_idx + 1;
    }
    0
}

/// ntpath `basename`: splitdrive tail, then after the last separator.
fn basename(path: &str) -> &str {
    let tail = &path[drive_len(path)..];
    match tail.rfind(|c| c == '/' || c == '\\') {
        Some(idx) => &tail[idx + 1..],
        None => tail,
    }
}

/// ntpath `splitext` root: before the last `.`, where leading dots
/// of the basename never start an extension.
fn splitext_root(base: &str) -> &str {
    let bytes = base.as_bytes();
    let mut i = bytes.len();
    while i > 0 {
        i -= 1;
        if bytes[i] == b'.' {
            if bytes[..i].iter().all(|&b| b == b'.') {
                return base;
            }
            return &base[..i];
        }
    }
    base
}

/// `label_for(filename)`: `03_Bullet list.md` -> `Bullet list`.
pub fn label_for(filename: &str) -> String {
    let base = basename(filename);
    let mut stem = splitext_root(base).to_string();

    // _ORDER_PREFIX: ^\d+[_\-. ]+  (Unicode Nd digits, one sub).
    let chars: Vec<char> = stem.chars().collect();
    let mut i = 0;
    while i < chars.len() && is_decimal_digit(chars[i]) {
        i += 1;
    }
    if i > 0 {
        let mut j = i;
        while j < chars.len()
            && matches!(chars[j], '_' | '-' | '.' | ' ')
        {
            j += 1;
        }
        if j > i {
            stem = chars[j..].iter().collect();
        }
    }

    let replaced: String = stem.chars().map(|c| if c == '_' { ' ' } else { c }).collect();
    let label: String = replaced.trim_matches(is_py_space).to_string();
    if label.is_empty() {
        base.to_string()
    } else {
        label
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shipped_labels_match_canon() {
        assert_eq!(label_for("03_Bullet list.md"), "Bullet list");
        assert_eq!(label_for("10_Table.md"), "Table");
        assert_eq!(label_for("plain.md"), "plain");
        assert_eq!(label_for("01_TODO.md"), "TODO");
        assert_eq!(label_for("03_.md"), "03_.md");
        assert_eq!(label_for("1.md"), "1");
    }

    #[test]
    fn unicode_decimal_prefix_strips() {
        assert_eq!(label_for("\u{663}_x.md"), "x");
        assert_eq!(label_for("\u{ff11}\u{ff12}_x.md"), "x");
        assert_eq!(label_for("\u{b2}_x.md"), "\u{b2} x");
    }
}
