//! 1:1 port of the pure text slice of `fastprompter.core.limits`
//! (T-1590): the hit/not-hit phrase scan, the absolute-clock reset
//! parse and the relative `in …` reset parse.
//!
//! What stays Python by design: `LimitState` (the wrapper builds it),
//! `assume_window`, and all `datetime` objects — the native boundary
//! carries `(reached, matched, source, reset_triple)` scalars and
//! `(now_y, now_mo, now_d, now_h, now_mi, now_s)` in.
//!
//! Parity notes — CPython `re` semantics reproduced:
//! - All five canon patterns are ported verbatim to the `regex` crate
//!   with `(?i)` (Unicode case folding, matching Python `re.I` on
//!   `str` for these ASCII-literal patterns; the one non-ASCII arm
//!   member is the `\w` class, which both engines treat as Unicode
//!   word characters).
//! - The crate's leftmost-first search mirrors CPython's: at a given
//!   start position the first alternative that matches wins (e.g.
//!   `usage limit` beats `limit reached` at position 0 — verified
//!   against the canon). Greedy quantifiers backtrack identically
//!   for these patterns (`\s+`, `[\w-]+\s+`, `[^.\n]{0,20}?` lazy).
//! - `[^\n]` and `.` classes: patterns use explicit negated classes
//!   (`[^.\n]`), never bare `.`, so no dotall concerns arise.
//! - `_AT_RE` has two arms; arm 1 groups 1-3, arm 2 groups 4-6. The
//!   canon reads `group(1) or group(4)` etc. — the port returns the
//!   six groups in order and lets the shared scalar logic pick.
//! - `_IN_RE` can match empty parts (`in ` with all groups None);
//!   the canon skips those. The port exposes every match with its
//!   groups; skipping lives here too (`parse_in_minutes` returns
//!   None for an all-empty match list, min over positive deltas).
//! - `scan_text` tail is the LAST 4000 *characters* (Python slicing
//!   is by codepoint); the port takes the last 4000 chars, and the
//!   `source`/`window` slices (`tail[-200:]`, `hit±60`) are in
//!   characters — all slicing here is char-indexed.

use std::sync::OnceLock;

use regex::Regex;

fn hit_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)(limit\s+reached|reached\s+your\s+(?:usage\s+)?limit|you(?:\s+have|'?ve)\s+(?:hit|reached)\s+(?:the|your)\s+(?:[\w-]+\s+)*limit|out\s+of\s+(?:free\s+)?(?:messages|credits|usage)|quota\s+(?:exceeded|exhausted)|rate\s*limit(?:ed|\s+exceeded)|come\s+back\s+after\s+the\s+\w+\s+reset|try\s+again\s+(?:later|after|in|at)\b|usage\s+limit|daily\s+(?:free\s+)?limit)",
        )
        .expect("static pattern")
    })
}

fn not_hit_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)(no\s+limit|unlimited|limits?\s+apply|limit:\s*\d|limit\s+is\s+\d|about\s+(?:usage\s+)?limits)",
        )
        .expect("static pattern")
    })
}

fn at_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)(?:reset[s]?|back|again|retry|available)\b[^.\n]{0,20}?\bat\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?|reset[s]?\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)",
        )
        .expect("static pattern")
    })
}

fn in_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)\bin\s+(?:(\d+)\s*d(?:ays?)?[,\s]*)?(?:(\d+)\s*h(?:ours?|rs?)?[,\s]*)?(?:(\d+)\s*m(?:in(?:ute)?s?)?)?",
        )
        .expect("static pattern")
    })
}

fn refresh_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)(?:refresh(?:es)?|reset(?:s)?)\b[^.\n]{0,50}\b(?:at|in)\b")
            .expect("static pattern")
    })
}

/// Scan result scalars mirroring the canon `LimitState` fields:
/// `(reached, resets_at_triple, matched, source)` where the triple is
/// `(y, mo, d, h, mi, s)` with `s` always 0.
pub struct ScanOutcome {
    pub reached: bool,
    pub resets_at: Option<(i64, i64, i64, i64, i64, i64)>,
    pub matched: String,
    pub source: String,
}

/// Whole-scan outcome: the canon `_parse_in` can raise OverflowError
/// mid-scan; the port reports it so the wrapper reproduces the raise
/// through the canon instead of fabricating a state.
pub enum ScanResult {
    Done(ScanOutcome),
    Overflow,
}

fn char_slice(s: &str, start: usize, end: usize) -> String {
    s.chars()
        .skip(start)
        .take(end.saturating_sub(start))
        .collect()
}

fn char_len(s: &str) -> usize {
    s.chars().count()
}

/// Byte span -> char span for a match in `s`.
fn char_span(s: &str, start: usize, end: usize) -> (usize, usize) {
    let cs = s[..start].chars().count();
    let ce = cs + s[start..end].chars().count();
    (cs, ce)
}

/// `_parse_at`: first `_AT_RE` match -> next datetime after `now`
/// (same-day if strictly after `now`, else tomorrow; canon compares
/// full datetimes incl. seconds, and zeroes second/microsecond).
fn parse_at(
    text: &str,
    now: (i64, i64, i64, i64, i64, i64),
) -> Option<(i64, i64, i64, i64, i64, i64)> {
    let caps = at_re().captures(text)?;
    let g = |i: usize| caps.get(i).map(|m| m.as_str().to_string());
    let hour_s = g(1).or_else(|| g(4))?;
    let minute_s = g(2).or_else(|| g(5)).unwrap_or_else(|| "0".to_string());
    let ampm = g(3).or_else(|| g(6)).unwrap_or_default().to_lowercase();
    let mut hour: i64 = hour_s.parse().ok()?;
    let minute: i64 = minute_s.parse().ok()?;
    if ampm == "pm" && hour < 12 {
        hour += 12;
    } else if ampm == "am" && hour == 12 {
        hour = 0;
    }
    if !(0..=23).contains(&hour) || !(0..=59).contains(&minute) {
        return None;
    }
    let (ny, nmo, nd, nh, nmi, ns) = now;
    let same_day_after = (hour, minute, 0) > (nh, nmi, ns);
    let (y, mo, d) = if same_day_after {
        (ny, nmo, nd)
    } else {
        crate::duration::add_days_pub(ny, nmo, nd, 1)?
    };
    Some((y, mo, d, hour, minute, 0))
}

/// `_parse_in` outcome: the canon builds `timedelta(days, hours,
/// minutes)` per match and raises `OverflowError` when a component
/// exceeds timedelta/C-int range or when `now + delta` leaves year
/// 1..9999, and `ValueError` when `int()` sees >4300 digits. The port
/// mirrors the raise-vs-value decision: `Overflow` tells the wrapper
/// to reproduce via the canon; `None` is a genuine no-match.
enum InParse {
    Value(i64),
    Overflow,
    None,
}

fn parse_in_secs(text: &str, now: (i64, i64, i64, i64, i64, i64)) -> InParse {
    let mut best: Option<i64> = None;
    for caps in in_re().captures_iter(text) {
        let (d_s, h_s, m_s) = (caps.get(1), caps.get(2), caps.get(3));
        if d_s.is_none() && h_s.is_none() && m_s.is_none() {
            continue;
        }
        // int() digit-limit + C-int conversion mirrors: any group
        // with >4300 digits or a value that overflows timedelta's
        // per-component limits raises in the canon.
        let mut parts = [0i128; 3];
        let mut overflow = false;
        for (slot, g) in parts.iter_mut().zip([d_s, h_s, m_s]) {
            if let Some(m) = g {
                let s = m.as_str();
                if s.len() > 4300 {
                    overflow = true;
                    break;
                }
                match s.parse::<i128>() {
                    Ok(v) => *slot = v,
                    Err(_) => {
                        overflow = true;
                        break;
                    }
                }
            }
        }
        if overflow {
            return InParse::Overflow;
        }
        let (d, h, mi) = (parts[0], parts[1], parts[2]);
        // timedelta(days<=999999999, hours/minutes must fit C int
        // after normalization): canon raises OverflowError when the
        // total exceeds timedelta max or any component is huge.
        const TD_MAX_SECS: i128 = 999_999_999 * 86400 + 86399;
        let secs = d * 86400 + h * 3600 + mi * 60;
        if d > 999_999_999 || secs > TD_MAX_SECS || h > i32::MAX as i128 || mi > i32::MAX as i128 {
            return InParse::Overflow;
        }
        if secs > 0 {
            // now + delta must stay within year 1..9999 (canon raises).
            let end = add_secs(now, secs as i64);
            if !(1..=9999).contains(&end.0) {
                return InParse::Overflow;
            }
            let s = secs as i64;
            best = Some(best.map_or(s, |b: i64| b.min(s)));
        }
    }
    match best {
        Some(s) => InParse::Value(s),
        None => InParse::None,
    }
}

/// `scan_text` on pre-sliced inputs: `text` is the full blob; the
/// last-4000-char tail, hit search, negation window and reset parses
/// mirror the canon step for step.
pub fn scan(text: Option<&str>, now: (i64, i64, i64, i64, i64, i64)) -> ScanResult {
    let Some(text) = text.filter(|t| !t.is_empty()) else {
        return ScanResult::Done(ScanOutcome {
            reached: false,
            resets_at: None,
            matched: String::new(),
            source: String::new(),
        });
    };
    let total = char_len(text);
    let tail_start = total.saturating_sub(4000);
    let tail: String = text.chars().skip(tail_start).collect();

    type Stamp = (i64, i64, i64, i64, i64, i64);
    let resets_or_overflow = |after: &str| -> Result<Option<Stamp>, ()> {
        if let Some(t) = parse_at(after, now) {
            return Ok(Some(t));
        }
        Ok(match parse_in_secs(after, now) {
            InParse::Value(s) => Some(add_secs(now, s)),
            InParse::Overflow => return Err(()),
            InParse::None => None,
        })
    };

    let Some(hit) = hit_re().find(&tail) else {
        // No hit: a refresh/reset mention can still name a reset time.
        let mut resets = None;
        if let Some(rm) = refresh_re().find(&tail) {
            let (cs, _) = char_span(&tail, rm.start(), rm.end());
            let after: String = char_slice(&tail, cs, cs + 300);
            match resets_or_overflow(&after) {
                Ok(r) => resets = r,
                Err(()) => return ScanResult::Overflow,
            }
        }
        let src_start = char_len(&tail).saturating_sub(200);
        return ScanResult::Done(ScanOutcome {
            reached: false,
            resets_at: resets,
            matched: String::new(),
            source: char_slice(&tail, src_start, char_len(&tail)),
        });
    };

    let (hs, he) = char_span(&tail, hit.start(), hit.end());
    let matched = hit.as_str().to_string();
    let win_start = hs.saturating_sub(60);
    let win_end = (he + 60).min(char_len(&tail));
    let window = char_slice(&tail, win_start, win_end);

    if not_hit_re().is_match(&window) {
        return ScanResult::Done(ScanOutcome {
            reached: false,
            resets_at: None,
            matched,
            source: window,
        });
    }

    let after: String = char_slice(&tail, hs, hs + 300);
    let resets = match resets_or_overflow(&after) {
        Ok(r) => r,
        Err(()) => return ScanResult::Overflow,
    };
    ScanResult::Done(ScanOutcome {
        reached: true,
        resets_at: resets,
        matched,
        source: window,
    })
}

fn add_secs(now: (i64, i64, i64, i64, i64, i64), secs: i64) -> (i64, i64, i64, i64, i64, i64) {
    // Only called with the min positive delta; day overflow beyond
    // year 9999 mirrors the canon OverflowError path — the wrapper
    // detects year > 9999 results and falls back to the canon.
    let (y, mo, d, h, mi, s) = now;
    let total = h * 3600 + mi * 60 + s + secs;
    let days = total.div_euclid(86400);
    let rem = total.rem_euclid(86400);
    let (ny, nmo, nd) = crate::duration::add_days_pub(y, mo, d, days).unwrap_or((y, mo, d));
    (ny, nmo, nd, rem / 3600, (rem % 3600) / 60, rem % 60)
}

#[cfg(test)]
mod tests {
    use super::*;

    const NOW: (i64, i64, i64, i64, i64, i64) = (2026, 7, 22, 14, 30, 0);

    fn done(r: ScanResult) -> ScanOutcome {
        match r {
            ScanResult::Done(o) => o,
            ScanResult::Overflow => panic!("unexpected overflow"),
        }
    }

    #[test]
    fn hits_and_resets() {
        let s = done(scan(Some("5-hour limit reached \u{2219} resets 3pm"), NOW));
        assert!(s.reached);
        assert_eq!(s.resets_at, Some((2026, 7, 22, 15, 0, 0)));
        let s = done(scan(Some("limit reached, resets at 9:00"), NOW));
        assert_eq!(s.resets_at, Some((2026, 7, 23, 9, 0, 0)));
        let s = done(scan(Some("rate limited. try again in 2h 15m"), NOW));
        assert_eq!(s.resets_at, Some((2026, 7, 22, 16, 45, 0)));
        assert!(!done(scan(Some("No limit on file size."), NOW)).reached);
        assert!(!done(scan(None, NOW)).reached);
        assert!(matches!(
            scan(
                Some("limit reached in 999999999999999999999999999999h"),
                NOW
            ),
            ScanResult::Overflow
        ));
    }
}
