//! Python-parity port of `fastprompter.ui.silo_table` parsing.
//!
//! Markdown tables are plain text: rows are pipe-delimited lines, a separator
//! row is required, and an escaped pipe is content. This module mirrors
//! `is_table_row`, `fenced_mask`, `split_row`, `is_separator_row`, `align_of`
//! and `parse()` exactly, including Python whitespace and the odd/even
//! trailing-backslash border rule. Spans are line indices.

/// One parsed table: rows, alignments and the line block it occupied.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct TableSpan {
    pub first_block: usize,
    pub last_block: usize,
    pub rows: Vec<Vec<String>>,
    pub aligns: Vec<String>,
    pub has_header: bool,
}

fn is_py_space(ch: char) -> bool {
    ch.is_whitespace() || matches!(ch, '\u{1c}'..='\u{1f}')
}

fn py_strip(value: &str) -> &str {
    value.trim_matches(is_py_space)
}

/// A markdown table row: starts and ends with a pipe once stripped.
pub fn is_table_row(text: &str) -> bool {
    let s = py_strip(text);
    s.chars().count() >= 2 && s.starts_with('|') && s.ends_with('|')
}

/// True where a line sits INSIDE a ``` or ~~~ fence (open/close lines are not).
pub fn fenced_mask(lines: &[String]) -> Vec<bool> {
    let mut mask = vec![false; lines.len()];
    let mut fence: Option<String> = None;
    for (index, raw) in lines.iter().enumerate() {
        let s = raw.trim_start_matches(is_py_space);
        match fence.as_deref() {
            None => {
                if s.starts_with("```") || s.starts_with("~~~") {
                    fence = Some(s.chars().take(3).collect());
                }
            }
            Some(fence_text) => {
                let stripped = py_strip(s);
                if stripped.starts_with(fence_text)
                    && py_strip(stripped.trim_matches(|ch| fence_text.contains(ch))).is_empty()
                {
                    fence = None;
                } else {
                    mask[index] = true;
                }
            }
        }
    }
    mask
}

/// Cells of a row, with escaped pipes kept as content and outer padding removed.
pub fn split_row(text: &str) -> Vec<String> {
    let stripped = py_strip(text);
    let mut chars: Vec<char> = stripped.chars().collect();
    if chars.first() == Some(&'|') {
        chars.remove(0);
    }
    if chars.last() == Some(&'|') {
        let mut index = chars.len() as isize - 2;
        let mut backslashes = 0usize;
        while index >= 0 && chars[index as usize] == '\\' {
            backslashes += 1;
            index -= 1;
        }
        if backslashes.is_multiple_of(2) {
            chars.pop();
        }
    }

    let mut cells: Vec<String> = Vec::new();
    let mut current: Vec<(char, bool)> = Vec::new();
    let mut escaped = false;
    for ch in chars {
        if escaped {
            current.push((ch, true));
            escaped = false;
            continue;
        }
        if ch == '\\' {
            escaped = true;
            continue;
        }
        if ch == '|' {
            finish_cell(&current, &mut cells);
            current.clear();
            continue;
        }
        current.push((ch, false));
    }
    if escaped {
        current.push(('\\', false));
    }
    finish_cell(&current, &mut cells);
    cells
}

fn finish_cell(items: &[(char, bool)], cells: &mut Vec<String>) {
    let mut start = 0usize;
    while start < items.len() && !items[start].1 && matches!(items[start].0, ' ' | '\t') {
        start += 1;
    }
    let mut end = items.len();
    while end > start && !items[end - 1].1 && matches!(items[end - 1].0, ' ' | '\t') {
        end -= 1;
    }
    let mut parts: Vec<char> = Vec::new();
    for (ch, is_escaped) in &items[start..end] {
        if *is_escaped {
            parts.push('\\');
        }
        parts.push(*ch);
    }
    cells.push(parts.into_iter().collect());
}

/// The `| :--- | ---: |` line under the header.
pub fn is_separator_row(text: &str) -> bool {
    if !is_table_row(text) {
        return false;
    }
    let cells = split_row(text);
    if cells.is_empty() {
        return false;
    }
    for cell in &cells {
        let trimmed = py_strip(cell);
        if trimmed.is_empty()
            || trimmed.chars().any(|ch| ch != ':' && ch != '-')
            || !trimmed.contains('-')
        {
            return false;
        }
    }
    true
}

fn is_separator_cells(cells: &[String]) -> bool {
    if cells.is_empty() {
        return false;
    }
    for cell in cells {
        let trimmed = py_strip(cell);
        if trimmed.is_empty()
            || trimmed.chars().any(|ch| ch != ':' && ch != '-')
            || !trimmed.contains('-')
        {
            return false;
        }
    }
    true
}

/// Alignment encoded by one separator cell.
pub fn align_of(spec: &str) -> &'static str {
    let s = py_strip(spec);
    if s.starts_with(':') && s.ends_with(':') {
        "center"
    } else if s.ends_with(':') {
        "right"
    } else {
        "left"
    }
}

/// The table containing line `index`, or None when that line is not in one.
pub fn parse(lines: &[String], index: i64, mask: Option<&[bool]>) -> Option<TableSpan> {
    let len = lines.len();
    if index < 0 || index as usize >= len {
        return None;
    }
    let index = index as usize;
    if !is_table_row(&lines[index]) {
        return None;
    }
    let computed_mask;
    let mask: &[bool] = match mask {
        Some(value) => value,
        None => {
            computed_mask = fenced_mask(lines);
            &computed_mask
        }
    };
    if mask.get(index).copied().unwrap_or(false) {
        return None;
    }
    let mut first = index;
    while first > 0
        && is_table_row(&lines[first - 1])
        && !mask.get(first - 1).copied().unwrap_or(false)
    {
        first -= 1;
    }
    let mut last = index;
    while last + 1 < len
        && is_table_row(&lines[last + 1])
        && !mask.get(last + 1).copied().unwrap_or(false)
    {
        last += 1;
    }

    let mut body: Vec<Vec<String>> = Vec::new();
    let mut aligns: Vec<String> = Vec::new();
    let mut has_header = false;
    let mut separator_seen = false;
    for (line_index, line) in lines.iter().enumerate().take(last + 1).skip(first) {
        let cells = split_row(line);
        if is_separator_cells(&cells) && aligns.is_empty() {
            aligns = cells
                .iter()
                .map(|cell| align_of(cell).to_string())
                .collect();
            has_header = line_index > first;
            separator_seen = true;
            continue;
        }
        body.push(cells);
    }
    if !separator_seen {
        return None;
    }
    let width = body.iter().map(|row| row.len()).max().unwrap_or(0);
    while aligns.len() < width {
        aligns.push("left".to_string());
    }
    Some(TableSpan {
        first_block: first,
        last_block: last,
        rows: body,
        aligns,
        has_header,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn lines(values: &[&str]) -> Vec<String> {
        values.iter().map(|value| value.to_string()).collect()
    }

    #[test]
    fn parses_a_simple_table() {
        let table = parse(
            &lines(&[
                "notes",
                "| A | B |",
                "| --- | ---: |",
                "| 1 | 2 |",
                "footer",
            ]),
            1,
            None,
        )
        .unwrap();
        assert_eq!(table.first_block, 1);
        assert_eq!(table.last_block, 3);
        assert_eq!(table.rows, vec![vec!["A", "B"], vec!["1", "2"]]);
        assert_eq!(table.aligns, vec!["left", "right"]);
        assert!(table.has_header);
    }

    #[test]
    fn escaped_pipes_stay_content() {
        assert_eq!(split_row(r"| a\|b | c |"), vec![r"a\|b", "c"]);
        assert_eq!(split_row(r"| a\\ | b |"), vec![r"a\\", "b"]);
    }

    #[test]
    fn trailing_pipe_border_obeys_backslash_parity() {
        assert_eq!(split_row("| a | b |"), vec!["a", "b"]);
        assert_eq!(split_row(r"| a | b\|"), vec![r"a", r"b\|"]);
    }

    #[test]
    fn a_fenced_run_is_not_a_table() {
        let input = lines(&["```", "| A |", "| --- |", "```"]);
        assert!(parse(&input, 1, None).is_none());
    }

    #[test]
    fn separator_is_required() {
        assert!(parse(&lines(&["| A |", "| B |"]), 0, None).is_none());
    }

    #[test]
    fn mask_can_be_supplied() {
        let input = lines(&["| A |", "| --- |"]);
        assert!(parse(&input, 0, Some(&[true, false])).is_none());
    }
}
