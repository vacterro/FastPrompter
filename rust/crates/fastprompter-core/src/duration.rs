//! 1:1 port of the pure text slice of `fastprompter.core.duration`
//! (T-1589): `parse_duration`, `parse_when`, `format_remaining`.
//!
//! What stays Python by design: `resolve_target`'s datetime
//! arithmetic (the wrappers compose it from the same helpers in
//! Python), `PRESETS` (data), and `now` handling.
//!
//! Return shapes keep the boundary scalar-only:
//! - `parse_duration_secs(text) -> Option<i64>`: total seconds after
//!   the canon's `round(total)` (banker's rounding, as Python).
//! - `parse_when_parts(text, now_triple) -> Option<(y,m,d,H,M)>` plus
//!   a day-offset/bump already applied in day arithmetic on triples;
//!   the wrapper rebuilds `datetime` falling back to the canon on any
//!   disagreement (e.g. year < 1 or > 9999 from a bump — Python would
//!   raise OverflowError; the port refuses instead and the wrapper
//!   re-raises via the canon path).
//! - `format_remaining` is already native in the timers slice via
//!   `timers::countdown` shapes; here it is ported in full (short /
//!   minutes flags) as `format_remaining_text`.
//!
//! Parity notes:
//! - `\d` is Unicode Nd (`_DECIMAL_DIGIT_RANGES` from silo_presets,
//!   CPython 3.12 / Unicode 15.0.0), and `int()`/`float()` accept those
//!   digits with their Nd values. The port parses digits by Nd value.
//! - `_PART_RE = (\d+(?:[.,]\d+)?)\s*([a-zA-Zа-яА-ЯёЁ]*)`: the letter
//!   class is ASCII + Cyrillic а-я/А-Я + ё/Ё only. `\s` in the regex
//!   is Python Unicode whitespace. Matches are non-overlapping
//!   leftmost scans; junk between matches is checked against
//!   `strip(" ,;+&\t")` plus the filler words `and`/`и`.
//! - The input is `.strip().lower()`ed first (Python full lowercasing
//!   via `unicode_compat::lower`); unit lookup is longest-first per
//!   `_UNITS` order with the prefix rule for longer stems.
//! - `float(m.group(1).replace(",", "."))` — Python float parsing of
//!   an Nd-digit decimal string; the port computes the same f64 by
//!   Nd-value accumulation (exact for the magnitudes involved, and
//!   verified by fuzz against the canon).
//! - Clock/date regexes are anchored scans, hand-written.
//! - ISO date validity follows the proleptic Gregorian calendar
//!   (same leap rule as `timers` month lengths).

use crate::unicode_compat as uc;

pub const MAX_SECONDS: i64 = 365 * 24 * 3600;

/// `(names, seconds)` longest-first, canon `_UNITS` order.
const UNITS: &[(&[&str], f64)] = &[
    (
        &[
            "weeks",
            "week",
            "wk",
            "w",
            "\u{043d}\u{0435}\u{0434}\u{0435}\u{043b}",
        ],
        7.0 * 24.0 * 3600.0,
    ),
    (
        &[
            "days",
            "day",
            "d",
            "\u{0434}\u{043d}\u{0435}\u{0439}",
            "\u{0434}\u{043d}\u{044f}",
            "\u{0434}\u{0435}\u{043d}\u{044c}",
            "\u{0434}",
        ],
        24.0 * 3600.0,
    ),
    (
        &[
            "hours",
            "hour",
            "hrs",
            "hr",
            "h",
            "\u{0447}\u{0430}\u{0441}\u{043e}\u{0432}",
            "\u{0447}\u{0430}\u{0441}\u{0430}",
            "\u{0447}\u{0430}\u{0441}",
            "\u{0447}",
        ],
        3600.0,
    ),
    (
        &[
            "minutes",
            "minute",
            "mins",
            "min",
            "m",
            "\u{043c}\u{0438}\u{043d}\u{0443}\u{0442}",
            "\u{043c}\u{0438}\u{043d}",
            "\u{043c}",
        ],
        60.0,
    ),
    (
        &[
            "seconds",
            "second",
            "secs",
            "sec",
            "s",
            "\u{0441}\u{0435}\u{043a}\u{0443}\u{043d}\u{0434}",
            "\u{0441}\u{0435}\u{043a}",
            "\u{0441}",
        ],
        1.0,
    ),
];

pub fn is_py_space_pub(c: char) -> bool {
    is_py_space(c)
}

fn is_py_space(c: char) -> bool {
    matches!(c, '\t'..='\r' | '\u{1c}'..=' ') || (c > '\u{7f}' && uc::is_space(c))
}

fn py_lower(s: &str) -> String {
    uc::lower(py_strip(s))
}

fn py_strip(s: &str) -> &str {
    s.trim_matches(is_py_space)
}

fn is_letter(c: char) -> bool {
    c.is_ascii_alphabetic()
        || ('\u{0430}'..='\u{044f}').contains(&c)
        || ('\u{0410}'..='\u{042f}').contains(&c)
        || c == '\u{0451}'
        || c == '\u{0401}'
}

/// Nd digit value (0-9 within its block), or None. Blocks are ranges
/// of exactly 10 starting at a multiple-of-10 codepoint in the table
/// generated from Unicode 15.0.0 Nd categories.
pub fn digit_value_pub(c: char) -> Option<u32> {
    digit_value(c)
}

fn digit_value(c: char) -> Option<u32> {
    let cp = c as u32;
    // ASCII fast path.
    if (0x30..=0x39).contains(&cp) {
        return Some(cp - 0x30);
    }
    // Block starts are the lo of each 10-wide Nd range; the merged
    // mathematical-digit range 0x1D7CE..=0x1D7FF holds five blocks of
    // ten, each still aligned so (cp - lo) % 10 is the value within
    // its block — but a codepoint in a gap between blocks within a
    // merged range must not match. The ranges below keep each block
    // separate except that merged one; handle it by table lookup.
    if DECIMAL_DIGIT_RANGES
        .binary_search_by(|&(lo, hi)| {
            if cp < lo {
                std::cmp::Ordering::Greater
            } else if cp > hi {
                std::cmp::Ordering::Less
            } else {
                std::cmp::Ordering::Equal
            }
        })
        .is_ok()
    {
        // Find the block lo <= cp with (cp - lo) < 10 by scanning the
        // (short) table for the containing range start aligned to 10.
        for &(lo, hi) in DECIMAL_DIGIT_RANGES {
            if lo <= cp && cp <= hi {
                // Block start is lo rounded down to a multiple of 10
                // offset within this range: digits are consecutive
                // from lo in every Nd block except the merged
                // mathematical range, whose blocks start at
                // 0x1D7CE + 10k. Compute value accordingly.
                let block_start = if lo == 0x1D7CE {
                    lo + ((cp - lo) / 10) * 10
                } else {
                    lo
                };
                if cp - block_start < 10 {
                    return Some(cp - block_start);
                }
                return None;
            }
        }
    }
    None
}

const DECIMAL_DIGIT_RANGES: &[(u32, u32)] = &[
    (0x30, 0x39),
    (0x660, 0x669),
    (0x6F0, 0x6F9),
    (0x7C0, 0x7C9),
    (0x966, 0x96F),
    (0x9E6, 0x9EF),
    (0xA66, 0xA6F),
    (0xAE6, 0xAEF),
    (0xB66, 0xB6F),
    (0xBE6, 0xBEF),
    (0xC66, 0xC6F),
    (0xCE6, 0xCEF),
    (0xD66, 0xD6F),
    (0xDE6, 0xDEF),
    (0xE50, 0xE59),
    (0xED0, 0xED9),
    (0xF20, 0xF29),
    (0x1040, 0x1049),
    (0x1090, 0x1099),
    (0x17E0, 0x17E9),
    (0x1810, 0x1819),
    (0x1946, 0x194F),
    (0x19D0, 0x19D9),
    (0x1A80, 0x1A89),
    (0x1A90, 0x1A99),
    (0x1B50, 0x1B59),
    (0x1BB0, 0x1BB9),
    (0x1C40, 0x1C49),
    (0x1C50, 0x1C59),
    (0xA620, 0xA629),
    (0xA8D0, 0xA8D9),
    (0xA900, 0xA909),
    (0xA9D0, 0xA9D9),
    (0xA9F0, 0xA9F9),
    (0xAA50, 0xAA59),
    (0xABF0, 0xABF9),
    (0xFF10, 0xFF19),
    (0x104A0, 0x104A9),
    (0x10D30, 0x10D39),
    (0x11066, 0x1106F),
    (0x110F0, 0x110F9),
    (0x11136, 0x1113F),
    (0x111D0, 0x111D9),
    (0x112F0, 0x112F9),
    (0x11450, 0x11459),
    (0x114D0, 0x114D9),
    (0x11650, 0x11659),
    (0x116C0, 0x116C9),
    (0x11730, 0x11739),
    (0x118E0, 0x118E9),
    (0x11950, 0x11959),
    (0x11C50, 0x11C59),
    (0x11D50, 0x11D59),
    (0x11DA0, 0x11DA9),
    (0x11F50, 0x11F59),
    (0x16A60, 0x16A69),
    (0x16AC0, 0x16AC9),
    (0x16B50, 0x16B59),
    (0x1D7CE, 0x1D7FF),
    (0x1E140, 0x1E149),
    (0x1E2F0, 0x1E2F9),
    (0x1E4F0, 0x1E4F9),
    (0x1E950, 0x1E959),
    (0x1FBF0, 0x1FBF9),
];

fn match_unit(word: &str) -> Option<f64> {
    if word.is_empty() {
        return None;
    }
    for (names, secs) in UNITS {
        if names.contains(&word) {
            return Some(*secs);
        }
    }
    for (names, secs) in UNITS {
        for n in *names {
            if n.chars().count() > 1 && word.starts_with(n) {
                return Some(*secs);
            }
        }
    }
    None
}

/// Parse an Nd-digit decimal (`123`, `1.5`, `1,5`) to f64 the way
/// `float(s.replace(",", "."))` does for canon-shaped strings.
fn parse_number(digits: &str) -> f64 {
    let normalized: String = digits
        .chars()
        .map(|c| {
            if c == ',' {
                '.'
            } else if let Some(v) = digit_value(c) {
                char::from_digit(v, 10).unwrap()
            } else {
                c
            }
        })
        .collect();
    normalized.parse::<f64>().unwrap_or(f64::NAN)
}

/// `parse_duration` -> total seconds (post canon `round`), or None.
pub fn parse_duration_secs(text: &str) -> Option<i64> {
    if text.is_empty() {
        return None;
    }
    let s = py_lower(text);
    if s.is_empty() {
        return None;
    }
    // HM shorthand on the lowered string: ^\s*(\d{1,2})\s*[hч]\s*(\d{1,2})\s*$
    if let Some((h, mins)) = hm_shorthand(&s) {
        if mins >= 60 {
            return None;
        }
        return Some(h * 3600 + mins * 60);
    }

    let chars: Vec<(usize, char)> = s.char_indices().collect();
    let byte_at = |ci: usize| -> usize {
        if ci < chars.len() {
            chars[ci].0
        } else {
            s.len()
        }
    };
    let slice = |a: usize, b: usize| -> &str { &s[byte_at(a)..byte_at(b)] };

    let mut total = 0.0f64;
    let mut matched = false;
    let mut last_end = 0usize;
    let mut pending: Option<f64> = None;
    let mut i = 0usize;
    // finditer emulation: search for (\d+(?:[.,]\d+)?)\s*([letters]*)
    while i < chars.len() {
        // find next digit run start
        let mut start = i;
        while start < chars.len() && digit_value(chars[start].1).is_none() {
            start += 1;
        }
        if start >= chars.len() {
            break;
        }
        let mut j = start;
        while j < chars.len() && digit_value(chars[j].1).is_some() {
            j += 1;
        }
        // optional fraction [.,]\d+
        let mut num_end = j;
        if j < chars.len()
            && (chars[j].1 == '.' || chars[j].1 == ',')
            && chars
                .get(j + 1)
                .is_some_and(|&(_, c)| digit_value(c).is_some())
        {
            let mut k = j + 1;
            while k < chars.len() && digit_value(chars[k].1).is_some() {
                k += 1;
            }
            num_end = k;
        }
        // \s*
        let mut m = num_end;
        while m < chars.len() && is_py_space(chars[m].1) {
            m += 1;
        }
        // letters*
        let mut e = m;
        while e < chars.len() && is_letter(chars[e].1) {
            e += 1;
        }

        let between = slice(last_end, start);
        let between_clean: String = between
            .trim_matches(|c| matches!(c, ' ' | ',' | ';' | '+' | '&' | '\t'))
            .to_string();
        if !between_clean.is_empty() && between_clean != "and" && between_clean != "\u{0438}" {
            return None;
        }
        last_end = e;

        let value = parse_number(slice(start, num_end));
        let unit_word = slice(m, e);
        match match_unit(unit_word) {
            None => {
                if !unit_word.is_empty() {
                    return None;
                }
                if pending.is_some() {
                    return None;
                }
                pending = Some(value);
                matched = true;
            }
            Some(unit) => {
                total += value * unit;
                matched = true;
            }
        }
        i = e.max(start + 1);
    }

    let trailing = slice(last_end, chars.len());
    let trailing_clean: String = trailing
        .trim_matches(|c| matches!(c, ' ' | ',' | ';' | '+' | '&' | '\t'))
        .to_string();
    if !trailing_clean.is_empty() && trailing_clean != "and" && trailing_clean != "\u{0438}" {
        return None;
    }
    if !matched {
        return None;
    }
    if let Some(p) = pending {
        total += p * 60.0;
    }
    if total <= 0.0 || total > MAX_SECONDS as f64 {
        return None;
    }
    // Python round(): banker's rounding to nearest even.
    Some(round_half_even(total))
}

fn round_half_even(x: f64) -> i64 {
    let f = x.floor();
    let diff = x - f;
    let base = f as i64;
    if diff < 0.5 {
        base
    } else if diff > 0.5 {
        base + 1
    } else if base % 2 == 0 {
        base
    } else {
        base + 1
    }
}

fn hm_shorthand(s: &str) -> Option<(i64, i64)> {
    // ^\s*(\d{1,2})\s*[hч]\s*(\d{1,2})\s*$ on the lowered string.
    let chars: Vec<char> = s.chars().collect();
    let mut i = 0;
    while i < chars.len() && is_py_space(chars[i]) {
        i += 1;
    }
    let (h, ni) = take_digits(&chars, i, 2)?;
    i = ni;
    while i < chars.len() && is_py_space(chars[i]) {
        i += 1;
    }
    if i >= chars.len() || !(chars[i] == 'h' || chars[i] == '\u{0447}') {
        return None;
    }
    i += 1;
    while i < chars.len() && is_py_space(chars[i]) {
        i += 1;
    }
    let (mins, ni) = take_digits(&chars, i, 2)?;
    i = ni;
    while i < chars.len() && is_py_space(chars[i]) {
        i += 1;
    }
    if i != chars.len() {
        return None;
    }
    Some((h, mins))
}

fn take_digits(chars: &[char], start: usize, max: usize) -> Option<(i64, usize)> {
    let mut v: i64 = 0;
    let mut i = start;
    let mut n = 0;
    while i < chars.len() && n < max && digit_value(chars[i]).is_some() {
        v = v * 10 + digit_value(chars[i])? as i64;
        i += 1;
        n += 1;
    }
    if n == 0 {
        return None;
    }
    Some((v, i))
}

/// `^\s*(\d{1,2})\s*[:.]\s*(\d{2})\s*$` -> (hour, minute).
fn clock_re(s: &str) -> Option<(i64, i64)> {
    let chars: Vec<char> = s.chars().collect();
    let mut i = 0;
    while i < chars.len() && is_py_space(chars[i]) {
        i += 1;
    }
    let (h, ni) = take_digits(&chars, i, 2)?;
    i = ni;
    while i < chars.len() && is_py_space(chars[i]) {
        i += 1;
    }
    if i >= chars.len() || !(chars[i] == ':' || chars[i] == '.') {
        return None;
    }
    i += 1;
    while i < chars.len() && is_py_space(chars[i]) {
        i += 1;
    }
    // exactly 2 minute digits
    let mut mins: i64 = 0;
    let mut n = 0;
    while i < chars.len() && n < 2 {
        mins = mins * 10 + digit_value(chars[i])? as i64;
        i += 1;
        n += 1;
    }
    if n != 2 {
        return None;
    }
    while i < chars.len() && is_py_space(chars[i]) {
        i += 1;
    }
    if i != chars.len() {
        return None;
    }
    Some((h, mins))
}

fn is_leap(y: i64) -> bool {
    (y % 4 == 0 && y % 100 != 0) || y % 400 == 0
}

fn days_in_month(y: i64, m: i64) -> i64 {
    match m {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 => {
            if is_leap(y) {
                29
            } else {
                28
            }
        }
        _ => 0,
    }
}

/// Proleptic-Gregorian (y,m,d) validation like `datetime.date`.
fn valid_date(y: i64, m: i64, d: i64) -> bool {
    (1..=9999).contains(&y) && (1..=12).contains(&m) && d >= 1 && d <= days_in_month(y, m)
}

/// Add days to a (y,m,d) triple (proleptic Gregorian), or None when
/// the result leaves 1..=9999 (canon raises OverflowError there; the
/// wrapper falls back to the canon to reproduce it).
pub fn add_days_pub(y: i64, m: i64, d: i64, add: i64) -> Option<(i64, i64, i64)> {
    add_days(y, m, d, add)
}

fn add_days(y: i64, m: i64, d: i64, add: i64) -> Option<(i64, i64, i64)> {
    // civil-from-days (Howard Hinnant), epoch 1970-01-01 = day 0 here
    // via a March-based era walk on an absolute day count.
    fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
        let y_adj = if m <= 2 { y - 1 } else { y };
        let era = if y_adj >= 0 { y_adj } else { y_adj - 399 } / 400;
        let yoe = y_adj - era * 400;
        let mp = if m > 2 { m - 3 } else { m + 9 };
        let doy = (153 * mp + 2) / 5 + d - 1;
        let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
        era * 146097 + doe - 719468
    }
    fn civil_from_days(z: i64) -> (i64, i64, i64) {
        let z = z + 719468;
        let era = if z >= 0 { z } else { z - 146096 } / 146097;
        let doe = z - era * 146097;
        let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
        let y = yoe + era * 400;
        let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
        let mp = (5 * doy + 2) / 153;
        let d = doy - (153 * mp + 2) / 5 + 1;
        let m = if mp < 10 { mp + 3 } else { mp - 9 };
        (if m <= 2 { y + 1 } else { y }, m, d)
    }
    let r = civil_from_days(days_from_civil(y, m, d) + add);
    if (1..=9999).contains(&r.0) {
        Some(r)
    } else {
        None
    }
}

const TOMORROW: &[&str] = &[
    "tomorrow",
    "tmr",
    "\u{0437}\u{0430}\u{0432}\u{0442}\u{0440}\u{0430}",
];
const TODAY: &[&str] = &[
    "today",
    "\u{0441}\u{0435}\u{0433}\u{043e}\u{0434}\u{043d}\u{044f}",
];

/// `parse_when` on the lowered string with `now` as
/// (year, month, day, hour, minute, second). Returns
/// (y, m, d, H, M, S) with S always 0 except the ISO path (which
/// also zeroes seconds), or None. A past bare time bumps a day;
/// year overflow returns None (wrapper falls back to canon).
pub fn parse_when_parts(
    text: &str,
    now: (i64, i64, i64, i64, i64, i64),
) -> Option<(i64, i64, i64, i64, i64, i64)> {
    if text.is_empty() {
        return None;
    }
    let (ny, nmo, nd, nh, nmi, ns) = now;
    let s_full = py_lower(text);

    // ISO date branch: ^(\d{4})-(\d{1,2})-(\d{1,2})[\st]*
    if let Some(res) = parse_iso_prefix(&s_full) {
        let (y, mo, d, rest) = res;
        if !valid_date(y, mo, d) {
            return None;
        }
        let rest_trim = py_strip(rest);
        if rest_trim.is_empty() {
            return Some((y, mo, d, 0, 0, 0));
        }
        let (h, mi) = clock_re(rest_trim)?;
        if h > 23 || mi > 59 {
            return None;
        }
        return Some((y, mo, d, h, mi, 0));
    }

    let mut s: &str = &s_full;
    let mut day_offset: i64 = 0;
    for word in TOMORROW {
        if let Some(rest) = s.strip_prefix(word) {
            day_offset = 1;
            s = py_strip(rest);
            break;
        }
    }
    if day_offset == 0 {
        for word in TODAY {
            if let Some(rest) = s.strip_prefix(word) {
                s = py_strip(rest);
                break;
            }
        }
    }

    let (hour, minute) = clock_re(s)?;
    if hour > 23 || minute > 59 {
        return None;
    }
    let (mut y, mut mo, mut d) = (ny, nmo, nd);
    if day_offset != 0 {
        let r = add_days(y, mo, d, day_offset)?;
        y = r.0;
        mo = r.1;
        d = r.2;
    }
    // bare time already passed (second precision on `now`) -> tomorrow
    if day_offset == 0 {
        let passed =
            hour < nh || (hour == nh && minute < nmi) || (hour == nh && minute == nmi && ns > 0);
        if passed {
            let r = add_days(y, mo, d, 1)?;
            y = r.0;
            mo = r.1;
            d = r.2;
        }
    }
    Some((y, mo, d, hour, minute, 0))
}

/// `^(\d{4})-(\d{1,2})-(\d{1,2})[\st]*` on the lowered string.
/// Returns (y, m, d, rest) where rest starts right after the
/// trailing `[\st]*` run (canon re.match end position).
fn parse_iso_prefix(s: &str) -> Option<(i64, i64, i64, &str)> {
    let chars: Vec<(usize, char)> = s.char_indices().collect();
    let byte_at = |ci: usize| -> usize {
        if ci < chars.len() {
            chars[ci].0
        } else {
            s.len()
        }
    };
    let mut i = 0;
    let read = |chars: &[(usize, char)], mut i: usize, count: usize| -> Option<(i64, usize)> {
        let mut v: i64 = 0;
        let mut n = 0;
        while i < chars.len() && n < count {
            match digit_value(chars[i].1) {
                Some(d) => v = v * 10 + d as i64,
                None => break,
            }
            i += 1;
            n += 1;
        }
        if n == 0 {
            None
        } else {
            Some((v, i))
        }
    };
    let (y, ni) = read(&chars, i, 4)?;
    // year must be exactly 4 digits: a 5th digit fails the '-'
    if chars.get(ni).map(|&(_, c)| c) != Some('-') {
        return None;
    }
    i = ni + 1;
    let (mo, ni) = read(&chars, i, 2)?;
    if chars.get(ni).map(|&(_, c)| c) != Some('-') {
        return None;
    }
    i = ni + 1;
    let (d, ni) = read(&chars, i, 2)?;
    i = ni;
    // [\st]* : whitespace or 't'
    while i < chars.len() && (is_py_space(chars[i].1) || chars[i].1 == 't') {
        i += 1;
    }
    Some((y, mo, d, &s[byte_at(i)..]))
}

/// `format_remaining(seconds, short, minutes)` in full.
pub fn format_remaining_text(seconds: f64, short: bool, minutes: bool) -> String {
    let total = if seconds.is_nan() || seconds < 0.0 {
        0i64
    } else if seconds == f64::INFINITY {
        i64::MAX
    } else {
        seconds as i64
    };
    // Python: int(max(0, seconds)) — truncation toward zero for
    // non-negative; NaN: max(0, nan) is 0 (comparisons False -> the
    // 0.0 side wins in max())... int(nan) raises though! max() with
    // (0, nan) returns 0 because nan > 0 is False, so max returns its
    // first arg 0 -> int(0)=0. Mirror: NaN -> "now".
    if total <= 0 {
        return "now".to_string();
    }
    let d = total / 86400;
    let rem = total % 86400;
    let h = rem / 3600;
    let rem2 = rem % 3600;
    let m = rem2 / 60;
    let sec = rem2 % 60;
    if d > 0 {
        if minutes {
            return format!("{d}d {h}h {m:02}m");
        }
        return if short {
            format!("{d}d")
        } else {
            format!("{d}d {h}h")
        };
    }
    if h > 0 {
        return if !short || minutes {
            format!("{h}h {m:02}m")
        } else {
            format!("{h}h")
        };
    }
    if m > 0 {
        return if !short || minutes {
            format!("{m}m {sec:02}s")
        } else {
            format!("{m}m")
        };
    }
    format!("{sec}s")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn headline_durations() {
        assert_eq!(
            parse_duration_secs("4 days 11 hours"),
            Some(4 * 86400 + 11 * 3600)
        );
        assert_eq!(parse_duration_secs("1h30"), Some(3600 + 30 * 60));
        assert_eq!(parse_duration_secs("45"), Some(45 * 60));
        assert_eq!(parse_duration_secs("soon"), None);
        assert_eq!(parse_duration_secs(""), None);
        assert_eq!(parse_duration_secs("500 days"), None);
    }

    #[test]
    fn clock_and_iso() {
        let now = (2026, 7, 21, 10, 0, 0);
        assert_eq!(
            parse_when_parts("18:30", now),
            Some((2026, 7, 21, 18, 30, 0))
        );
        assert_eq!(parse_when_parts("09:00", now), Some((2026, 7, 22, 9, 0, 0)));
        assert_eq!(
            parse_when_parts("2026-08-10 11:00", now),
            Some((2026, 8, 10, 11, 0, 0))
        );
        assert_eq!(parse_when_parts("25:00", now), None);
    }

    #[test]
    fn remaining_labels() {
        assert_eq!(format_remaining_text(90.0, false, false), "1m 30s");
        assert_eq!(format_remaining_text(0.0, false, false), "now");
        assert_eq!(
            format_remaining_text(4.0 * 86400.0 + 11.0 * 3600.0 + 5.0 * 60.0, false, true),
            "4d 11h 05m"
        );
    }
}
