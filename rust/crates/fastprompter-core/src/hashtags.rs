//! Python-parity port of `fastprompter.core.hashtags`.
//!
//! The Python module uses the regex `(?<![\w#])#(\w[\w-]*)` with `re.UNICODE`.
//! Rust's `regex` crate has no lookbehind and its `\w` class is not guaranteed
//! to match Python's `str` classification, so this module implements the
//! scanner explicitly over `char`s. Offsets are Unicode scalar (Python `str`)
//! indices, never UTF-8 bytes and never UTF-16 units.

use std::collections::{HashMap, HashSet};

use crate::unicode_compat;

/// One occurrence returned by [`find_occurrences`].
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Hit {
    pub silo: usize,
    pub name: String,
    pub line: usize,
    pub text: String,
}

/// Python's `str.isspace()`-compatible test.
///
/// Rust's `char::is_whitespace` follows the Unicode White_Space property,
/// which excludes the four C0 separator characters `\x1c`-`\x1f` that Python
/// treats as whitespace. `\s` and `str.strip()` include them, so the scanner
/// must too.
pub fn is_space(ch: char) -> bool {
    ch.is_whitespace() || matches!(ch, '\u{1c}'..='\u{1f}')
}

/// Python regex `\w` for `str`: Unicode alphanumeric or underscore.
///
/// Delegates to the generated tables: `char::is_alphanumeric` follows Rust's
/// (newer) Unicode version and accepts ~11k combining marks Python excludes.
pub fn is_word(ch: char) -> bool {
    unicode_compat::is_word(ch)
}

/// Characters `str.splitlines()` treats as line boundaries.
fn is_line_boundary(ch: char) -> bool {
    matches!(
        ch,
        '\n' | '\r'
            | '\u{0b}'
            | '\u{0c}'
            | '\u{1c}'
            | '\u{1d}'
            | '\u{1e}'
            | '\u{85}'
            | '\u{2028}'
            | '\u{2029}'
    )
}

/// Python `str.splitlines()`: no trailing empty line, `\r\n` is one boundary.
pub fn splitlines(text: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let mut start = 0usize;
    let mut chars = text.char_indices().peekable();
    while let Some((index, ch)) = chars.next() {
        if !is_line_boundary(ch) {
            continue;
        }
        let mut next = index + ch.len_utf8();
        if ch == '\r' {
            if let Some(&(next_index, '\n')) = chars.peek() {
                chars.next();
                next = next_index + 1;
            }
        }
        out.push(&text[start..index]);
        start = next;
    }
    if start < text.len() {
        out.push(&text[start..]);
    }
    out
}

/// Python `_HEADER_RE = ^\s*#{1,6}\s`.
pub fn is_header(line: &str) -> bool {
    let mut chars = line.chars().peekable();
    while let Some(&ch) = chars.peek() {
        if is_space(ch) {
            chars.next();
        } else {
            break;
        }
    }
    let mut hashes = 0usize;
    while let Some(&ch) = chars.peek() {
        if ch == '#' && hashes < 6 {
            chars.next();
            hashes += 1;
        } else {
            break;
        }
    }
    if hashes == 0 {
        return false;
    }
    matches!(chars.peek(), Some(&ch) if is_space(ch))
}

/// Every tag on one line as `(lowercase tag, start, end)` in char offsets.
pub fn tags_in_line(line: &str) -> Vec<(String, usize, usize)> {
    if is_header(line) {
        return Vec::new();
    }
    let chars: Vec<char> = line.chars().collect();
    let mut out = Vec::new();
    let mut index = 0usize;
    while index < chars.len() {
        if chars[index] != '#' {
            index += 1;
            continue;
        }
        let previous_ok = index == 0 || (!is_word(chars[index - 1]) && chars[index - 1] != '#');
        if previous_ok && index + 1 < chars.len() && is_word(chars[index + 1]) {
            let start = index;
            let mut end = index + 1;
            while end < chars.len() && (is_word(chars[end]) || chars[end] == '-') {
                end += 1;
            }
            let tag: String =
                unicode_compat::lower(&chars[start + 1..end].iter().collect::<String>());
            out.push((tag, start, end));
            index = end;
            continue;
        }
        index += 1;
    }
    out
}

/// Distinct tags in first-seen order, lowercased.
pub fn extract_tags(text: Option<&str>) -> Vec<String> {
    let mut seen = HashSet::new();
    let mut out = Vec::new();
    for line in splitlines(text.unwrap_or("")) {
        if is_header(line) {
            continue;
        }
        for (tag, _start, _end) in tags_in_line(line) {
            if seen.insert(tag.clone()) {
                out.push(tag);
            }
        }
    }
    out
}

/// The tag under a cursor column, inclusive of the leading `#` and the end.
pub fn tag_at(line: Option<&str>, column: i64) -> Option<String> {
    for (tag, start, end) in tags_in_line(line.unwrap_or("")) {
        if (start as i64) <= column && column <= (end as i64) {
            return Some(tag);
        }
    }
    None
}

/// Every line carrying `tag` across all silos, 1-based line numbers.
pub fn find_occurrences(
    tag: Option<&str>,
    silos: &[Option<&str>],
    names: Option<&[Option<&str>]>,
) -> Vec<Hit> {
    let wanted = unicode_compat::lower(tag.unwrap_or("").trim_start_matches('#'));
    if wanted.is_empty() {
        return Vec::new();
    }
    let mut hits = Vec::new();
    for (index, body) in silos.iter().enumerate() {
        let Some(body) = body else {
            continue;
        };
        if body.is_empty() {
            continue;
        }
        let mut name = String::new();
        if let Some(names) = names {
            if !names.is_empty() && index < names.len() {
                name = names[index]
                    .unwrap_or("")
                    .trim_matches(is_space)
                    .to_string();
            }
        }
        let display = if name.is_empty() {
            format!("Silo {}", index + 1)
        } else {
            name
        };
        for (line_index, line) in splitlines(body).iter().enumerate() {
            if tags_in_line(line)
                .iter()
                .any(|(candidate, _start, _end)| candidate == &wanted)
            {
                hits.push(Hit {
                    silo: index,
                    name: display.clone(),
                    line: line_index + 1,
                    text: line.trim_matches(is_space).to_string(),
                });
            }
        }
    }
    hits
}

/// `{tag: number of lines carrying it}` in first-seen order.
///
/// Python builds the counts dict by iterating a per-line `set`, so the dict's
/// key ORDER is not a language guarantee. The values and the key set must
/// match exactly; parity tests compare dicts as mappings, not sequences.
pub fn collect_all(silos: &[Option<&str>]) -> Vec<(String, usize)> {
    let mut order: Vec<(String, usize)> = Vec::new();
    let mut positions: HashMap<String, usize> = HashMap::new();
    for body in silos {
        let Some(body) = body else {
            continue;
        };
        for line in splitlines(body) {
            let mut line_seen = HashSet::new();
            for (tag, _start, _end) in tags_in_line(line) {
                if !line_seen.insert(tag.clone()) {
                    continue;
                }
                if let Some(&position) = positions.get(&tag) {
                    order[position].1 += 1;
                } else {
                    positions.insert(tag.clone(), order.len());
                    order.push((tag, 1));
                }
            }
        }
    }
    order
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn splitlines_matches_python_cases() {
        assert_eq!(splitlines(""), Vec::<&str>::new());
        assert_eq!(splitlines("a"), vec!["a"]);
        assert_eq!(splitlines("a\n"), vec!["a"]);
        assert_eq!(splitlines("\n"), vec![""]);
        assert_eq!(splitlines("a\r\nb"), vec!["a", "b"]);
        assert_eq!(splitlines("a\n\nb"), vec!["a", "", "b"]);
        assert_eq!(splitlines("a\rb\u{2028}c"), vec!["a", "b", "c"]);
        assert_eq!(splitlines("a\u{85}b"), vec!["a", "b"]);
    }

    #[test]
    fn plain_tag_and_headers() {
        assert_eq!(extract_tags(Some("buy milk #todo")), vec!["todo"]);
        assert_eq!(extract_tags(Some("# Title")), Vec::<String>::new());
        assert_eq!(extract_tags(Some("## Sub")), Vec::<String>::new());
        assert_eq!(extract_tags(Some("###### Deep")), Vec::<String>::new());
        assert_eq!(
            extract_tags(Some("--- \n### Heading with #tag")),
            Vec::<String>::new()
        );
        assert_eq!(tags_in_line("# Title with #tag"), Vec::new());
    }

    #[test]
    fn case_unicode_and_order() {
        assert_eq!(extract_tags(Some("#Todo #todo #TODO")), vec!["todo"]);
        assert_eq!(extract_tags(Some("#b #a #b #c")), vec!["b", "a", "c"]);
        assert_eq!(extract_tags(Some("надо купить #дела")), vec!["дела"]);
        assert_eq!(
            extract_tags(Some("#in-progress #two_words")),
            vec!["in-progress", "two_words"]
        );
        assert_eq!(extract_tags(Some("#2026goals")), vec!["2026goals"]);
        assert_eq!(extract_tags(Some("タグ #日本語")), vec!["日本語"]);
    }

    #[test]
    fn boundaries_and_bare_hashes() {
        assert_eq!(extract_tags(Some("# ")), Vec::<String>::new());
        assert_eq!(extract_tags(None), Vec::<String>::new());
        assert_eq!(extract_tags(Some("c# is a language")), Vec::<String>::new());
        assert_eq!(extract_tags(Some("item#5")), Vec::<String>::new());
        assert_eq!(
            extract_tags(Some("http://x/page#anchor")),
            Vec::<String>::new()
        );
        assert_eq!(extract_tags(Some("see ##notatag")), Vec::<String>::new());
        assert_eq!(extract_tags(Some("####### #tag")), vec!["tag"]);
        assert_eq!(tags_in_line(""), Vec::new());
    }

    #[test]
    fn offsets_are_char_positions() {
        assert_eq!(
            tags_in_line("buy milk #todo later"),
            vec![("todo".to_string(), 9, 14)]
        );
        let line = "надо #дела";
        assert_eq!(tags_in_line(line), vec![("дела".to_string(), 5, 10)]);
        assert_eq!(tag_at(Some(line), 5).as_deref(), Some("дела"));
        assert_eq!(tag_at(Some(line), 9).as_deref(), Some("дела"));
        assert_eq!(tag_at(Some(line), 10).as_deref(), Some("дела"));
        assert_eq!(tag_at(Some(line), 4), None);
        assert_eq!(tag_at(Some(line), -1), None);
    }

    #[test]
    fn combining_marks_and_emoji_terminate_a_tag() {
        // Python `\w` does not include combining marks; the tag stops before it.
        assert_eq!(extract_tags(Some("#cafe\u{0301}")), vec!["cafe"]);
        assert_eq!(extract_tags(Some("#tag😀")), vec!["tag"]);
        assert_eq!(
            tags_in_line("#cafe\u{0301}"),
            vec![("cafe".to_string(), 0, 5)]
        );
    }

    #[test]
    fn occurrences_span_silos() {
        let silos = vec![
            Some("shopping\nmilk #todo\nbread"),
            Some("# Notes\nnothing tagged here"),
            Some("call bank #todo #urgent\nrest\nlater #todo"),
        ];
        let names = vec![Some("Home"), Some("Notes"), Some("Work")];
        let hits = find_occurrences(Some("todo"), &silos, Some(&names));
        assert_eq!(
            hits.iter().map(|h| (h.silo, h.line)).collect::<Vec<_>>(),
            vec![(0, 2), (2, 1), (2, 3)]
        );
        assert_eq!(hits[0].name, "Home");
        assert_eq!(hits[0].text, "milk #todo");
        assert_eq!(
            find_occurrences(Some("#todo"), &silos, None),
            find_occurrences(Some("todo"), &silos, None)
        );
        assert_eq!(find_occurrences(Some("TODO"), &silos, None).len(), 3);
    }

    #[test]
    fn occurrences_fallbacks_and_junk() {
        let silos = vec![None, Some(""), Some("x #todo")];
        let names = vec![Some(""), Some(""), Some("")];
        let hits = find_occurrences(Some("todo"), &silos, Some(&names));
        assert_eq!(hits[0].silo, 2);
        assert_eq!(hits[0].name, "Silo 3");
        assert_eq!(find_occurrences(Some(""), &silos, None), Vec::new());
        assert_eq!(find_occurrences(Some("#"), &silos, None), Vec::new());
        assert_eq!(find_occurrences(None, &silos, None), Vec::new());
    }

    #[test]
    fn collect_all_counts_lines() {
        let silos = vec![
            Some("shopping\nmilk #todo\nbread"),
            Some("# Notes\nnothing tagged here"),
            Some("call bank #todo #urgent\nrest\nlater #todo"),
        ];
        let counts: HashMap<String, usize> = collect_all(&silos).into_iter().collect();
        assert_eq!(counts.get("todo"), Some(&3));
        assert_eq!(counts.get("urgent"), Some(&1));
        assert_eq!(
            collect_all(&[Some("#a #a")])
                .into_iter()
                .collect::<HashMap<_, _>>()
                .get("a"),
            Some(&1)
        );
        assert!(collect_all(&[]).is_empty());
    }
}
