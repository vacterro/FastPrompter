//! 1:1 port of the `parse_thresholds` slice of
//! `fastprompter.core.voice_store` (T-1592).
//!
//! What stays Python by design: the SQLite `VoiceStore`, pack file
//! locations/scans and `DEFAULTS` (thresholds default string is built
//! from `COUNTDOWN_THRESHOLDS` in Python).
//!
//! Parity notes (probed against the canon):
//! - The known set is exactly `{3600, 1800, 900, 600, 300}` from
//!   `voice_engine.COUNTDOWN_THRESHOLDS`.
//! - Container inputs (`list`/`tuple`/`set`) iterate their elements
//!   AS-IS; anything else goes through `str(raw or "").split(",")`
//!   with each piece `.strip()`ed and empties dropped. A bare `900.0`
//!   therefore stringifies to `"900.0"` and fails `int()`; a bare
//!   `1800` stringifies to `"1800"` and passes — both probed.
//! - Per-part `int(part)`: Python int() semantics (whitespace, sign,
//!   single underscores between digits, Unicode Nd digits) with
//!   `(TypeError, ValueError)` healed by skipping. `OverflowError`
//!   (an `inf` element in a container) is NOT caught by the canon
//!   and propagates — the port reports it as `Overflow` so the
//!   wrapper reproduces the raise via the canon.
//! - Dedupe preserves first occurrence, output sorted descending.
//!   Ints equal by value dedupe (`1800` and `1800.0` via int()).
//!
//! Boundary: the wrapper classifies each element like the timers
//! heal rows (`(kind, text, int, float)`) — bool/int/float/text/
//! other — plus, for the scalar path, the stringified form. The
//! native side owns: Nd/underscore/sign int parsing, known-set
//! filter, dedupe and descending sort.

pub const KNOWN: [i64; 5] = [3600, 1800, 900, 600, 300];

/// One classified element crossing the boundary.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Elem {
    /// Python bool (int(True)==1, never in KNOWN, but classified).
    Bool,
    /// Python int within i64 (wrapper guarantees range).
    Int(i64),
    /// Python float (finite or not; inf/nan classified by kind).
    Float(f64),
    /// Python str (wrapper passed the raw string).
    Text,
    /// Anything else (None, dict, bytes, ...): int() TypeErrors.
    Other,
}

pub enum ParseOutcome {
    Values(Vec<i64>),
    /// Canon raises OverflowError (inf element int() conversion).
    Overflow,
}

/// Parse one text part with Python `int(text)` semantics.
/// Returns None on TypeError/ValueError shapes (heal-skip).
fn int_from_text(text: &str) -> Option<i128> {
    // Python int(str): strip Python whitespace, optional sign,
    // digits with single underscores between digits, Nd values.
    let stripped = text.trim_matches(crate::duration::is_py_space_pub);
    if stripped.is_empty() {
        return None;
    }
    let (sign, digits) = match stripped.strip_prefix('-') {
        Some(rest) => (-1i128, rest),
        None => (1i128, stripped.strip_prefix('+').unwrap_or(stripped)),
    };
    if digits.is_empty() {
        return None;
    }
    // underscore rules: single, between digits only.
    let mut value: i128 = 0;
    let mut prev_underscore = true; // start-of-digits counts as non-digit
    let mut any_digit = false;
    let mut overflow = false;
    for c in digits.chars() {
        if c == '_' {
            if prev_underscore {
                return None;
            }
            prev_underscore = true;
            continue;
        }
        let d = crate::duration::digit_value_pub(c)? as i128;
        any_digit = true;
        prev_underscore = false;
        match value.checked_mul(10).and_then(|v| v.checked_add(d)) {
            Some(v) => value = v,
            None => overflow = true,
        }
    }
    if !any_digit || prev_underscore {
        return None;
    }
    if overflow {
        // int() itself never overflows in Python (arbitrary precision);
        // an enormous literal simply isn't in KNOWN. Signal via a
        // saturated sentinel the caller filters out.
        return Some(i128::MAX);
    }
    Some(sign * value)
}

/// `parse_thresholds` over classified elements (container path).
pub fn parse_thresholds_elems(elems: &[(Elem, Option<&str>)]) -> ParseOutcome {
    let mut out: Vec<i64> = Vec::new();
    for (kind, text) in elems {
        let value: Option<i128> = match kind {
            Elem::Bool => None, // int(True)=1 / int(False)=0: never known
            Elem::Int(v) => Some(*v as i128),
            Elem::Float(f) => {
                if f.is_infinite() {
                    // int(inf) raises OverflowError (not caught).
                    return ParseOutcome::Overflow;
                }
                if f.is_nan() {
                    None
                } else {
                    // int(float) truncates toward zero; the canon
                    // converts then checks membership, so 399.9 -> 399
                    // (not known) and 1800.0 -> 1800 (known).
                    Some(f.trunc() as i128)
                }
            }
            Elem::Text => match text {
                Some(t) => int_from_text(t),
                None => None,
            },
            Elem::Other => None,
        };
        if let Some(v) = value {
            if KNOWN.contains(&(v.clamp(i64::MIN as i128, i64::MAX as i128) as i64))
                && v >= i64::MIN as i128
                && v <= i64::MAX as i128
            {
                let iv = v as i64;
                if !out.contains(&iv) {
                    out.push(iv);
                }
            }
        }
    }
    out.sort_unstable_by(|a, b| b.cmp(a));
    ParseOutcome::Values(out)
}

/// `parse_thresholds` scalar path: `str(raw or "").split(",")` with
/// strip+empty-drop, then the same int()/known/dedupe/sort pipeline.
/// `float('inf')` scalar stringifies to "inf" and heals (probed);
/// overflow only arises from container elements.
pub fn parse_thresholds_text(raw_text: &str) -> ParseOutcome {
    let elems: Vec<(Elem, Option<&str>)> = raw_text
        .split(',')
        .map(|p| p.trim_matches(crate::duration::is_py_space_pub))
        .filter(|p| !p.is_empty())
        .map(|p| (Elem::Text, Some(p)))
        .collect();
    parse_thresholds_elems(&elems)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn known_filter_dedupe_sort() {
        let out = parse_thresholds_text("1800,7,300,notanumber,300");
        match out {
            ParseOutcome::Values(v) => assert_eq!(v, vec![1800, 300]),
            ParseOutcome::Overflow => panic!("unexpected overflow"),
        }
        let out = parse_thresholds_text("1_800,+900,\u{661}\u{668}\u{660}\u{660}");
        match out {
            ParseOutcome::Values(v) => assert_eq!(v, vec![1800, 900]),
            ParseOutcome::Overflow => panic!("unexpected overflow"),
        }
    }
}
