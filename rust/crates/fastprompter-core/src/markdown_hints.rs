//! Necessary markers for the live editor's inline rules. A set bit only
//! permits a full match attempt; it never authorizes formatting or a link.

const STAR: u8 = 1;
const UNDERSCORE: u8 = 2;
const STRIKE: u8 = 4;
const TAG: u8 = 8;
pub const CODE: u8 = 16;
const IMAGE: u8 = 32;
pub const BRACKET: u8 = 64;
pub const BARE: u8 = 128;

pub fn inline_mask(text: &str) -> u8 {
    let bytes = text.as_bytes();
    let mut mask = 0u8;
    // memchr-style byte search for each literal marker: the CPython canon
    // does eight C-speed `in` scans, so a per-byte dispatch loop loses.
    // Each scan stops as soon as its bit is set.
    if bytes.contains(&b'*') {
        mask |= STAR;
    }
    if bytes.contains(&b'_') {
        mask |= UNDERSCORE;
    }
    if bytes.windows(2).any(|w| w == b"~~") {
        mask |= STRIKE;
    }
    if bytes.contains(&b'#') {
        mask |= TAG;
    }
    if bytes.contains(&b'`') {
        mask |= CODE;
    }
    if bytes.contains(&b'[') {
        mask |= BRACKET;
        if bytes.windows(2).any(|w| w == b"![") {
            mask |= IMAGE;
        }
    }
    let has_bare = bytes
        .iter()
        .enumerate()
        .any(|(i, &byte)| {
            (byte == b':' && (bytes[i + 1..].starts_with(b"//")
                || (i > 0 && matches!(bytes[i - 1], b'o' | b'O'))))
                || (byte == b'.'
                    && i >= 3
                    && bytes[i - 3..i].eq_ignore_ascii_case(b"www"))
        });
    if has_bare {
        mask |= BARE;
    }
    mask
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn markers_are_literal_and_url_prefix_is_case_insensitive() {
        assert_eq!(inline_mask("猫。plain! ＊［ ~"), 0);
        assert_eq!(inline_mask("ёж WwW.Example"), BARE);
        assert_eq!(inline_mask("MAILTO:x"), BARE);
        assert_eq!(inline_mask("12:30"), 0);
        assert_eq!(inline_mask("![file](x)"), IMAGE | BRACKET);
        assert_eq!(
            inline_mask("*_~~#`"),
            STAR | UNDERSCORE | STRIKE | TAG | CODE
        );
    }
}
