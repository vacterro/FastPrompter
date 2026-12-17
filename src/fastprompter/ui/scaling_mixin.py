"""Scaling mixin for FastPrompter — button sizing, UI scaling, and font adjustment.

Extracted from main.py Phase 1 of the modularization plan.
Provides ScalingMixin class for use as a mixin with FastPrompter QMainWindow.
"""

from PyQt6 import sip
from PyQt6.QtWidgets import QPushButton

from fastprompter.core.logging import logger
from fastprompter.ui.ui_scale import (
    SIDEBAR_FONT_DEFAULT,
    SIDEBAR_FONT_MAX,
    SIDEBAR_FONT_MIN,
    UI_BASE_FONT_PX,
    UI_SCALE_DEFAULT,
    UI_SCALE_STEP,
    clamp_ui_scale,
    legacy_px,
    rescale_layouts,
    rescale_widget_tree,
    scale_qss,
    set_current_ui_scale,
    ui_font_px,
    ui_font_pt,
    ui_px,
)

_is_deleted = sip.isdeleted


def _is_icon_label(text: str) -> bool:
    """True for a label that is glyphs, not words.

    A multi-letter ASCII label ("NEW", "Save", "Line") is a word and the
    theme's text padding is right for it. Everything else — 📁, ☰, ✕, -→•,
    and the single-letter format buttons B / I / U / S / H — is a mark that
    needs the button's whole box. A lone letter counts as a mark: those live
    in 24px squares where 6px of side padding leaves 8px for an 11px glyph.
    """
    if not text:
        return True
    letters = [ch for ch in text if ch.isascii() and ch.isalpha()]
    return len(letters) < 2

# Static button height / font scale data for apply_scaled_ui
_BTN_BASE_HEIGHTS = {
    "btn_clear": 24,
    "btn_clear_fmt": 24,
    "btn_files": 24,
    "btn_header": 24,
    "btn_pin_top": 20,
    "btn_line_nums": 20,
    "btn_add_line": 24,
    "btn_bullet_toggle": 24,
    "btn_save": 24,
    "btn_home": 24,
    "btn_end": 24,
    "btn_new": 24,
    "btn_add_tab": 24,
    "btn_del_tab": 24,
    "btn_settings_toggle": 24,
    "btn_page_up": 14,
    "btn_page_down": 14,
    "btn_silo_up": 14,
    "btn_silo_down": 14,
    "btn_add_snip": 18,
    "btn_del_snip": 18,
    "btn_hotkeys": 20,
    "btn_backup": 20,
    "btn_restore": 20,
    "btn_exit": 20,
    "btn_sidebar_toggle": 24,
    "btn_bold": 24,
    "btn_italic": 24,
    "btn_under": 24,
    "btn_strike": 24,
    "btn_find_prev": 24,
    "btn_find_next": 24,
    "btn_close_search": 24,
    "btn_replace": 24,
    "btn_replace_all": 24,
}

# Width-scaling button names for apply_scaled_ui (format toolbar)
_BTN_WIDTH_SCALE_NAMES = (
    "btn_bold",
    "btn_italic",
    "btn_under",
    "btn_strike",
    "btn_find_prev",
    "btn_find_next",
    "btn_close_search",
)


class ScalingMixin:
    """Mixin providing button scaling, UI scaling, and font adjustment.

    Type hints assume these attributes are provided by the FastPrompter
    QMainWindow instance at runtime:
        self._button_scale, self._ui_scale, self.data, self.font_spin
    """

    # Text must stay readable at EVERY scale (50-175%): fonts never go
    # below the canonical 8 px floor and heights never below what an 8 px
    # line + scaled borders need.
    MIN_FONT_PT = 8.0
    MIN_BTN_PX = 16
    MIN_LABEL_PX = 8
    # 12pt at 100% keeps all steps distinct above the 8pt floor.
    BASE_FONT_PT = 12.0
    #: Sidebar's minimum visible width at the 100% reference (scales linearly).
    SIDEBAR_MIN_BASE_PX = 184

    def _effective_scale(self):
        """The one unified, finite, stepped UI scale."""
        try:
            return clamp_ui_scale(self._ui_scale, UI_SCALE_DEFAULT)
        except Exception:
            return UI_SCALE_DEFAULT

    def _scale_button_font(self, widget, scale):
        """Scale a button's font with the canonical readable floor."""
        try:
            font = widget.font()
            try:
                font.setPixelSize(ui_font_px(scale))
            except AttributeError:
                font.setPointSizeF(max(self.MIN_FONT_PT,
                                       self.BASE_FONT_PT * scale))
            widget.setFont(font)
        except Exception:
            logger.debug("Failed to scale font on %s", widget)

    def scale_button_qss(self, qss):
        """Scale px lengths in a per-button stylesheet with the global scale."""
        return scale_qss(qss, self._effective_scale())

    def _apply_button_geometry(self, widget, base_w, base_h, scale):
        min_w = legacy_px(base_w, scale, minimum=self.MIN_BTN_PX)
        if base_h is None:
            if getattr(widget, "is_squishable", False):
                widget.setMaximumHeight(max(self.MIN_BTN_PX, min_w))
                widget.setMinimumHeight(1)
            else:
                widget.setFixedHeight(min_w)
        else:
            sz = legacy_px(base_h, scale, minimum=self.MIN_BTN_PX)
            widget.setFixedSize(min_w, sz)

    def apply_button_size(self, widget, base_w, base_h=None):
        """Set widget size based on the one canonical UI scale.

        Base sizes are authored on the historical 12 px reference; the
        canonical 16 px reference maps them through ``legacy_px`` so a 24 px
        button is 16 px at 50%, 32 px at 100% and 48 px at 150%.
        """
        scale = self._effective_scale()
        widget._base_size = (base_w, base_h)
        widget.setProperty("fp_icon_button", _is_icon_label(widget.text()))
        self._apply_button_geometry(widget, base_w, base_h, scale)
        self._scale_button_font(widget, scale)

    def refresh_button_scale(self):
        """Re-apply the current scale to all children with _base_size."""
        scale = self._effective_scale()
        for widget in self.findChildren(QPushButton):
            if (_is_deleted(widget) or not hasattr(widget, "_base_size")
                    or widget._base_size is None):
                continue
            base_w, base_h = widget._base_size
            try:
                self._apply_button_geometry(widget, base_w, base_h, scale)
                self._scale_button_font(widget, scale)
            except Exception:
                logger.debug("Failed to resize widget: %s", widget)

    def cycle_button_scale(self):
        """Legacy hook: advance the scale one 5% step (kept for callers)."""
        self.adjust_ui_scale(UI_SCALE_STEP)
        try:
            self.save_data_to_db(force=True)
        except Exception:
            pass

    def _sync_scale_controls(self, value):
        pct = int(round(value * 100))
        for attr in ("scale_spin", "btn_button_scale"):
            widget = getattr(self, attr, None)
            if widget is None:
                continue
            try:
                if _is_deleted(widget):
                    continue
            except (TypeError, RuntimeError):
                pass
            try:
                widget.blockSignals(True)
            except Exception:
                pass
            try:
                if hasattr(widget, "setValue"):
                    widget.setValue(pct)
                else:
                    widget.setText(f"UI Scale: {pct}%")
            except Exception:
                pass
            try:
                widget.blockSignals(False)
            except Exception:
                pass

    def _rescale_splitter_widths(self, old_scale, new_scale):
        """Resize sidebar panes from a scale-1 logical width (no drift)."""
        if abs(old_scale - new_scale) < 1e-9:
            return
        splitter = getattr(self, "splitter", None)
        if splitter is None or _is_deleted(splitter):
            return
        try:
            sizes = list(splitter.sizes())
            if not sizes:
                return
            logical = getattr(self, "_splitter_logical_sizes", None)
            if logical is None or len(logical) != len(sizes):
                logical = [s / old_scale for s in sizes]
            else:
                # Keep user drags: current sizes are authoritative for the
                # old scale if they differ from our last projection.
                projected = [int(round(v * old_scale)) for v in logical]
                if projected != sizes:
                    logical = [s / old_scale for s in sizes]
            self._splitter_logical_sizes = logical
            scaled = [max(1, int(round(v * new_scale))) if v > 0 else 0
                      for v in logical]
            total = sum(sizes)
            if all(v == 0 for v in scaled):
                return
            # Preserve the total window split: let the centre absorb rounding.
            diff = total - sum(scaled)
            centre_idx = splitter.indexOf(getattr(self, "center_panel", None))
            if 0 <= centre_idx < len(scaled) and scaled[centre_idx] + diff > 0:
                scaled[centre_idx] += diff
            for idx, panel_attr in enumerate(("left_panel", "center_panel",
                                              "files_dock")):
                pass
            splitter.setSizes(scaled)
        except Exception:
            logger.debug("splitter rescale failed", exc_info=True)

    def _set_unified_scale(self, value):
        """One canonical knob scales every UI surface live.

        The editor font is deliberately NOT touched here (it has its own
        independent Editor Font control, and T-1472/fs04 pins that contract).
        """
        old_scale = self._effective_scale()
        value = clamp_ui_scale(value, UI_SCALE_DEFAULT)
        self.data["ui_scale"] = f"{value:.2f}"
        self.data["button_scale"] = f"{value:.2f}"
        self._sync_scale_controls(value)
        self.mark_dirty("settings")
        set_current_ui_scale(value)

        # 1. One app-level QSS pass + palette; then theme button strings.
        try:
            styles = getattr(self, "refresh_ui_scale_styles", None)
            if callable(styles):
                styles()
        except Exception:
            logger.debug("_set_unified_scale: QSS refresh failed",
                         exc_info=True)
        # 2. Chrome font scaled; editor font left at its own preference.
        try:
            font = getattr(self, "apply_font", None)
            if callable(font):
                try:
                    font(repolish_stylesheets=False)
                except TypeError:
                    font()
        except Exception:
            logger.debug("_set_unified_scale: font refresh failed",
                         exc_info=True)
        # 3. Rescale recorded base geometry and layout metrics everywhere.
        try:
            from PyQt6.QtWidgets import QApplication
            from fastprompter.ui.ui_scale import rescale_top_level
            for top in QApplication.topLevelWidgets():
                if top is None or _is_deleted(top):
                    continue
                rescale_top_level(top, value)
        except Exception:
            logger.debug("_set_unified_scale: widget rescale failed",
                         exc_info=True)
        self.apply_scaled_ui()
        self.refresh_button_scale()
        try:
            self._rescale_splitter_widths(old_scale, value)
        except Exception:
            logger.debug("_set_unified_scale: splitter rescale failed")
        # 4. Sidebar/snippet rows carry their own scaled fonts; rebuild now.
        try:
            self.refresh_temp_presets()
        except Exception:
            logger.debug("_set_unified_scale: silo row refresh failed")
        try:
            self.refresh_snippets_panel()
        except Exception:
            logger.debug("_set_unified_scale: snippet row refresh failed")
        try:
            header_density = getattr(self, "_apply_header_density", None)
            if callable(header_density):
                self._header_dense = None
                header_density()
        except Exception:
            logger.debug("_set_unified_scale: header density failed")
        # 4b. Custom-painted header widgets repaint at the new geometry.
        for attr in ("limit_gauges", "analog_clock"):
            widget = getattr(self, attr, None)
            if widget is None or _is_deleted(widget):
                continue
            try:
                if attr == "limit_gauges":
                    widget._update_width()
                    widget.refresh_hover_card()
                else:
                    widget.setFixedWidth(widget.SIZE + 2 * widget.PAD)
                    widget.setMinimumHeight(widget.SIZE)
                widget.updateGeometry()
                widget.update()
            except Exception:
                logger.debug("_set_unified_scale: %s refresh failed", attr)
        # 5. Live settings strip, dialogs and window minimum.
        align = getattr(self, "_align_appearance_strip", None)
        if callable(align):
            try:
                align()
            except Exception:
                pass
        frame = getattr(self, "mini_settings_frame", None)
        fit = getattr(self, "_fit_settings_tabs", None)
        if (frame is not None and not _is_deleted(frame) and frame.isVisible()
                and callable(fit)):
            try:
                fit()
            except Exception:
                pass
        if not getattr(self, "is_locked", False):
            self.setMinimumSize(max(320, ui_px(480, value)),
                                max(240, ui_px(320, value)))

    def set_ui_scale_percent(self, pct):
        """Set the global UI scale from a 50..175 percentage value."""
        try:
            value = float(pct) / 100.0
        except (TypeError, ValueError):
            return
        self._set_unified_scale(value)

    def reset_ui_scale(self):
        """Ctrl+0: return the global UI scale to 100%."""
        self._set_unified_scale(UI_SCALE_DEFAULT)

    def adjust_ui_scale(self, delta):
        """Step the global UI scale by ``delta`` (0.05 per Ctrl+Plus/Minus)."""
        self._set_unified_scale(self._effective_scale() + delta)

    def change_sidebar_font_size(self, size):
        """Independent sidebar row font preference (8..24 logical pt)."""
        try:
            size = int(float(size))
        except (TypeError, ValueError):
            size = SIDEBAR_FONT_DEFAULT
        size = max(SIDEBAR_FONT_MIN, min(SIDEBAR_FONT_MAX, size))
        self.data["sidebar_font_size"] = size
        spin = getattr(self, "sidebar_font_spin", None)
        if spin is not None and not _is_deleted(spin):
            try:
                if spin.value() != size:
                    spin.blockSignals(True)
                    try:
                        spin.setValue(size)
                    finally:
                        spin.blockSignals(False)
            except Exception:
                pass
        set_current_ui_scale(self._ui_scale)
        try:
            self.refresh_temp_presets()
        except Exception:
            logger.debug("change_sidebar_font_size: silo refresh failed")
        try:
            self.refresh_snippets_panel()
        except Exception:
            logger.debug("change_sidebar_font_size: snippet refresh failed")
        self.mark_dirty("settings")

    def adjust_sidebar_font_size(self, step):
        try:
            current = int(float(self.data.get("sidebar_font_size",
                                               SIDEBAR_FONT_DEFAULT)))
        except (TypeError, ValueError):
            current = SIDEBAR_FONT_DEFAULT
        new = max(SIDEBAR_FONT_MIN, min(SIDEBAR_FONT_MAX, current + int(step)))
        if new != current:
            self.change_sidebar_font_size(new)

    def adjust_font_size(self, step):
        """Change the app-wide font size by ``step`` points (Ctrl+/-).

        T-1626: the persisted ``data["font_size"]`` is the authority. The
        settings spin box is only a VIEW of it: it can be missing before the
        panel is built, and reading it first made a zoom land on the spin
        box's own initial value (measured: 11 -> 12 instead of 11 -> 13).
        """
        try:
            base = int(float(self.data.get("font_size", 11)))
        except (TypeError, ValueError, AttributeError):
            base = 11
        low, high = 8, 48
        spin = getattr(self, "font_spin", None)
        if spin is not None and not _is_deleted(spin):
            try:
                low = max(low, int(spin.minimum()))
                high = max(low, int(spin.maximum()))
            except (RuntimeError, TypeError, ValueError):
                pass
        new_size = max(low, min(high, base + step))
        if new_size == base:
            return
        change = getattr(self, "change_font_size", None)
        if callable(change):
            change(new_size)
        else:
            self.data["font_size"] = new_size
            self.apply_font()

    def adjust_ui_scale(self, delta):
        """Fine-adjust the unified scale (Ctrl+plus / Ctrl+minus)."""
        try:
            current = self._ui_scale
        except Exception:
            current = 1.0
        self._set_unified_scale(current + delta)

    def apply_scaled_ui(self):
        """Apply UI scale to button heights, fonts, and widths."""
        try:
            scale = self._effective_scale()
        except Exception:
            scale = UI_SCALE_DEFAULT

        for name, base in _BTN_BASE_HEIGHTS.items():
            w = getattr(self, name, None)
            if w is None or _is_deleted(w):
                continue
            try:
                w.setFixedHeight(legacy_px(base, scale,
                                           minimum=self.MIN_BTN_PX))
            except Exception:
                logger.debug("apply_scaled_ui: failed to set height on %s", name)
            try:
                self._scale_button_font(w, scale)
            except Exception:
                logger.debug("apply_scaled_ui: failed to set font on %s", name)

        if hasattr(self, "btn_sidebar_toggle") and not _is_deleted(self.btn_sidebar_toggle):
            self.btn_sidebar_toggle.setFixedWidth(
                legacy_px(24, scale, minimum=self.MIN_BTN_PX))
        for btn_name in _BTN_WIDTH_SCALE_NAMES:
            w = getattr(self, btn_name, None)
            if w is not None and not _is_deleted(w):
                try:
                    w.setFixedWidth(legacy_px(24, scale,
                                              minimum=self.MIN_BTN_PX))
                except Exception:
                    logger.debug("apply_scaled_ui: failed to set width on %s", btn_name)
                try:
                    self._scale_button_font(w, scale)
                except Exception:
                    logger.debug("apply_scaled_ui: failed to set font on %s", btn_name)

        self.refresh_scaled_button_qss()
        self.enforce_button_fit()

    # How small a label may get before growing the box is the better trade.
    # Below this a glyph is mush, so the box gives way instead.
    FIT_MIN_FONT_PT = 7.0

    def button_content_rect(self, btn):
        """The box a button really has for its label, chrome subtracted.

        MUST come from the style, not from contentsRect(): a QWidget knows
        nothing about the padding and border its stylesheet asks for, so
        contentsRect() cheerfully reports the whole 20x20 while the style is
        handing the label a 4x10 slot. That gap is why every previous size
        check passed while the icons were visibly sliced.
        """
        from PyQt6.QtWidgets import QStyle, QStyleOptionButton
        opt = QStyleOptionButton()
        btn.initStyleOption(opt)
        return btn.style().subElementRect(
            QStyle.SubElement.SE_PushButtonContents, opt, btn)

    def _label_fits(self, btn):
        """Does this button's label fit the box the style gives it?"""
        from PyQt6.QtGui import QFontMetrics
        content = self.button_content_rect(btn)
        fm = QFontMetrics(btn.font())
        return (content.width() >= fm.horizontalAdvance(btn.text())
                and content.height() >= fm.height())

    def fit_button_label(self, btn):
        """Guarantee this button's label fits the box the style gives it.

        Two levers, in order of who should give way:

        1. The FONT, while the button has a fixed size. A header button is
           fixed on purpose (the toolbar packs to a budget) so growing it is
           not allowed — the label shrinks, down to FIT_MIN_FONT_PT.
        2. The BOX, for anything the layout is free to size. A settings
           button with a word on it should be as wide as the word.

        Returns True when it had to change something.
        """
        from PyQt6.QtGui import QFontMetrics
        if _is_deleted(btn) or not btn.text():
            return False
        text = btn.text()
        changed = False

        chrome_w = btn.width() - self.button_content_rect(btn).width()
        chrome_h = btn.height() - self.button_content_rect(btn).height()
        fixed_w = btn.minimumWidth() == btn.maximumWidth()
        fixed_h = btn.minimumHeight() == btn.maximumHeight()

        # Start from the size somebody else intended, not from whatever this
        # pass left last time. Without this the shrink is a ratchet: a button
        # squeezed once at 50% scale stays small forever, and the "fix" then
        # depends on the history of themes the window has been through rather
        # than on the theme it is wearing.
        base = btn.property("_fit_base_pt")
        applied = btn.property("_fit_applied_pt")
        current = btn.font().pointSizeF()
        if base is None or applied is None or abs(current - float(applied)) > 0.01:
            base = current                  # a real font change: new baseline
            btn.setProperty("_fit_base_pt", base)
        # `current == applied` is THIS pass's own previous result. Restoring
        # the pre-fit baseline here would undo the fit and then re-shrink it,
        # so every run reported the same buttons as "changed" forever.

        # How far the label may shrink before the box has to give instead.
        # A fixed button (a toolbar square) can go to the hard floor — it is
        # not allowed to grow at all. A free one only gives up 2pt: past that
        # the box growing is the better trade, since the alternative is a
        # settings panel full of tiny text.
        floor = self.FIT_MIN_FONT_PT
        if not (fixed_w or fixed_h):
            floor = max(floor, btn.font().pointSizeF() - 2.0)

        for _ in range(24):                       # 24 half-point steps floor-ward
            content = self.button_content_rect(btn)
            fm = QFontMetrics(btn.font())
            need_w, need_h = fm.horizontalAdvance(text), fm.height()
            if content.width() >= need_w and content.height() >= need_h:
                btn.setProperty("_fit_applied_pt", btn.font().pointSizeF())
                return changed
            size = btn.font().pointSizeF()
            if size <= floor:
                break
            font = btn.font()
            font.setPointSizeF(max(floor, size - 0.5))
            btn.setFont(font)
            changed = True

        # Still short, and the box is free: leave it to the layout. Raising
        # the minimum of a button inside the wrapping settings panel pushes
        # that panel into another row, which is the wasted-vertical-space
        # complaint T-605 was about — and a free button is one the user can
        # give room by widening the window. Only a FIXED box, which no layout
        # will ever grow, has to be enlarged here.
        if not (fixed_w or fixed_h):
            btn.setProperty("_fit_applied_pt", btn.font().pointSizeF())
            return changed

        # Never shrinks a button — only raises the minimum it needs, so a
        # layout that already gave it more keeps that.
        fm = QFontMetrics(btn.font())
        need_w, need_h = fm.horizontalAdvance(text), fm.height()
        content = self.button_content_rect(btn)
        if content.width() < need_w:
            want = need_w + max(0, chrome_w)
            if fixed_w:
                if (btn.minimumWidth() != want
                        or btn.maximumWidth() != want):
                    btn.setFixedWidth(want)
                    changed = True
            elif btn.minimumWidth() < want:
                btn.setMinimumWidth(want)
                changed = True
        if content.height() < need_h:
            want = need_h + max(0, chrome_h)
            if fixed_h:
                if (btn.minimumHeight() != want
                        or btn.maximumHeight() != want):
                    btn.setFixedHeight(want)
                    changed = True
            elif btn.minimumHeight() < want:
                btn.setMinimumHeight(want)
                changed = True
        btn.setProperty("_fit_applied_pt", btn.font().pointSizeF())
        return changed

    def enforce_button_fit(self):
        """Run fit_button_label over every button in the window.

        One pass, after the theme and the scale have settled. Deliberately
        not a per-button opt-in: the cropped-icon bug survived years of
        per-button fixes precisely because every new button, theme and scale
        combination was a fresh chance to get it wrong. Measuring every
        button after every change is the only version of this that stays
        fixed.
        """
        from PyQt6.QtWidgets import QApplication, QPushButton
        if not hasattr(self, "findChildren"):
            return 0            # the mixin used on its own, without a widget
        style = QApplication.style()
        fixed = 0
        for btn in self.findChildren(QPushButton):
            if _is_deleted(btn) or btn.isHidden() or not btn.text():
                continue

            # Tag by label HERE, not only in apply_button_size. Half the
            # buttons in the app are built by panels that never call it — the
            # snippet row's ▲ ▶ ▼ among them — and those kept the theme's
            # text padding, which on Vintage Classic left 10px of a 20px box
            # for an 11px mark. Tagging centrally is the difference between
            # "the buttons I remembered" and "every button".
            want_icon = _is_icon_label(btn.text())
            tag_changed = btn.property("fp_icon_button") != want_icon
            if tag_changed:
                btn.setProperty("fp_icon_button", want_icon)
            # Repolish whenever the tag CHANGED, and also whenever a tagged
            # button still does not fit: a property set before the theme's
            # stylesheet existed (apply_button_size runs during construction)
            # is not re-evaluated on its own, so the padding rule silently
            # never applied to it and the measurement below was of the old
            # chrome. Only offenders pay for the repolish.
            if style is not None and (tag_changed or
                                      (want_icon and not self._label_fits(btn))):
                style.unpolish(btn)
                style.polish(btn)
            # Only marks and fixed boxes are guaranteed. A word in a layout
            # that squeezes it gets elided by Qt — "+ Fon…" is legible and
            # the user can widen the window; forcing those wider instead
            # makes the settings panel wrap into extra rows, which is the
            # wasted-vertical-space complaint T-605 was about. A MARK cannot
            # elide into anything readable: half a folder is just a slice.
            if not (btn.property("fp_icon_button")
                    or btn.minimumWidth() == btn.maximumWidth()
                    or btn.minimumHeight() == btn.maximumHeight()):
                continue
            # is_squishable is a deliberate "this may be squeezed" mark on the
            # snippet-row arrows; they are meant to lose a pixel rather than
            # push the row taller, so the guarantee does not apply to them.
            if getattr(btn, "is_squishable", False):
                continue
            try:
                if self.fit_button_label(btn):
                    fixed += 1
            except Exception:
                logger.debug("fit pass failed on %s", btn.objectName(), exc_info=True)
        return fixed

    def refresh_scaled_button_qss(self):
        """Re-apply the themed button stylesheets at the current scale."""
        theme = getattr(self, "_theme_cache", None)
        if not theme:
            return
        scale = self._effective_scale()
        for name, key in (("btn_new", "btn_new"), ("btn_save", "btn_save")):
            btn = getattr(self, name, None)
            if btn is None or _is_deleted(btn) or key not in theme:
                continue
            try:
                btn.setStyleSheet(scale_qss(theme[key], scale))
            except Exception:
                logger.debug("failed to rescale the stylesheet on %s", name)
