//! Editor statistics over immutable text snapshots.

use crate::unicode_compat;

/// Count transitions into non-whitespace runs, like Python len(text.split()).
/// The C0 separators U+001C..U+001F are whitespace in Python too.
pub fn word_count(text: &str) -> usize {
    let mut count = 0;
    let mut previous_space = true;
    for ch in text.chars() {
        let space = match ch {
            '\t'..='\r' | '\u{1c}'..=' ' => true,
            '\0'..='\x7f' => false,
            _ => unicode_compat::is_space(ch),
        };
        count += usize::from(previous_space && !space);
        previous_space = space;
    }
    count
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn counts_python_whitespace_runs() {
        assert_eq!(word_count(""), 0);
        assert_eq!(word_count(" \r\n\t "), 0);
        assert_eq!(word_count("a\u{1c}b\u{1f}c\u{85}d\u{a0}e"), 5);
        assert_eq!(word_count("🐍\u{200b}🦀\u{2029}猫\u{3000}ёж"), 3);
    }
}
