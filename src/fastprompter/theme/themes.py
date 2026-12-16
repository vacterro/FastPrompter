"""Theme palettes and the QSS they generate.

The pure color/QSS stage (hex parsing, blending, the three fragment
builders and ``generate_custom_theme``) dispatches through
``native_backend`` to the Rust port in ``fastprompter-core`` (T-1582);
the Python implementations below stay canonical and are the fallback
for every mode except ``strict_rust``. ``theme_raw_colors`` reads a Qt
widget cache and the static ``THEMES`` table is literal data, so both
stay Python by design.
"""

from __future__ import annotations

import math

from fastprompter.core import native_backend

# --- native eligibility gates --------------------------------------------
# The native binding takes typed values. A call whose Python argument is
# outside the representable contract (non-finite blend factors, a palette
# that is not a str->value dict, lone-surrogate text PyO3 cannot carry)
# stays on the Python path so the original exception/behaviour is
# preserved exactly. django-style ``_py_`` bodies below are the canon.

def _text_ok(value) -> bool:
    return value is None or isinstance(value, str)


def _encodable(value) -> bool:
    if not isinstance(value, str):
        return True
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _palette_ok(value) -> bool:
    """Native-eligible palette: a dict of str keys to str values only.

    ``.get(key, default)`` in the canon returns a present non-string
    verbatim (``5`` interpolates into the QSS), while the native row
    contract carries strings only, so such palettes stay on the canon
    in every mode instead of being silently healed here.
    ``generate_custom_theme`` is the one exception: its own boundary
    heals non-strings, so its gate accepts them (handled there).
    """
    return isinstance(value, dict) and all(
        isinstance(k, str) and _encodable(k) and isinstance(v, str)
        and _encodable(v)
        for k, v in value.items())


def _finite_number(value) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _palette_rows(value) -> list:
    """(key, str-value-or-None) rows in dict order for the native call."""
    return [
        (k, v if isinstance(v, str) else None) for k, v in value.items()
    ]


def _healed_items(value) -> dict:
    """The dict ``generate_custom_theme`` would start from, healed.

    Non-string values become the key default (grey for unknown keys) --
    the same generation-boundary healing the ``_py_`` canon performs --
    so the native batch sees canonical strings only.
    """
    healed = {}
    for k, v in dict(value or {}).items():
        if isinstance(v, str):
            healed[k] = v
        else:
            healed[k] = CUSTOM_COLOR_DEFAULTS.get(k, "#808080")
    return healed


def _themes_native_reason(text) -> str | None:
    if not isinstance(text, str):
        return "themes.text"
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return "themes.lone_surrogate"
    return None


def _float_reason(value, label: str) -> str | None:
    if not _finite_number(value):
        return f"themes.{label}"
    return None


def _py_clamp_byte(v):
    return max(0, min(255, int(round(v))))


def theme_raw_colors(main_win, fallback):
    """Resolve a widget's raw_colors from the ACTIVE theme cache.

    Shared by widgets that derive their palette from the theme's raw_colors
    (analog clock, drop overlay). Each widget used to keep its own copy of
    this try/getattr dance with a private fallback dict. Returns the fallback
    until the theme cache is reachable (very early paint).
    """
    raw = fallback
    try:
        cached = getattr(main_win, "_theme_cache", None)
        if cached and cached.get("raw_colors"):
            raw = cached["raw_colors"]
    except Exception as exc:
        import logging
        logging.getLogger(__name__).warning("theme_raw_colors resolve failed: %s", exc)
    return raw


def _py_hex_to_rgb(h):
    """#rgb or #rrggbb -> (r, g, b). Invalid input falls back to mid grey."""
    if not isinstance(h, str):
        # The documented fallback must cover EVERY invalid input. Persisted
        # custom-colour mappings can carry an int/list/dict (the settings codec
        # validates only the top-level type); calling .strip() on those raised
        # AttributeError inside theme generation, which apply_theme runs during
        # window construction -- so one corrupt value stopped the app starting.
        return (128, 128, 128)
    h = h.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(ch * 2 for ch in h)
    if len(h) != 6:
        return (128, 128, 128)
    try:
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return (128, 128, 128)


def _py_blend_hex(c1, c2, t):
    """Blend two hex colors: t=0 -> c1, t=1 -> c2.

    Shared by every widget that has to derive a theme-aware shade from the
    active theme's raw_colors (drop overlay, analog clock, markdown
    highlighter, header bar) — previously each kept its own private copy.
    """
    t = max(0.0, min(1.0, float(t)))
    r1, g1, b1 = _py_hex_to_rgb(c1)
    r2, g2, b2 = _py_hex_to_rgb(c2)
    return f"#{_py_clamp_byte(r1 + (r2 - r1) * t):02x}{_py_clamp_byte(g1 + (g2 - g1) * t):02x}{_py_clamp_byte(b1 + (b2 - b1) * t):02x}"


def _py_header_tint(raw):
    """Background of the header/toolbar bar for a theme's raw colours.

    Lives here because two places need the identical value: theme_mixin
    paints the bar with it, and the mini clock fills its own rectangle with
    it. When only theme_mixin knew the formula, the clock kept whatever was
    behind it when it was built and showed the Default theme's tint on every
    other theme - a visible square that never followed the theme.
    """
    return _py_blend_hex(raw.get("bg_main", "#1a1a1a"),
                     raw.get("accent", "#bfa65e"), 0.16)


def _py_hex_to_rgba(h, alpha):
    """Hex color -> 'rgba(r, g, b, a)' for QSS. alpha is 0.0-1.0."""
    r, g, b = _py_hex_to_rgb(h)
    return f"rgba({r}, {g}, {b}, {max(0.0, min(1.0, float(alpha))):.2f})"


def _py_scrollbar_qss(raw_colors):
    """Thin, ghost-until-hovered scrollbars tinted from the active theme.

    Native scrollbars dominate the window visually; this keeps them 7px,
    trackless and near-invisible at rest, fading up on hover.
    """
    accent = raw_colors.get("accent", "#bfa65e")
    return f"""
QScrollBar:vertical {{ background: transparent; width: 7px; margin: 0px; }}
QScrollBar:horizontal {{ background: transparent; height: 7px; margin: 0px; }}
QScrollBar::handle:vertical, QScrollBar::handle:horizontal {{
    background: {_py_hex_to_rgba(accent, 0.28)}; border: none; border-radius: 0px; min-height: 24px; min-width: 24px;
}}
QScrollBar::handle:vertical:hover, QScrollBar::handle:horizontal:hover {{ background: {_py_hex_to_rgba(accent, 0.85)}; }}
QScrollBar::handle:vertical:pressed, QScrollBar::handle:horizontal:pressed {{ background: {accent}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ height: 0px; width: 0px; border: none; background: none; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
"""


def _py_header_view_qss(raw_colors):
    """Table/list headers and grid lines, tinted from the active theme.

    Nothing in any theme sheet mentioned `QHeaderView` or `gridline-color`
    (measured: zero hits across themes.py), so Qt painted both with its own
    near-white default — a bright bar across the top of every dark dialog and
    pale grid between the cells. Reported on Sound Settings, on the Timers
    alarm list, and on the calendar popup's weekday strip; that last one is
    the giveaway that these are all one widget class rather than three
    dialogs each needing their own patch.
    """
    bg = raw_colors.get("bg_main", "#1a1a1a")
    view_bg = raw_colors.get("bg_text", "#2c2c2c")
    fg = raw_colors.get("text_main", "#c0c0c0")
    edge = raw_colors.get("border_light", "#4d4d4d")
    # Zebra rows must not be white. Qt's default AlternateBase is WHITE, so
    # a table with alternating row colors and no alternate-background-color
    # draws light rows under the light text — "white on near-white" (user
    # report, v0.8.29). Blend view_bg toward the theme's TEXT colour by a
    # little: dark themes get a subtly lighter dark row, and a pale theme
    # (Vintage Classic has a white bg_text) gets a subtly darker one — never
    # the unstyled white default either way.
    alt_bg = _py_blend_hex(view_bg, fg, 0.08)
    return f"""
QHeaderView {{ background-color: {bg}; border: none; }}
QHeaderView::section {{
    background-color: {bg}; color: {fg};
    border: none; border-right: 1px solid {edge}; border-bottom: 1px solid {edge};
    padding: 2px 4px;
}}
QHeaderView::section:last {{ border-right: none; }}
QHeaderView::section:hover {{ background-color: {view_bg}; }}
QTableView, QTableWidget, QTreeView, QTreeWidget, QListView, QListWidget {{
    background-color: {view_bg}; color: {fg};
    alternate-background-color: {alt_bg};
    gridline-color: {edge}; border: 1px solid {edge};
}}
QTableCornerButton::section {{ background-color: {bg}; border: none; }}
"""


def _py_control_surfaces_qss(raw_colors):
    """Sub-controls the theme sheets never mentioned (T-1461).

    Every sheet styles the *frame* of a checkbox, combo, spin box, etc., but
    none styled the parts the style engine draws itself: the radio indicator,
    the combo/spin arrow buttons, the menu tick column. On the native Windows
    style those parts were painted with the OS's own near-white chrome; under
    the pinned Fusion they would take Fusion's grey instead of the theme. One
    rule set per theme keeps every surface on the theme's own palette.

    Deliberately forces ``border-radius: 0`` on every surface it touches:
    UI.md's Golden Default is square-cornered (zero rounded corners is a hard
    invariant), and Qt's own radio indicator default is a circle, so leaving
    the radius unstated would ship a round dot under the theme.
    """
    bg = raw_colors.get("bg_main", "#1a1a1a")
    field = raw_colors.get("bg_text", "#2c2c2c")
    btn = raw_colors.get("btn_bg", "#3a3a3a")
    pressed = raw_colors.get("btn_pressed", "#4a4a4a")
    fg = raw_colors.get("text_main", "#c0c0c0")
    edge = raw_colors.get("border_dark", "#0a0a0a")
    light = raw_colors.get("border_light", "#4d4d4d")
    accent = raw_colors.get("accent", "#bfa65e")
    return f"""
QRadioButton::indicator {{
    width: 11px; height: 11px;
    background: {field}; border: 1px solid {edge};
    border-radius: 0px;
}}
QRadioButton::indicator:checked {{ background: {accent}; border: 1px solid {edge}; }}
QRadioButton::indicator:disabled {{ background: {bg}; border: 1px solid {light}; }}
QComboBox::drop-down {{
    background: {btn}; border: none; border-left: 1px solid {edge}; width: 16px;
}}
QComboBox::down-arrow {{
    width: 0; height: 0;
    border-left: 4px solid transparent; border-right: 4px solid transparent;
    border-top: 5px solid {fg};
}}
QComboBox::down-arrow:on {{ border-top-color: {accent}; }}
QSpinBox::up-button, QDoubleSpinBox::up-button,
QDateTimeEdit::up-button, QTimeEdit::up-button, QDateEdit::up-button {{
    background: {btn}; border: none; border-left: 1px solid {edge};
    border-bottom: 1px solid {edge}; width: 15px;
}}
QSpinBox::down-button, QDoubleSpinBox::down-button,
QDateTimeEdit::down-button, QTimeEdit::down-button, QDateEdit::down-button {{
    background: {btn}; border: none; border-left: 1px solid {edge}; width: 15px;
}}
QSpinBox::up-button:hover, QSpinBox::down-button:hover,
QDoubleSpinBox::up-button:hover, QDoubleSpinBox::down-button:hover {{
    background: {pressed};
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow,
QDateTimeEdit::up-arrow, QTimeEdit::up-arrow, QDateEdit::up-arrow {{
    width: 0; height: 0;
    border-left: 4px solid transparent; border-right: 4px solid transparent;
    border-bottom: 5px solid {fg};
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow,
QDateTimeEdit::down-arrow, QTimeEdit::down-arrow, QDateEdit::down-arrow {{
    width: 0; height: 0;
    border-left: 4px solid transparent; border-right: 4px solid transparent;
    border-top: 5px solid {fg};
}}
QMenu::indicator {{ width: 12px; height: 12px; }}
QMenu::indicator:checked {{ background: {accent}; border: 1px solid {edge}; }}
QGroupBox::indicator {{ width: 11px; height: 11px; }}
QGroupBox::indicator:checked {{ background: {accent}; border: 1px solid {edge}; }}
"""


CUSTOM_COLOR_DEFAULTS = {
    "bg_main": "#1a1a1a",
    "bg_text": "#2c2c2c",
    "text_main": "#c0c0c0",
    "border_light": "#4d4d4d",
    "border_dark": "#0a0a0a",
    "btn_bg": "#3a3a3a",
    "btn_text": "#d0d0d0",
    "btn_pressed": "#4a4a4a",
    "accent": "#bfa65e",
    "notif_bg": "#1a1a1a",
    "notif_header": "#3a3a3a",
    "notif_header_text": "#bfa65e",
    "notif_title": "#bfa65e",
    "notif_text": "#c0c0c0",
    "notif_info": "#868686",
    "notif_accent": "#bfa65e",
    "notif_border": "#4d4d4d",
    "notif_border_dark": "#0a0a0a",
    "notif_btn_bg": "#3a3a3a",
    "notif_btn_text": "#bfa65e",
    "notif_btn_pressed": "#434343",
}

#: The global QSS font size the themes shipped with. It is a FLOOR/default,
#: not a constant: ``font_px`` lets the one persisted font-size setting drive
#: every widget, which a literal in the global ``QWidget`` rule blocked.
DEFAULT_STYLESHEET_FONT_PX = 11


def _safe_font_px(value, default: int = DEFAULT_STYLESHEET_FONT_PX) -> int:
    """A usable QSS pixel size, clamped to what the font control offers."""
    try:
        size = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    return max(8, min(48, size))


def _py_generate_custom_theme(c, font_px=DEFAULT_STYLESHEET_FONT_PX):
    # copy first: this used to c.setdefault() straight into the caller's dict,
    # silently mutating shared config references
    c = dict(c or {})
    font_px = _safe_font_px(font_px)
    
    # 1. Base tokens defaults (only those that notification tokens might derive from)
    for k in ["bg_main", "bg_text", "text_main", "border_light", "border_dark", "btn_bg", "btn_text", "btn_pressed", "accent"]:
        c.setdefault(k, CUSTOM_COLOR_DEFAULTS[k])

    # 2. Derive missing notification tokens from base tokens
    derived = {
        "notif_bg": c["bg_main"],
        "notif_header": c["btn_bg"],
        "notif_header_text": c["accent"],
        "notif_title": c["accent"],
        "notif_text": c["text_main"],
        "notif_info": _py_blend_hex(c["text_main"], c["border_light"], 0.5),
        "notif_accent": c["accent"],
        "notif_border": c["border_light"],
        "notif_border_dark": c["border_dark"],
        "notif_btn_bg": c["btn_bg"],
        "notif_btn_text": c["accent"],
        "notif_btn_pressed": _py_blend_hex(c["btn_bg"], c["border_light"], 0.5),
    }

    # Backward heal missing 6 new tokens if the old 6 were present
    if "notif_header_text" not in c and "notif_accent" in c:
        c["notif_header_text"] = c["notif_accent"]
    if "notif_info" not in c and "notif_text" in c and "notif_border" in c:
        c["notif_info"] = _py_blend_hex(c["notif_text"], c["notif_border"], 0.5)
    if "notif_border_dark" not in c and "border_dark" in c:
        c["notif_border_dark"] = c["border_dark"]
    if "notif_btn_bg" not in c and "notif_header" in c:
        c["notif_btn_bg"] = c["notif_header"]
    if "notif_btn_text" not in c and "notif_accent" in c:
        c["notif_btn_text"] = c["notif_accent"]
    if "notif_btn_pressed" not in c and "notif_header" in c and "notif_border" in c:
        c["notif_btn_pressed"] = _py_blend_hex(c["notif_header"], c["notif_border"], 0.5)

    for k, v in derived.items():
        c.setdefault(k, v)
        
    # 3. Any remaining from defaults
    for k, v in CUSTOM_COLOR_DEFAULTS.items():
        c.setdefault(k, v)

    # 4. A present-but-invalid value must never leave this boundary. Paint
    #    consumers call QColor(raw_value) unguarded, and Qt raises TypeError
    #    for anything that is not a str -- inside a paintEvent slot, which
    #    PyQt treats as fatal. Replace non-strings with the key's default
    #    (grey for unknown extra keys) so every consumer receives text.
    for key, value in list(c.items()):
        if not isinstance(value, str):
            c[key] = CUSTOM_COLOR_DEFAULTS.get(key, "#808080")

    # T-1626: the font size lives on the CHROME, never on the base QWidget
    # rule. A base-rule pixel size also landed on QTextEdit/QPlainTextEdit and
    # Qt prefers it over the widget's own QFont, so the editor stopped
    # reporting the user's chosen point size (measured: pointSize() == -1).
    # Naming the surfaces that never set a font gives the same app-wide
    # scaling without touching any text surface.
    # T-1639: these notes live OUTSIDE the QSS string. Written with `#` inside
    # it, Qt's stylesheet parser stopped reading at that line and silently
    # dropped every rule after it (table backgrounds, scrollbars, control
    # surfaces) -- measured as 300 near-white pixels on a themed QTableView.
    return {
        "stylesheet": f"""
QWidget {{ background-color: {c['bg_main']}; color: {c['text_main']}; }}
QLabel, QPushButton, QCheckBox, QRadioButton, QGroupBox, QTabBar::tab,
QMenu, QMenuBar, QStatusBar, QToolTip, QComboBox, QLineEdit, QTreeView,
QTableView, QHeaderView, QListWidget, QListView, QSpinBox, QDoubleSpinBox
{{ font-size: {font_px}px; }}
QMainWindow {{ background-color: {c['bg_main']}; border: 1px solid {c['border_dark']}; }}
QTextEdit {{ background-color: {c['bg_text']}; color: {c['text_main']}; border: 1px solid {c['border_dark']}; padding: 2px; }}
QPushButton {{ background-color: {c['btn_bg']}; color: {c['btn_text']}; border: 1px solid {c['border_dark']}; padding: 2px 4px; }}
QPushButton:pressed, QPushButton:checked {{ background-color: {c['btn_pressed']}; border: 1px inset {c['border_dark']}; color: {c['accent']}; padding: 4px 2px 0px 6px; }}
QTabBar::tab {{ background: {c['btn_bg']}; border: 1px solid {c['border_dark']}; padding: 3px 8px; color: {c['text_main']}; }}
QTabBar::tab:selected {{ background: {c['bg_main']}; border: 1px solid {c['accent']}; font-weight: bold; color: {c['accent']}; padding: 4px 7px 2px 9px; }}
QTabBar::scroller {{ width: 36px; }}
QTabWidget::pane {{ border: 1px solid {c['border_dark']}; }}
QMenu {{ background-color: {c['btn_bg']}; border: 1px solid {c['border_dark']}; }}
QMenu::item:selected {{ background-color: {c['accent']}; color: {c['bg_main']}; }}
QSpinBox, QDoubleSpinBox, QDateTimeEdit, QComboBox, QLineEdit {{ background-color: {c['bg_text']}; color: {c['text_main']}; border: 1px solid {c['border_dark']}; padding: 1px; }}
QCheckBox {{ color: {c['text_main']}; spacing: 4px; padding: 0px; margin: 0px; }}
QCheckBox::indicator {{ width: 10px; height: 10px; background: {c['bg_main']}; border: 1px solid {c['border_dark']}; }}
QCheckBox::indicator:checked {{ background: {c['accent']}; border: 1px solid {c['border_dark']}; }}
QGroupBox {{ border: 1px solid {c['border_dark']}; margin-top: 1ex; padding-top: 10px; }}
QGroupBox::title {{ subcontrol-origin: margin; subcontrol-position: top left; padding: 0 3px; color: {c['text_main']}; }}
QToolTip {{ color: {c['text_main']}; background-color: {c['bg_main']}; border: 1px solid {c['border_dark']}; padding: 2px; }}
QSplitter::handle {{ background-color: {c['border_dark']}; }}
#SearchFrame {{ background-color: {c['bg_text']}; border: 1px solid {c['border_dark']}; border-radius: 0px; padding: 0px; }}
QDockWidget {{ margin: 0px; padding: 0px; border: 0px; }}
QDockWidget::title {{ padding: 1px; border: 1px solid {c['border_dark']}; background-color: {c['bg_main']}; margin: 0px; }}
""",
        "preset_colors": [c['bg_main']] * 10,
        "active_temp_color": c['btn_bg'],
        "inactive_temp_color": c['bg_main'],
        "tray_color": c['accent'],
        "btn_new": f"background-color: {c['btn_bg']}; color: {c['text_main']}; font-weight: bold; font-size: {font_px}px; padding: 4px; border: 1px solid {c['border_dark']};",
        "btn_save": f"background-color: {c['btn_bg']}; color: {c['text_main']}; font-weight: bold; font-size: {font_px}px; padding: 4px; border: 1px solid {c['border_dark']};",
        "lbl_help": f"font-size: 12px; color: {c['text_main']};",
        "lbl_title": f"font-weight: bold; color: {c['text_main']};",
        "mini_settings": f"QFrame {{ background-color: {c['bg_main']}; border: 1px solid {c['border_dark']}; padding: 0px; }}",
        "raw_colors": c
    }

THEMES = {
    # You can easily add your own themes! Just uncomment the block below and adjust colors:
    # "My Awesome Theme": _py_generate_custom_theme({
    #     "bg_main": "#1a1a1a", "bg_text": "#2c2c2c", "text_main": "#c0c0c0",
    #     "border_light": "#4d4d4d", "border_dark": "#0a0a0a",
    #     "btn_bg": "#2b2b2b", "btn_pressed": "#141414", "btn_text": "#c0c0c0",
    #     "accent": "#ff00aa"
    # }),
    # -- Wintage palettes ported from the ProBlipAndroid reference ------
    # Source: ProBlipAndroid app/src/main/java/com/vacster/problip/ui/theme/
    # Palettes.kt (exact ARGB values, not guessed).  Wintage token mapping:
    # Bg->bg_main, Compare->bg_text + btn_pressed (the sunken field and the
    # pressed state, exactly how ProblipScreen.kt uses it), Surface->btn_bg,
    # Bevel->border_light, BDark->border_dark, TextMain->text_main,
    # TextDim->btn_text, Gold->accent.  No existing palette is modified.
    'Dark Golden (Win95)': _py_generate_custom_theme({
        "bg_main": "#342012", "bg_text": "#24170C", "text_main": "#E2CA95",
        "border_light": "#826941", "border_dark": "#1C1208",
        "btn_bg": "#4A341B", "btn_pressed": "#24170C", "btn_text": "#C5AB6E",
        "accent": "#D3B57A"
    }),
    'Claude Code': _py_generate_custom_theme({
        "bg_main": "#29241D", "bg_text": "#1C1914", "text_main": "#E0B997",
        "border_light": "#75644F", "border_dark": "#15130F",
        "btn_bg": "#3B362A", "btn_pressed": "#1C1914", "btn_text": "#C39870",
        "accent": "#D1A27C"
    }),
    'Antigravity': _py_generate_custom_theme({
        "bg_main": "#1B1F2C", "bg_text": "#12151E", "text_main": "#95DEE2",
        "border_light": "#4B6678", "border_dark": "#0D0F17",
        "btn_bg": "#272B3E", "btn_pressed": "#12151E", "btn_text": "#6EBFC5",
        "accent": "#7AD0D3"
    }),
    'K-Lite (MPC-HC)': _py_generate_custom_theme({
        "bg_main": "#212325", "bg_text": "#171819", "text_main": "#B8BABF",
        "border_light": "#5E6165", "border_dark": "#111213",
        "btn_bg": "#303235", "btn_pressed": "#171819", "btn_text": "#95989E",
        "accent": "#A2A5AB"
    }),
    'FreeBuff': _py_generate_custom_theme({
        "bg_main": "#1B232B", "bg_text": "#13181D", "text_main": "#A0E295",
        "border_light": "#506B5F", "border_dark": "#0E1116",
        "btn_bg": "#28303D", "btn_pressed": "#13181D", "btn_text": "#7AC56E",
        "accent": "#89D37A"
    }),
    'CodeNomad': _py_generate_custom_theme({
        "bg_main": "#1C242A", "bg_text": "#13181D", "text_main": "#B099DE",
        "border_light": "#575776", "border_dark": "#0E1216",
        "btn_bg": "#29313C", "btn_pressed": "#13181D", "btn_text": "#9C84C8",
        "accent": "#9D86D1"
    }),
    "Default": _py_generate_custom_theme({
        "bg_main": "#1a1a1a", "bg_text": "#2c2c2c", "text_main": "#c0c0c0",
        "border_light": "#4d4d4d", "border_dark": "#0a0a0a",
        "btn_bg": "#2b2b2b", "btn_pressed": "#141414", "btn_text": "#c0c0c0",
        "accent": "#5a7a96"
    }),
    "Golden Vintage": {
        "stylesheet": """
QWidget { background-color: #1a1a1a; color: #c4ba9f; }
QMainWindow { background-color: #1a1a1a; border: 1px solid #4a4a4a; }
QTextEdit { background-color: #0f0f0f; color: #dcd3b6; border: 1px inset #050505; padding: 2px; }
QPushButton { background-color: #2b2b2b; color: #bfa65e; border: 1px outset #4a4a4a; padding: 2px 4px; }
QPushButton:pressed, QPushButton:checked { background-color: #1c1c1c; border: 1px inset #050505; color: #d6be76; }
QTabBar::tab { background: #2b2b2b; border: 1px outset #4a4a4a; padding: 3px 8px; color: #7a7566; }
QTabBar::tab:selected { background: #1c1c1c; border: 1px inset #050505; font-weight: bold; color: #d6be76; }
QTabBar::scroller { width: 36px; }
QTabWidget::pane { border: 1px solid #050505; }
QMenu { background-color: #1c1c1c; border: 1px outset #4a4a4a; }
QMenu::item:selected { background-color: #bfa65e; color: #000000; }
QSpinBox, QDoubleSpinBox, QDateTimeEdit, QComboBox, QLineEdit { background-color: #0f0f0f; color: #c4ba9f; border: 1px inset #050505; padding: 2px; }
QCheckBox { color: #c4ba9f; }
QCheckBox::indicator { width: 12px; height: 12px; background: #0f0f0f; border: 1px inset #050505; }
QCheckBox::indicator:checked { background: #bfa65e; }
QGroupBox { border: 1px solid #050505; margin-top: 1ex; padding-top: 10px; }
QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top left; padding: 0 3px; color: #c4ba9f; }
QToolTip { color: #ffffff; background-color: #2b2b2b; border: 1px solid #bfa65e; padding: 2px; }
QSplitter::handle { background-color: #2b2b2b; }
#SearchFrame { background-color: #1c1c1c; border: 1px solid #4a4a4a; border-radius: 2px; }
QDockWidget { margin: 0px; padding: 0px; border: 0px; }
QDockWidget::title { padding: 2px; border: 1px outset #4a4a4a; background-color: #2b2b2b; margin: 0px; }
""",
        "preset_colors": ["#1e1e1e","#24221c","#1c2420","#241f1c","#1c1c24", "#22241c","#1c2224","#241c22","#24241c","#1a1a1a"],
        "active_temp_color": "#3a3a2a",
        "inactive_temp_color": "#1c1c1c",
        "tray_color": "#8b4513",
        "btn_new": "background-color: #4a3b1f; color: #ffeb99; font-weight: bold; padding: 4px; border: 1px outset #5a4b2f;",
        "btn_save": "background-color: #1b2c3b; color: #8acee6; font-weight: bold; padding: 4px; border: 1px outset #2c4257;",
        "lbl_help": "font-size: 12px; color: #8acee6;",
        "lbl_title": "font-weight: bold; color: #bfa65e;",
        "mini_settings": "QFrame { background-color: #2b2b2b; border: 1px solid #4a4a4a; padding: 2px; }",
        "raw_colors": {
            "bg_main": "#1a1a1a", "bg_text": "#0f0f0f", "text_main": "#c4ba9f",
            "border_light": "#4a4a4a", "border_dark": "#050505",
            "btn_bg": "#2b2b2b", "btn_pressed": "#1c1c1c", "btn_text": "#bfa65e",
            "accent": "#d6be76",
            "notif_bg": "#1a1a1a", "notif_header": "#2b2b2b",
            "notif_title": "#d6be76", "notif_text": "#c4ba9f",
            "notif_accent": "#d6be76", "notif_border": "#4a4a4a"
        }
    },
    "Golden Default": {
        "stylesheet": """
QWidget { background-color: #232018; color: #d4c89a; }
QMainWindow { background-color: #232018; border: 1px solid #5a5040; }
QTextEdit { background-color: #1a1810; color: #d4c89a; border: 1px inset #100e08; padding: 2px; }
QPushButton { background-color: #332e22; color: #f0d060; border: 1px outset #5a5040; padding: 2px 4px; }
QPushButton:pressed, QPushButton:checked { background-color: #232018; border: 1px inset #100e08; color: #f0d060; }
QTabBar::tab { background: #332e22; border: 1px outset #5a5040; padding: 3px 8px; color: #6e674e; }
QTabBar::tab:selected { background: #232018; border: 1px inset #100e08; font-weight: bold; color: #f0d060; }
QTabBar::scroller { width: 36px; }
QTabWidget::pane { border: 1px solid #100e08; }
QMenu { background-color: #232018; border: 1px outset #5a5040; }
QMenu::item:selected { background-color: #f0d060; color: #000000; }
QSpinBox, QDoubleSpinBox, QDateTimeEdit, QComboBox, QLineEdit { background-color: #1a1810; color: #d4c89a; border: 1px inset #100e08; padding: 2px; }
QCheckBox { color: #d4c89a; }
QCheckBox::indicator { width: 12px; height: 12px; background: #1a1810; border: 1px inset #100e08; }
QCheckBox::indicator:checked { background: #f0d060; }
QGroupBox { border: 1px solid #100e08; margin-top: 1ex; padding-top: 10px; }
QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top left; padding: 0 3px; color: #d4c89a; }
QToolTip { color: #d4c89a; background-color: #332e22; border: 1px solid #f0d060; padding: 2px; }
QSplitter::handle { background-color: #332e22; }
#SearchFrame { background-color: #232018; border: 1px solid #5a5040; border-radius: 0px; }
QDockWidget { margin: 0px; padding: 0px; border: 0px; }
QDockWidget::title { padding: 2px; border: 1px outset #5a5040; background-color: #332e22; margin: 0px; }
""",
        "preset_colors": ["#282310","#2a2818","#282520","#2a2318","#231828", "#28281a","#1a2828","#28182a","#28281a","#232018"],
        "active_temp_color": "#3d3820",
        "inactive_temp_color": "#232018",
        "tray_color": "#a05010",
        "btn_new": "background-color: #5a4520; color: #ffe599; font-weight: bold; padding: 4px; border: 1px outset #6a5530;",
        "btn_save": "background-color: #1e3040; color: #90d8f0; font-weight: bold; padding: 4px; border: 1px outset #2e4860;",
        "lbl_help": "font-size: 12px; color: #90d8f0;",
        "lbl_title": "font-weight: bold; color: #f0d060;",
        "mini_settings": "QFrame { background-color: #332e22; border: 1px solid #5a5040; padding: 2px; }",
        "raw_colors": {
            "bg_main": "#232018", "bg_text": "#1a1810", "text_main": "#d4c89a",
            "border_light": "#5a5040", "border_dark": "#100e08",
            "btn_bg": "#332e22", "btn_pressed": "#232018", "btn_text": "#f0d060",
            "accent": "#f0d060",
            "notif_bg": "#232018", "notif_header": "#332e22",
            "notif_title": "#f0d060", "notif_text": "#d4c89a",
            "notif_accent": "#f0d060", "notif_border": "#5a5040"
        }
    },
    "Vintage Dark": {
        "stylesheet": """
QWidget { background-color: #1b1b1b; color: #c0c0c0; }
QMainWindow { background-color: #1b1b1b; border: 2px solid #4d4d4d; }
QTextEdit { background-color: #181818; color: #c0c0c0; border: 2px solid; border-top-color: #0a0a0a; border-left-color: #0a0a0a; border-right-color: #4d4d4d; border-bottom-color: #4d4d4d; padding: 2px; }
QPushButton { background-color: #2b2b2b; color: #c0c0c0; border: 2px solid; border-top-color: #4d4d4d; border-left-color: #4d4d4d; border-right-color: #0a0a0a; border-bottom-color: #0a0a0a; padding: 2px 4px; }
QPushButton:pressed, QPushButton:checked { background-color: #141414; border: 2px solid; border-top-color: #0a0a0a; border-left-color: #0a0a0a; border-right-color: #4d4d4d; border-bottom-color: #4d4d4d; color: #5a7a96; padding: 4px 2px 0px 6px; }
QTabBar::tab { background: #2b2b2b; border: 2px solid; border-top-color: #4d4d4d; border-left-color: #4d4d4d; border-right-color: #0a0a0a; border-bottom-color: #0a0a0a; padding: 3px 8px; color: #969696; }
QTabBar::tab:selected { background: #1b1b1b; border: 2px solid; border-top-color: #0a0a0a; border-left-color: #0a0a0a; border-right-color: #4d4d4d; border-bottom-color: #4d4d4d; font-weight: bold; color: #5a7a96; padding: 4px 7px 2px 9px; }
QTabBar::scroller { width: 36px; }
QTabWidget::pane { border: 1px solid #0a0a0a; }
QMenu { background-color: #2b2b2b; border: 2px solid #4d4d4d; }
QMenu::item:selected { background-color: #5a7a96; color: #000000; }
QSpinBox, QDoubleSpinBox, QDateTimeEdit, QComboBox, QLineEdit { background-color: #181818; color: #c0c0c0; border: 2px solid; border-top-color: #0a0a0a; border-left-color: #0a0a0a; border-right-color: #4d4d4d; border-bottom-color: #4d4d4d; padding: 1px; }
QCheckBox { color: #c0c0c0; spacing: 4px; padding: 0px; margin: 0px; }
QCheckBox::indicator { width: 10px; height: 10px; background: #181818; border: 2px solid; border-top-color: #0a0a0a; border-left-color: #0a0a0a; border-right-color: #4d4d4d; border-bottom-color: #4d4d4d; }
QCheckBox::indicator:checked { background: #5a7a96; border: 2px solid; border-top-color: #0a0a0a; border-left-color: #0a0a0a; border-right-color: #4d4d4d; border-bottom-color: #4d4d4d; }
QGroupBox { border: 1px solid #0a0a0a; margin-top: 1ex; padding-top: 10px; }
QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top left; padding: 0 3px; color: #c0c0c0; }
QToolTip { color: #c0c0c0; background-color: #2b2b2b; border: 1px solid #4d4d4d; padding: 2px; }
QSplitter::handle { background-color: #1b1b1b; }
#SearchFrame { background-color: #141414; border: 2px solid; border-top-color: #4d4d4d; border-left-color: #4d4d4d; border-right-color: #0a0a0a; border-bottom-color: #0a0a0a; border-radius: 0px; padding: 0px; }
QDockWidget { margin: 0px; padding: 0px; border: 0px; }
QDockWidget::title { padding: 1px; border: 2px solid; border-top-color: #4d4d4d; border-left-color: #4d4d4d; border-right-color: #0a0a0a; border-bottom-color: #0a0a0a; background-color: #2b2b2b; margin: 0px; }
""",
        "preset_colors": ["#1b1b1b"] * 10,
        "active_temp_color": "#203a4f",
        "inactive_temp_color": "#1b1b1b",
        "tray_color": "#8b4513",
        "btn_new": "background-color: #2b2b2b; color: #5a7a96; font-weight: bold; font-size: 11px; padding: 4px; border: 2px solid; border-top-color: #4d4d4d; border-left-color: #4d4d4d; border-right-color: #0a0a0a; border-bottom-color: #0a0a0a;",
        "btn_save": "background-color: #1e1e1e; color: #c0c0c0; font-weight: bold; font-size: 11px; padding: 4px; border: 2px solid; border-top-color: #4d4d4d; border-left-color: #4d4d4d; border-right-color: #0a0a0a; border-bottom-color: #0a0a0a;",
        "lbl_help": "font-size: 12px; color: #5a7a96;",
        "lbl_title": "font-weight: bold; color: #c0c0c0;",
        "mini_settings": "QFrame { background-color: #141414; border: 2px solid; border-top-color: #0a0a0a; border-left-color: #0a0a0a; border-right-color: #4d4d4d; border-bottom-color: #4d4d4d; padding: 0px; }",
        "raw_colors": {
            "bg_main": "#1b1b1b", "bg_text": "#181818", "text_main": "#c0c0c0",
            "border_light": "#4d4d4d", "border_dark": "#0a0a0a",
            "btn_bg": "#2b2b2b", "btn_pressed": "#141414", "btn_text": "#c0c0c0",
            "accent": "#5a7a96",
            "notif_bg": "#1b1b1b", "notif_header": "#2b2b2b",
            "notif_title": "#5a7a96", "notif_text": "#c0c0c0",
            "notif_accent": "#5a7a96", "notif_border": "#4d4d4d"
        }
    },
    "Vintage Classic": {
        "stylesheet": """
QWidget { background-color: #c0c0c0; color: #000000; }
QMainWindow { background-color: #c0c0c0; border: 2px solid #808080; }
QTextEdit { background-color: #ffffff; color: #000000; border: 2px inset #808080; padding: 4px; }
QPushButton { background-color: #c0c0c0; color: #000000; border: 2px outset #ffffff; padding: 3px 6px; }
QPushButton:pressed, QPushButton:checked { background-color: #e6e6e6; border: 2px inset #808080; color: #5e7a7a; }
QTabBar::tab { background: #c0c0c0; border: 2px outset #ffffff; padding: 4px 10px; color: #202020; }
QTabBar::tab:selected { background: #e6e6e6; border: 2px inset #808080; font-weight: bold; color: #5e7a7a; }
QTabBar::scroller { width: 36px; }
QTabWidget::pane { border: 1px solid #808080; }
QMenu { background-color: #c0c0c0; border: 2px outset #ffffff; }
QMenu::item:selected { background-color: #5e7a7a; color: #ffffff; }
QSpinBox, QDoubleSpinBox, QDateTimeEdit, QComboBox, QLineEdit { background-color: #ffffff; color: #000000; border: 2px inset #808080; padding: 2px; }
QCheckBox { color: #000000; }
QCheckBox::indicator { width: 12px; height: 12px; background: #ffffff; border: 2px inset #808080; }
QCheckBox::indicator:checked { background: #5e7a7a; }
QGroupBox { border: 2px solid; border-top-color: #ffffff; border-left-color: #ffffff; border-right-color: #808080; border-bottom-color: #808080; margin-top: 1ex; padding-top: 10px; }
QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top left; padding: 0 3px; color: #000000; }
QToolTip { color: #000000; background-color: #ffffff; border: 1px solid #000000; padding: 4px; }
QSplitter::handle { background-color: #c0c0c0; }
#SearchFrame { background-color: #c0c0c0; border: 1px solid #808080; border-radius: 2px; }
QDockWidget { margin: 0px; padding: 0px; border: 0px; }
QDockWidget::title { padding: 2px; border: 2px outset #ffffff; background-color: #c0c0c0; margin: 0px; }
""",
        "preset_colors": ["#d4d0c8", "#c0c0c0", "#a0a0a0", "#c0c0c0"],
        "active_temp_color": "#5e7a7a",
        "inactive_temp_color": "#e6e6e6",
        "tray_color": "#8b4513",
        "btn_new": "background-color: #c0c0c0; color: #3a5e5e; font-weight: bold; font-size: 12px; padding: 6px; border: 2px outset #ffffff;",
        "btn_save": "background-color: #c0c0c0; color: #000000; font-weight: bold; font-size: 12px; padding: 6px; border: 2px outset #ffffff;",
        "lbl_help": "font-size: 14px; color: #505050;",
        "lbl_title": "font-weight: bold; color: #000000;",
        "mini_settings": "QFrame { background-color: #c0c0c0; border: 2px solid #ffffff; border-bottom-color: #808080; border-right-color: #808080; } QLabel { color: #000000; } QCheckBox { color: #000000; } QComboBox, QSpinBox, QDoubleSpinBox, QDateTimeEdit { background-color: #ffffff; color: #000000; border: 2px solid #808080; border-bottom-color: #ffffff; border-right-color: #ffffff; } QPushButton { background-color: #c0c0c0; color: #000000; border: 2px solid #ffffff; border-bottom-color: #808080; border-right-color: #808080; }",
        "raw_colors": {
            "bg_main": "#c0c0c0", "bg_text": "#ffffff", "text_main": "#000000",
            "border_light": "#ffffff", "border_dark": "#808080",
            "btn_bg": "#c0c0c0", "btn_pressed": "#e6e6e6", "btn_text": "#000000",
            "accent": "#5e7a7a",
            "notif_bg": "#c0c0c0", "notif_header": "#c0c0c0",
            "notif_title": "#5e7a7a", "notif_text": "#000000",
            "notif_accent": "#5e7a7a", "notif_border": "#ffffff"
        }
    },
    "Dark 2 (OLED)": {
        "stylesheet": """
QWidget { background-color: #000000; color: #a0a0a0; }
QMainWindow { background-color: #000000; border: 1px solid #1a1a1a; }
QTextEdit { background-color: #000000; color: #b0b0b0; border: 1px solid #1a1a1a; padding: 2px; }
QPushButton { background-color: #0a0a0a; color: #a0a0a0; border: 1px solid #1a1a1a; padding: 2px 4px; }
QPushButton:pressed, QPushButton:checked { background-color: #141414; border: 1px inset #050505; color: #ffffff; padding: 4px 2px 0px 6px; }
QTabBar::tab { background: #0a0a0a; border: 1px solid #1a1a1a; padding: 3px 8px; color: #666666; }
QTabBar::tab:selected { background: #000000; border: 1px solid #333333; font-weight: bold; color: #ffffff; padding: 4px 7px 2px 9px; }
QTabBar::scroller { width: 36px; }
QTabWidget::pane { border: 1px solid #1a1a1a; }
QMenu { background-color: #050505; border: 1px solid #1a1a1a; }
QMenu::item:selected { background-color: #1a1a1a; color: #ffffff; }
QSpinBox, QDoubleSpinBox, QDateTimeEdit, QComboBox, QLineEdit { background-color: #050505; color: #a0a0a0; border: 1px solid #1a1a1a; padding: 1px; }
QCheckBox { color: #a0a0a0; spacing: 4px; padding: 0px; margin: 0px; }
QCheckBox::indicator { width: 10px; height: 10px; background: #000000; border: 1px solid #1a1a1a; }
QCheckBox::indicator:checked { background: #1a1a1a; border: 1px solid #333333; }
QGroupBox { border: 1px solid #1a1a1a; margin-top: 1ex; padding-top: 10px; }
QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top left; padding: 0 3px; color: #a0a0a0; }
QToolTip { color: #a0a0a0; background-color: #000000; border: 1px solid #1a1a1a; padding: 2px; }
QSplitter::handle { background-color: #050505; }
#SearchFrame { background-color: #050505; border: 1px solid #1a1a1a; border-radius: 0px; padding: 0px; }
QDockWidget { margin: 0px; padding: 0px; border: 0px; }
QDockWidget::title { padding: 1px; border: 1px solid #1a1a1a; background-color: #050505; margin: 0px; }
""",
        "preset_colors": ["#000000"] * 10,
        "active_temp_color": "#1a1a1a",
        "inactive_temp_color": "#000000",
        "tray_color": "#333333",
        "btn_new": "background-color: #050505; color: #ffffff; font-weight: bold; font-size: 11px; padding: 4px; border: 1px solid #333333;",
        "btn_save": "background-color: #050505; color: #ffffff; font-weight: bold; font-size: 11px; padding: 4px; border: 1px solid #333333;",
        "lbl_help": "font-size: 12px; color: #666666;",
        "lbl_title": "font-weight: bold; color: #666666;",
        "mini_settings": "QFrame { background-color: #000000; border: 1px solid #1a1a1a; padding: 0px; }",
        "raw_colors": {
            "bg_main": "#000000", "bg_text": "#000000", "text_main": "#a0a0a0",
            "border_light": "#333333", "border_dark": "#1a1a1a",
            "btn_bg": "#0a0a0a", "btn_pressed": "#141414", "btn_text": "#a0a0a0",
            "accent": "#ffffff",
            "notif_bg": "#000000", "notif_header": "#0a0a0a",
            "notif_title": "#ffffff", "notif_text": "#a0a0a0",
            "notif_accent": "#ffffff", "notif_border": "#333333"
        }
    },
    # Popular community palettes. Built through generate_custom_theme() so
    # they carry the same 15-key raw_colors schema every theme-aware widget
    # reads — no extra wiring needed for any of them.
    "Dracula": _py_generate_custom_theme({
        "bg_main": "#282a36", "bg_text": "#21222c", "text_main": "#f8f8f2",
        "border_light": "#6272a4", "border_dark": "#191a21",
        "btn_bg": "#44475a", "btn_pressed": "#565a72", "btn_text": "#f8f8f2",
        "accent": "#bd93f9",
    }),
    "Nord": _py_generate_custom_theme({
        "bg_main": "#2e3440", "bg_text": "#272c36", "text_main": "#d8dee9",
        "border_light": "#4c566a", "border_dark": "#232831",
        "btn_bg": "#3b4252", "btn_pressed": "#4c566a", "btn_text": "#eceff4",
        "accent": "#88c0d0",
    }),
    "Solarized Dark": _py_generate_custom_theme({
        "bg_main": "#002b36", "bg_text": "#073642", "text_main": "#93a1a1",
        "border_light": "#586e75", "border_dark": "#001f27",
        "btn_bg": "#073642", "btn_pressed": "#0a4655", "btn_text": "#eee8d5",
        "accent": "#268bd2",
    }),
}


# --- public API -----------------------------------------------------------
# Each wrapper dispatches to the Rust port under the selected backend mode
# and falls back to the ``_py_`` canon above. ``THEMES`` is built at import
# time through ``_py_generate_custom_theme`` so the static table never
# depends on the optional extension.

def clamp_byte(v):
    reason = _float_reason(v, "clamp_byte_value")
    return native_backend.dispatch(
        "themes.clamp_byte",
        lambda: _py_clamp_byte(v),
        lambda native: native.themes_clamp_byte(
            float(v) if _finite_number(v) else v),
        unsupported_reason=reason)


def hex_to_rgb(h):
    reason = _themes_native_reason(h) if isinstance(h, str) else None
    return native_backend.dispatch(
        "themes.hex_to_rgb",
        lambda: _py_hex_to_rgb(h),
        lambda native: native.themes_hex_to_rgb(h if isinstance(h, str) else None),
        unsupported_reason=reason)


def blend_hex(c1, c2, t):
    reason = None
    if isinstance(c1, str):
        reason = _themes_native_reason(c1)
    if reason is None and isinstance(c2, str):
        reason = _themes_native_reason(c2)
    if reason is None:
        reason = _float_reason(t, "blend_hex_t")
    # Adoption Policy 2.0 (T-1598): measured 0.841x — one lerped hex
    # triple cannot pay a crossing. Python-intentional.
    return native_backend.dispatch_to_python(
        "themes.blend_hex",
        lambda: _py_blend_hex(c1, c2, t),
        "adoption.python_intentional:blend_hex_0.841x")


def header_tint(raw):
    reason = None if _palette_ok(raw) else "themes.header_tint_raw"
    return native_backend.dispatch(
        "themes.header_tint",
        lambda: _py_header_tint(raw),
        lambda native: native.themes_header_tint(_palette_rows(raw)),
        unsupported_reason=reason)


def hex_to_rgba(h, alpha):
    reason = _themes_native_reason(h) if isinstance(h, str) else None
    if reason is None:
        reason = _float_reason(alpha, "hex_to_rgba_alpha")
    return native_backend.dispatch(
        "themes.hex_to_rgba",
        lambda: _py_hex_to_rgba(h, alpha),
        lambda native: native.themes_hex_to_rgba(
            h if isinstance(h, str) else None, float(alpha)),
        unsupported_reason=reason)


def settings_group_qss():
    """Static QSS for the settings-group cards and their caption headers.

    T-1639: these rules used to be applied with one QWidget.setStyleSheet()
    call per group and per header (63 calls, ~55 ms of the first-open cost,
    because every call re-polishes the widget subtree). They are theme
    independent, so they ride the single app-level stylesheet instead.
    """
    return (
        "\n#SettingsGroup { background: rgba(255,255,255,0.025);"
        " border: 1px solid rgba(255,255,255,0.08); border-radius: 0px; }\n"
        "QLabel#SettingsGroupHeader { font-weight: bold; font-size: 10px;"
        " color: #c9a84c; padding: 0 2px;"
        " border-bottom: 1px solid rgba(255,255,255,0.06); }\n"
    )


def scrollbar_qss(raw_colors):
    # Adoption Policy 2.0 (T-1598): measured 0.805x (themes_bench.json).
    # Palette-row extraction + crossing exceeds the f-string build.
    return native_backend.dispatch_to_python(
        "themes.scrollbar_qss",
        lambda: _py_scrollbar_qss(raw_colors),
        "adoption.python_intentional:scrollbar_qss_0.805x")


def header_view_qss(raw_colors):
    reason = None if _palette_ok(raw_colors) else "themes.header_view_raw"
    return native_backend.dispatch(
        "themes.header_view_qss",
        lambda: _py_header_view_qss(raw_colors),
        lambda native: native.themes_header_view_qss(_palette_rows(raw_colors)),
        unsupported_reason=reason)


def control_surfaces_qss(raw_colors):
    reason = None if _palette_ok(raw_colors) else "themes.control_surfaces_raw"
    return native_backend.dispatch(
        "themes.control_surfaces_qss",
        lambda: _py_control_surfaces_qss(raw_colors),
        lambda native: native.themes_control_surfaces_qss(_palette_rows(raw_colors)),
        unsupported_reason=reason)


def generate_custom_theme(c, font_px=DEFAULT_STYLESHEET_FONT_PX):
    font_px = _safe_font_px(font_px)
    reason = None
    if c is not None and not isinstance(c, dict):
        reason = "themes.generate_custom_theme_input"
    elif isinstance(c, dict) and not all(
            isinstance(k, str) and _encodable(k) for k in c):
        # Keys must be strings the binding can carry; VALUES may be
        # anything -- the canon's own healing replaces non-strings
        # before formatting, and _healed_items mirrors that here.
        reason = "themes.generate_custom_theme_keys"
    elif isinstance(c, dict) and not all(
            _encodable(v) for v in c.values() if isinstance(v, str)):
        reason = "themes.generate_custom_theme_lone_surrogate"
    healed = _healed_items(c) if reason is None else {}

    def _python_result():
        return _py_generate_custom_theme(healed, font_px=font_px)

    # Adoption Policy 2.0 (T-1598): measured 0.765x / 0.700x
    # (themes_bench.json) — healing mirrors + row extraction + flat-dict
    #977 rebuild dwarf the native stylesheet build. Python-intentional;
    # the earlier ``reason`` classification is preserved inside the
    # canon call itself (healed == {}), exactly as before.
    return native_backend.dispatch_to_python(
        "themes.generate_custom_theme",
        _python_result,
        "adoption.python_intentional:generate_custom_theme_0.765x")
