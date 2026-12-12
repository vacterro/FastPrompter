//! Python-parity port of `fastprompter.ui.silo_region` region finding.
//!
//! The Python `table_region` re-parses (and, through the native dispatcher,
//! re-marshals the whole document) for every pipe-row candidate, which is
//! quadratic on a document full of pipe lines without a separator row. This
//! module computes the fence mask once and scans candidates in Rust, in one
//! crossing. `board_span` is derived from the existing kanban parser exactly
//! as the Python does (first heading to the last card of the last column,
//! trailing blank lines excluded). Spans are line indices.

use crate::silo_kanban as kanban;
use crate::silo_table as table;

/// Python `str.strip()` emptiness (includes U+001C..U+001F).
fn py_is_blank(text: &str) -> bool {
    text.chars()
        .all(|ch| ch.is_whitespace() || matches!(ch, '\u{1c}'..='\u{1f}'))
}

/// `(first, last)` of the first markdown table, or None if there is none.
///
/// Candidates are scanned in maximal unmasked pipe-row runs. A table
/// exists exactly when a run holds an unmasked separator row, and Python's
/// `parse` then expands from the first run line (`silo_table._py_parse`
/// searches the whole run for its separator). Resuming the scan after a
/// run (instead of re-parsing from every line) keeps this linear where the
/// Python loop is quadratic on separator-less pipe runs. The result is
/// the same span `parse` would return for the first qualifying line.
pub fn table_region(lines: &[String]) -> Option<(usize, usize)> {
    let mask = table::fenced_mask(lines);
    let total = lines.len();
    let mut index = 0usize;
    while index < total {
        if mask[index] || !table::is_table_row(&lines[index]) {
            index += 1;
            continue;
        }
        let mut last = index;
        while last + 1 < total && !mask[last + 1] && table::is_table_row(&lines[last + 1]) {
            last += 1;
        }
        // No separator anywhere in this run: no line of it can qualify
        // (parsing only expands within the run), so skip the whole run.
        let has_separator = (index..=last).any(|row| table::is_separator_row(&lines[row]));
        if has_separator {
            // `parse` expands to the whole run from any candidate in it and
            // succeeds exactly when the run holds a separator, so parsing
            // from the run start gives Python's span for this run.
            if let Some(found) = table::parse(lines, index as i64, Some(&mask)) {
                return Some((found.first_block, found.last_block));
            }
        }
        index = last + 1;
    }
    None
}

/// `(first, last)` of the kanban board, or None if there is none.
pub fn board_span(lines: &[String]) -> Option<(usize, usize)> {
    let board = kanban::parse(lines);
    let tail = board.columns.last()?;
    let first = board.columns[0].heading;
    let mut last = tail
        .cards
        .last()
        .map(|card| card.last)
        .unwrap_or(tail.heading);
    while last > first && py_is_blank(&lines[last]) {
        last -= 1;
    }
    Some((first, last))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn lines(values: &[&str]) -> Vec<String> {
        values.iter().map(|value| value.to_string()).collect()
    }

    #[test]
    fn finds_first_table_after_prose() {
        let input = lines(&[
            "# Weekly",
            "notes",
            "| A | B |",
            "| --- | --- |",
            "| 1 | 2 |",
            "",
            "footer",
        ]);
        assert_eq!(table_region(&input), Some((2, 4)));
        assert_eq!(board_span(&input), None);
    }

    #[test]
    fn fenced_pipes_never_qualify_but_a_later_table_does() {
        let input = lines(&[
            "```", "| A |", "| --- |", "```", "| B |", "| --- |", "| 2 |",
        ]);
        assert_eq!(table_region(&input), Some((4, 6)));
    }

    #[test]
    fn pipe_runs_without_separator_do_not_qualify() {
        let input: Vec<String> = (0..30).map(|_| "| a | b |".to_string()).collect();
        assert_eq!(table_region(&input), None);
        let with_separator = lines(&["| a |", "| --- |"]);
        assert_eq!(table_region(&with_separator), Some((0, 1)));
    }

    #[test]
    fn board_span_ends_at_last_card_without_trailing_blanks() {
        let input = lines(&[
            "# title",
            "## To Do",
            "- [ ] one",
            "",
            "## Doing",
            "- [ ] two",
            "  continuation",
            "",
            "   ",
            "footer prose is outside the last column card span only if after a blank? no: footer line",
        ]);
        // Last column card ends at its continuation (line 6); the trailing
        // blank lines (7, 8) are trimmed, the prose line 9 is not blank so
        // the Python while-loop would have stopped at 9 only if it started
        // there — it starts at the last card, so span ends at 6... but the
        // last card's `last` is 6, and lines 7-8 are blank, so the loop
        // only trims from 6. Python: last = card.last = 6 (lines[6] not
        // blank) -> (1, 6). The prose at 9 is outside the span either way.
        assert_eq!(board_span(&input), Some((1, 6)));
    }

    #[test]
    fn board_span_uses_heading_for_empty_final_column() {
        let input = lines(&["notes", "## A", "- [ ] x", "", "## B"]);
        assert_eq!(board_span(&input), Some((1, 4)));
        assert_eq!(board_span(&lines(&["no board here"])), None);
        assert_eq!(table_region(&[]), None);
        assert_eq!(board_span(&[]), None);
    }
}
