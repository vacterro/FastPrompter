//! Python-parity port of `fastprompter.core.markdown_refs.find_markdown_refs`.
//!
//! The Python scanner works on `str` indices, so every offset this module
//! returns is a Unicode scalar index, never a UTF-8 byte offset and never a
//! UTF-16 unit. The Python wrapper slices the original text at these spans and
//! computes `clean_target` with `urllib.parse.unquote`; the destination codec
//! therefore stays Python-canonical while the scanning walk runs natively.

use std::collections::HashMap;

/// One discovered reference, with Python `str` character spans.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct RefSpan {
    pub is_image: bool,
    /// `(start, end)` of the whole `[text](target)` / `![alt](target)`.
    pub link_start: usize,
    pub link_end: usize,
    /// `(start, end)` of the verbatim target substring inside the parentheses.
    pub target_start: usize,
    pub target_end: usize,
    pub doc_index: usize,
}

/// Find every Markdown link and image reference in `text`.
pub fn find_markdown_refs(text: &str) -> Vec<RefSpan> {
    if text.is_empty() {
        return Vec::new();
    }
    let chars: Vec<char> = text.chars().collect();
    let len = chars.len();
    let mut refs = Vec::new();
    let mut doc_index = 0usize;
    let mut pos = 0usize;

    // PERF-001 in the Python original: both maps are built at most once, and
    // only when a candidate actually needs them.
    let mut pairs: Option<HashMap<usize, usize>> = None;
    let mut stops: Option<Vec<usize>> = None;

    while pos < len {
        let Some((link_start, dest_start)) = find_prefix(&chars, pos) else {
            break;
        };

        let mut curr = dest_start;
        while curr < len && matches!(chars[curr], ' ' | '\t' | '\r' | '\n') {
            curr += 1;
        }
        if curr >= len {
            pos = dest_start;
            continue;
        }

        let raw_target_start = curr;
        let mut raw_target_end = curr;

        if chars[curr] == '<' {
            // T-1553 Wave D: the angle walk stops at the first UNESCAPED '>'
            // or newline. One precomputed index makes that lookup O(log n)
            // instead of a fresh suffix scan per candidate.
            let stop_positions = stops.get_or_insert_with(|| angle_stops(&chars));
            let at = stop_positions.partition_point(|stop| *stop < curr + 1);
            if at >= stop_positions.len() || chars[stop_positions[at]] != '>' {
                pos = dest_start;
                continue;
            }
            curr = stop_positions[at] + 1;
            raw_target_end = curr;
        } else {
            let table = pairs.get_or_insert_with(|| paren_pairs(&chars));
            if !table.contains_key(&(dest_start - 1)) {
                pos = dest_start;
                continue;
            }
            let mut paren_depth = 1i32;
            let mut in_quotes: Option<char> = None;
            while curr < len {
                let ch = chars[curr];
                if ch == '\\' {
                    curr += 2;
                    continue;
                }
                if let Some(quote) = in_quotes {
                    if ch == quote {
                        in_quotes = None;
                    }
                    curr += 1;
                    continue;
                }
                if (ch == '"' || ch == '\'')
                    && curr > raw_target_start
                    && matches!(chars[curr - 1], ' ' | '\t')
                {
                    raw_target_end = curr - 1;
                    in_quotes = Some(ch);
                    curr += 1;
                    continue;
                }
                if ch == '(' {
                    paren_depth += 1;
                } else if ch == ')' {
                    paren_depth -= 1;
                    if paren_depth == 0 {
                        if raw_target_end == 0 || raw_target_end <= raw_target_start {
                            raw_target_end = curr;
                        }
                        break;
                    }
                }
                curr += 1;
            }
            if paren_depth != 0 {
                pos = dest_start;
                continue;
            }
        }

        // Skip any trailing title and whitespace up to the closing ')'.
        while curr < len && chars[curr] != ')' {
            curr += 1;
        }
        if curr >= len || chars[curr] != ')' {
            pos = dest_start;
            continue;
        }
        let link_end = curr + 1;

        refs.push(RefSpan {
            is_image: link_start < len && chars[link_start] == '!',
            link_start,
            link_end,
            target_start: raw_target_start,
            target_end: raw_target_end,
            doc_index,
        });
        doc_index += 1;
        pos = link_end;
    }
    refs
}

/// The `(!?)\[([^\]\n]*)\]\(` prefix search, over chars, from `from`.
///
/// Run-based and linear (T-1553 Wave D): runs between `]`/newline boundaries
/// share one terminator, so only the first `[` in a run can win. One forward
/// pass uses O(1) memory; rescanning the suffix from every unmatched `[` was
/// quadratic on adversarial input. The leftmost-match semantics are unchanged.
fn find_prefix(chars: &[char], from: usize) -> Option<(usize, usize)> {
    let len = chars.len();
    let mut candidate: Option<usize> = None;
    let mut index = from;
    while index < len {
        match chars[index] {
            '[' => {
                if candidate.is_none() {
                    candidate = Some(index);
                }
            }
            ']' | '\n' => {
                if chars[index] == ']' && index + 1 < len && chars[index + 1] == '(' {
                    if let Some(opening) = candidate {
                        // The optional '!' must lie inside the searched
                        // window; the regex cannot match before `from`.
                        let start = if opening > from && chars[opening - 1] == '!' {
                            opening - 1
                        } else {
                            opening
                        };
                        return Some((start, index + 2));
                    }
                }
                candidate = None;
            }
            _ => {}
        }
        index += 1;
    }
    None
}

/// Escape-aware `(` -> `)` pairing; quote state is irrelevant here.
fn paren_pairs(chars: &[char]) -> HashMap<usize, usize> {
    let mut pairs = HashMap::new();
    let mut stack: Vec<usize> = Vec::new();
    let mut index = 0usize;
    while index < chars.len() {
        match chars[index] {
            '\\' => index += 2,
            '(' => {
                stack.push(index);
                index += 1;
            }
            ')' => {
                if let Some(opening) = stack.pop() {
                    pairs.insert(opening, index);
                }
                index += 1;
            }
            _ => index += 1,
        }
    }
    pairs
}

/// Every UNESCAPED `>` or newline position, in order.
///
/// The angle-destination walk stops at the first of these; the escape rule is
/// the walk's own (a backslash consumes the next character).
fn angle_stops(chars: &[char]) -> Vec<usize> {
    let mut stops = Vec::new();
    let mut index = 0usize;
    while index < chars.len() {
        match chars[index] {
            '\\' => index += 2,
            '>' | '\n' => {
                stops.push(index);
                index += 1;
            }
            _ => index += 1,
        }
    }
    stops
}

#[cfg(test)]
mod tests {
    use super::*;

    fn spans(text: &str) -> Vec<(bool, usize, usize, usize, usize, usize)> {
        find_markdown_refs(text)
            .into_iter()
            .map(|r| {
                (
                    r.is_image,
                    r.link_start,
                    r.link_end,
                    r.target_start,
                    r.target_end,
                    r.doc_index,
                )
            })
            .collect()
    }

    #[test]
    fn plain_links_and_images() {
        let text = "see [doc](a/b.md) and ![pic](media/x.png) end";
        let refs = find_markdown_refs(text);
        assert_eq!(refs.len(), 2);
        assert!(!refs[0].is_image);
        assert_eq!(
            text.chars().collect::<Vec<_>>()[refs[0].link_start..refs[0].link_end]
                .iter()
                .collect::<String>(),
            "[doc](a/b.md)"
        );
        assert!(refs[1].is_image);
        assert_eq!(refs[1].doc_index, 1);
    }

    #[test]
    fn angle_brackets_and_balanced_parens() {
        let text = "[a](<x y.md>) [b](dir/(one).md) [c](a%20b.md)";
        let refs = find_markdown_refs(text);
        assert_eq!(refs.len(), 3);
        let chars: Vec<char> = text.chars().collect();
        assert_eq!(
            chars[refs[0].target_start..refs[0].target_end]
                .iter()
                .collect::<String>(),
            "<x y.md>"
        );
        assert_eq!(
            chars[refs[1].target_start..refs[1].target_end]
                .iter()
                .collect::<String>(),
            "dir/(one).md"
        );
    }

    #[test]
    fn titles_escapes_and_unclosed_candidates() {
        let text = r#"[t](url "title") [x](a\\b) [bad](never closes"#;
        let refs = find_markdown_refs(text);
        assert_eq!(refs.len(), 2);
        let chars: Vec<char> = text.chars().collect();
        assert_eq!(
            chars[refs[0].target_start..refs[0].target_end]
                .iter()
                .collect::<String>(),
            "url"
        );
        assert_eq!(
            chars[refs[1].target_start..refs[1].target_end]
                .iter()
                .collect::<String>(),
            r"a\\b"
        );
    }

    #[test]
    fn empty_and_linkless_text_costs_nothing() {
        assert!(find_markdown_refs("").is_empty());
        assert!(find_markdown_refs("no links here at all").is_empty());
        assert!(find_markdown_refs("[not a link] (x)").is_empty());
    }

    #[test]
    fn unicode_offsets_are_char_indices() {
        let text = "# Заголовок [файл](данные/тест.md) хвост";
        let refs = find_markdown_refs(text);
        assert_eq!(refs.len(), 1);
        let chars: Vec<char> = text.chars().collect();
        assert_eq!(
            chars[refs[0].target_start..refs[0].target_end]
                .iter()
                .collect::<String>(),
            "данные/тест.md"
        );
        assert_eq!(refs[0].link_end, chars.len() - " хвост".chars().count());
    }

    #[test]
    fn fuzz_shapes_do_not_panic() {
        let cases = [
            "[]()",
            "![]()",
            "[a](b(c)d)",
            "[a](b(c)",
            "[a](<b>",
            "[a](<b\nc>)",
            "[a](  )",
            "[a]( b \"t\" ) x",
            r"[a](b\)c)",
            "[a\nb](c)",
        ];
        for case in cases {
            let _ = spans(case);
        }
    }
}
