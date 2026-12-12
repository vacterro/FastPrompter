//! Python-parity port of `fastprompter.ui.clipboard_tsv`.
//!
//! The parser is the original single-pass state machine, including its lenient
//! handling of a leading quote that is not a well-formed quoted field. Input is
//! held as `Vec<char>` so every index is a Python code point; no UTF-8 byte
//! offset is ever exposed. `scan_shape` never allocates a cell string.

/// Encode one cell: quoted only when a quote, tab or line break is present.
pub fn encode_cell(cell: Option<&str>) -> String {
    let text = cell.unwrap_or("");
    if text.contains(['"', '\t', '\n', '\r']) {
        let mut out = String::with_capacity(text.len() + 2);
        out.push('"');
        for ch in text.chars() {
            if ch == '"' {
                out.push('"');
            }
            out.push(ch);
        }
        out.push('"');
        out
    } else {
        text.to_string()
    }
}

/// Encode a rectangular grid as a TSV payload, one row per line.
pub fn encode_grid(rows: &[Vec<Option<String>>]) -> String {
    if rows.is_empty() {
        return String::new();
    }
    let mut encoded_rows = Vec::with_capacity(rows.len());
    for row in rows {
        if row.len() == 1 && row[0].as_deref().is_none_or(str::is_empty) {
            encoded_rows.push("\"\"".to_string());
        } else {
            let cells: Vec<String> = row
                .iter()
                .map(|cell| encode_cell(cell.as_deref()))
                .collect();
            encoded_rows.push(cells.join("\t"));
        }
    }
    encoded_rows.join("\n")
}

/// Index of the closing quote of a well-formed quoted field, or None.
fn quoted_end(payload: &[char], start: usize) -> Option<usize> {
    let mut index = start + 1;
    let n = payload.len();
    while index < n {
        let ch = payload[index];
        if ch == '"' {
            if index + 1 < n && payload[index + 1] == '"' {
                index += 2;
                continue;
            }
            let next = payload.get(index + 1).copied();
            return match next {
                None | Some('\t') | Some('\r') | Some('\n') => Some(index),
                _ => None,
            };
        }
        index += 1;
    }
    None
}

struct Parser {
    collect: bool,
    grid: Vec<Vec<String>>,
    row: Vec<String>,
    field: Vec<char>,
    n_rows: usize,
    n_cols: usize,
    trailing_empty: usize,
    fields_in_row: usize,
    row_any_char: bool,
    field_empty: bool,
}

impl Parser {
    fn new(collect: bool) -> Self {
        Self {
            collect,
            grid: Vec::new(),
            row: Vec::new(),
            field: Vec::new(),
            n_rows: 1,
            n_cols: 1,
            trailing_empty: 0,
            fields_in_row: 0,
            row_any_char: false,
            field_empty: true,
        }
    }

    fn end_row(&mut self) {
        self.n_cols = self.n_cols.max(self.fields_in_row + 1);
        if self.collect {
            self.row.push(self.field.iter().collect());
            self.grid.push(self.row.clone());
            self.row.clear();
            self.field.clear();
        }
        self.field_empty = true;
        self.trailing_empty = if !self.row_any_char && self.fields_in_row == 0 {
            self.trailing_empty + 1
        } else {
            0
        };
        self.fields_in_row = 0;
        self.row_any_char = false;
        self.n_rows += 1;
    }

    fn finish(mut self) -> (Option<Vec<Vec<String>>>, usize, usize) {
        self.n_cols = self.n_cols.max(self.fields_in_row + 1);
        if self.collect {
            self.row.push(self.field.iter().collect());
            self.grid.push(std::mem::take(&mut self.row));
        }
        if !self.row_any_char && self.fields_in_row == 0 {
            self.trailing_empty += 1;
        } else {
            self.trailing_empty = 0;
        }
        if self.collect {
            for _ in 0..self.trailing_empty {
                self.grid.pop();
            }
        }
        let final_rows = self.n_rows.saturating_sub(self.trailing_empty);
        let final_cols = if final_rows > 0 { self.n_cols } else { 0 };
        let grid = if self.collect { Some(self.grid) } else { None };
        (grid, final_rows, final_cols)
    }
}

fn append_unescaped(payload: &[char], start: usize, end: usize, field: &mut Vec<char>) {
    let mut index = start;
    while index < end {
        let ch = payload[index];
        field.push(ch);
        if ch == '"' && index + 1 < end && payload[index + 1] == '"' {
            index += 2;
            continue;
        }
        index += 1;
    }
}

fn parse(payload: &str, collect: bool) -> (Option<Vec<Vec<String>>>, usize, usize) {
    if payload.is_empty() {
        return (if collect { Some(Vec::new()) } else { None }, 0, 0);
    }
    let chars: Vec<char> = payload.chars().collect();
    let n = chars.len();
    let mut parser = Parser::new(collect);
    let mut index = 0usize;
    while index < n {
        let ch = chars[index];
        if ch == '"' && parser.field_empty {
            if let Some(end) = quoted_end(&chars, index) {
                if collect {
                    append_unescaped(&chars, index + 1, end, &mut parser.field);
                }
                parser.row_any_char = true;
                parser.field_empty = false;
                index = end + 1;
                continue;
            }
        }
        if ch == '\t' {
            if collect {
                parser.row.push(parser.field.iter().collect());
                parser.field.clear();
            }
            parser.field_empty = true;
            parser.fields_in_row += 1;
            index += 1;
            continue;
        }
        if ch == '\r' || ch == '\n' {
            if ch == '\r' && index + 1 < n && chars[index + 1] == '\n' {
                index += 1;
            }
            parser.end_row();
            index += 1;
            continue;
        }
        if collect {
            parser.field.push(ch);
        }
        parser.row_any_char = true;
        parser.field_empty = false;
        index += 1;
    }
    parser.finish()
}

/// Index of the closing quote of a well-formed quoted field, or None.
///
/// Byte-level: every structural character (`"`, tab, CR, LF) is ASCII, so a
/// UTF-8 continuation byte can never be mistaken for one.
fn quoted_end_bytes(payload: &[u8], start: usize) -> Option<usize> {
    let mut index = start + 1;
    let n = payload.len();
    while index < n {
        if payload[index] == b'"' {
            if index + 1 < n && payload[index + 1] == b'"' {
                index += 2;
                continue;
            }
            return match payload.get(index + 1).copied() {
                None | Some(b'\t') | Some(b'\r') | Some(b'\n') => Some(index),
                _ => None,
            };
        }
        index += 1;
    }
    None
}

/// `(rows, columns)` of a payload without materialising any cell.
///
/// This is the paste-budget guard, so it streams the UTF-8 bytes directly: no
/// `Vec<char>` (4 bytes per code point) and no cell strings. The state machine
/// is identical to [`decode_grid`]'s, which keeps the preflight shape and the
/// materialised grid from disagreeing.
pub fn scan_shape(payload: &str) -> (usize, usize) {
    if payload.is_empty() {
        return (0, 0);
    }
    let bytes = payload.as_bytes();
    let n = bytes.len();
    let mut n_rows = 1usize;
    let mut n_cols = 1usize;
    let mut fields_in_row = 0usize;
    let mut trailing_empty = 0usize;
    let mut row_any_char = false;
    let mut field_empty = true;
    let mut index = 0usize;
    while index < n {
        let byte = bytes[index];
        if byte == b'"' && field_empty {
            if let Some(end) = quoted_end_bytes(bytes, index) {
                row_any_char = true;
                field_empty = false;
                index = end + 1;
                continue;
            }
        }
        if byte == b'\t' {
            field_empty = true;
            fields_in_row += 1;
            index += 1;
            continue;
        }
        if byte == b'\r' || byte == b'\n' {
            if byte == b'\r' && index + 1 < n && bytes[index + 1] == b'\n' {
                index += 1;
            }
            n_cols = n_cols.max(fields_in_row + 1);
            field_empty = true;
            trailing_empty = if !row_any_char && fields_in_row == 0 {
                trailing_empty + 1
            } else {
                0
            };
            fields_in_row = 0;
            row_any_char = false;
            n_rows += 1;
            index += 1;
            continue;
        }
        row_any_char = true;
        field_empty = false;
        index += 1;
    }
    n_cols = n_cols.max(fields_in_row + 1);
    if !row_any_char && fields_in_row == 0 {
        trailing_empty += 1;
    } else {
        trailing_empty = 0;
    }
    let final_rows = n_rows.saturating_sub(trailing_empty);
    let final_cols = if final_rows > 0 { n_cols } else { 0 };
    (final_rows, final_cols)
}

/// The rectangular grid a payload describes.
pub fn decode_grid(payload: &str) -> Vec<Vec<String>> {
    let (grid, _, _) = parse(payload, true);
    grid.unwrap_or_default()
}

/// True when any cell holds a line break.
pub fn has_multiline_cell(grid: &[Vec<String>]) -> bool {
    grid.iter()
        .flat_map(|row| row.iter())
        .any(|cell| cell.contains('\n') || cell.contains('\r'))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn cells(values: &[Option<&str>]) -> Vec<Option<String>> {
        values
            .iter()
            .map(|value| value.map(str::to_string))
            .collect()
    }

    fn decoded(grid: &[Vec<Option<String>>]) -> Vec<Vec<String>> {
        grid.iter()
            .map(|row| {
                row.iter()
                    .map(|cell| cell.clone().unwrap_or_default())
                    .collect()
            })
            .collect()
    }

    #[test]
    fn encoding_rules() {
        assert_eq!(encode_cell(Some("plain")), "plain");
        assert_eq!(encode_cell(Some("")), "");
        assert_eq!(encode_cell(None), "");
        assert_eq!(encode_cell(Some("a\tb")), "\"a\tb\"");
        assert_eq!(encode_cell(Some("a\nb")), "\"a\nb\"");
        assert_eq!(encode_cell(Some("say \"hi\"")), "\"say \"\"hi\"\"\"");
        assert_eq!(encode_grid(&[]), "");
        assert_eq!(encode_grid(&[cells(&[Some("")])]), "\"\"");
        assert_eq!(encode_grid(&[cells(&[None])]), "\"\"");
        assert_eq!(encode_grid(&[cells(&[Some("a"), Some("b")])]), "a\tb");
    }

    #[test]
    fn ordinary_payload_shapes() {
        assert_eq!(decode_grid("a\tb"), vec![vec!["a", "b"]]);
        assert_eq!(
            decode_grid("a\tb\nc\td"),
            vec![vec!["a", "b"], vec!["c", "d"]]
        );
        assert_eq!(decode_grid("a\tb\n"), vec![vec!["a", "b"]]);
        assert_eq!(decode_grid("a\tb\n\n"), vec![vec!["a", "b"]]);
        assert_eq!(
            decode_grid("a\tb\r\nc\td\r\n"),
            vec![vec!["a", "b"], vec!["c", "d"]]
        );
        assert_eq!(decode_grid("a\t\tb"), vec![vec!["a", "", "b"]]);
        assert_eq!(decode_grid("a\tb\t"), vec![vec!["a", "b", ""]]);
        assert_eq!(decode_grid("\ta"), vec![vec!["", "a"]]);
        assert_eq!(decode_grid("a\n\nb"), vec![vec!["a"], vec![""], vec!["b"]]);
        assert_eq!(decode_grid("single"), vec![vec!["single"]]);
        assert_eq!(decode_grid("a\tb\nc"), vec![vec!["a", "b"], vec!["c"]]);
    }

    #[test]
    fn quoting_and_malformed_quotes() {
        assert_eq!(
            decode_grid("\"alpha\tbeta\"\tX"),
            vec![vec!["alpha\tbeta", "X"]]
        );
        assert_eq!(decode_grid("\"a\nb\"\tX"), vec![vec!["a\nb", "X"]]);
        assert_eq!(
            decode_grid("\"unterminated\tX"),
            vec![vec!["\"unterminated", "X"]]
        );
        assert_eq!(decode_grid("\"a\"b\tX"), vec![vec!["\"a\"b", "X"]]);
        for text in ["\"", "\"\"", "a\"", "\"a", "\"a\""] {
            let grid = vec![cells(&[Some(text)])];
            assert_eq!(decode_grid(&encode_grid(&grid)), decoded(&grid));
        }
    }

    #[test]
    fn unicode_and_trailing_empties() {
        let grid = vec![
            cells(&[Some("Ünïcødé"), Some("日本語")]),
            cells(&[Some("emoji 🙂"), Some("кириллица")]),
        ];
        assert_eq!(decode_grid(&encode_grid(&grid)), decoded(&grid));
        let grid = vec![
            cells(&[Some("a"), Some(""), Some("")]),
            cells(&[Some(""), Some("b"), Some("")]),
        ];
        assert_eq!(decode_grid(&encode_grid(&grid)), decoded(&grid));
        for grid in [
            vec![cells(&[Some("x")]), cells(&[Some("")])],
            vec![cells(&[Some("")]), cells(&[Some("x")]), cells(&[Some("")])],
            vec![cells(&[Some("")])],
            vec![cells(&[Some("")]), cells(&[Some("")])],
        ] {
            assert_eq!(decode_grid(&encode_grid(&grid)), decoded(&grid));
            assert_eq!(scan_shape(&encode_grid(&grid)), (grid.len(), 1));
        }
    }

    #[test]
    fn shape_scan_matches_grid() {
        for payload in [
            "a\tb",
            "a\tb\nc\td",
            "a\tb\n",
            "a\tb\n\n",
            "a\n\nb",
            "\"a\tb\"\tX",
            "\"a\nb\"\tX",
            "a\tb\t",
            "\ta",
            "single",
            "\"q\"\t\"r\"\n\"s\"\t\"t\"",
            "a\tb\r\nc\td\r\n",
        ] {
            let (rows, cols) = scan_shape(payload);
            let grid = decode_grid(payload);
            assert_eq!(rows, grid.len());
            assert_eq!(cols, grid.iter().map(Vec::len).max().unwrap_or(0));
        }
        assert_eq!(scan_shape("\"a\nb\"\tX"), (1, 2));
        let huge = "x".repeat(100).to_string() + "\t";
        let huge = huge.repeat(20000);
        assert_eq!(scan_shape(&huge), (1, 20001));
    }

    #[test]
    fn randomized_roundtrip() {
        let tokens = [
            "",
            " ",
            "  ",
            "x",
            "hello",
            "quote\"in\"cell",
            "\"",
            "\"\"",
            "tab\there",
            "\t",
            "pipe|here",
            "\\",
            "\\\\",
            "日本語",
            "emoji🙂",
        ];
        let mut state = 42u64;
        let mut next = || {
            state = state.wrapping_mul(6364136223846793005).wrapping_add(1);
            (state >> 33) as usize
        };
        for _ in 0..5000 {
            let rows = next() % 8 + 1;
            let cols = next() % 5 + 1;
            let grid: Vec<Vec<Option<String>>> = (0..rows)
                .map(|_| {
                    (0..cols)
                        .map(|_| Some(tokens[next() % tokens.len()].to_string()))
                        .collect()
                })
                .collect();
            let encoded = encode_grid(&grid);
            let decoded = decode_grid(&encoded);
            let expected: Vec<Vec<String>> = grid
                .iter()
                .map(|row| {
                    row.iter()
                        .map(|cell| cell.clone().unwrap_or_default())
                        .collect()
                })
                .collect();
            assert_eq!(decoded, expected);
            let shape = scan_shape(&encoded);
            assert_eq!(shape.0, decoded.len());
            assert_eq!(shape.1, decoded.iter().map(Vec::len).max().unwrap_or(0));
        }
    }

    #[test]
    fn byte_scan_matches_char_state_machine() {
        let fixed = [
            "",
            "\"",
            "\"\"",
            "\"\"\"",
            "\"a\"b\tX",
            "\"\t\"\t\"",
            "\"a\nb\"\tX",
            "\"unterminated\tX",
            "a\tb\r\nc\td\r\n",
        ];
        for payload in fixed {
            let scan = scan_shape(payload);
            let (_, rows, cols) = parse(payload, false);
            assert_eq!(scan, (rows, cols), "payload {payload:?}");
        }
        let tokens = [
            "\"", "a", "\t", "\n", "\r", "日本", "🙂", "", "\"\"", "\"a\"", "\\",
        ];
        let mut state = 7u64;
        let mut next = || {
            state = state.wrapping_mul(6364136223846793005).wrapping_add(1);
            (state >> 33) as usize
        };
        for _ in 0..20_000 {
            let payload: String = (0..next() % 24)
                .map(|_| tokens[next() % tokens.len()])
                .collect();
            let scan = scan_shape(&payload);
            let (_, rows, cols) = parse(&payload, false);
            assert_eq!(scan, (rows, cols), "payload {payload:?}");
            let grid = decode_grid(&payload);
            assert_eq!(rows, grid.len(), "payload {payload:?}");
            assert_eq!(cols, grid.iter().map(Vec::len).max().unwrap_or(0));
        }
    }

    #[test]
    fn malformed_quote_payload_stays_linear() {
        let no_closer = format!("\"{}", "x".repeat(500_000));
        assert_eq!(scan_shape(&no_closer), (1, 1));
        let repeated = "\"a\"b\t".repeat(50_000);
        let (rows, cols) = scan_shape(&repeated);
        assert_eq!(rows, 1);
        assert_eq!(cols, 50_001);
    }

    #[test]
    fn multiline_detection() {
        assert!(has_multiline_cell(&[vec!["a\nb".to_string()]]));
        assert!(has_multiline_cell(&[vec!["a\rb".to_string()]]));
        assert!(!has_multiline_cell(&[vec!["a\tb".to_string()]]));
        assert!(!has_multiline_cell(&[]));
    }
}
