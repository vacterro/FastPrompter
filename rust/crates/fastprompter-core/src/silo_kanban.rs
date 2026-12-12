//! Python-parity port of `fastprompter.ui.silo_kanban` parsing.
//!
//! The board is plain text: level-2/3 headings are columns, top-level list
//! items are cards, and blank/indented lines belong to the card above. This
//! module mirrors `CARD_RE`, `COLUMN_RE` and `parse()` exactly, including
//! Python's whitespace and `$`/`.*` newline behaviour. Spans are line
//! indices, not characters.

/// One card with its inclusive line span.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct CardSpan {
    pub first: usize,
    pub last: usize,
    pub text: String,
    pub done: bool,
}

/// One column with its heading line, name, owned end and cards.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ColumnSpan {
    pub heading: usize,
    pub name: String,
    pub end: usize,
    pub cards: Vec<CardSpan>,
}

/// The parsed board.
#[derive(Clone, Debug, PartialEq, Eq, Default)]
pub struct BoardSpan {
    pub columns: Vec<ColumnSpan>,
}

/// Python `str.isspace()` whitespace (includes U+001C..U+001F).
fn is_py_space(ch: char) -> bool {
    ch.is_whitespace() || matches!(ch, '\u{1c}'..='\u{1f}')
}

fn py_strip(value: &str) -> &str {
    value.trim_matches(is_py_space)
}

/// Python `$`/`.*` tail: the body may end with at most one trailing newline.
fn body_end(chars: &[char], start: usize) -> Option<usize> {
    match chars[start..].iter().position(|ch| *ch == '\n') {
        None => Some(chars.len()),
        Some(offset) if start + offset + 1 == chars.len() => Some(start + offset),
        Some(_) => None,
    }
}

struct CardMatch {
    indent_len: usize,
    body_start: usize,
    body_end: usize,
    box_state: Option<char>,
}

fn match_card(chars: &[char]) -> Option<CardMatch> {
    let len = chars.len();
    let mut index = 0usize;
    // `\s*` may cross newlines; only the bullet position matters.
    while index < len && is_py_space(chars[index]) {
        index += 1;
    }
    let indent_len = index;
    if index >= len || !matches!(chars[index], '-' | '*' | '+') {
        return None;
    }
    index += 1;
    let mut spaces = 0usize;
    while index < len && is_py_space(chars[index]) {
        index += 1;
        spaces += 1;
    }
    if spaces == 0 {
        return None;
    }
    // Optional `\[( |x|X)\]\s*`.
    let mut box_state = None;
    if index + 2 < len
        && chars[index] == '['
        && matches!(chars[index + 1], ' ' | 'x' | 'X')
        && chars[index + 2] == ']'
    {
        box_state = Some(chars[index + 1]);
        index += 3;
        while index < len && is_py_space(chars[index]) {
            index += 1;
        }
    }
    let end = body_end(chars, index)?;
    Some(CardMatch {
        indent_len,
        body_start: index,
        body_end: end,
        box_state,
    })
}

fn match_column(chars: &[char]) -> Option<(usize, String)> {
    let len = chars.len();
    let mut hashes = 0usize;
    while hashes < len && chars[hashes] == '#' {
        hashes += 1;
    }
    if hashes != 2 && hashes != 3 {
        return None;
    }
    let mut index = hashes;
    let mut spaces = 0usize;
    while index < len && is_py_space(chars[index]) {
        index += 1;
        spaces += 1;
    }
    if spaces == 0 {
        return None;
    }
    let end = body_end(chars, index)?;
    let name: String = chars[index..end].iter().collect();
    Some((hashes, py_strip(&name).to_string()))
}

/// True for a top-level list item with no leading whitespace.
pub fn is_card_line(text: &str) -> bool {
    let chars: Vec<char> = text.chars().collect();
    match match_card(&chars) {
        Some(found) => found.indent_len == 0,
        None => false,
    }
}

/// The card's title with markers stripped.
pub fn card_text(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    match match_card(&chars) {
        Some(found) => {
            let body: String = chars[found.body_start..found.body_end].iter().collect();
            py_strip(&body).to_string()
        }
        None => py_strip(text).to_string(),
    }
}

/// True when the card carries an `[x]`/`[X]` checkbox.
pub fn card_done(text: &str) -> bool {
    let chars: Vec<char> = text.chars().collect();
    match match_card(&chars) {
        Some(found) => matches!(found.box_state, Some('x') | Some('X')),
        None => false,
    }
}

/// Read the board out of the lines, preserving columns without cards.
pub fn parse(lines: &[String]) -> BoardSpan {
    let mut columns: Vec<ColumnSpan> = Vec::new();
    for (index, line) in lines.iter().enumerate() {
        let chars: Vec<char> = line.chars().collect();
        if let Some((_hashes, name)) = match_column(&chars) {
            columns.push(ColumnSpan {
                heading: index,
                name,
                end: index,
                cards: Vec::new(),
            });
        }
    }
    if columns.is_empty() {
        return BoardSpan::default();
    }
    let total = lines.len();
    for column_index in 0..columns.len() {
        let end = if column_index + 1 < columns.len() {
            columns[column_index + 1].heading - 1
        } else {
            total - 1
        };
        columns[column_index].end = end;
        let heading = columns[column_index].heading;
        let mut card: Option<CardSpan> = None;
        for (index, line) in lines.iter().enumerate().take(end + 1).skip(heading + 1) {
            let stripped = py_strip(line);
            if is_card_line(line) {
                card = Some(CardSpan {
                    first: index,
                    last: index,
                    text: card_text(line),
                    done: card_done(line),
                });
                columns[column_index].cards.push(card.clone().unwrap());
            } else if card.is_some()
                && (stripped.is_empty() || line.starts_with(' ') || line.starts_with('\t'))
            {
                if !stripped.is_empty() {
                    if let Some(current) = card.as_mut() {
                        current.last = index;
                    }
                    if let Some(last) = columns[column_index].cards.last_mut() {
                        last.last = index;
                    }
                }
            } else {
                card = None;
            }
        }
    }
    BoardSpan { columns }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn lines(values: &[&str]) -> Vec<String> {
        values.iter().map(|value| value.to_string()).collect()
    }

    #[test]
    fn parses_columns_cards_and_continuations() {
        let board = parse(&lines(&[
            "# Sprint",
            "",
            "## To Do",
            "- [ ] write the thing",
            "- [ ] read the docs",
            "",
            "## Doing",
            "- [ ] the other thing",
            "  with a second line",
            "",
            "## Done",
            "- [x] the easy one",
        ]));
        assert_eq!(
            board
                .columns
                .iter()
                .map(|c| c.name.as_str())
                .collect::<Vec<_>>(),
            ["To Do", "Doing", "Done"]
        );
        assert_eq!(
            board
                .columns
                .iter()
                .map(|c| c.cards.len())
                .collect::<Vec<_>>(),
            [2, 1, 1]
        );
        assert_eq!(board.columns[1].cards[0].first, 7);
        assert_eq!(board.columns[1].cards[0].last, 8);
        assert!(board.columns[2].cards[0].done);
        assert!(!board.columns[0].cards[0].done);
    }

    #[test]
    fn predicates_match_python_shapes() {
        assert!(is_card_line("- [ ] x"));
        assert!(is_card_line("* x"));
        assert!(is_card_line("+ [X] x"));
        assert!(!is_card_line(" - x"));
        assert!(!is_card_line("## x"));
        assert_eq!(card_text("- [x] hello"), "hello");
        assert_eq!(card_text("- x"), "x".to_string());
        assert_eq!(card_text("plain"), "plain");
        assert!(card_done("- [X] x"));
        assert!(!card_done("- [ ] x"));
        assert!(!card_done("- [y] x"));
    }

    #[test]
    fn column_names_and_empty_columns() {
        let board = parse(&lines(&["## A", "## B", "## C"]));
        assert_eq!(board.columns.len(), 3);
        assert!(board.columns.iter().all(|column| column.cards.is_empty()));
        assert_eq!(board.columns[0].end, 0);
        assert_eq!(board.columns[2].end, 2);
    }

    #[test]
    fn non_column_text_is_ignored() {
        assert!(parse(&lines(&["#### not a column", "# nope"]))
            .columns
            .is_empty());
    }
}
