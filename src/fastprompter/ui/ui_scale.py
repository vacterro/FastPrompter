"""One canonical UI scaling system for FastPrompter.

Everything visual that should follow the global UI scale reads its numbers
from here instead of inventing another factor:

* the persisted value is a multiplicative scale: 0.50..1.75 in 0.05 steps;
* 1.00 is the reference layout (15 px chrome text on a 96 dpi host);
* fonts are linear with one documented readability floor (8 px / 8 pt);
* QSS pixel dimensions scale with the same factor in one pass;
* widget geometry is always derived from a stored BASE value, so repeated
  transitions 50 -> 150 -> 100 -> 50 never ratchet or accumulate drift.

The module keeps no widget references and imports no Qt at import time, so
theme generation and non-GUI tests can import it cheaply.
"""

from __future__ import annotations

import math
import re

UI_SCALE_MIN = 0.50
UI_SCALE_MAX = 1.75
UI_SCALE_STEP = 0.05
UI_SCALE_DEFAULT = 1.00

#: Reference chrome text at 100%: 15 px.
UI_BASE_FONT_PX = 15
#: Documented readability floor at the 50% end of the range. Together with
#: the 15 px reference it makes 50% -> 8 px and 150% -> 23 px (2.875x linear).
UI_MIN_FONT_PX = 8
UI_MIN_FONT_PT = 8.0

#: Sidebar font preference is expressed on the same logical 8..24 scale as a
#: historical 10 pt row font. 10 is the reference size: 15 px at 100%.
_SIDEBAR_FONT_REF = 10.0
SIDEBAR_FONT_MIN = 8
SIDEBAR_FONT_MAX = 24
SIDEBAR_FONT_DEFAULT = 10

#: The theme's legacy button/row bases were authored for a 12 px base font.
#: Scaling them by 15/12 maps them onto the 15 px reference without editing
#: every table.
LEGACY_PX_TO_UI = UI_BASE_FONT_PX / 12.0

_current_scale = UI_SCALE_DEFAULT


def clamp_ui_scale(value, default: float = UI_SCALE_DEFAULT) -> float:
    """Finite, range-clamped scale snapped to 5% increments."""
    try:
        scale = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(scale):
        return float(default)
    steps = round((scale - UI_SCALE_MIN) / UI_SCALE_STEP)
    snapped = UI_SCALE_MIN + steps * UI_SCALE_STEP
    return round(max(UI_SCALE_MIN, min(UI_SCALE_MAX, snapped)), 2)


def ui_scale_from_data(data) -> float:
    if not isinstance(data, dict):
        return UI_SCALE_DEFAULT
    return clamp_ui_scale(data.get("ui_scale", UI_SCALE_DEFAULT))


def set_ui_scale_data(data: dict, value) -> float:
    scale = clamp_ui_scale(value)
    if isinstance(data, dict):
        data["ui_scale"] = f"{scale:.2f}"
        # Compatibility key for older code paths that still read button_scale.
        data["button_scale"] = f"{scale:.2f}"
    return scale


def current_ui_scale() -> float:
    return _current_scale


def set_current_ui_scale(value) -> float:
    global _current_scale
    _current_scale = clamp_ui_scale(value)
    return _current_scale


def ui_px(value, scale: float | None = None, minimum: int = 1) -> int:
    """Scale a logical pixel length for the active UI scale."""
    s = current_ui_scale() if scale is None else scale
    try:
        base = float(value)
    except (TypeError, ValueError):
        return int(minimum)
    scaled = int(round(base * float(s)))
    if base > 0:
        return max(int(minimum), scaled)
    if base < 0:
        return -max(int(minimum), abs(scaled))
    return 0


def legacy_px(value, scale: float | None = None, minimum: int = 1) -> int:
    """Scale a base authored for the historical 12 px reference font."""
    return ui_px(float(value) * LEGACY_PX_TO_UI, scale=scale, minimum=minimum)


def ui_font_px(scale: float | None = None) -> int:
    """Chrome font pixel size at ``scale`` with the readable floor.

    Half-step values round up (15 px at 150% -> 23, not Python's banker's 22).
    """
    s = current_ui_scale() if scale is None else scale
    return max(UI_MIN_FONT_PX, int(math.floor(UI_BASE_FONT_PX * float(s) + 0.5)))


def sidebar_font_px(preference=SIDEBAR_FONT_DEFAULT,
                    scale: float | None = None) -> int:
    """Effective sidebar row font pixel size.

    The visible sidebar font is the product of the user's independent base
    preference and the global scale; neither write path overwrites the other.
    """
    try:
        pref = float(preference)
    except (TypeError, ValueError):
        pref = float(SIDEBAR_FONT_DEFAULT)
    if not math.isfinite(pref):
        pref = float(SIDEBAR_FONT_DEFAULT)
    pref = max(float(SIDEBAR_FONT_MIN), min(float(SIDEBAR_FONT_MAX), pref))
    s = current_ui_scale() if scale is None else scale
    base_px = UI_BASE_FONT_PX * (pref / _SIDEBAR_FONT_REF)
    return max(UI_MIN_FONT_PX, int(math.floor(base_px * float(s) + 0.5)))


def ui_font_pt(reference_pt=12.0, scale: float | None = None,
               minimum: float = UI_MIN_FONT_PT) -> float:
    """Scale a legacy point-sized font with the same floor."""
    s = current_ui_scale() if scale is None else scale
    return max(float(minimum), round(float(reference_pt) * float(s), 2))


def _scale_px_value(value: str, scale: float, is_font: bool) -> str:
    def _one(match):
        sign, digits = match.group(1), match.group(2)
        try:
            number = float(digits)
        except ValueError:
            return match.group(0)
        if number == 0:
            return match.group(0)
        if is_font:
            new = max(UI_MIN_FONT_PX, int(math.floor(number * scale + 0.5)))
        else:
            new = max(1, int(math.floor(number * scale + 0.5)))
        return f"{sign}{new}px"

    return re.sub(r"(-?)(\d+(?:\.\d+)?)px", _one, value)


def _scale_declarations(body: str, scale: float) -> str:
    out = []
    for part in body.split(";"):
        if ":" not in part:
            out.append(part)
            continue
        prop, value = part.split(":", 1)
        key = prop.strip().lower()
        is_font = key in ("font-size", "font")
        out.append(f"{prop}:{_scale_px_value(value, scale, is_font)}")
    return ";".join(out)


_QSS_BLOCK_RE = re.compile(r"\{([^{}]*)\}")
_STYLE_ATTR_RE = re.compile(
    r"(style\s*=\s*)(['\"])(.*?)(\2)", re.IGNORECASE | re.DOTALL)


def scale_qss(qss: str, scale: float | None = None) -> str:
    """Scale every ``px`` declaration in a stylesheet by one factor.

    Selector text is untouched; only declaration blocks are rewritten.
    ``font-size`` uses the documented readability floor, every other length
    scales linearly (a non-zero border never disappears below 1 px).
    """
    if not isinstance(qss, str) or not qss:
        return qss
    s = current_ui_scale() if scale is None else clamp_ui_scale(scale)
    if abs(s - 1.0) < 1e-9:
        return qss
    if "{" not in qss:
        return _scale_declarations(qss, s)
    return _QSS_BLOCK_RE.sub(
        lambda m: "{" + _scale_declarations(m.group(1), s) + "}", qss)


def _style_attr_repl(match: re.Match) -> str:
    prefix, quote, body, close = (match.group(1), match.group(2),
                                  match.group(3), match.group(4))
    s = current_ui_scale()
    return f"{prefix}{quote}{_scale_declarations(body, s)}{close}"


def scale_html_px(html: str, scale: float | None = None) -> str:
    """Scale inline ``style='...'`` pixel declarations in tooltip HTML."""
    if not isinstance(html, str) or not html:
        return html
    s = current_ui_scale() if scale is None else clamp_ui_scale(scale)
    if abs(s - 1.0) < 1e-9:
        return html

    def repl(match):
        prefix, quote, body, close = (match.group(1), match.group(2),
                                      match.group(3), match.group(4))
        return f"{prefix}{quote}{_scale_declarations(body, s)}{close}"

    return _STYLE_ATTR_RE.sub(repl, html)


# ---------------------------------------------------------------------------
# Widget geometry helpers: store the base once, always derive from base.
# ---------------------------------------------------------------------------

def _alter(widget, name, base, minimum=None):
    setattr(widget, f"_fp_base_{name}", float(base))
    if minimum is not None:
        setattr(widget, f"_fp_min_{name}", int(minimum))


def _apply_widget(widget, scale: float) -> None:
    s = scale
    icon_w = getattr(widget, "_fp_base_icon_w", None)
    if icon_w is not None:
        from PyQt6.QtCore import QSize
        icon_h = getattr(widget, "_fp_base_icon_h", icon_w)
        widget.setIconSize(QSize(ui_px(icon_w, s), ui_px(icon_h, s)))
    base_w = getattr(widget, "_fp_base_fixed_w", None)
    if base_w is not None:
        floor = getattr(widget, "_fp_min_fixed_w", 1)
        widget.setFixedWidth(ui_px(base_w, s, minimum=floor))
    base_h = getattr(widget, "_fp_base_fixed_h", None)
    if base_h is not None:
        floor = getattr(widget, "_fp_min_fixed_h", 1)
        widget.setFixedHeight(ui_px(base_h, s, minimum=floor))
    base = getattr(widget, "_fp_base_min_w", None)
    if base is not None:
        floor = getattr(widget, "_fp_min_min_w", 1)
        widget.setMinimumWidth(ui_px(base, s, minimum=floor))
    base = getattr(widget, "_fp_base_max_w", None)
    if base is not None:
        floor = getattr(widget, "_fp_min_max_w", 1)
        widget.setMaximumWidth(ui_px(base, s, minimum=floor))
    base = getattr(widget, "_fp_base_min_h", None)
    if base is not None:
        floor = getattr(widget, "_fp_min_min_h", 1)
        widget.setMinimumHeight(ui_px(base, s, minimum=floor))
    base = getattr(widget, "_fp_base_max_h", None)
    if base is not None:
        floor = getattr(widget, "_fp_min_max_h", 1)
        widget.setMaximumHeight(ui_px(base, s, minimum=floor))


def apply_scaled_widget(widget, scale: float | None = None) -> None:
    _apply_widget(widget, current_ui_scale() if scale is None else scale)


def scaled_fixed_width(widget, base, *, minimum: int = 1,
                       scale: float | None = None):
    _alter(widget, "fixed_w", base, minimum)
    apply_scaled_widget(widget, scale)
    return widget


def scaled_fixed_height(widget, base, *, minimum: int = 1,
                        scale: float | None = None):
    _alter(widget, "fixed_h", base, minimum)
    apply_scaled_widget(widget, scale)
    return widget


def scaled_fixed_size(widget, base_w, base_h, *, min_w: int = 1,
                      min_h: int = 1, scale: float | None = None):
    _alter(widget, "fixed_w", base_w, min_w)
    _alter(widget, "fixed_h", base_h, min_h)
    apply_scaled_widget(widget, scale)
    return widget


def scaled_icon_size(widget, base_w, base_h, *, scale: float | None = None):
    widget._fp_base_icon_w = float(base_w)
    widget._fp_base_icon_h = float(base_h)
    apply_scaled_widget(widget, scale)
    return widget


def scaled_min_width(widget, base, *, minimum: int = 1,
                     scale: float | None = None):
    _alter(widget, "min_w", base, minimum)
    apply_scaled_widget(widget, scale)
    return widget


def scaled_max_width(widget, base, *, minimum: int = 1,
                     scale: float | None = None):
    _alter(widget, "max_w", base, minimum)
    apply_scaled_widget(widget, scale)
    return widget


def scaled_min_height(widget, base, *, minimum: int = 1,
                      scale: float | None = None):
    _alter(widget, "min_h", base, minimum)
    apply_scaled_widget(widget, scale)
    return widget


def scaled_max_height(widget, base, *, minimum: int = 1,
                      scale: float | None = None):
    _alter(widget, "max_h", base, minimum)
    apply_scaled_widget(widget, scale)
    return widget


def rescale_widget_tree(root, scale: float | None = None) -> int:
    """Re-apply every recorded base size in ``root``'s widget tree."""
    if root is None:
        return 0
    from PyQt6.QtWidgets import QWidget
    s = current_ui_scale() if scale is None else scale
    count = 0
    widgets = [root]
    if isinstance(root, QWidget):
        widgets.extend(root.findChildren(QWidget))
    for widget in widgets:
        if widget is None:
            continue
        has = any(hasattr(widget, f"_fp_base_{name}") for name in (
            "fixed_w", "fixed_h", "min_w", "max_w", "min_h", "max_h"))
        if not has:
            continue
        try:
            _apply_widget(widget, s)
            count += 1
        except Exception:
            pass
    return count


def scale_layout(layout, scale: float) -> None:
    """Re-apply a layout's recorded base margins/spacing (or record it now)."""
    if layout is None:
        return
    try:
        base_m = getattr(layout, "_fp_base_margins", None)
        if base_m is None:
            m = layout.contentsMargins()
            base_m = (m.left(), m.top(), m.right(), m.bottom())
            layout._fp_base_margins = base_m
        layout.setContentsMargins(*[ui_px(v, scale) for v in base_m])
        base_s = getattr(layout, "_fp_base_spacing", None)
        if base_s is None:
            try:
                base_s = layout.spacing()
            except Exception:
                base_s = 0
            layout._fp_base_spacing = base_s
        try:
            layout.setSpacing(ui_px(base_s, scale, minimum=0))
        except Exception:
            pass
    except Exception:
        pass


def rescale_layouts(root, scale: float | None = None) -> None:
    """Scale recorded layout margins/spacing in a window's layout tree."""
    if root is None:
        return
    from PyQt6.QtWidgets import QLayout, QWidget
    s = current_ui_scale() if scale is None else scale
    layouts = []
    if isinstance(root, QWidget):
        if root.layout() is not None:
            layouts.append(root.layout())
        layouts.extend(root.findChildren(QLayout))
    for layout in layouts:
        scale_layout(layout, s)


def rescale_top_level(widget, scale: float | None = None) -> None:
    """Scale a top-level window/dialog's layouts and recorded geometry live."""
    if widget is None:
        return
    s = current_ui_scale() if scale is None else scale
    try:
        min_w = getattr(widget, "_fp_base_min_size_w", None)
        min_h = getattr(widget, "_fp_base_min_size_h", None)
        if min_w is None or min_h is None:
            size = widget.minimumSize()
            maximum = widget.maximumSize()
            # A content-sized popup (hover card, tooltip panel) calls
            # setFixedSize() per show. Recording that transient width as a
            # minimum base would pin the NEXT, smaller show to the old wide
            # width. Only genuine resize minima are recorded.
            fixed_axis = (
                (size.width() > 0 and size.width() == maximum.width())
                or (size.height() > 0 and size.height() == maximum.height()))
            if ((size.width() > 0 or size.height() > 0) and not fixed_axis):
                widget._fp_base_min_size_w = size.width()
                widget._fp_base_min_size_h = size.height()
                min_w, min_h = size.width(), size.height()
        if min_w is not None and min_h is not None and (min_w or min_h):
            widget.setMinimumSize(
                max(1, ui_px(min_w, s)) if min_w else 0,
                max(1, ui_px(min_h, s)) if min_h else 0)
    except Exception:
        pass
    rescale_layouts(widget, s)
    rescale_widget_tree(widget, s)


class UiScaleShowFilter:
    """Qt event filter: scale dialogs opened at the active UI scale.

    Standard controls inherit the application font/QSS automatically; this
    hook applies the same canonical scale to explicit layout margins, fixed
    bases and minimum sizes of a dialog the moment it is shown.
    """

    def __init__(self):
        from PyQt6.QtCore import QObject
        outer = self

        class _Filter(QObject):
            def eventFilter(self, watched, event):
                return outer.eventFilter(watched, event)

        self._object = _Filter()
        self._installed_app = None

    def install(self):
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None and app is not self._installed_app:
            app.installEventFilter(self._object)
            self._installed_app = app

    def eventFilter(self, watched, event):
        from PyQt6.QtCore import QEvent
        try:
            if event.type() == QEvent.Type.Show and hasattr(watched, "isWindow"):
                if watched.isWindow():
                    rescale_top_level(watched, current_ui_scale())
        except Exception:
            pass
        return False


_UI_SCALE_FILTER = None


def install_ui_scale_filter():
    """Install the dialog show hook once per process/QApplication."""
    global _UI_SCALE_FILTER
    if _UI_SCALE_FILTER is None:
        _UI_SCALE_FILTER = UiScaleShowFilter()
    _UI_SCALE_FILTER.install()
    return _UI_SCALE_FILTER
