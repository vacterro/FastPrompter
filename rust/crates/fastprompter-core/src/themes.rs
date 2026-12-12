//! Python-parity port of the pure color/QSS stage of
//! `fastprompter.theme.themes` (T-1582).
//!
//! The Python module owns two things this port deliberately does not touch:
//! `theme_raw_colors` (reads a Qt widget cache) and the static `THEMES`
//! table (literal data, several entries hand-written stylesheets). What
//! moves to Rust is the pure string/number work every theme application
//! re-runs: hex parsing, blending, the three QSS fragment builders and
//! `generate_custom_theme`.
//!
//! Parity notes — Python semantics reproduced exactly, never "fixed":
//! - `clamp_byte` rounds half-to-even (`round()`), then clamps to 0..=255.
//! - `hex_to_rgb` strips Python whitespace, strips ALL leading `#`, expands
//!   the 3-digit form, and parses pairs with `int(s, 16)` semantics: an
//!   optional sign, surrounding ASCII whitespace and single underscores
//!   between digits are accepted, exactly as Python accepts them. Any
//!   failure (wrong length, bad digit, non-str input) is mid grey.
//! - `blend_hex` clamps `t` to 0.0..=1.0 before blending and formats each
//!   channel as two lowercase hex digits.
//! - `hex_to_rgba` clamps alpha the same way and formats it with Python's
//!   `:.2f` (round-half-even on the exact binary value; Rust's `{:.2}`
//!   agrees on the reference values).
//! - Non-string color values inside a palette map reach Rust as absent:
//!   Python replaces them with the key default (grey for unknown keys)
//!   before any formatting, so the native batch functions treat a missing
//!   or non-string value exactly like Python's `.get(key, default)` plus
//!   the generation-boundary healing in `generate_custom_theme`.
//! - `generate_custom_theme` derives notification tokens from the base
//!   tokens, heals the six legacy token shapes, fills remaining defaults
//!   and returns the same nine-key dict. Dict key ORDER is part of the
//!   Python contract and is preserved: base tokens in `CUSTOM_COLOR_DEFAULTS`
//!   order, then healed keys in first-set order, then derived keys in
//!   derivation order, then the rest of the defaults. Python's
//!   `dict.setdefault` never moves an existing key, and neither do we.

use std::collections::HashMap;

/// The 21 custom-colour tokens and their defaults, in
/// `CUSTOM_COLOR_DEFAULTS` declaration order.
pub const CUSTOM_COLOR_DEFAULTS: [(&str, &str); 21] = [
    ("bg_main", "#1a1a1a"),
    ("bg_text", "#2c2c2c"),
    ("text_main", "#c0c0c0"),
    ("border_light", "#4d4d4d"),
    ("border_dark", "#0a0a0a"),
    ("btn_bg", "#3a3a3a"),
    ("btn_text", "#d0d0d0"),
    ("btn_pressed", "#4a4a4a"),
    ("accent", "#bfa65e"),
    ("notif_bg", "#1a1a1a"),
    ("notif_header", "#3a3a3a"),
    ("notif_header_text", "#bfa65e"),
    ("notif_title", "#bfa65e"),
    ("notif_text", "#c0c0c0"),
    ("notif_info", "#868686"),
    ("notif_accent", "#bfa65e"),
    ("notif_border", "#4d4d4d"),
    ("notif_border_dark", "#0a0a0a"),
    ("notif_btn_bg", "#3a3a3a"),
    ("notif_btn_text", "#bfa65e"),
    ("notif_btn_pressed", "#434343"),
];

/// The nine base tokens `generate_custom_theme` seeds before derivation.
const BASE_TOKENS: [&str; 9] = [
    "bg_main",
    "bg_text",
    "text_main",
    "border_light",
    "border_dark",
    "btn_bg",
    "btn_text",
    "btn_pressed",
    "accent",
];

/// Order-preserving string map: the Python `dict` contract.
pub type OrderedMap = Vec<(String, String)>;

fn map_get<'a>(map: &'a OrderedMap, key: &str) -> Option<&'a str> {
    map.iter().find(|(k, _)| k == key).map(|(_, v)| v.as_str())
}

fn map_set(map: &mut OrderedMap, key: &str, value: &str) {
    if let Some(slot) = map.iter_mut().find(|(k, _)| k == key) {
        slot.1 = value.to_string();
    } else {
        map.push((key.to_string(), value.to_string()));
    }
}

fn map_setdefault(map: &mut OrderedMap, key: &str, value: &str) {
    if map_get(map, key).is_none() {
        map.push((key.to_string(), value.to_string()));
    }
}

fn default_for(key: &str) -> &'static str {
    CUSTOM_COLOR_DEFAULTS
        .iter()
        .find(|(k, _)| *k == key)
        .map(|(_, v)| *v)
        .unwrap_or("#808080")
}

/// `clamp_byte(v)`: `max(0, min(255, int(round(v))))`, round-half-even.
pub fn clamp_byte(v: f64) -> i64 {
    // Python round() on a float is round-half-even on the exact binary
    // value; Rust f64::round_ties_even is the same operation. NaN raises
    // ValueError in Python (int(round(nan))); callers never pass it, and
    // the binding sanitises non-finite input before dispatch.
    let rounded = v.round_ties_even();
    if rounded <= 0.0 {
        0
    } else if rounded >= 255.0 {
        255
    } else {
        rounded as i64
    }
}

/// One `int(pair, 16)` parse with Python's accepted spellings: optional
/// sign, ASCII whitespace around, underscores only between digits.
fn parse_hex_pair(pair: &str) -> Option<i64> {
    let trimmed = pair.trim_matches(|c: char| c == ' ' || ('\t'..='\r').contains(&c));
    let (sign, digits) = match trimmed.chars().next() {
        Some('+') => (1i64, &trimmed[1..]),
        Some('-') => (-1i64, &trimmed[1..]),
        _ => (1i64, trimmed),
    };
    if digits.is_empty() {
        return None;
    }
    let mut value: i64 = 0;
    let mut prev_digit = false;
    for ch in digits.chars() {
        if ch == '_' {
            if !prev_digit {
                return None;
            }
            prev_digit = false;
            continue;
        }
        let digit = ch.to_digit(16)? as i64;
        value = value.checked_mul(16)?.checked_add(digit)?;
        prev_digit = true;
    }
    if !prev_digit {
        return None;
    }
    Some(sign * value)
}

/// `hex_to_rgb(h)`: `#rgb`/`#rrggbb` -> (r, g, b); anything else mid grey.
/// `None` stands for a non-string input (the Python fallback).
pub fn hex_to_rgb(h: Option<&str>) -> (i64, i64, i64) {
    let Some(h) = h else {
        return (128, 128, 128);
    };
    // Python str.strip() also removes \x1c-\x1f and Unicode spaces;
    // hashtags::is_space is the crate's Python-isspace authority.
    let stripped: String = h
        .trim_matches(|c: char| crate::hashtags::is_space(c))
        .trim_start_matches('#')
        .to_string();
    let expanded: String = if stripped.chars().count() == 3 {
        stripped.chars().flat_map(|c| [c, c]).collect()
    } else {
        stripped
    };
    if expanded.len() != 6 {
        return (128, 128, 128);
    }
    let pairs: Vec<&str> = (0..6).step_by(2).map(|i| &expanded[i..i + 2]).collect();
    match (
        parse_hex_pair(pairs[0]),
        parse_hex_pair(pairs[1]),
        parse_hex_pair(pairs[2]),
    ) {
        (Some(r), Some(g), Some(b)) => (r, g, b),
        _ => (128, 128, 128),
    }
}

fn clamp_t(t: f64) -> f64 {
    t.clamp(0.0, 1.0)
}

/// `blend_hex(c1, c2, t)`: t=0 -> c1, t=1 -> c2, `#rrggbb` lowercase.
pub fn blend_hex(c1: Option<&str>, c2: Option<&str>, t: f64) -> String {
    let t = clamp_t(t);
    let (r1, g1, b1) = hex_to_rgb(c1);
    let (r2, g2, b2) = hex_to_rgb(c2);
    let channel = |a: i64, b: i64| clamp_byte(a as f64 + (b - a) as f64 * t);
    format!(
        "#{:02x}{:02x}{:02x}",
        channel(r1, r2),
        channel(g1, g2),
        channel(b1, b2)
    )
}

/// `header_tint(raw)`: bar background for a theme's raw colours.
pub fn header_tint(raw: &OrderedMap) -> String {
    let bg = map_get(raw, "bg_main").unwrap_or("#1a1a1a");
    let accent = map_get(raw, "accent").unwrap_or("#bfa65e");
    blend_hex(Some(bg), Some(accent), 0.16)
}

/// `hex_to_rgba(h, alpha)`: `'rgba(r, g, b, a)'` with two-decimal alpha.
pub fn hex_to_rgba(h: Option<&str>, alpha: f64) -> String {
    let (r, g, b) = hex_to_rgb(h);
    format!("rgba({}, {}, {}, {:.2})", r, g, b, clamp_t(alpha))
}

/// `scrollbar_qss(raw_colors)`.
pub fn scrollbar_qss(raw: &OrderedMap) -> String {
    let accent = map_get(raw, "accent").unwrap_or("#bfa65e");
    let faint = hex_to_rgba(Some(accent), 0.28);
    let strong = hex_to_rgba(Some(accent), 0.85);
    format!(
        "\nQScrollBar:vertical {{ background: transparent; width: 7px; margin: 0px; }}\n\
QScrollBar:horizontal {{ background: transparent; height: 7px; margin: 0px; }}\n\
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{\n    \
background: {}; border: none; border-radius: 0px; min-height: 24px; min-width: 24px;\n}}\n\
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {{ background: {}; }}\n\
QScrollBar::handle:vertical:pressed, QScrollBar::handle:horizontal:pressed {{ background: {}; }}\n\
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0px; width: 0px; border: none; background: none; }}\n\
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}\n",
        faint, strong, accent
    )
}

/// `header_view_qss(raw_colors)`.
pub fn header_view_qss(raw: &OrderedMap) -> String {
    let bg = map_get(raw, "bg_main").unwrap_or("#1a1a1a");
    let view_bg = map_get(raw, "bg_text").unwrap_or("#2c2c2c");
    let fg = map_get(raw, "text_main").unwrap_or("#c0c0c0");
    let edge = map_get(raw, "border_light").unwrap_or("#4d4d4d");
    let alt_bg = blend_hex(Some(view_bg), Some(fg), 0.08);
    format!(
        "\nQHeaderView {{ background-color: {}; border: none; }}\n\
QHeaderView::section {{\n    background-color: {}; color: {};\n    \
border: none; border-right: 1px solid {}; border-bottom: 1px solid {};\n    padding: 2px 4px;\n}}\n\
QHeaderView::section:last {{ border-right: none; }}\n\
QHeaderView::section:hover {{ background-color: {}; }}\n\
QTableView, QTableWidget, QTreeView, QTreeWidget, QListView, QListWidget {{\n    \
background-color: {}; color: {};\n    alternate-background-color: {};\n    \
gridline-color: {}; border: 1px solid {};\n}}\n\
QTableCornerButton::section {{ background-color: {}; border: none; }}\n",
        bg, bg, fg, edge, edge, view_bg, view_bg, fg, alt_bg, edge, edge, bg
    )
}

/// `control_surfaces_qss(raw_colors)`.
pub fn control_surfaces_qss(raw: &OrderedMap) -> String {
    let bg = map_get(raw, "bg_main").unwrap_or("#1a1a1a");
    let field = map_get(raw, "bg_text").unwrap_or("#2c2c2c");
    let btn = map_get(raw, "btn_bg").unwrap_or("#3a3a3a");
    let pressed = map_get(raw, "btn_pressed").unwrap_or("#4a4a4a");
    let fg = map_get(raw, "text_main").unwrap_or("#c0c0c0");
    let edge = map_get(raw, "border_dark").unwrap_or("#0a0a0a");
    let light = map_get(raw, "border_light").unwrap_or("#4d4d4d");
    let accent = map_get(raw, "accent").unwrap_or("#bfa65e");
    format!(
        "\nQRadioButton::indicator {{\n    width: 11px; height: 11px;\n    \
background: {}; border: 1px solid {};\n    border-radius: 0px;\n}}\n\
QRadioButton::indicator:checked {{ background: {}; border: 1px solid {}; }}\n\
QRadioButton::indicator:disabled {{ background: {}; border: 1px solid {}; }}\n\
QComboBox::drop-down {{\n    background: {}; border: none; border-left: 1px solid {}; width: 16px;\n}}\n\
QComboBox::down-arrow {{\n    width: 0; height: 0;\n    \
border-left: 4px solid transparent; border-right: 4px solid transparent;\n    border-top: 5px solid {};\n}}\n\
QComboBox::down-arrow:on {{ border-top-color: {}; }}\n\
QSpinBox::up-button, QDoubleSpinBox::up-button,\n\
QDateTimeEdit::up-button, QTimeEdit::up-button, QDateEdit::up-button {{\n    \
background: {}; border: none; border-left: 1px solid {};\n    \
border-bottom: 1px solid {}; width: 15px;\n}}\n\
QSpinBox::down-button, QDoubleSpinBox::down-button,\n\
QDateTimeEdit::down-button, QTimeEdit::down-button, QDateEdit::down-button {{\n    \
background: {}; border: none; border-left: 1px solid {}; width: 15px;\n}}\n\
QSpinBox::up-button:hover, QSpinBox::down-button:hover,\n\
QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {{\n    background: {};\n}}\n\
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow,\n\
QDateTimeEdit::up-arrow, QTimeEdit::up-arrow, QDateEdit::up-arrow {{\n    width: 0; height: 0;\n    \
border-left: 4px solid transparent; border-right: 4px solid transparent;\n    \
border-bottom: 5px solid {};\n}}\n\
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow,\n\
QDateTimeEdit::down-arrow, QTimeEdit::down-arrow, QDateEdit::down-arrow {{\n    width: 0; height: 0;\n    \
border-left: 4px solid transparent; border-right: 4px solid transparent;\n    \
border-top: 5px solid {};\n}}\n\
QMenu::indicator {{ width: 12px; height: 12px; }}\n\
QMenu::indicator:checked {{ background: {}; border: 1px solid {}; }}\n\
QGroupBox::indicator {{ width: 11px; height: 11px; }}\n\
QGroupBox::indicator:checked {{ background: {}; border: 1px solid {}; }}\n",
        field, edge, accent, edge, bg, light, btn, edge, fg, accent, btn, edge, edge, btn,
        edge, pressed, fg, fg, accent, edge, accent, edge
    )
}

/// The healed raw-colour map `generate_custom_theme` embeds as `raw_colors`.
pub fn healed_colors(input: &OrderedMap) -> OrderedMap {
    let mut c: OrderedMap = input.to_vec();

    for key in BASE_TOKENS {
        let value = default_for(key);
        map_setdefault(&mut c, key, value);
    }

    let get =
        |map: &OrderedMap, key: &str| -> String { map_get(map, key).unwrap_or("").to_string() };
    let derived: [(&str, String); 12] = [
        ("notif_bg", get(&c, "bg_main")),
        ("notif_header", get(&c, "btn_bg")),
        ("notif_header_text", get(&c, "accent")),
        ("notif_title", get(&c, "accent")),
        ("notif_text", get(&c, "text_main")),
        (
            "notif_info",
            blend_hex(
                Some(&get(&c, "text_main")),
                Some(&get(&c, "border_light")),
                0.5,
            ),
        ),
        ("notif_accent", get(&c, "accent")),
        ("notif_border", get(&c, "border_light")),
        ("notif_border_dark", get(&c, "border_dark")),
        ("notif_btn_bg", get(&c, "btn_bg")),
        ("notif_btn_text", get(&c, "accent")),
        (
            "notif_btn_pressed",
            blend_hex(
                Some(&get(&c, "btn_bg")),
                Some(&get(&c, "border_light")),
                0.5,
            ),
        ),
    ];

    // Backward heal of the legacy token shapes, in the canon's order.
    if map_get(&c, "notif_header_text").is_none() {
        if let Some(v) = map_get(&c, "notif_accent").map(str::to_string) {
            map_set(&mut c, "notif_header_text", &v);
        }
    }
    if map_get(&c, "notif_info").is_none()
        && map_get(&c, "notif_text").is_some()
        && map_get(&c, "notif_border").is_some()
    {
        let v = blend_hex(
            Some(&get(&c, "notif_text")),
            Some(&get(&c, "notif_border")),
            0.5,
        );
        map_set(&mut c, "notif_info", &v);
    }
    if map_get(&c, "notif_border_dark").is_none() && map_get(&c, "border_dark").is_some() {
        let v = get(&c, "border_dark");
        map_set(&mut c, "notif_border_dark", &v);
    }
    if map_get(&c, "notif_btn_bg").is_none() && map_get(&c, "notif_header").is_some() {
        let v = get(&c, "notif_header");
        map_set(&mut c, "notif_btn_bg", &v);
    }
    if map_get(&c, "notif_btn_text").is_none() && map_get(&c, "notif_accent").is_some() {
        let v = get(&c, "notif_accent");
        map_set(&mut c, "notif_btn_text", &v);
    }
    if map_get(&c, "notif_btn_pressed").is_none()
        && map_get(&c, "notif_header").is_some()
        && map_get(&c, "notif_border").is_some()
    {
        let v = blend_hex(
            Some(&get(&c, "notif_header")),
            Some(&get(&c, "notif_border")),
            0.5,
        );
        map_set(&mut c, "notif_btn_pressed", &v);
    }

    for (key, value) in &derived {
        map_setdefault(&mut c, key, value);
    }
    for (key, value) in CUSTOM_COLOR_DEFAULTS {
        map_setdefault(&mut c, key, value);
    }

    // Present-but-invalid values never leave this boundary. The binding
    // drops non-strings before they reach here, so this step is a no-op in
    // Rust; it stays visible so the two implementations diff cleanly.
    let lookup: HashMap<&str, &str> = CUSTOM_COLOR_DEFAULTS.iter().copied().collect();
    for (key, value) in c.iter_mut() {
        if value.is_empty() {
            *value = lookup
                .get(key.as_str())
                .copied()
                .unwrap_or("#808080")
                .to_string();
        }
    }
    c
}

/// `generate_custom_theme(c)`: the whole nine-key theme dict as flat rows:
/// `stylesheet`, `preset_colors` (repeated bg_main), `active_temp_color`,
/// `inactive_temp_color`, `tray_color`, `btn_new`, `btn_save`, `lbl_help`,
/// `lbl_title`, `mini_settings`, then `raw_colors.*` in map order.
pub fn generate_custom_theme(input: &OrderedMap) -> Vec<(String, String)> {
    let c = healed_colors(input);
    let g = |key: &str| map_get(&c, key).unwrap_or("").to_string();

    let stylesheet = format!(
        "\nQWidget {{ background-color: {}; color: {}; font-size: 11px; }}\n\
QMainWindow {{ background-color: {}; border: 1px solid {}; }}\n\
QTextEdit {{ background-color: {}; color: {}; border: 1px solid {}; padding: 2px; }}\n\
QPushButton {{ background-color: {}; color: {}; border: 1px solid {}; padding: 2px 4px; }}\n\
QPushButton:pressed, QPushButton:checked {{ background-color: {}; border: 1px inset {}; color: {}; padding: 4px 2px 0px 6px; }}\n\
QTabBar::tab {{ background: {}; border: 1px solid {}; padding: 3px 8px; color: {}; }}\n\
QTabBar::tab:selected {{ background: {}; border: 1px solid {}; font-weight: bold; color: {}; padding: 4px 7px 2px 9px; }}\n\
QTabBar::scroller {{ width: 36px; }}\n\
QTabWidget::pane {{ border: 1px solid {}; }}\n\
QMenu {{ background-color: {}; border: 1px solid {}; }}\n\
QMenu::item:selected {{ background-color: {}; color: {}; }}\n\
QSpinBox, QDoubleSpinBox, QDateTimeEdit, QComboBox, QLineEdit {{ background-color: {}; color: {}; border: 1px solid {}; padding: 1px; }}\n\
QCheckBox {{ color: {}; spacing: 4px; padding: 0px; margin: 0px; }}\n\
QCheckBox::indicator {{ width: 10px; height: 10px; background: {}; border: 1px solid {}; }}\n\
QCheckBox::indicator:checked {{ background: {}; border: 1px solid {}; }}\n\
QGroupBox {{ border: 1px solid {}; margin-top: 1ex; padding-top: 10px; }}\n\
QGroupBox::title {{ subcontrol-origin: margin; subcontrol-position: top left; padding: 0 3px; color: {}; }}\n\
QToolTip {{ color: {}; background-color: {}; border: 1px solid {}; padding: 2px; }}\n\
QSplitter::handle {{ background-color: {}; }}\n\
#SearchFrame {{ background-color: {}; border: 1px solid {}; border-radius: 0px; padding: 0px; }}\n\
QDockWidget {{ margin: 0px; padding: 0px; border: 0px; }}\n\
QDockWidget::title {{ padding: 1px; border: 1px solid {}; background-color: {}; margin: 0px; }}\n",
        g("bg_main"),
        g("text_main"),
        g("bg_main"),
        g("border_dark"),
        g("bg_text"),
        g("text_main"),
        g("border_dark"),
        g("btn_bg"),
        g("btn_text"),
        g("border_dark"),
        g("btn_pressed"),
        g("border_dark"),
        g("accent"),
        g("btn_bg"),
        g("border_dark"),
        g("text_main"),
        g("bg_main"),
        g("accent"),
        g("accent"),
        g("border_dark"),
        g("btn_bg"),
        g("border_dark"),
        g("accent"),
        g("bg_main"),
        g("bg_text"),
        g("text_main"),
        g("border_dark"),
        g("text_main"),
        g("bg_main"),
        g("border_dark"),
        g("accent"),
        g("border_dark"),
        g("border_dark"),
        g("text_main"),
        g("text_main"),
        g("bg_main"),
        g("border_dark"),
        g("border_dark"),
        g("bg_text"),
        g("border_dark"),
        g("border_dark"),
        g("bg_main"),
    );

    let btn = format!(
        "background-color: {}; color: {}; font-weight: bold; font-size: 11px; \
padding: 4px; border: 1px solid {};",
        g("btn_bg"),
        g("text_main"),
        g("border_dark")
    );

    let mut out: Vec<(String, String)> = vec![
        ("stylesheet".to_string(), stylesheet),
        ("preset_colors.bg_main".to_string(), g("bg_main")),
        ("active_temp_color".to_string(), g("btn_bg")),
        ("inactive_temp_color".to_string(), g("bg_main")),
        ("tray_color".to_string(), g("accent")),
        ("btn_new".to_string(), btn.clone()),
        ("btn_save".to_string(), btn),
        (
            "lbl_help".to_string(),
            format!("font-size: 12px; color: {};", g("text_main")),
        ),
        (
            "lbl_title".to_string(),
            format!("font-weight: bold; color: {};", g("text_main")),
        ),
        (
            "mini_settings".to_string(),
            format!(
                "QFrame {{ background-color: {}; border: 1px solid {}; padding: 0px; }}",
                g("bg_main"),
                g("border_dark")
            ),
        ),
    ];
    for (key, value) in &c {
        out.push((format!("raw_colors.{key}"), value.clone()));
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pairs(items: &[(&str, &str)]) -> OrderedMap {
        items
            .iter()
            .map(|(k, v)| (k.to_string(), v.to_string()))
            .collect()
    }

    #[test]
    fn clamp_byte_rounds_half_even_then_clamps() {
        assert_eq!(clamp_byte(0.5), 0);
        assert_eq!(clamp_byte(1.5), 2);
        assert_eq!(clamp_byte(2.5), 2);
        assert_eq!(clamp_byte(127.5), 128);
        assert_eq!(clamp_byte(254.5), 254);
        assert_eq!(clamp_byte(-3.0), 0);
        assert_eq!(clamp_byte(999.0), 255);
    }

    #[test]
    fn hex_to_rgb_forms_and_fallback() {
        assert_eq!(hex_to_rgb(Some("#fff")), (255, 255, 255));
        assert_eq!(hex_to_rgb(Some("#102030")), (16, 32, 48));
        assert_eq!(hex_to_rgb(Some("##abc")), (170, 187, 204));
        assert_eq!(hex_to_rgb(Some("  #0F0 ")), (0, 255, 0));
        assert_eq!(hex_to_rgb(Some("")), (128, 128, 128));
        assert_eq!(hex_to_rgb(Some("#12")), (128, 128, 128));
        assert_eq!(hex_to_rgb(Some("#gggggg")), (128, 128, 128));
        assert_eq!(hex_to_rgb(Some("#12345g")), (128, 128, 128));
        assert_eq!(hex_to_rgb(None), (128, 128, 128));
    }

    #[test]
    fn hex_to_rgb_python_int_spellings() {
        // int("+f", 16), int("-1", 16), int("1_2", 16), int(" 1", 16) all parse.
        assert_eq!(hex_to_rgb(Some("#+f+f+f")), (15, 15, 15));
        assert_eq!(hex_to_rgb(Some("#-1-1-1")), (-1, -1, -1));
        assert_eq!(hex_to_rgb(Some("#1_1_1_")), (128, 128, 128)); // len 8 after strip
                                                                  // int("1_", 16)/int("2_", 16) are invalid in Python: grey. (In a
                                                                  // 2-char pair an underscore can never sit between two digits.)
        assert_eq!(hex_to_rgb(Some("#1_2123")), (128, 128, 128));
        assert_eq!(hex_to_rgb(Some("#112_23")), (128, 128, 128));
        assert_eq!(hex_to_rgb(Some("# 1 2 3")), (1, 2, 3)); // int(" 1", 16) parses
    }

    #[test]
    fn blend_and_rgba_format() {
        assert_eq!(blend_hex(Some("#000000"), Some("#ffffff"), 0.5), "#808080");
        assert_eq!(blend_hex(Some("#102030"), Some("#ffffff"), 0.0), "#102030");
        assert_eq!(blend_hex(Some("#102030"), Some("#ffffff"), 2.0), "#ffffff");
        assert_eq!(blend_hex(None, Some("#000000"), 0.5), "#404040");
        assert_eq!(hex_to_rgba(Some("#102030"), 0.28), "rgba(16, 32, 48, 0.28)");
        assert_eq!(
            hex_to_rgba(Some("#102030"), 0.855),
            "rgba(16, 32, 48, 0.85)"
        );
        assert_eq!(hex_to_rgba(Some("#102030"), 7.0), "rgba(16, 32, 48, 1.00)");
    }

    #[test]
    fn header_tint_defaults() {
        assert_eq!(
            header_tint(&Vec::new()),
            blend_hex(Some("#1a1a1a"), Some("#bfa65e"), 0.16)
        );
        let raw = pairs(&[("accent", "#ff0000")]);
        assert_eq!(
            header_tint(&raw),
            blend_hex(Some("#1a1a1a"), Some("#ff0000"), 0.16)
        );
    }

    #[test]
    fn healed_colors_derive_and_order() {
        let healed = healed_colors(&pairs(&[("bg_main", "#101010")]));
        let keys: Vec<&str> = healed.iter().map(|(k, _)| k.as_str()).collect();
        assert_eq!(keys[0], "bg_main");
        assert_eq!(keys[1], "bg_text");
        assert_eq!(map_get(&healed, "notif_bg"), Some("#101010"));
        assert_eq!(map_get(&healed, "notif_info"), Some("#868686"));
        assert_eq!(healed.len(), 21);
    }

    #[test]
    fn healed_colors_legacy_heal_wins_over_derived() {
        let input = pairs(&[("notif_accent", "#aabbcc"), ("notif_text", "#112233")]);
        let healed = healed_colors(&input);
        assert_eq!(map_get(&healed, "notif_header_text"), Some("#aabbcc"));
    }

    #[test]
    fn generate_custom_theme_rows() {
        let out = generate_custom_theme(&pairs(&[("accent", "#123456")]));
        let get = |key: &str| {
            out.iter()
                .find(|(k, _)| k == key)
                .map(|(_, v)| v.clone())
                .unwrap()
        };
        assert!(get("stylesheet").contains("#123456"));
        assert_eq!(get("active_temp_color"), "#3a3a3a");
        assert_eq!(get("tray_color"), "#123456");
        assert_eq!(get("raw_colors.accent"), "#123456");
        assert_eq!(get("raw_colors.notif_accent"), "#123456");
    }

    #[test]
    fn qss_builders_embed_values() {
        let raw = pairs(&[("accent", "#ff0000"), ("bg_main", "#010203")]);
        assert!(scrollbar_qss(&raw).contains("rgba(255, 0, 0, 0.28)"));
        assert!(header_view_qss(&raw).contains("#010203"));
        assert!(control_surfaces_qss(&raw).contains("border-top: 5px solid #c0c0c0"));
    }
}
