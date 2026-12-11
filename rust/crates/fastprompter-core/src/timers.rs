//! Python-parity port of the pure scheduling slice of
//! `fastprompter.core.timers` (T-1583).
//!
//! What moves: the temperature colour ramp, the four persistence healers
//! (`_heal_bool`/`_heal_int`/`_heal_volume`/`_heal_sound_rules`), the
//! anchor-date healer, the sound-rule window test and the calendar
//! recurrence queries (`occurs_on_date`/`occurrences_in_month`). What
//! stays Python by design: the `Timer` class itself (stateful, owns
//! `advance()`/`snooze()` mutation), `load_timers`/`save_timers`
//! (uuid minting + object graph), `next_due`/`collect_due`/
//! `missed_attention` (object identity) and `choose_timer_sound`'s
//! random pick (the RNG stays injectable in Python).
//!
//! Parity notes — Python semantics reproduced exactly, never "fixed":
//! - `int()` accepts surrounding whitespace, a sign, single underscores
//!   between digits and arbitrary precision; floats truncate toward
//!   zero. Non-finite values heal to the default BEFORE conversion.
//! - `_heal_volume`: a digit string (or int) in 0..=10 is the legacy
//!   0-10 scale; a non-integral float in (1, 10] is NOT rescaled, it is
//!   clamped to 1.0. NaN/inf are not special-cased: comparisons make
//!   `nan > 1.0` False and the final clamp yields 1.0 for NaN (Python
//!   `max(0.0, min(1.0, nan))` is 1.0 because every comparison with NaN
//!   is False, so `min` returns the 1.0 side... verified against canon).
//! - `_heal_bool`: only exact bools, "true"/"false"/"1"/"0" strings and
//!   numeric 0/1 carry meaning; everything else is the field default.
//! - Temperature stops blend through the crate's `themes::blend_hex`,
//!   the same authority the Python canon calls.
//! - Dates are (year, month, day) triples; month lengths follow the
//!   proleptic Gregorian rule Python's `calendar.monthrange` uses.
//!   Weekly recurrence counts whole days between anchor and date.

use crate::themes;

/// Cold -> hot temperature stops: `(seconds_remaining, colour)`.
const TEMPERATURE_STOPS: [(i64, &str); 5] = [
    (24 * 3600, "#4a90d9"),
    (6 * 3600, "#46b98a"),
    (2 * 3600, "#d9c04a"),
    (30 * 60, "#e08a3c"),
    (0, "#e05555"),
];

/// Default (non-short) countdown used by the alarm list. A positive
/// fraction below one second is "now", distinct from an elapsed alarm.
pub fn countdown(seconds: f64) -> String {
    let s = seconds as u64;
    match s {
        0 => "now".into(),
        1..60 => format!("{s}s"),
        60..3600 => format!("{}m {:02}s", s / 60, s % 60),
        3600..86400 => format!("{}h {:02}m", s / 3600, s / 60 % 60),
        _ => format!("{}d {}h", s / 86400, s / 3600 % 24),
    }
}

/// `temperature_color(remaining_seconds)`: blend smoothly between stops.
pub fn temperature_color(remaining_seconds: f64) -> String {
    let rem = remaining_seconds.max(0.0);
    let stops = TEMPERATURE_STOPS;
    if rem >= stops[0].0 as f64 {
        return stops[0].1.to_string();
    }
    for i in 0..stops.len() - 1 {
        let (hi_s, hi_c) = stops[i];
        let (lo_s, lo_c) = stops[i + 1];
        if (lo_s as f64) <= rem && rem <= hi_s as f64 {
            let span = (hi_s - lo_s) as f64;
            let t = if span <= 0.0 {
                0.0
            } else {
                (hi_s as f64 - rem) / span
            };
            return themes::blend_hex(Some(hi_c), Some(lo_c), t);
        }
    }
    stops[stops.len() - 1].1.to_string()
}

/// One typed healable value crossing the PyO3 boundary. The Python
/// wrapper classifies the raw value (bool / int / float / str / other)
/// because Python truthiness and `int()` coercions are the contract.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum HealValue {
    Bool(bool),
    Int(i128),
    Float(f64),
    Text,
    Other,
}

/// `_heal_bool(value, default)` over a classified value.
pub fn heal_bool(value: HealValue, text: Option<&str>, default: bool) -> bool {
    match value {
        HealValue::Bool(b) => b,
        HealValue::Text => {
            let Some(text) = text else {
                return default;
            };
            let s = text
                .trim_matches(|c: char| crate::hashtags::is_space(c))
                .to_ascii_lowercase();
            match s.as_str() {
                "true" | "1" => true,
                "false" | "0" => false,
                _ => default,
            }
        }
        HealValue::Int(n) => match n {
            0 => false,
            1 => true,
            _ => default,
        },
        HealValue::Float(f) => {
            if !f.is_finite() {
                return default;
            }
            match f {
                0.0 => false,
                1.0 => true,
                _ => default,
            }
        }
        HealValue::Other => default,
    }
}

/// Python `int(str)` for base 10: optional surrounding whitespace and
/// sign, single underscores between digits, arbitrary precision
/// (saturates at i128 bounds, which is far outside every clamp here).
fn parse_python_int(text: &str) -> Option<i128> {
    let trimmed = text.trim_matches(|c: char| crate::hashtags::is_space(c));
    let (neg, digits) = match trimmed.strip_prefix('-') {
        Some(rest) => (true, rest),
        None => (false, trimmed.strip_prefix('+').unwrap_or(trimmed)),
    };
    if digits.is_empty() {
        return None;
    }
    let mut value: i128 = 0;
    let mut prev_digit = false;
    for ch in digits.chars() {
        if ch == '_' {
            if !prev_digit {
                return None;
            }
            prev_digit = false;
            continue;
        }
        let digit = ch.to_digit(10)? as i128;
        value = value
            .checked_mul(10)
            .and_then(|v| v.checked_add(digit))
            .unwrap_or(i128::MAX);
        prev_digit = true;
    }
    if !prev_digit {
        return None;
    }
    Some(if neg {
        value.checked_neg().unwrap_or(i128::MIN)
    } else {
        value
    })
}

/// `_heal_int(raw, lo, hi, default)` over a classified value.
/// `hi <= lo` with hi == i64::MIN means "no upper bound" (canon `None`).
pub fn heal_int(
    value: HealValue,
    text: Option<&str>,
    lo: i64,
    hi: Option<i64>,
    default: i64,
) -> i64 {
    let number: i128 = match value {
        HealValue::Bool(_) | HealValue::Other => return default,
        HealValue::Float(f) => {
            if !f.is_finite() {
                return default;
            }
            f.trunc() as i128
        }
        HealValue::Int(n) => n,
        HealValue::Text => {
            let Some(text) = text else {
                return default;
            };
            match parse_python_int(text) {
                Some(n) => n,
                None => return default,
            }
        }
    };
    if number < lo as i128 {
        return lo;
    }
    if let Some(hi) = hi {
        if number > hi as i128 {
            return hi;
        }
    }
    // Unbounded path (hi None) keeps the canon's arbitrary precision;
    // every canon caller passes lo/hi inside i64, but clamp defensively.
    number.clamp(i64::MIN as i128, i64::MAX as i128) as i64
}

/// `_heal_volume(raw)`: 0.0-1.0, legacy int 0-10 -> float; None = inherit.
/// Returns None for unusable values.
pub fn heal_volume(
    value: HealValue,
    text: Option<&str>,
    int_value: Option<i64>,
    float_value: Option<f64>,
) -> Option<f64> {
    match value {
        HealValue::Other => None,
        HealValue::Bool(_) => None,
        _ => {
            if let HealValue::Text = value {
                if let Some(text) = text {
                    let stripped = text.trim_matches(|c: char| crate::hashtags::is_space(c));
                    // str.isdigit(): decimal digits only (Python also
                    // accepts Unicode decimal digits; the wrapper sends
                    // the parsed i64 when it recognises the shape).
                    if !stripped.is_empty() && stripped.chars().all(|c| c.is_ascii_digit()) {
                        if let Some(iv) = int_value {
                            if (0..=10).contains(&iv) {
                                return Some((iv as f64 / 10.0).clamp(0.0, 1.0));
                            }
                        }
                    }
                }
            }
            let v = match float_value {
                Some(v) => v,
                None => match int_value {
                    Some(iv) => iv as f64,
                    None => return None,
                },
            };
            if let Some(iv) = int_value {
                if (0..=10).contains(&iv) && matches!(value, HealValue::Int(_)) {
                    return Some((iv as f64 / 10.0).clamp(0.0, 1.0));
                }
            }
            if v > 1.0 && v <= 10.0 && v.fract() == 0.0 {
                return Some((v / 10.0).clamp(0.0, 1.0));
            }
            // Python: max(0.0, min(1.0, v)). With NaN every comparison
            // is False, so min() keeps the 1.0 argument and max() then
            // keeps 1.0. Rust clamp() panics on NaN bounds only, not on
            // a NaN input value... it propagates NaN, so spell it out.
            if v.is_nan() {
                return Some(1.0);
            }
            Some(v.clamp(0.0, 1.0))
        }
    }
}

/// One healed sound-pool row: `(sound, enabled, all_day, start_minute,
/// end_minute, volume)`.
pub type SoundRuleRow = (String, bool, bool, i64, i64, Option<f64>);

/// `_heal_sound_rules(raw)` over pre-classified entries. Each entry is
/// `(sound_or_none, enabled, all_day, start, end, volume)` already
/// healed field-wise by the wrapper's shared helpers... except the
/// cap and the drop-malformed rule, which live here.
pub fn heal_sound_rules(entries: Vec<SoundRuleRow>, cap: usize) -> Vec<SoundRuleRow> {
    let mut out = Vec::new();
    for entry in entries {
        if entry.0.is_empty() {
            continue;
        }
        out.push(entry);
        if out.len() >= cap {
            break;
        }
    }
    out
}

/// Proleptic Gregorian month length (Python `calendar.monthrange`).
pub fn monthrange(year: i64, month: i64) -> i64 {
    match month {
        1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
        4 | 6 | 9 | 11 => 30,
        2 => {
            let leap = (year % 4 == 0 && year % 100 != 0) || year % 400 == 0;
            if leap {
                29
            } else {
                28
            }
        }
        _ => 30,
    }
}

/// Serial day number for a proleptic Gregorian date (Howard Hinnant's
/// days-from-civil), so weekly recurrence is plain subtraction.
fn days_from_civil(y: i64, m: i64, d: i64) -> i64 {
    let y = if m <= 2 { y - 1 } else { y };
    let era = if y >= 0 { y } else { y - 399 } / 400;
    let yoe = y - era * 400;
    let mp = (m + 9) % 12;
    let doy = (153 * mp + 2) / 5 + d - 1;
    let doe = yoe * 365 + yoe / 4 - yoe / 100 + doy;
    era * 146097 + doe - 719468
}

/// `_rule_matches_window(rule, minute)` over healed fields.
pub fn rule_matches_window(all_day: bool, start: i64, end: i64, minute: i64) -> bool {
    if all_day {
        return true;
    }
    if start == end {
        return false;
    }
    if start < end {
        start <= minute && minute < end
    } else {
        minute >= start || minute < end
    }
}

/// `occurs_on_date(...)` over field tuples. `target` and `anchor` are
/// (year, month, day); `date` likewise. Repeat strings are the canon's
/// REPEAT_* vocabulary.
pub fn occurs_on_date(
    repeat: &str,
    target: (i64, i64, i64),
    anchor: (i64, i64, i64),
    date: (i64, i64, i64),
) -> bool {
    if repeat == "once" {
        return date == target;
    }
    if date < anchor {
        return false;
    }
    match repeat {
        "daily" => true,
        "weekly" => {
            (days_from_civil(date.0, date.1, date.2)
                - days_from_civil(anchor.0, anchor.1, anchor.2))
                % 7
                == 0
        }
        "monthly" => {
            let day = anchor.2.min(monthrange(date.0, date.1));
            date.2 == day
        }
        "yearly" => {
            let day = anchor.2.min(monthrange(date.0, anchor.1));
            date.1 == anchor.1 && date.2 == day
        }
        _ => false,
    }
}

/// `occurrences_in_month(...)`: every (year, month, day) of the month
/// on which the timer recurs, in day order.
pub fn occurrences_in_month(
    repeat: &str,
    target: (i64, i64, i64),
    anchor: (i64, i64, i64),
    year: i64,
    month: i64,
) -> Vec<(i64, i64, i64)> {
    if !(1..=12).contains(&month) {
        return Vec::new();
    }
    let last = monthrange(year, month);
    let mut out = Vec::new();
    for d in 1..=last {
        let date = (year, month, d);
        if occurs_on_date(repeat, target, anchor, date) {
            out.push(date);
        }
    }
    out
}

pub type CalendarRow = (String, (i64, i64, i64), (i64, i64, i64), bool);

/// Keep input order and identity, including paused timers and duplicate IDs.
pub fn day_indices(rows: &[CalendarRow], date: (i64, i64, i64)) -> Vec<usize> {
    rows.iter()
        .enumerate()
        .filter_map(|(index, (repeat, target, anchor, _))| {
            occurs_on_date(repeat, *target, *anchor, date).then_some(index)
        })
        .collect()
}

/// One marker per occupied day. Enabled events take precedence over paused ones.
pub fn month_markers(rows: &[CalendarRow], year: i64, month: i64) -> Vec<(i64, bool)> {
    if !(1..=9999).contains(&year) || !(1..=12).contains(&month) {
        return Vec::new();
    }
    let last = monthrange(year, month);
    let mut days = [None; 31];
    let mut enabled_days = 0;
    for (repeat, target, anchor, enabled) in rows {
        for day in 1..=last {
            let slot = &mut days[day as usize - 1];
            if *slot == Some(true) || (!enabled && slot.is_some()) {
                continue;
            }
            if occurs_on_date(repeat, *target, *anchor, (year, month, day)) {
                *slot = Some(*enabled);
                enabled_days += i64::from(*enabled);
            }
        }
        if enabled_days == last {
            break;
        }
    }
    days.into_iter()
        .enumerate()
        .filter_map(|(i, state)| state.map(|enabled| (i as i64 + 1, enabled)))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn alarm_countdown_boundaries() {
        for (seconds, expected) in [
            (0.99, "now"),
            (59.99, "59s"),
            (60.0, "1m 00s"),
            (3599.99, "59m 59s"),
            (3600.0, "1h 00m"),
            (86399.99, "23h 59m"),
            (86400.0, "1d 0h"),
            (90000.0, "1d 1h"),
        ] {
            assert_eq!(countdown(seconds), expected);
        }
    }

    #[test]
    fn temperature_stops_and_blends() {
        assert_eq!(temperature_color(90000.0), "#4a90d9");
        assert_eq!(temperature_color(86400.0), "#4a90d9");
        assert_eq!(temperature_color(21600.0), "#46b98a");
        assert_eq!(temperature_color(7200.0), "#d9c04a");
        assert_eq!(temperature_color(1800.0), "#e08a3c");
        assert_eq!(temperature_color(0.0), "#e05555");
        assert_eq!(temperature_color(-5.0), "#e05555");
        assert_eq!(temperature_color(43200.0), "#47aba4");
        assert_eq!(temperature_color(900.0), "#e07048");
        assert_eq!(temperature_color(f64::INFINITY), "#4a90d9");
    }

    #[test]
    fn heal_bool_contract() {
        assert!(heal_bool(HealValue::Bool(true), None, false));
        assert!(heal_bool(HealValue::Text, Some(" True "), false));
        assert!(!heal_bool(HealValue::Text, Some("0"), true));
        assert!(heal_bool(HealValue::Text, Some("yes"), true));
        assert!(!heal_bool(HealValue::Text, Some("yes"), false));
        assert!(heal_bool(HealValue::Int(1), None, false));
        assert!(!heal_bool(HealValue::Int(0), None, true));
        assert!(heal_bool(HealValue::Int(2), None, true));
        assert!(heal_bool(HealValue::Float(0.5), None, true)); // non-0/1 -> default
        assert!(!heal_bool(HealValue::Float(0.0), None, true));
        assert!(heal_bool(HealValue::Float(f64::NAN), None, true));
        assert!(heal_bool(HealValue::Other, None, true));
    }

    #[test]
    fn heal_int_contract() {
        let heal = |v: HealValue, t: Option<&str>| heal_int(v, t, 0, Some(1439), 7);
        assert_eq!(heal(HealValue::Text, Some("12")), 12);
        assert_eq!(heal(HealValue::Text, Some(" 12 ")), 12);
        assert_eq!(heal(HealValue::Text, Some("+12")), 12);
        assert_eq!(heal(HealValue::Text, Some("-3")), 0);
        assert_eq!(heal(HealValue::Text, Some("1_000")), 1000);
        assert_eq!(heal(HealValue::Text, Some("12.9")), 7);
        assert_eq!(heal(HealValue::Text, Some("0x10")), 7);
        assert_eq!(heal(HealValue::Text, Some("inf")), 7);
        assert_eq!(heal(HealValue::Int(2000), None), 1439);
        assert_eq!(heal(HealValue::Float(12.9), None), 12);
        assert_eq!(heal(HealValue::Float(f64::INFINITY), None), 7);
        assert_eq!(heal(HealValue::Float(f64::NAN), None), 7);
        assert_eq!(heal(HealValue::Bool(true), None), 7);
        assert_eq!(heal(HealValue::Other, None), 7);
        let big = heal(HealValue::Float(1e30), None);
        assert_eq!(big, 1439);
    }

    #[test]
    fn heal_volume_contract() {
        let hv = |v: HealValue, t: Option<&str>, iv: Option<i64>, fv: Option<f64>| {
            heal_volume(v, t, iv, fv)
        };
        assert_eq!(
            hv(HealValue::Text, Some("5"), Some(5), Some(5.0)),
            Some(0.5)
        );
        assert_eq!(
            hv(HealValue::Text, Some("11"), Some(11), Some(11.0)),
            Some(1.0)
        );
        assert_eq!(hv(HealValue::Text, Some("0.5"), None, Some(0.5)), Some(0.5));
        assert_eq!(
            hv(HealValue::Int(10), None, Some(10), Some(10.0)),
            Some(1.0)
        );
        assert_eq!(
            hv(HealValue::Int(11), None, Some(11), Some(11.0)),
            Some(1.0)
        );
        assert_eq!(
            hv(HealValue::Float(10.5), None, None, Some(10.5)),
            Some(1.0)
        );
        assert_eq!(hv(HealValue::Float(3.0), None, None, Some(3.0)), Some(0.3));
        assert_eq!(
            hv(HealValue::Float(-1.0), None, None, Some(-1.0)),
            Some(0.0)
        );
        assert_eq!(hv(HealValue::Other, None, None, None), None);
        assert_eq!(hv(HealValue::Bool(true), None, None, None), None);
        assert_eq!(
            hv(HealValue::Float(f64::NAN), None, None, Some(f64::NAN)),
            Some(1.0)
        );
        assert_eq!(
            hv(
                HealValue::Float(f64::INFINITY),
                None,
                None,
                Some(f64::INFINITY)
            ),
            Some(1.0)
        );
    }

    #[test]
    fn sound_rules_cap_and_drop() {
        let entries = vec![
            ("a.wav".to_string(), true, true, 0, 0, None),
            ("".to_string(), true, true, 0, 0, None),
            ("b.wav".to_string(), false, false, 60, 120, Some(0.5)),
        ];
        let healed = heal_sound_rules(entries, 1);
        assert_eq!(healed.len(), 1);
        assert_eq!(healed[0].0, "a.wav");
    }

    #[test]
    fn window_matching() {
        assert!(rule_matches_window(true, 0, 0, 700));
        assert!(!rule_matches_window(false, 100, 100, 100));
        assert!(rule_matches_window(false, 60, 120, 60));
        assert!(!rule_matches_window(false, 60, 120, 120));
        assert!(rule_matches_window(false, 1380, 120, 1400));
        assert!(rule_matches_window(false, 1380, 120, 30));
        assert!(!rule_matches_window(false, 1380, 120, 600));
    }

    #[test]
    fn monthly_clamps_from_anchor() {
        let anchor = (2026, 1, 31);
        assert!(occurs_on_date("monthly", anchor, anchor, (2026, 2, 28)));
        assert!(occurs_on_date("monthly", anchor, anchor, (2026, 3, 31)));
        assert!(!occurs_on_date("monthly", anchor, anchor, (2026, 2, 27)));
        assert!(!occurs_on_date("monthly", anchor, anchor, (2026, 1, 30)));
    }

    #[test]
    fn yearly_leap_clamp() {
        let anchor = (2024, 2, 29);
        assert!(occurs_on_date("yearly", anchor, anchor, (2025, 2, 28)));
        assert!(occurs_on_date("yearly", anchor, anchor, (2028, 2, 29)));
        assert!(!occurs_on_date("yearly", anchor, anchor, (2025, 3, 1)));
    }

    #[test]
    fn weekly_and_daily_and_once() {
        let anchor = (2026, 1, 5); // a Monday
        assert!(occurs_on_date("weekly", anchor, anchor, (2026, 1, 12)));
        assert!(!occurs_on_date("weekly", anchor, anchor, (2026, 1, 13)));
        assert!(!occurs_on_date("weekly", anchor, anchor, (2026, 1, 4)));
        assert!(occurs_on_date("daily", anchor, anchor, (2030, 12, 31)));
        assert!(occurs_on_date("once", (2026, 5, 1), anchor, (2026, 5, 1)));
        assert!(!occurs_on_date("once", (2026, 5, 1), anchor, (2026, 5, 2)));
    }

    #[test]
    fn month_occurrences_bounded() {
        let anchor = (2026, 1, 31);
        let feb = occurrences_in_month("monthly", anchor, anchor, 2026, 2);
        assert_eq!(feb, vec![(2026, 2, 28)]);
        assert!(occurrences_in_month("monthly", anchor, anchor, 2026, 13).is_empty());
        let daily = occurrences_in_month("daily", anchor, anchor, 2026, 2);
        assert_eq!(daily.len(), 28);
    }
}
