//! Python-parity port of `fastprompter.core.link_tokens`.
//!
//! The Python module is the canonical tokenizer for every surface that has to
//! recognise a link. This port reproduces its observable behaviour exactly:
//! the same token order, kinds, labels, verbatim destinations, character
//! spans, action classes and normalized targets.
//!
//! Two Python `re` facts shape the hand-written scanners:
//!
//! * an inline-code span is ``(`+)(.+?)\1`` -- a greedy backtick run, at
//!   least one non-newline character, and the SAME run again, so the greedy
//!   run may backtrack to a shorter run;
//! * the BBCode patterns are IGNORECASE, the destination form is DOTALL over
//!   its label, and Python's `\s`/`str.strip()` whitespace includes the
//!   U+001C..U+001F range that Rust's `char::is_whitespace` does not.
//!
//! Spans are Python `str` (Unicode scalar) indices, never UTF-8 bytes.

/// One recognised link, shaped like `fastprompter.core.link_tokens.LinkToken`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Token {
    pub kind: &'static str,
    pub label: String,
    pub destination: String,
    pub span: (usize, usize),
    pub target_span: (usize, usize),
    pub action: &'static str,
    pub normalized: String,
}

const TRAILING_PUNCT: [char; 8] = ['.', ',', ';', ':', '!', '?', '\'', '"'];

const HTTPS_PREFIX: &[char] = &['h', 't', 't', 'p', 's', ':', '/', '/'];
const HTTP_PREFIX: &[char] = &['h', 't', 't', 'p', ':', '/', '/'];
const FTP_PREFIX: &[char] = &['f', 't', 'p', ':', '/', '/'];
const FILE_PREFIX: &[char] = &['f', 'i', 'l', 'e', ':', '/', '/'];
const MAILTO_PREFIX: &[char] = &['m', 'a', 'i', 'l', 't', 'o', ':'];
const WWW_PREFIX: &[char] = &['w', 'w', 'w', '.'];

/// Python `str.isspace()` whitespace, including U+001C..U+001F.
fn is_py_space(ch: char) -> bool {
    ch.is_whitespace() || matches!(ch, '\u{1c}'..='\u{1f}')
}

fn py_strip(value: &str) -> &str {
    value.trim_matches(is_py_space)
}

fn starts_with_ci(chars: &[char], at: usize, needle: &[char]) -> bool {
    if at + needle.len() > chars.len() {
        return false;
    }
    needle
        .iter()
        .enumerate()
        .all(|(index, wanted)| chars[at + index].eq_ignore_ascii_case(wanted))
}

fn ascii_ci_starts_with(text: &str, needle: &str) -> bool {
    let mut chars = text.chars();
    needle.chars().all(|wanted| {
        chars
            .next()
            .map(|ch| ch.eq_ignore_ascii_case(&wanted))
            .unwrap_or(false)
    })
}

fn collect(chars: &[char], start: usize, end: usize) -> String {
    chars[start..end].iter().collect()
}

/// `(action, normalized_target)` for one destination string.
pub fn classify_destination(destination: &str) -> (&'static str, String) {
    let mut dest = py_strip(destination);
    if dest.starts_with('<') && dest.ends_with('>') && dest.len() >= 2 {
        dest = py_strip(&dest[1..dest.len() - 1]);
    }
    if dest.is_empty() {
        return ("unsupported", String::new());
    }
    if let Some(scheme) = scheme_of(dest) {
        return match scheme.to_ascii_lowercase().as_str() {
            "http" | "https" | "ftp" => ("web", dest.to_string()),
            "mailto" => ("email", dest.to_string()),
            "file" => ("local_file", dest.to_string()),
            _ => ("unsupported", dest.to_string()),
        };
    }
    if ascii_ci_starts_with(dest, "www.") {
        return ("web", format!("https://{dest}"));
    }
    if dest.starts_with("//") {
        return ("web", format!("https:{dest}"));
    }
    ("unsupported", dest.to_string())
}

/// The Python `^([A-Za-z][A-Za-z0-9+.\\-]*):` capture, without the colon.
fn scheme_of(dest: &str) -> Option<&str> {
    let mut chars = dest.char_indices();
    let (_, first) = chars.next()?;
    if !first.is_ascii_alphabetic() {
        return None;
    }
    let mut end = first.len_utf8();
    for (index, ch) in chars {
        if ch.is_ascii_alphanumeric() || matches!(ch, '+' | '.' | '-') {
            end = index + ch.len_utf8();
            continue;
        }
        if ch == ':' {
            return Some(&dest[..end]);
        }
        return None;
    }
    None
}

/// True when the line opens or closes a fenced code block.
pub fn is_fence_line(text: &str) -> bool {
    py_strip(text).starts_with("```")
}

/// True when the line is a bare closing fence.
pub fn is_fence_closer(text: &str) -> bool {
    let stripped = py_strip(text);
    stripped.starts_with("```") && stripped.trim_end_matches('`').is_empty()
}

fn inline_code_spans(chars: &[char]) -> Vec<(usize, usize)> {
    let len = chars.len();
    // Maximal backtick runs, grouped by the newlines that split a scan
    // region. A close candidate must lie in the opening run's suffix or in a
    // later run of the SAME group; anything after a newline cannot match.
    let mut runs: Vec<(usize, usize, usize)> = Vec::new(); // (start, len, group)
    let mut group = 0usize;
    let mut index = 0usize;
    while index < len {
        if chars[index] == '`' {
            let start = index;
            let mut run = 0usize;
            while index + run < len && chars[index + run] == '`' {
                run += 1;
            }
            runs.push((start, run, group));
            index += run;
        } else {
            if chars[index] == '\n' {
                group += 1;
            }
            index += 1;
        }
    }
    // Suffix maximum run length within each newline group. This is the bound
    // that makes a hopeless width O(1) instead of a suffix scan (T-1555 D2).
    let mut group_max = vec![0usize; runs.len()];
    for position in (0..runs.len()).rev() {
        group_max[position] = runs[position].1;
        if position + 1 < runs.len() && runs[position + 1].2 == runs[position].2 {
            group_max[position] = group_max[position].max(group_max[position + 1]);
        }
    }

    let mut spans = Vec::new();
    let mut cursor = 0usize;
    while cursor < len {
        if chars[cursor] != '`' {
            cursor += 1;
            continue;
        }
        let run_index = runs.partition_point(|run| run.0 <= cursor) - 1;
        let (run_start, run_len, _run_group) = runs[run_index];
        let run = run_start + run_len - cursor; // remaining run at `cursor`
        let mut matched: Option<(usize, usize)> = None;
        // Python's greedy `(`+)` backtracks from the full run down to one.
        let mut width = run;
        'widths: while width >= 1 {
            let content_start = cursor + width;
            if content_start >= len || chars[content_start] == '\n' {
                width -= 1;
                continue;
            }
            // A close inside the opening run's suffix is the remainder after
            // `content_start + 1`; if it is long enough the scan matches in
            // O(1). Otherwise the only possible close is in a later run of the
            // same newline group, bounded by group_max.
            let same_run_close = width + 1 < run && run - width > width;
            if !same_run_close {
                let after =
                    if run_index + 1 < runs.len() && runs[run_index + 1].2 == runs[run_index].2 {
                        group_max[run_index + 1]
                    } else {
                        0
                    };
                if after < width {
                    width -= 1;
                    continue;
                }
            }
            let mut close = content_start + 1;
            while close < len {
                let ch = chars[close];
                if ch == '\n' {
                    break;
                }
                if ch == '`' {
                    let mut close_run = 0usize;
                    while close + close_run < len && chars[close + close_run] == '`' {
                        close_run += 1;
                    }
                    if close_run >= width {
                        matched = Some((close, width));
                        break 'widths;
                    }
                    close += close_run;
                    continue;
                }
                close += 1;
            }
            width -= 1;
        }
        if let Some((close, width)) = matched {
            let end = close + width;
            spans.push((cursor, end));
            cursor = end;
        } else {
            cursor += 1;
        }
    }
    spans
}

/// True when `[start, end)` intersects any sorted, disjoint span.
fn overlaps(spans: &[(usize, usize)], start: usize, end: usize) -> bool {
    let index = spans.partition_point(|&(span_start, _)| span_start < end);
    index > 0 && spans[index - 1].1 > start
}

/// Python `_claim`: keep spans sorted, disjoint and merged.
fn claim(spans: &mut Vec<(usize, usize)>, start: usize, end: usize) {
    let mut index = spans.partition_point(|&(span_start, _)| span_start < start);
    let mut start = start;
    let mut end = end;
    if index > 0 && spans[index - 1].1 >= start {
        let (previous_start, previous_end) = spans[index - 1];
        start = start.min(previous_start);
        end = end.max(previous_end);
        index -= 1;
        spans.remove(index);
    }
    while index < spans.len() && spans[index].0 <= end {
        end = end.max(spans[index].1);
        spans.remove(index);
    }
    spans.insert(index, (start, end));
}

fn trim_url_end(chars: &[char], start: usize, end: usize) -> usize {
    let mut end = end;
    while end > start && TRAILING_PUNCT.contains(&chars[end - 1]) {
        end -= 1;
    }
    // Count once, then decrement while removing; the historical order and
    // semantics are unchanged (T-1555 D1).
    let opens = chars[start..end].iter().filter(|ch| **ch == '(').count();
    let mut closes = chars[start..end].iter().filter(|ch| **ch == ')').count();
    while end > start && chars[end - 1] == ')' && closes > opens {
        closes -= 1;
        end -= 1;
    }
    let opens_sq = chars[start..end].iter().filter(|ch| **ch == '[').count();
    let mut closes_sq = chars[start..end].iter().filter(|ch| **ch == ']').count();
    while end > start && chars[end - 1] == ']' && closes_sq > opens_sq {
        closes_sq -= 1;
        end -= 1;
    }
    end
}

fn markdown_label(chars: &[char], start: usize, end: usize) -> String {
    let mut close = None;
    let mut index = start;
    while index < chars.len() {
        if chars[index] == ']' {
            close = Some(index);
            break;
        }
        index += 1;
    }
    match close {
        Some(close) if close <= end && close > start => collect(chars, start + 1, close),
        _ => String::new(),
    }
}

/// Every link token in one block, in Python's exact order and spans.
pub fn tokenize_block(text: &str, in_code: bool) -> Vec<Token> {
    use crate::markdown_hints::{inline_mask, BARE, BRACKET, CODE};
    if in_code {
        return Vec::new();
    }
    let mask = inline_mask(text);
    if mask & (BARE | BRACKET) == 0 {
        return Vec::new();
    }
    let chars: Vec<char> = text.chars().collect();
    let len = chars.len();
    let mut tokens: Vec<Token> = Vec::new();
    let mut claimed: Vec<(usize, usize)> = Vec::new();
    let code_spans = if mask & CODE != 0 {
        inline_code_spans(&chars)
    } else {
        Vec::new()
    };

    // 1. Markdown links and images.
    let refs = if mask & BRACKET != 0 && text.contains("](") {
        crate::markdown_refs::find_markdown_refs(text)
    } else {
        Vec::new()
    };
    for reference in refs {
        let (start, end) = (reference.link_start, reference.link_end);
        if overlaps(&code_spans, start, end) {
            continue;
        }
        let mut destination = py_strip(&collect(
            &chars,
            reference.target_start,
            reference.target_end,
        ))
        .to_string();
        if destination.starts_with('<') && destination.ends_with('>') && destination.len() >= 2 {
            let inner = py_strip(&destination[1..destination.len() - 1]);
            destination = inner.to_string();
        }
        let (action, normalized) = classify_destination(&destination);
        let label = markdown_label(&chars, start, end);
        tokens.push(Token {
            kind: if reference.is_image {
                "image"
            } else {
                "markdown"
            },
            label,
            destination,
            span: (start, end),
            target_span: (reference.target_start, reference.target_end),
            action,
            normalized,
        });
        claim(&mut claimed, start, end);
    }

    // 2a. BBCode [url=destination]label[/url].
    let has_bbcode = mask & BRACKET != 0 && text.contains("[/");
    let mut index = 0usize;
    while has_bbcode && index < len {
        if starts_with_ci(&chars, index, &['[', 'u', 'r', 'l', '=']) {
            let mut close = index + 5;
            while close < len && chars[close] != ']' && chars[close] != '\n' {
                close += 1;
            }
            if close < len && chars[close] == ']' && close > index + 5 {
                let mut label_end = close + 1;
                let mut found = None;
                while label_end + 6 <= len {
                    if starts_with_ci(&chars, label_end, &['[', '/', 'u', 'r', 'l', ']']) {
                        found = Some(label_end);
                        break;
                    }
                    label_end += 1;
                }
                if let Some(label_end) = found {
                    let start = index;
                    let end = label_end + 6;
                    if !overlaps(&code_spans, start, end) {
                        let destination = py_strip(&collect(&chars, index + 5, close)).to_string();
                        let label = collect(&chars, close + 1, label_end);
                        let (action, normalized) = classify_destination(&destination);
                        tokens.push(Token {
                            kind: "bbcode",
                            label,
                            destination,
                            span: (start, end),
                            target_span: (index + 5, close),
                            action,
                            normalized,
                        });
                        claim(&mut claimed, start, end);
                    }
                    index = end;
                    continue;
                }
            }
        }
        index += 1;
    }

    // 2b. BBCode [url]destination[/url].
    index = 0;
    while has_bbcode && index < len {
        if starts_with_ci(&chars, index, &['[', 'u', 'r', 'l', ']']) {
            let mut close = index + 5;
            while close < len && chars[close] != '[' && chars[close] != '\n' {
                close += 1;
            }
            if close < len
                && close > index + 5
                && starts_with_ci(&chars, close, &['[', '/', 'u', 'r', 'l', ']'])
            {
                let start = index;
                let end = close + 6;
                if !overlaps(&code_spans, start, end) {
                    let destination = py_strip(&collect(&chars, index + 5, close)).to_string();
                    let (action, normalized) = classify_destination(&destination);
                    tokens.push(Token {
                        kind: "bbcode",
                        label: destination.clone(),
                        destination,
                        span: (start, end),
                        target_span: (index + 5, close),
                        action,
                        normalized,
                    });
                    claim(&mut claimed, start, end);
                }
                index = end;
                continue;
            }
        }
        index += 1;
    }

    // 3. Bare URLs anywhere else in the block.
    index = 0;
    while mask & BARE != 0 && index < len {
        if !matches!(chars[index], 'h' | 'H' | 'f' | 'F' | 'm' | 'M' | 'w' | 'W') {
            index += 1;
            continue;
        }
        let scheme_len = if starts_with_ci(&chars, index, HTTPS_PREFIX) {
            HTTPS_PREFIX.len()
        } else if starts_with_ci(&chars, index, HTTP_PREFIX) {
            HTTP_PREFIX.len()
        } else if starts_with_ci(&chars, index, FTP_PREFIX) {
            FTP_PREFIX.len()
        } else if starts_with_ci(&chars, index, FILE_PREFIX) {
            FILE_PREFIX.len()
        } else if starts_with_ci(&chars, index, MAILTO_PREFIX) {
            MAILTO_PREFIX.len()
        } else if starts_with_ci(&chars, index, WWW_PREFIX) {
            WWW_PREFIX.len()
        } else {
            0
        };
        if scheme_len == 0 {
            index += 1;
            continue;
        }
        let mut full_end = index + scheme_len;
        while full_end < len {
            let ch = chars[full_end];
            if is_py_space(ch) || matches!(ch, '<' | '>' | '"' | '\'' | '`') {
                break;
            }
            full_end += 1;
        }
        if full_end == index + scheme_len {
            index += 1;
            continue;
        }
        let end = trim_url_end(&chars, index, full_end);
        if end > index && !overlaps(&code_spans, index, end) && !overlaps(&claimed, index, end) {
            let raw = collect(&chars, index, end);
            let (action, normalized) = classify_destination(&raw);
            tokens.push(Token {
                kind: "autolink",
                label: raw.clone(),
                destination: raw,
                span: (index, end),
                target_span: (index, end),
                action,
                normalized,
            });
        }
        index = full_end;
    }

    tokens.sort_by_key(|token| token.span.0);
    tokens
}

#[cfg(test)]
mod tests {
    use super::*;

    fn destinations(text: &str) -> Vec<(String, String, String)> {
        tokenize_block(text, false)
            .into_iter()
            .map(|token| (token.kind.to_string(), token.label, token.destination))
            .collect()
    }

    #[test]
    fn classifies_destinations() {
        assert_eq!(classify_destination("https://x.test").0, "web");
        assert_eq!(classify_destination("WWW.x.test").0, "web");
        assert_eq!(classify_destination("WWW.x.test").1, "https://WWW.x.test");
        assert_eq!(classify_destination("mailto:a@b.c").0, "email");
        assert_eq!(classify_destination("file:///C:/x").0, "local_file");
        assert_eq!(classify_destination("javascript:alert(1)").0, "unsupported");
        assert_eq!(classify_destination("C:\\notes.txt").0, "unsupported");
    }

    #[test]
    fn tokenizes_markdown_bare_and_bbcode_without_duplicates() {
        let tokens = destinations(
            "[doc](https://x.test/a) then https://y.test/z and [url]ftp://f.test/q[/url]",
        );
        assert_eq!(tokens.len(), 3);
        assert_eq!(tokens[0].0, "markdown");
        assert_eq!(tokens[1].0, "autolink");
        assert_eq!(tokens[2].0, "bbcode");
        assert_eq!(tokens[2].2, "ftp://f.test/q");
    }

    #[test]
    fn inline_code_backreference_backtracks() {
        assert!(tokenize_block("`https://x.test`", false).is_empty());
        // Greedy run backtracks: ```abc`` matches with a two-backtick opening.
        assert_eq!(tokenize_block("```abc``", false).len(), 0);
        assert_eq!(tokenize_block("``a`b``", false).len(), 0);
    }

    #[test]
    fn fence_helpers_match_python() {
        assert!(is_fence_line("  ```rust"));
        assert!(is_fence_closer("```"));
        assert!(!is_fence_closer("```rust"));
        assert!(!is_fence_line("``"));
    }

    #[test]
    fn python_whitespace_includes_information_separators() {
        let token = tokenize_block("\u{1c}https://x.test\u{1f}", false);
        assert_eq!(token.len(), 1);
        assert_eq!(token[0].destination, "https://x.test");
        assert_eq!(token[0].span, (1, 15));
    }
}
