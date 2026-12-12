//! Python-parity port of `fastprompter.ui.qt_text_coords` (T-1551).
//!
//! Qt `QTextDocument` positions count UTF-16 code units; Python `str` indexes
//! count Unicode scalar values. These four functions are the ONE sanctioned
//! bridge between the coordinate systems. Every returned index is a Python
//! character index; every accepted position is a Qt UTF-16 position. The
//! mid-surrogate rule is part of the contract: a position landing inside a
//! surrogate pair maps to the index of the character itself, exactly as the
//! Python implementation documents.

/// How many UTF-16 code units `text` occupies (Qt's idea of its length).
pub fn qt_units(text: &str) -> usize {
    text.chars().map(char::len_utf16).sum()
}

/// `prefix[i]` is the unit width of the first `i` characters.
///
/// ONE pass per call, so the batch conversion below never re-encodes a prefix
/// for every endpoint (the Python canonical path is `qa_units(s[:i])` per
/// endpoint, which is O(n) each).
fn prefix_units(text: &str) -> Vec<usize> {
    let mut prefix = Vec::with_capacity(text.chars().count() + 1);
    prefix.push(0);
    let mut total = 0usize;
    for ch in text.chars() {
        total += ch.len_utf16();
        prefix.push(total);
    }
    prefix
}

/// Convert a Python code-point index in `text` to a Qt UTF-16 position.
pub fn py_to_qt(text: &str, index: i64) -> usize {
    if index <= 0 {
        return 0;
    }
    // Only the prefix before `index` is measured: a per-call O(n) table would
    // make the single-endpoint path slower than Python's C-speed encode.
    let mut units = 0usize;
    for (seen, ch) in text.chars().enumerate() {
        if seen >= index as usize {
            break;
        }
        units += ch.len_utf16();
    }
    units
}

/// Convert a Qt UTF-16 position into a Python code-point index in `text`.
pub fn qt_to_py(text: &str, position: i64) -> usize {
    if position <= 0 {
        return 0;
    }
    let mut units = 0usize;
    for (index, ch) in text.chars().enumerate() {
        let width = ch.len_utf16();
        let at = position as usize;
        if at <= units || at < units + width {
            // Before this character, or inside its surrogate pair: the
            // character itself is the owning index.
            return index;
        }
        if at == units + width {
            // Exactly on the boundary after this character.
            return index + 1;
        }
        units += width;
    }
    text.chars().count()
}

/// Convert a complete list of Python code-point spans into Qt UTF-16 spans.
///
/// Called exactly once at the GUI/document boundary against the same immutable
/// snapshot the spans were computed from. The prefix table is built once for
/// the whole batch.
pub fn convert_spans(text: &str, spans: &[(i64, i64)]) -> Vec<(usize, usize)> {
    let prefix = prefix_units(text);
    let chars = prefix.len() - 1;
    let map = |index: i64| -> usize {
        if index <= 0 {
            0
        } else if index as usize >= chars {
            prefix[chars]
        } else {
            prefix[index as usize]
        }
    };
    spans
        .iter()
        .map(|&(start, end)| (map(start), map(end)))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn units_count_utf16_not_codepoints() {
        assert_eq!(qt_units(""), 0);
        assert_eq!(qt_units("abc"), 3);
        assert_eq!(qt_units("😀"), 2);
        assert_eq!(qt_units("A😀B"), 4);
        assert_eq!(qt_units("日本語"), 3);
    }

    #[test]
    fn py_to_qt_clamps_and_widens() {
        assert_eq!(py_to_qt("A😀B", 0), 0);
        assert_eq!(py_to_qt("A😀B", -3), 0);
        assert_eq!(py_to_qt("A😀B", 1), 1);
        assert_eq!(py_to_qt("A😀B", 2), 3);
        assert_eq!(py_to_qt("A😀B", 3), 4);
        assert_eq!(py_to_qt("A😀B", 99), 4);
    }

    #[test]
    fn qt_to_py_maps_boundaries_and_mid_pair() {
        assert_eq!(qt_to_py("A😀B", 0), 0);
        assert_eq!(qt_to_py("A😀B", 1), 1);
        // A position inside the surrogate pair maps to the character itself.
        assert_eq!(qt_to_py("A😀B", 2), 1);
        assert_eq!(qt_to_py("A😀B", 3), 2);
        assert_eq!(qt_to_py("A😀B", 4), 3);
        assert_eq!(qt_to_py("A😀B", 99), 3);
        assert_eq!(qt_to_py("😀", 1), 0);
        assert_eq!(qt_to_py("😀", 2), 1);
    }

    #[test]
    fn convert_spans_is_endpoint_equivalent() {
        let text = "A😀B日";
        let spans = [(-5, 0), (0, 99), (1, 2), (2, 3), (3, 4)];
        let batch = convert_spans(text, &spans);
        let one_by_one: Vec<(usize, usize)> = spans
            .iter()
            .map(|&(start, end)| (py_to_qt(text, start), py_to_qt(text, end)))
            .collect();
        assert_eq!(batch, one_by_one);
        assert_eq!(batch[0], (0, 0));
        assert_eq!(batch[1], (0, 5));
    }
}
