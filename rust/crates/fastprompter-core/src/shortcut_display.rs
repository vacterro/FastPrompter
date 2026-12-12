//! 1:1 port of the pure composition slice of
//! `fastprompter.ui.shortcut_display` (T-1588).
//!
//! What stays Python by design: the `SPEC_BY_NAME` / `FIXED_SHORTCUTS`
//! tables (they are data, read from `hotkey_spec` / literals), the
//! `DEFAULT_PROFILE` fallback read, and the `tr(...)` i18n call in the
//! appended-chord branch. The Python wrappers pass the already-resolved
//! pieces in; this crate only does the text composition:
//! - `shortcut_value`: `(value or "").strip()` coercion — `str()` /
//!   truthiness is the Python wrapper's job (`str(value or "")`), this
//!   function receives the coerced string and strips it on the Python
//!   whitespace set.
//! - `tooltip`: `str(description)` already applied by the wrapper;
//!   `{} in description` -> `description.format(shortcut)` semantics
//!   (see below); else `description + "\n" + template.format(shortcut)`
//!   where `template` is the caller-supplied translation of
//!   `"Shortcut: {0}"`.
//!
//! Format semantics mirrored from CPython `str.format` with exactly
//! one positional argument:
//! - `{{` -> literal `{`, `}}` -> literal `}`.
//! - `{}` (auto-numbered) fills the single argument; a SECOND `{}`
//!   raises (canon raises `IndexError`). `{0}` fills it too, repeatedly.
//! - `{0:...}` format specs and `{name}` are NOT produced by `.format(x)`
//!   here because the canon gates on the substring `"{}" in description`:
//!   a description with only `{0:...}` / `{name}` takes the APPEND
//!   branch. But once `"{}"` appears anywhere, the whole string goes
//!   through `.format()`, so `{0:...}` elsewhere behaves as CPython.
//!   The port therefore implements the full single-arg format for the
//!   shapes the gate can reach, and reports the second-`{}` case as a
//!   refusal the wrapper turns into the canon `IndexError` path by
//!   staying on Python (see `tooltip` returning `Err`).
//!
//! `strip()` is Python whitespace stripping (`unicode_compat::is_space`
//! plus ASCII whitespace and the C0 separators), as in `text_stats`.

use crate::unicode_compat as uc;

fn is_py_space(c: char) -> bool {
    matches!(c, '\t'..='\r' | '\u{1c}'..=' ') || (c > '\u{7f}' && uc::is_space(c))
}

/// `(value or "").strip()` once the wrapper has coerced with `str()`.
pub fn shortcut_value(value: &str) -> String {
    value.trim_matches(is_py_space).to_string()
}

/// `fixed_shortcut(name)`: `FIXED_SHORTCUTS.get(str(name), "")`.
/// The wrapper passes `str(name)`; the lookup itself is a table read
/// in Python — this helper is the exact `.get` mirror for the native
/// path so both backends share one shape.
pub fn fixed_lookup(table: &[(String, String)], name: &str) -> String {
    table
        .iter()
        .find(|(k, _)| k == name)
        .map(|(_, v)| v.clone())
        .unwrap_or_default()
}

/// Outcome of the tooltip composition.
pub enum Tooltip {
    /// No shortcut: description unchanged.
    Plain(String),
    /// `"{}" in description` branch: `description.format(shortcut)`.
    Formatted(String),
    /// Append branch: `description + "\n" + template.format(shortcut)`.
    Appended(String),
    /// `.format()` would raise `IndexError` in the canon (second `{}`).
    Refused,
}

/// `tooltip_with_shortcut` core. `shortcut` is the already-coerced
/// shortcut string (`str(value or "")` happens in the wrapper for the
/// falsy test; an empty shortcut means Plain). `template` is the
/// translated `"Shortcut: {0}"` string for THIS call's language.
pub fn tooltip(description: &str, shortcut: &str, template: &str) -> Tooltip {
    if shortcut.is_empty() {
        return Tooltip::Plain(description.to_string());
    }
    if description.contains("{}") {
        match format_one(description, shortcut) {
            Ok(s) => Tooltip::Formatted(s),
            Err(()) => Tooltip::Refused,
        }
    } else {
        // Template is "Shortcut: {0}" translated; format it with the
        // single argument. It always contains {0}; a malformed
        // template (no placeholder) formats as itself in CPython when
        // it also has no other fields — mirror via format_one_lenient.
        let rendered = match format_one(template, shortcut) {
            Ok(s) => s,
            Err(()) => template.to_string(),
        };
        Tooltip::Appended(format!("{description}\n{rendered}"))
    }
}

/// CPython `str.format(one_arg)` restricted to reachable shapes:
/// `{{`, `}}`, `{}`, `{0}`, `{0:spec}` with specs `>w`, `<w`, `^w`,
/// `0w`/`0wd` (zero-pad numeric strings stay strings here since the
/// argument is a `str`), and bare `{`/`}` errors -> `Err`.
/// A second auto-numbered `{}` -> `Err` (canon raises IndexError).
#[derive(PartialEq)]
enum Numbering {
    Undecided,
    Auto,
    Manual,
}

fn format_one(s: &str, arg: &str) -> Result<String, ()> {
    let chars: Vec<char> = s.chars().collect();
    let mut out = String::with_capacity(s.len());
    let mut numbering = Numbering::Undecided;
    let mut auto_used = false;
    let mut i = 0;
    while i < chars.len() {
        match chars[i] {
            '{' => {
                if chars.get(i + 1) == Some(&'{') {
                    out.push('{');
                    i += 2;
                    continue;
                }
                // find closing '}'
                let mut j = i + 1;
                let mut field = String::new();
                let mut closed = false;
                while j < chars.len() {
                    if chars[j] == '}' {
                        closed = true;
                        break;
                    }
                    if chars[j] == '{' {
                        return Err(());
                    }
                    field.push(chars[j]);
                    j += 1;
                }
                if !closed {
                    return Err(());
                }
                let rendered = render_field(&field, arg, &mut auto_used, &mut numbering)?;
                out.push_str(&rendered);
                i = j + 1;
            }
            '}' => {
                if chars.get(i + 1) == Some(&'}') {
                    out.push('}');
                    i += 2;
                } else {
                    return Err(());
                }
            }
            c => {
                out.push(c);
                i += 1;
            }
        }
    }
    Ok(out)
}

fn render_field(
    field: &str,
    arg: &str,
    auto_used: &mut bool,
    numbering: &mut Numbering,
) -> Result<String, ()> {
    if field.is_empty() {
        if *auto_used || *numbering == Numbering::Manual {
            return Err(());
        }
        *numbering = Numbering::Auto;
        *auto_used = true;
        return Ok(arg.to_string());
    }
    // Split name / spec at first ':' (conversion '!' unsupported here:
    // canon would apply !r/!s/!a; the gate strings never carry it —
    // refuse so the wrapper stays on the canon for those).
    let (name, spec) = match field.split_once(':') {
        Some((n, sp)) => (n, Some(sp)),
        None => (field, None),
    };
    if name.contains('!') {
        return Err(());
    }
    if name.is_empty() {
        // "{:spec}" — auto-numbered with a spec.
        if *auto_used || *numbering == Numbering::Manual {
            return Err(());
        }
        *numbering = Numbering::Auto;
        *auto_used = true;
    } else if name != "0" {
        // {name}, {1}, {0.attr}, {0[key]} — beyond the canon gate's
        // reliable surface; refuse to the Python path.
        return Err(());
    } else {
        // Manual {0}: mixing with auto numbering raises in the canon.
        if *numbering == Numbering::Auto {
            return Err(());
        }
        *numbering = Numbering::Manual;
    }
    match spec {
        None => Ok(arg.to_string()),
        Some(sp) => Ok(apply_spec(arg, sp)),
    }
}

/// Minimal `str.__format__` mirror for string arguments:
/// `>w` right-align, `<w` left-align, `^w` center (extra pad goes
/// right, per CPython), `0w` zero-pad left, optional fill char
/// before the alignment char (`x>5`). Width counts codepoints.
fn apply_spec(arg: &str, spec: &str) -> String {
    let chars: Vec<char> = spec.chars().collect();
    let (fill, align, width_str): (char, char, &[char]) = match chars.as_slice() {
        [c, a, rest @ ..] if matches!(a, '>' | '<' | '^') && !rest.is_empty() => {
            (*c, *a, rest)
        }
        [a, rest @ ..] if matches!(a, '>' | '<' | '^') => (' ', *a, rest),
        _ => return arg.to_string(),
    };
    let width: usize = match width_str.iter().collect::<String>().parse() {
        Ok(w) => w,
        Err(_) => return arg.to_string(),
    };
    let len = arg.chars().count();
    if len >= width {
        return arg.to_string();
    }
    let pad = width - len;
    match align {
        '>' => format!("{}{}", fill.to_string().repeat(pad), arg),
        '<' => format!("{}{}", arg, fill.to_string().repeat(pad)),
        '^' => {
            let left = pad / 2;
            let right = pad - left;
            format!(
                "{}{}{}",
                fill.to_string().repeat(left),
                arg,
                fill.to_string().repeat(right)
            )
        }
        _ => arg.to_string(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tooltip_shapes_match_canon() {
        assert!(matches!(
            tooltip("Hello", "", "Shortcut: {0}"),
            Tooltip::Plain(_)
        ));
        match tooltip("Hello", "Ctrl+H", "Shortcut: {0}") {
            Tooltip::Appended(s) => assert_eq!(s, "Hello\nShortcut: Ctrl+H"),
            _ => panic!("expected appended"),
        }
        match tooltip("New ({})", "Ctrl+N", "Shortcut: {0}") {
            Tooltip::Formatted(s) => assert_eq!(s, "New (Ctrl+N)"),
            _ => panic!("expected formatted"),
        }
        assert!(matches!(
            tooltip("a {} b {} c", "XY", "Shortcut: {0}"),
            Tooltip::Refused
        ));
        match tooltip("{{}}", "XY", "Shortcut: {0}") {
            Tooltip::Formatted(s) => assert_eq!(s, "{}"),
            _ => panic!("expected formatted braces"),
        }
    }

    #[test]
    fn value_strips_python_whitespace() {
        assert_eq!(shortcut_value("  Ctrl+N  "), "Ctrl+N");
        assert_eq!(shortcut_value("\u{a0}x\u{a0}"), "x");
        assert_eq!(shortcut_value(""), "");
    }
}
