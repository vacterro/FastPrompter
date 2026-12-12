//! Typo-check scan: a 1:1 port of `fastprompter.core.typecheck.find_unknown`.
//!
//! One batch crossing does the whole document: the URL/e-mail skip ranges
//! (the canon's two `finditer` passes), the `iter_tokens` linear scan
//! (fence toggle, inline-code jumps, identifier glue) and the
//! `Dictionary.unknown` rules (checkable normalisation, per-script coverage
//! threshold, contraction fallback). Character comparisons use the
//! generated Python-parity tables in `unicode_compat` (Unicode 15.0), and
//! all offsets are Unicode scalar (Python `str`) indices, as `Vec<char>`
//! positions.
//!
//! The dictionary arrives as a snapshot: the pool words and the cached
//! per-script counts of the canon `Dictionary`, exactly the state
//! `unknown` reads.

use std::collections::{HashMap, HashSet};

use crate::unicode_compat as uc;

const MIN_SCRIPT_WORDS: i64 = 2000;
const RIGHT_SINGLE_QUOTATION: char = '\u{2019}';

/// Canon `_IDENT_GLUE`: `set("._-#/@\\~[]")`.
fn is_ident_glue(ch: char) -> bool {
    matches!(
        ch,
        '.' | '_' | '-' | '#' | '/' | '@' | '\\' | '~' | '[' | ']'
    )
}

/// Python `str.isupper()` for a whole word: at least one cased char and
/// every cased char uppercase (cased = lower/upper/title per char).
fn word_is_upper(chars: &[char]) -> bool {
    let mut any_cased = false;
    for &ch in chars {
        if uc::is_cased(ch) {
            any_cased = true;
            if !uc::is_upper(ch) {
                return false;
            }
        }
    }
    any_cased
}

/// Canon `checkable`: the normalised lookup form, or None to never judge.
/// Returns the lowercased word with U+2019 folded to ASCII apostrophe.
/// ASCII words take a table-free fast path (the overwhelmingly common
/// case); it is exactly the general rules restricted to ASCII cased
/// chars (A-Z / a-z).
fn checkable(chars: &[char]) -> Option<String> {
    if chars.len() < 2 {
        return None;
    }
    if chars.iter().all(|c| c.is_ascii()) {
        let mut any_cased = false;
        let mut all_upper = true;
        for &c in chars {
            if c.is_ascii_alphabetic() {
                any_cased = true;
                if !c.is_ascii_uppercase() {
                    all_upper = false;
                    break;
                }
            }
        }
        if any_cased && all_upper {
            return None;
        }
        if chars[0].is_ascii_lowercase() && chars[1..].iter().any(|c| c.is_ascii_uppercase()) {
            return None;
        }
        return Some(chars.iter().map(|c| c.to_ascii_lowercase()).collect());
    }
    if word_is_upper(chars) {
        return None;
    }
    // Mixed case beyond a capitalised first letter is an identifier.
    if uc::is_lower(chars[0]) && chars[1..].iter().any(|&c| uc::is_upper(c)) {
        return None;
    }
    let word: String = chars.iter().collect();
    Some(uc::lower(&word).replace(RIGHT_SINGLE_QUOTATION, "'"))
}

/// Canon `Dictionary.unknown` against a pool/script-count snapshot.
fn unknown(word: &[char], pool: &HashSet<&str>, script_counts: &HashMap<&str, i64>) -> bool {
    let Some(norm) = checkable(word) else {
        return false;
    };
    let Some(first) = norm.chars().next() else {
        return false;
    };
    let script = uc::script_of(first);
    if script_counts.get(script).copied().unwrap_or(0) < MIN_SCRIPT_WORDS {
        return false;
    }
    if pool.contains(norm.as_str()) {
        return false;
    }
    // Contraction fallback: "don't" -> "dont" may live in the pool.
    if norm.contains('\'') {
        let stripped: String = norm.chars().filter(|&c| c != '\'').collect();
        if !stripped.is_empty() && pool.contains(stripped.as_str()) {
            return false;
        }
    }
    true
}

/// True when position `pos` is a regex `\b` boundary over `chars`.
fn is_boundary(chars: &[char], pos: usize) -> bool {
    let left = pos > 0 && uc::is_word(chars[pos - 1]);
    let right = pos < chars.len() && uc::is_word(chars[pos]);
    left != right
}

/// ASCII case-insensitive literal match (canon `(?i)`), honouring the one
/// non-ASCII fold Python's re applies inside these literals: U+017F
/// (LATIN SMALL LETTER LONG S) matches 's'/'S'.
fn ascii_ci_eq(a: char, b: char) -> bool {
    if a == b {
        return true;
    }
    let (a, b) = (
        if a == '\u{017F}' { 's' } else { a },
        if b == '\u{017F}' { 's' } else { b },
    );
    a.eq_ignore_ascii_case(&b)
}

fn ci_prefix_at(chars: &[char], pos: usize, literal: &str) -> bool {
    pos + literal.len() <= chars.len()
        && literal
            .chars()
            .enumerate()
            .all(|(offset, want)| ascii_ci_eq(chars[pos + offset], want))
}

/// One `_URL_RE` attempt at `pos`: `(?i)\b(?:https?://|ftp://|www\.)\S+`.
/// The trailing `\S+` is mandatory and greedy, so a match is deterministic
/// once a prefix matches: consume to the next Python-space char.
fn url_match_at(chars: &[char], pos: usize) -> Option<usize> {
    if !is_boundary(chars, pos) {
        return None;
    }
    for literal in ["https://", "http://", "ftp://", "www."] {
        if ci_prefix_at(chars, pos, literal) {
            let start = pos + literal.len();
            let mut end = start;
            while end < chars.len() && !uc::is_space(chars[end]) {
                end += 1;
            }
            if end > start {
                return Some(end);
            }
        }
    }
    None
}

fn is_local_char(ch: char) -> bool {
    // [\w.+-]
    uc::is_word(ch) || ch == '.' || ch == '+' || ch == '-'
}

fn is_label_char(ch: char) -> bool {
    // [\w-]
    uc::is_word(ch) || ch == '-'
}

/// One `_EMAIL_RE` attempt at `pos` (`\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b`),
/// reproducing the regex backtracking order (greedy labels, greedy group
/// count, then the final `\b`). Non-final labels are pinned by their dot,
/// so backtracking only ever shortens the final label or drops trailing
/// groups. Returns `(match_end, local_run_end)`; the run end lets the
/// scan memoise failures over one local-part run (an attempt starting
/// inside the same run reaches the same `@` and the same domain).
fn email_match_at(chars: &[char], pos: usize) -> (Option<usize>, usize) {
    let n = chars.len();
    let mut local_end = pos;
    while local_end < n && is_local_char(chars[local_end]) {
        local_end += 1;
    }
    if local_end == pos || local_end >= n || chars[local_end] != '@' {
        return (None, local_end);
    }
    let first_start = local_end + 1;
    let mut first_end = first_start;
    while first_end < n && is_label_char(chars[first_end]) {
        first_end += 1;
    }
    if first_end == first_start {
        return (None, local_end);
    }
    // Dot-separated label runs after the first label: (dot, start, end).
    let mut segments: Vec<(usize, usize)> = Vec::new();
    let mut cursor = first_end;
    while cursor < n && chars[cursor] == '.' {
        let start = cursor + 1;
        let mut end = start;
        while end < n && is_label_char(chars[end]) {
            end += 1;
        }
        if end == start {
            break;
        }
        segments.push((start, end));
        cursor = end;
    }
    // Greedy group count first, then greedy final-label length, subject
    // to the trailing \b (segments walked in backtracking order).
    for idx in (0..segments.len()).rev() {
        let (start, end) = segments[idx];
        let mut candidate = end;
        while candidate > start {
            if is_boundary(chars, candidate) {
                return (Some(candidate), local_end);
            }
            candidate -= 1;
        }
    }
    (None, local_end)
}

/// All `finditer` ranges of the canon URL and e-mail patterns, merged and
/// sorted exactly like the canon's `skip.sort()` (start, then end).
fn skip_ranges(chars: &[char]) -> Vec<(usize, usize)> {
    let n = chars.len();
    let mut ranges: Vec<(usize, usize)> = Vec::new();
    let mut pos = 0;
    while pos < n {
        match url_match_at(chars, pos) {
            Some(end) => {
                ranges.push((pos, end));
                pos = end.max(pos + 1);
            }
            None => pos += 1,
        }
    }
    let mut failed_runs: HashSet<usize> = HashSet::new();
    let mut pos = 0;
    while pos < n {
        if !is_boundary(chars, pos) {
            pos += 1;
            continue;
        }
        let (end, local_end) = email_match_at(chars, pos);
        match end {
            Some(end) => {
                ranges.push((pos, end));
                pos = end.max(pos + 1);
            }
            None => {
                if !failed_runs.insert(local_end) {
                    // Same local run already failed at an earlier start;
                    // this start reaches the identical `@`/domain state.
                    pos += 1;
                    continue;
                }
                pos += 1;
            }
        }
    }
    ranges.sort_unstable();
    ranges
}

/// The 1:1 `iter_tokens` scan fused with `unknown` (the canon
/// `find_unknown` loop). `limit` is the canon append-then-break cap:
/// `max(limit, 1)` hits at most, so `limit <= 0` still yields one hit.
pub fn find_unknown(
    text: &str,
    pool: &[&str],
    script_counts: &[(String, i64)],
    limit: i64,
) -> Vec<(String, usize, usize)> {
    let chars: Vec<char> = text.chars().collect();
    let n = chars.len();
    let pool: HashSet<&str> = pool.iter().copied().collect();
    let script_counts: HashMap<&str, i64> = script_counts
        .iter()
        .map(|(key, value)| (key.as_str(), *value))
        .collect();
    let cap = limit.max(1) as usize;
    let mut out: Vec<(String, usize, usize)> = Vec::new();
    if n == 0 {
        return out;
    }
    let skip = skip_ranges(&chars);
    let mut fence = false;
    let mut i = 0usize;
    let mut skip_idx = 0usize;
    while i < n {
        while skip_idx < skip.len() && i >= skip[skip_idx].1 {
            skip_idx += 1;
        }
        if skip_idx < skip.len() && skip[skip_idx].0 <= i && i < skip[skip_idx].1 {
            i = skip[skip_idx].1;
            continue;
        }
        let ch = chars[i];
        if ch == '`' {
            let mut j = i;
            while j < n && chars[j] == '`' {
                j += 1;
            }
            let ticks = j - i;
            if ticks >= 3 {
                fence = !fence;
                i = j;
                continue;
            }
            if !fence {
                // Inline code: jump past the matching closing run (the
                // first run of at least `ticks` backticks from `j`).
                let mut close: Option<usize> = None;
                let mut k = j;
                while k < n {
                    if chars[k] == '`' {
                        let run_start = k;
                        while k < n && chars[k] == '`' {
                            k += 1;
                        }
                        if k - run_start >= ticks {
                            close = Some(run_start);
                            break;
                        }
                    } else {
                        k += 1;
                    }
                }
                i = close.map_or(n, |c| c + ticks);
                continue;
            }
            i = j;
            continue;
        }
        if fence {
            i += 1;
            continue;
        }
        if !uc::is_alpha(ch) {
            i += 1;
            continue;
        }
        let mut j = i;
        while j < n
            && (uc::is_alpha(chars[j]) || chars[j] == '\'' || chars[j] == RIGHT_SINGLE_QUOTATION)
        {
            j += 1;
        }
        let before = if i > 0 { Some(chars[i - 1]) } else { None };
        let after = if j < n { Some(chars[j]) } else { None };
        if before.is_some_and(|c| is_ident_glue(c) || uc::is_alnum(c)) {
            i = j;
            continue;
        }
        if after.is_some_and(|c| is_ident_glue(c) || uc::is_alnum(c)) {
            i = j;
            continue;
        }
        if after == Some(':') && j + 1 < n && (chars[j + 1] == '\\' || chars[j + 1] == '/') {
            i = j;
            continue;
        }
        if unknown(&chars[i..j], &pool, &script_counts) {
            out.push((chars[i..j].iter().collect(), i, j));
            if out.len() >= cap {
                break;
            }
        }
        i = j;
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pool<'a>(words: &[&'a str]) -> Vec<&'a str> {
        words.to_vec()
    }

    fn counts(pairs: &[(&str, i64)]) -> Vec<(String, i64)> {
        pairs.iter().map(|(k, v)| ((*k).to_string(), *v)).collect()
    }

    #[test]
    fn flags_typos_with_offsets() {
        let hits = find_unknown(
            "the wrold is wrold",
            &pool(&["the", "is", "world"]),
            &counts(&[("latin", 3000)]),
            2000,
        );
        assert_eq!(
            hits,
            vec![("wrold".to_string(), 4, 9), ("wrold".to_string(), 13, 18)]
        );
    }

    #[test]
    fn skips_code_urls_and_identifiers() {
        let text = "see https://example.com/wrold or `wrold` mail \
                    wrold@example.com foo.bar snake_case";
        let hits = find_unknown(
            text,
            &pool(&["see", "or", "mail"]),
            &counts(&[("latin", 3000)]),
            2000,
        );
        assert!(hits.is_empty(), "{hits:?}");
    }

    #[test]
    fn limit_is_append_then_break() {
        let hits = find_unknown(
            "wrold wrold wrold",
            &pool(&[]),
            &counts(&[("latin", 3000)]),
            2,
        );
        assert_eq!(hits.len(), 2);
        let hits = find_unknown("wrold wrold", &pool(&[]), &counts(&[("latin", 3000)]), 0);
        assert_eq!(hits.len(), 1);
    }

    #[test]
    fn uncovered_script_stays_silent() {
        let hits = find_unknown(
            "\u{043F}\u{0440}\u{0438}\u{0432}\u{0435}\u{0442}",
            &pool(&["hello"]),
            &counts(&[("latin", 3000)]),
            2000,
        );
        assert!(hits.is_empty());
    }

    #[test]
    fn email_trailing_hyphen_backtracks() {
        // `a@b.c-` matches up to the hyphen (final \b), so `c` is inside
        // the skipped range and never tokenised.
        assert_eq!(
            email_match_at(&"a@b.c-".chars().collect::<Vec<_>>(), 0).0,
            Some(5)
        );
    }
}
