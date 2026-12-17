from fastprompter.core.translations import tr

"""Theme mixin for FastPrompter — theme switching, font management, and preview modes.

Extracted from main.py Phase 3 of the modularization plan.
Provides ThemeMixin class for use as a mixin with FastPrompter QMainWindow.
"""

import ast
import json
import os

from PyQt6 import sip
from PyQt6.QtCore import QTimer
from PyQt6.QtGui import QColor, QFont, QFontDatabase, QIcon, QPalette
from PyQt6.QtWidgets import QApplication, QFileDialog, QMessageBox, QPushButton, QWidget

from fastprompter.core.config import create_tray_icon, extract_bg
from fastprompter.core.logging import logger
from fastprompter.theme.themes import (
    THEMES,
    control_surfaces_qss,
    generate_custom_theme,
    header_view_qss,
    scrollbar_qss,
    settings_group_qss,
)
from fastprompter.ui.qt_lifetime import weak_qt_callback
from fastprompter.ui.ui_scale import (
    UI_BASE_FONT_PX,
    scale_qss,
    set_current_ui_scale,
    ui_font_px,
)
from fastprompter.utils.paths import get_resource_path

_is_deleted = sip.isdeleted


_BUILTIN_FONTS = (
    "Verdana",
    "Tahoma",
    "Consolas",
    "Calibri",
    "Times New Roman",
    "Arial",
    "Segoe UI",
    "Courier New",
)


def _apply_theme_palette(app, raw) -> None:
    """Paint native windows in the active theme's colours, never white.

    Windows fills a freshly mapped top-level window with the palette Window
    brush before Qt's first styled paint. With the default (white) palette
    every dialog open and the app's first frame flash a small white rectangle
    (the operator's "white flashbang"). Setting the application palette from
    the active theme removes the white pre-paint for the main window and all
    dialogs created afterwards.
    """
    if app is None or not isinstance(raw, dict):
        return

    def _color(key):
        value = raw.get(key)
        if not isinstance(value, str):
            return QColor()
        try:
            color = QColor(value)
        except (TypeError, ValueError):
            return QColor()
        return color if color.isValid() else QColor()

    bg = _color("bg_main")
    bg_text = _color("bg_text")
    text = _color("text_main")
    btn = _color("btn_bg")
    accent = _color("accent")
    palette = app.palette()
    if bg.isValid():
        palette.setColor(QPalette.ColorRole.Window, bg)
        palette.setColor(QPalette.ColorRole.ToolTipBase, bg)
    if bg_text.isValid():
        palette.setColor(QPalette.ColorRole.Base, bg_text)
    if btn.isValid():
        palette.setColor(QPalette.ColorRole.Button, btn)
        palette.setColor(QPalette.ColorRole.AlternateBase, btn)
    if text.isValid():
        palette.setColor(QPalette.ColorRole.WindowText, text)
        palette.setColor(QPalette.ColorRole.Text, text)
        palette.setColor(QPalette.ColorRole.ButtonText, text)
        palette.setColor(QPalette.ColorRole.ToolTipText, text)
    if accent.isValid():
        palette.setColor(QPalette.ColorRole.Highlight, accent)
        if bg.isValid():
            palette.setColor(QPalette.ColorRole.HighlightedText, bg)
    app.setPalette(palette)


class ThemeMixin:
    """Mixin providing theme switching, font management, and preview modes.

    Type hints assume these attributes are provided by the FastPrompter
    QMainWindow instance at runtime:
        self.data, self._theme_cache, self._theme_cache_name,
        self.text_area, self.preview_area, self.highlighter,
        self.font_combo, self.preview_combo,
        self.btn_new, self.btn_save, self.btn_help, self.mini_settings_frame,
        self.tray_icon
    """

    def _get_custom_colors(self):
        """Parse custom_colors from data, handling string-serialized dicts. Cached via _custom_colors_cache."""
        raw = self.data.get("custom_colors", {})
        cache_key = str(raw)
        if cache_key != getattr(self, "_custom_colors_cache_key", None):
            if isinstance(raw, str):
                try:
                    parsed = ast.literal_eval(raw)
                except Exception:
                    parsed = {}
            else:
                parsed = raw
            self._custom_colors_cache = parsed if isinstance(parsed, dict) else {}
            self._custom_colors_cache_key = cache_key
        return self._custom_colors_cache

    def _refresh_theme_cache(self) -> None:
        """Cache the active theme dict for fast lookups."""
        name = self.data.get("theme", "Default")
        if name != self._theme_cache_name:
            self._theme_cache_name = name
            self._theme_cache = THEMES.get(name, THEMES["Default"])

    def _theme_val(self, key: str, fallback: str = "") -> str:
        """Fast single-value lookup from cached theme dict."""
        return self._theme_cache.get(key, fallback)

    def change_font_family(self, font_name):
        """Change the application font family through one canonical path."""
        font_name = str(font_name or "Verdana")
        self.data["font_family"] = font_name
        combo = getattr(self, "font_combo", None)
        if combo is not None:
            try:
                if not _is_deleted(combo) and combo.currentText() != font_name:
                    combo.blockSignals(True)
                    try:
                        combo.setCurrentText(font_name)
                    finally:
                        combo.blockSignals(False)
            except (RuntimeError, TypeError):
                pass
        self.apply_font()
        self.mark_dirty("settings")

    def change_font_size(self, size):
        """Change font size and keep the persisted value/control in sync.

        Programmatic callers (window presets, profile restore) used to update
        ``data`` without updating the spin box.  The next wheel/shortcut read
        the stale control and visually snapped the editor back to that value.
        """
        try:
            size = int(float(size))
        except (TypeError, ValueError):
            size = 11
        spin = getattr(self, "font_spin", None)
        low, high = 8, 48
        if spin is not None:
            try:
                if not _is_deleted(spin):
                    low = max(low, int(spin.minimum()))
                    high = max(low, int(spin.maximum()))
            except (RuntimeError, TypeError, ValueError):
                pass
        size = max(low, min(high, size))
        self.data["font_size"] = size
        if spin is not None:
            try:
                if not _is_deleted(spin) and spin.value() != size:
                    spin.blockSignals(True)
                    try:
                        spin.setValue(size)
                    finally:
                        spin.blockSignals(False)
            except (RuntimeError, TypeError):
                pass
        self.apply_font()
        self.mark_dirty("settings")

    def change_theme(self, theme_name):
        """Switch to a different theme."""
        # PERF-002: replacing one settings value is a compact undo record —
        # snapshotting every project's text for a theme click made the
        # action cost proportional to unrelated content.
        old_theme = self.data.get("theme", "Default")
        rec = self.add_compact_meta_undo("theme", None, old_theme)
        self.data["theme"] = theme_name
        self._finish_compact_meta_undo(rec, theme_name)
        self.mark_dirty()
        self._refresh_theme_cache()
        self.apply_theme()

    def _stylesheet_font_px(self) -> int:
        """Effective chrome QSS font pixel size at the persisted UI scale."""
        return ui_font_px(getattr(self, "_ui_scale", 1.0))

    def _base_theme(self):
        """Theme palette + unscaled 100%-reference QSS.

        The generator is always asked for the reference 16 px base; the
        caller scales the whole stylesheet once through ``scale_qss`` so QSS
        fonts and QSS pixel dimensions share one scale factor and can never
        drift from each other.
        """
        theme_name = self.data.get("theme", "Default")
        if theme_name == "Custom":
            c = self._get_custom_colors()
            if "bg_main" in c:
                theme = generate_custom_theme(c, font_px=UI_BASE_FONT_PX)
            else:
                palette = THEMES["Default"].get("raw_colors") or {}
                theme = generate_custom_theme(palette, font_px=UI_BASE_FONT_PX)
        else:
            base = THEMES.get(theme_name, THEMES["Default"])
            palette = base.get("raw_colors") or {}
            theme = generate_custom_theme(palette, font_px=UI_BASE_FONT_PX)
        self._theme_cache = theme
        return theme

    def _theme_extra_qss(self, raw) -> str:
        no_focus_rect_qss = (
            "\nQPushButton:focus, QToolButton:focus, QCheckBox:focus { outline: none; }\n"
            "QPushButton[fp_icon_button=\"true\"] { padding: 0px; }\n"
            "QCheckBox::indicator { border-radius: 0px; }\n"
            "QPushButton[fp_numbox=\"true\"] { padding: 0px; }\n"
            "QPushButton[fp_numbox=\"true\"]:pressed, QPushButton[fp_numbox=\"true\"]:checked { padding: 1px 0px 0px 1px; }\n"
        )
        extra_qss = no_focus_rect_qss
        if self.data.get("thin_scrollbars", "True") == "True":
            extra_qss += scrollbar_qss(raw)
        extra_qss += header_view_qss(raw)
        extra_qss += control_surfaces_qss(raw)
        extra_qss += settings_group_qss()
        return extra_qss

    def _scaled_theme_qss(self, key: str) -> str:
        theme = getattr(self, "_theme_cache", None) or {}
        return scale_qss(theme.get(key, ""), getattr(self, "_ui_scale", 1.0))

    def _apply_theme_widget_sheets(self, theme, scale: float) -> None:
        def _alive(obj):
            if obj is None:
                return False
            try:
                return not _is_deleted(obj)
            except (TypeError, RuntimeError):
                return True

        for name, key in (("btn_new", "btn_new"), ("btn_save", "btn_save"),
                          ("btn_help", "lbl_help")):
            btn = getattr(self, name, None)
            if _alive(btn):
                btn.setStyleSheet(scale_qss(theme[key], scale))
        frame = getattr(self, "mini_settings_frame", None)
        if _alive(frame):
            frame.setStyleSheet(scale_qss(theme["mini_settings"], scale))
        for name in ("snip_label", "silo_label"):
            lbl = getattr(self, name, None)
            if _alive(lbl):
                lbl.setStyleSheet(scale_qss(theme["lbl_title"], scale))
        archive = getattr(self, "archive_section", None)
        if _alive(archive):
            bg = extract_bg(theme.get("mini_settings", "")) or "#1a1a1a"
            archive.setStyleSheet(
                f"#ArchiveSection {{ background-color: {bg}; }}")

    def refresh_ui_scale_styles(self):
        """Apply the global UI scale without a full theme/panel rebuild.

        One app-level stylesheet pass plus the themed button strings is the
        whole visual refresh; layouts and widget base sizes are rescaled by
        ScalingMixin.  Calling this instead of ``apply_theme`` avoids
        rebuilding panels and menus on every 5% step.
        """
        scale = getattr(self, "_ui_scale", 1.0)
        set_current_ui_scale(scale)
        theme = self._base_theme()
        raw = theme.get("raw_colors") or {}
        app = QApplication.instance()
        _apply_theme_palette(app, raw)
        app_qss = scale_qss(theme["stylesheet"] + self._theme_extra_qss(raw), scale)
        if app is not None and app.styleSheet() != app_qss:
            from PyQt6.QtCore import QEvent
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.setStyleSheet(app_qss)
        self._apply_theme_widget_sheets(theme, scale)

    def apply_theme(self):
        """Apply the active theme stylesheet to all themed widgets."""
        scale = getattr(self, "_ui_scale", 1.0)
        set_current_ui_scale(scale)
        theme = self._base_theme()
        raw = theme.get("raw_colors") or {}
        extra_qss = self._theme_extra_qss(raw)
        app = QApplication.instance()
        _apply_theme_palette(app, raw)
        app_qss = scale_qss(theme["stylesheet"] + extra_qss, scale)
        if app is not None and app.styleSheet() != app_qss:
            from PyQt6.QtCore import QEvent
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            app.setStyleSheet(app_qss)

        # Header/toolbar bar gets its own per-theme tint instead of blending
        # flat into the window. NOTE: a plain QWidget needs
        # WA_StyledBackground (set in main.py) or this is a silent no-op.
        header = getattr(self, "header_widget", None)
        if header is not None and not _is_deleted(header):
            from fastprompter.theme.themes import header_tint
            header_bg = header_tint(raw)
            header.setStyleSheet(f"#HeaderBar {{ background-color: {header_bg}; }}")

        # The clock repaints itself only once a minute off its own timer —
        # without this nudge a theme switch left it showing stale colors for
        # up to 59 seconds ("themes don't refresh instantly").
        clock = getattr(self, "analog_clock", None)
        if clock is not None and not _is_deleted(clock):
            clock.update()
        # Re-pack the dense header AFTER the new stylesheet has re-polished
        # fonts — packing with pre-theme metrics truncates button labels
        if hasattr(self, "_apply_header_density"):
            from PyQt6.QtCore import QTimer
            self._header_dense = None  # force a full re-pack
            QTimer.singleShot(0, weak_qt_callback(
                self, type(self)._apply_header_density))
        self._apply_theme_widget_sheets(theme, scale)

        if hasattr(self, "tray_icon") and not _is_deleted(self.tray_icon):
            icon_path = get_resource_path("_res", "fastprompter_logo2.png")
            if os.path.exists(icon_path):
                icon = QIcon(icon_path)
            else:
                icon = create_tray_icon(theme["tray_color"])
            self.tray_icon.setIcon(icon)
            self.setWindowIcon(icon)
        if hasattr(self, "restyle_tray_menu"):
            self.restyle_tray_menu()

        try:
            highlighter = getattr(self, "highlighter", None)
            if highlighter is not None and not _is_deleted(highlighter):
                highlighter.update_theme(theme)
        except RuntimeError:
            pass

        try:
            fc = getattr(self, "_file_container", None)
            if fc is not None and not _is_deleted(fc) and hasattr(fc, "apply_theme"):
                fc.apply_theme()
        except Exception:
            pass

        # Re-apply the font LAST. Setting an application stylesheet makes Qt
        # re-polish every widget, and a widget whose font was set explicitly
        # comes back on the class default - measured: with "Courier New"
        # chosen, the editor and its document both read "Verdana" again the
        # moment a theme was applied, while data and the app font still said
        # Courier New. That is the "theme change loses my font" report.
        try:
            self.apply_font()
        except Exception:
            logger.debug("apply_theme: could not re-apply the font")

        # The padding override is keyed on the dynamic fp_icon_button
        # property, which an already-polished widget does not re-evaluate by
        # itself.
        try:
            self.repolish_icon_buttons()
        except Exception:
            logger.debug("apply_theme: icon-button repolish failed", exc_info=True)

        # Painted event pictograms carry the OLD theme's colour in cached
        # pixmaps. If a Sound Settings dialog is open across the theme switch,
        # regenerate just its icons — no other dialog state is rebuilt (spec 21).
        # getattr guards: the dialog may not exist yet, may already be closed,
        # or its widgets may be mid-teardown.
        try:
            from fastprompter.ui import sound_settings_dialog as _ssd
            _dlg = getattr(_ssd, "_LAST_INSTANCE", None)
            if _dlg is not None and not _ssd._is_deleted(_dlg) and _dlg.isVisible():
                _dlg.repaint_event_icons()
        except Exception:
            logger.debug("apply_theme: event-icon repaint failed", exc_info=True)

        self._begin_batch_update()
        try:
            self.refresh_snippets_panel()
            self.refresh_temp_presets()
        finally:
            self._end_batch_update()

        try:
            self._apply_kanban_theme(theme)
            self._apply_table_theme(theme)
        except Exception:
            logger.debug("apply_theme: visual widget theme pass failed", exc_info=True)

        # LAST. Every theme hands buttons a different content rect, and the
        # panels above rebuild their own buttons with their own fixed sizes,
        # so a fit pass run any earlier is simply overwritten by them.
        try:
            self.enforce_button_fit()
        except Exception:
            logger.debug("apply_theme: button fit pass failed", exc_info=True)

    def repolish_icon_buttons(self):
        """Make the fp_icon_button padding rule land on existing buttons.

        A dynamic property set after a widget was polished does not
        re-evaluate the stylesheet on its own, so without this the padding
        override only applied to buttons created after the theme.
        """
        style = QApplication.style()
        if style is None:
            return
        for btn in self.findChildren(QPushButton):
            if _is_deleted(btn) or not btn.property("fp_icon_button"):
                continue
            style.unpolish(btn)
            style.polish(btn)

    def configured_font(self):
        """Return the one font represented by the persisted global setting."""
        try:
            base_size = self._font_size
        except Exception:
            base_size = 11
        font_name = self._font_family
        # The stored font_size IS the final rendered size the user picked in
        # the spin box — it must NOT be multiplied by ui_scale, or a 17pt
        # selection silently renders as 8/12pt at any scale below 100%
        # (round(17*0.5)==8 with Python banker's rounding — the "always 8"
        # bug). ui_scale is a separate knob for button/geometry density and
        # is applied to those surfaces on its own.
        font_size = max(8, int(base_size))
        font_key: tuple = (font_name, font_size)
        if font_key != getattr(self, "_font_cache_key", None):
            self._font_cache_key = font_key
            self._cached_main_font = QFont(font_name, font_size)
            self._cached_main_font.setStyleStrategy(
                QFont.StyleStrategy.NoAntialias | QFont.StyleStrategy.NoSubpixelAntialias
            )
        return QFont(self._cached_main_font)

    def configured_ui_font(self):
        """The application chrome font: family + scaled pixel size.

        Independent from the editor's point-size preference: changing the
        editor font size never moves toolbar/settings/dialog text, and the
        global UI scale never rewrites the editor preference.
        """
        font_name = self._font_family
        px = ui_font_px(getattr(self, "_ui_scale", 1.0))
        font_key = (font_name, px)
        if font_key != getattr(self, "_ui_font_cache_key", None):
            self._ui_font_cache_key = font_key
            font = QFont(font_name)
            font.setPixelSize(px)
            font.setStyleStrategy(
                QFont.StyleStrategy.NoAntialias
                | QFont.StyleStrategy.NoSubpixelAntialias)
            self._cached_ui_font = font
        return QFont(self._cached_ui_font)

    def apply_font(self, repolish_stylesheets: bool = True):
        """Apply chrome and editor fonts to their own independent surfaces."""
        ui_font = self.configured_ui_font()
        font = self.configured_font()
        font_size = font.pointSize()
        QApplication.setFont(ui_font)
        from PyQt6.QtWidgets import QToolTip
        QToolTip.setFont(ui_font)
        # QApplication.setFont alone does not reach a widget whose look is
        # driven by its own stylesheet: those keep resolving their family
        # from the app font as it was when the style last ran. Measured with
        # "Courier New" picked - the toolbar buttons stayed Verdana until a
        # theme change happened to re-polish them. Re-polishing here is what
        # makes the font switch land everywhere at once. Scale changes come
        # through one app stylesheet pass instead, so they skip this loop.
        if repolish_stylesheets:
            style = QApplication.style()
            if style is not None:
                for widget in self.findChildren(QWidget):
                    if widget.styleSheet():
                        style.unpolish(widget)
                        style.polish(widget)

        try:
            self.text_area.setFont(font)
            self.text_area.document().setDefaultFont(font)
            self.highlighter.update_base_size(font_size)
            # code spans follow the editor font when monospace is off
            if hasattr(self, "_apply_code_font"):
                self._apply_code_font()
            # text alignment follows the saved setting
            if hasattr(self, "_apply_text_alignment"):
                self._apply_text_alignment()
        except Exception:
            logger.debug("apply_font: failed to set font on text_area")
        try:
            self.preview_area.setFont(font)
        except Exception:
            logger.debug("apply_font: failed to set font on preview_area")
        # T-1472: secondary panes and every attached QTextDocument keep their
        # own font; QApplication.setFont does not reach them once a stylesheet
        # resolved one. Re-assert the ONE persisted font without rebuilding
        # views or writing the preference.
        sync = getattr(self, "sync_workspace_fonts", None)
        if callable(sync):
            sync(font)
        self._begin_batch_update()
        try:
            self.refresh_snippets_panel()
        finally:
            self._end_batch_update()

    def load_custom_font(self):
        """Load a custom TTF/OTF font file and add it to the font combobox."""
        # json is already imported at module level
        self.ignore_focus_loss = True
        try:
            path, _ = QFileDialog.getOpenFileName(
                self, "Load Font File", "", "Font Files (*.ttf *.otf *.TTF *.OTF);;All Files (*.*)"
            )
        finally:
            self.ignore_focus_loss = False
        self.activateWindow()
        if not path:
            return

        path = os.path.abspath(path)

        font_id = QFontDatabase.addApplicationFont(path)
        if font_id < 0:
            QMessageBox.warning(self, tr("Load Font", getattr(self, "_current_lang", "EN")), tr("Failed to load font: {}", getattr(self, "_current_lang", "EN")).format(path))
            return

        families = QFontDatabase.applicationFontFamilies(font_id)
        if not families:
            QMessageBox.warning(self, tr("Load Font", getattr(self, "_current_lang", "EN")), tr("Font loaded but no font families found.", getattr(self, "_current_lang", "EN")))
            return

        loaded_paths = self.data.get("custom_font_paths", [])
        if isinstance(loaded_paths, str):
            try:
                loaded_paths = json.loads(loaded_paths)
            except Exception:
                loaded_paths = []
        if not isinstance(loaded_paths, list):
            loaded_paths = []
        if path not in loaded_paths:
            loaded_paths.append(path)
        self.data["custom_font_paths"] = loaded_paths

        if not hasattr(self, "_custom_font_runtime_ids"):
            self._custom_font_runtime_ids = []
        self._custom_font_runtime_ids.append(font_id)

        for family in families:
            if self.font_combo.findText(family) < 0:
                self.font_combo.addItem(family)

        self.font_combo.setCurrentText(families[0])
        self.change_font_family(families[0])
        QMessageBox.information(self, tr("Font Loaded", getattr(self, "_current_lang", "EN")), tr("Loaded: {}", getattr(self, "_current_lang", "EN")).format(families[0]))

    def clear_custom_fonts(self):
        """Remove all custom fonts from the combobox, reset to built-in list."""
        self.ignore_focus_loss = True
        try:
            reply = QMessageBox.question(
                self,
                "Clear Custom Fonts",
                "Remove all custom fonts from the font selector?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
        finally:
            self.ignore_focus_loss = False
        self.activateWindow()
        if reply != QMessageBox.StandardButton.Yes:
            return

        self._unregister_custom_fonts()

        self.font_combo.blockSignals(True)
        self.font_combo.clear()
        self.font_combo.addItems(_BUILTIN_FONTS)
        self.font_combo.blockSignals(False)

        if self._font_family not in _BUILTIN_FONTS:
            self.font_combo.setCurrentText("Verdana")
            self.change_font_family("Verdana")
        else:
            self.font_combo.setCurrentText(self._font_family)

        self.data["custom_font_paths"] = []
        self.mark_dirty("settings")

    def restore_custom_fonts(self):
        """Re-register custom fonts from persisted paths on startup.

        Returns a list of successfully registered font family names.
        Idempotent: calling twice does not duplicate entries.
        Safe against missing files and malformed persisted data.
        Also used on profile switch: drops every custom family and runtime
        id from the previous profile before registering the new profile's
        paths, so fonts do not leak across profiles.
        """
        # clean slate: a previous profile (or a previous restore) may have
        # registered fonts whose ids and combo entries must not survive.
        self._drop_custom_combo_families()
        self._unregister_custom_fonts()

        paths = self.data.get("custom_font_paths", [])
        if isinstance(paths, str):
            try:
                paths = json.loads(paths)
            except Exception:
                paths = []
        if not isinstance(paths, list):
            paths = []

        registered_families = []

        for path in paths:
            if not isinstance(path, str) or not path:
                continue
            if not os.path.isfile(path):
                # Keep the path in data so it can be restored if the drive
                # becomes available again (e.g., unmounted network share).
                continue

            font_id = QFontDatabase.addApplicationFont(path)
            if font_id < 0:
                continue

            families = QFontDatabase.applicationFontFamilies(font_id)
            if not families:
                QFontDatabase.removeApplicationFont(font_id)
                continue

            self._custom_font_runtime_ids.append(font_id)
            registered_families.extend(families)

            for family in families:
                if self.font_combo.findText(family) < 0:
                    self.font_combo.addItem(family)

        return registered_families

    def _drop_custom_combo_families(self):
        """Remove non-built-in families the combo gained from custom fonts."""
        combo = getattr(self, "font_combo", None)
        if combo is None:
            return
        combo.blockSignals(True)
        try:
            for i in range(combo.count() - 1, -1, -1):
                if combo.itemText(i) not in _BUILTIN_FONTS:
                    combo.removeItem(i)
        finally:
            combo.blockSignals(False)

    def _unregister_custom_fonts(self):
        """Unregister all runtime custom font IDs and clear the tracking list."""
        for font_id in getattr(self, "_custom_font_runtime_ids", []):
            try:
                QFontDatabase.removeApplicationFont(font_id)
            except Exception:
                pass
        self._custom_font_runtime_ids = []

    def _sync_live_preview_highlighter(self):
        """One place that (re)binds the markdown highlighter to the live doc.

        Called from both ``change_preview_mode`` (Source <-> Live Preview) and
        ``VaultTextEdit.set_active_document`` (silo swap). It owns ALL the
        state that used to live in two divergent spots — and, critically,
        recomputes the large-document policy for the document it is about to
        attach, so a big document cannot inherit a previous document's skip
        state and lose its headers.

        Live Preview:
          * compute large-doc state for THIS document (degraded, not skipped)
          * attach THIS document
          * re-arm conceal
          * exactly one rehighlight (headers/formatting appear immediately)
          * schedule one viewport repaint after the swap
        Source View: highlighter detached.
        """
        hl = getattr(self, "highlighter", None)
        if hl is None or _is_deleted(hl):
            return
        mode = (self.preview_combo.currentData()
                if hasattr(self, "preview_combo") else None) \
            or (self.preview_combo.currentText()
                if hasattr(self, "preview_combo") else "")
        if mode != "Live Preview":
            if mode == "Source View":
                hl.setDocument(None)
            return
        doc = self.text_area.document() if hasattr(self, "text_area") else None
        if doc is None or _is_deleted(doc):
            return
        # Never run a full regex pass while navigating a huge silo.  The
        # editor remains usable; rich highlighting can be requested later by
        # returning below the threshold or explicitly changing preview mode.
        huge_threshold = int(getattr(self, "_LARGE_DOC_THRESHOLD", 500000))
        huge = doc.characterCount() >= huge_threshold
        if hasattr(hl, "set_huge"):
            hl.set_huge(huge)
        if huge:
            hl.setDocument(None)
            return
        # never fully skip — degrade instead, so headers/links/URLs survive
        large = doc.blockCount() > 500
        if large and self.data.get("live_preview_keep_rich_on_large", "False") != "True":
            hl.set_degraded(True)
        else:
            hl.set_degraded(False)
        hl.setDocument(doc)
        if hasattr(self, "_apply_conceal_mode"):
            # conceal ON rehighlights itself; anything else needs exactly one
            if not self._apply_conceal_mode():
                hl.rehighlight()      # exactly one — no scroll band-aid
        else:
            hl.rehighlight()
        try:
            self.text_area.viewport().update()
        except Exception:
            pass

    def change_preview_mode(self, index):
        """Switch between Source View, Live Preview, and Reading modes."""
        # Read the English mode key from itemData — currentText() is localized
        # and would never match the English "Source View"/"Reading" checks.
        mode = self.preview_combo.currentData() or self.preview_combo.currentText()
        # the Vision button is a second face of this combo, so its tooltip
        # has to follow the mode however the mode was changed
        if hasattr(self, "_refresh_vision_button"):
            self._refresh_vision_button()

        if self._preview_connected and hasattr(self, "_preview_timer"):
            try:
                self.text_area.textChanged.disconnect(self._preview_timer.start)
            except Exception:
                logger.debug(
                    "change_preview_mode: textChanged disconnect failed (may not have been connected)"
                )
            try:
                self._preview_timer.stop()
                self._preview_timer.timeout.disconnect(self.update_preview)
            except Exception:
                logger.debug(
                    "change_preview_mode: timeout disconnect failed (may not have been connected)"
                )
            self._preview_connected = False

        if mode == "Source View":
            self.text_area.setVisible(True)
            self.text_area.setReadOnly(False)
            self.preview_area.setVisible(False)
            self._suspend_preview_media()
            self.highlighter.setDocument(None)

        elif mode == "Live Preview":
            self.text_area.setVisible(True)
            self.text_area.setReadOnly(False)
            self.preview_area.setVisible(False)
            self._suspend_preview_media()
            self._sync_live_preview_highlighter()

        elif mode == "Reading":
            # T-1269C append: Reading is a PRESENTATION mode. ``preview_area``
            # (the only surface on screen here) is read-only, so no editing can
            # reach the user -- but ``text_area`` used to stay WRITABLE while
            # hidden. Every paste route into it then succeeded invisibly:
            # ``keyPressEvent`` played the paste cue, ``insertFromMimeData``
            # wrote "INTRUDER" into a document nobody was looking at, and the
            # operator saw "the paste sound, and no text" -- intermittently,
            # because it depends on which view was active. Marking the hidden
            # editor read-only states the truth instead of forcing an insertion
            # into a surface that is not presented, and it makes the refusal
            # honest: no cue, nothing written, and a recorded reason.
            self.text_area.setVisible(False)
            self.text_area.setReadOnly(True)
            self.preview_area.setVisible(True)
            if not self._preview_connected:
                if not hasattr(self, "_preview_timer"):
                    self._preview_timer = QTimer(self)
                    self._preview_timer.setSingleShot(True)
                    self._preview_timer.setInterval(500)
                    self._preview_timer.timeout.connect(self.update_preview)
                self.text_area.textChanged.connect(self._preview_timer.start)
                self._preview_connected = True
            # Render FIRST, then resume: update_preview rebuilds the blocks, so
            # resuming before it started a request on blocks that the rebuild
            # then cancelled -- two round trips for one visible image.
            self.update_preview()
            # T-1486: returning resumes exactly what is on screen (a hidden
            # child never gets closeEvent, so this is the only entry point).
            self._resume_preview_media()

        self.mark_dirty()

    # -- rich-preview lifetime (T-1486) ----------------------------------
    def _suspend_preview_media(self):
        """Stop animations and image traffic while Reading is not presented."""
        panel = getattr(self, "preview_area", None)
        suspend = getattr(panel, "suspend_media", None)
        if callable(suspend):
            try:
                suspend()
            except Exception as e:
                logger.error("preview media suspend failed: %s", e)

    def _resume_preview_media(self):
        panel = getattr(self, "preview_area", None)
        resume = getattr(panel, "resume_media", None)
        if callable(resume):
            try:
                resume()
            except Exception as e:
                logger.error("preview media resume failed: %s", e)

    @property
    def _preview_external_media(self):
        """May Reading mode fetch remote images?  Off unless the user opted in.

        An external image is a third-party request that reveals the user's IP
        and mounts an untrusted decoder on whatever the host returns, so the
        default has to be no and the preference has to be explicit.
        """
        try:
            return str(self.data.get("preview_load_external_images",
                                      "False")) == "True"
        except Exception:
            return False

    def _preview_smart_links(self) -> tuple[bool, bool]:
        """The Smart Links switches for Reading mode: (enabled, copy on hover).

        T-1494: Reading honours the SAME settings as Source, so the switch
        that turns Smart Links off turns them off everywhere.
        """
        try:
            enabled = str(self.data.get("smart_links_enabled", "True")) == "True"
            copy = str(self.data.get("smart_links_copy_hover", "True")) == "True"
        except Exception:
            enabled, copy = True, True
        return enabled, copy

    def refresh_preview_link_settings(self) -> None:
        """Push the Smart Links switches into the Reading surface at once.

        ``configure()`` only stores, so this is cheap: no document is
        re-rendered and no block is rebuilt.
        """
        view = getattr(self, "preview_area", None)
        if view is None or not hasattr(view, "configure"):
            return
        smart_links, smart_links_copy = self._preview_smart_links()
        view.configure(smart_links=smart_links,
                       smart_links_copy=smart_links_copy,
                       lang=getattr(self, "_current_lang", "EN"))

    def _preview_tokens(self):
        """The active theme as rich-preview colour tokens.

        The renderer never hardcodes a palette: every colour here traces back
        to the theme's raw_colors, so Vintage Classic and OLED both render
        readable documents.
        """
        from fastprompter.theme.themes import blend_hex
        t = self._skin_tokens()
        return {
            "text": t["text"],
            "bg": t["bg"],
            "heading": t["accent"],
            "subheading": t["btn_text"],
            "link": t["accent"],
            "code_bg": t["sunken"],
            "code_text": t["text"],
            "border": t["light"],
            "quote": blend_hex(t["text"], t["bg"], 0.45),
            "table_head_bg": t["raised"],
            "accent": t["accent"],
        }

    def update_preview(self, text=None):
        """Update the preview area when in Reading mode.

        One render call feeds both the HTML string (kept for the flat fallback
        surface and for callers that only want markup) and the structured
        document the block surface needs for media.
        """
        mode = self.preview_combo.currentData() or self.preview_combo.currentText()
        if mode != "Reading":
            return
        if text is None:
            text = self.text_area.toPlainText()
        html_text = self.simple_markdown_to_html(text)
        view = getattr(self, "preview_area", None)
        doc = getattr(self, "_last_rendered_document", None)
        if doc is None or not hasattr(view, "set_rendered_document"):
            view.setHtml(html_text)
            return
        # configure() only stores; the single set_rendered_document() below is
        # what rebuilds the blocks, so a settings change does not render twice.
        if hasattr(view, "configure"):
            smart_links, smart_links_copy = self._preview_smart_links()
            view.configure(tokens=self._preview_tokens(),
                           external_media=self._preview_external_media,
                           smart_links=smart_links,
                           smart_links_copy=smart_links_copy,
                           lang=getattr(self, "_current_lang", "EN"))
        view.set_rendered_document(doc)

    # ---- SiloTable / SiloKanban skin ------------------------------------
    #
    # House rules (saipen UI.md), and they are rules, not taste:
    #   * depth is a 2px BEVEL and nothing else — no radius, no shadow, no
    #     gradient, no transition;
    #   * every colour traces back to a token — here the active theme's
    #     raw_colors, so the board follows Vintage Classic and OLED alike
    #     instead of carrying its own hardcoded greys;
    #   * compact by default, and states must be instant.

    def _skin_tokens(self):
        """The theme's palette, with sane fallbacks. One place, both widgets."""
        raw = (self._theme_cache or {}).get("raw_colors") or {}
        return {
            "bg": raw.get("bg_main", "#232018"),
            "sunken": raw.get("bg_text", "#1a1810"),
            "raised": raw.get("btn_bg", "#332e22"),
            "pressed": raw.get("btn_pressed", "#232018"),
            "light": raw.get("border_light", "#5a5040"),
            "dark": raw.get("border_dark", "#100e08"),
            "text": raw.get("text_main", "#d4c89a"),
            "btn_text": raw.get("btn_text", "#c9a84c"),
            "accent": raw.get("accent", "#c9a84c"),
        }

    @staticmethod
    def _bevel(t, raised=True):
        """A 2px Win95 bevel. Raised = lit from the top-left, sunken = inverse."""
        a, b = (t["light"], t["dark"]) if raised else (t["dark"], t["light"])
        return (f"border: 2px solid; border-top-color: {a}; "
                f"border-left-color: {a}; border-right-color: {b}; "
                f"border-bottom-color: {b};")

    def _apply_kanban_theme(self, theme):
        if getattr(self, "kanban_widget", None) is None:
            return
        from fastprompter.theme.themes import blend_hex
        t = self._skin_tokens()
        # a done card's text steps back rather than disappearing: still
        # readable, visibly finished
        muted = blend_hex(t["text"], t["bg"], 0.45)
        self.kanban_widget.setStyleSheet(
            f"QScrollArea {{ background-color: {t['bg']}; border: none; }}"
            f"QWidget {{ background-color: {t['bg']}; color: {t['text']}; }}"
            # column: a sunken well, so the cards read as sitting IN it
            f"QFrame#kanban_column {{ background-color: {t['sunken']}; "
            f"  {self._bevel(t, raised=False)} margin: 0px; }}"
            f"QLabel#kanban_column_name {{ background: transparent; "
            f"  color: {t['btn_text']}; font-weight: bold; padding: 1px 2px; }}"
            f"QLabel#kanban_column_count {{ background: transparent; "
            f"  color: {muted}; padding: 1px 2px; }}"
            # card: a raised tile
            f"QFrame#kanban_card {{ background-color: {t['raised']}; "
            f"  {self._bevel(t)} }}"
            f"QFrame#kanban_card:hover {{ background-color: {t['pressed']}; }}"
            f"QFrame#kanban_card QLabel {{ background: transparent; "
            f"  color: {t['text']}; }}"
            f"QFrame#kanban_card[done=\"true\"] QLabel {{ color: {muted}; }}"
            f"QFrame#kanban_card QLineEdit {{ background-color: {t['sunken']}; "
            f"  color: {t['text']}; {self._bevel(t, raised=False)} padding: 1px; }}"
            # the add controls are BUTTONS, not decorated labels
            f"QLabel#kanban_add {{ background-color: {t['raised']}; "
            f"  color: {t['btn_text']}; {self._bevel(t)} padding: 1px 6px; }}"
            f"QLabel#kanban_add:hover {{ background-color: {t['pressed']}; }}"
        )

    def _apply_table_theme(self, theme):
        if getattr(self, "table_widget", None) is None:
            return
        t = self._skin_tokens()
        # T-1462: the grid is a QTableView over a model now, not a layout of
        # QLineEdits, so the skin follows the table's own sub-controls. The
        # QLineEdit rules stay for the inline editor the delegate pops up on
        # a double-click: same sunken field, same instant focus.
        self.table_widget.setStyleSheet(
            f"QWidget {{ background-color: {t['bg']}; color: {t['text']}; }}"
            # the cells are the raised surface, the grid lines are the seam
            f"QTableView#silo_table_grid {{ background-color: {t['sunken']}; "
            f"  color: {t['text']}; gridline-color: {t['dark']}; "
            f"  selection-background-color: {t['accent']}; "
            f"  selection-color: {t['bg']}; "
            f"  {self._bevel(t, raised=False)} }}"
            f"QTableView#silo_table_grid::item {{ padding: 1px 3px; }}"
            # the inline editor a delegate opens on double-click
            f"QLineEdit {{ background-color: {t['pressed']}; color: {t['text']}; "
            f"  border: 1px solid {t['accent']}; padding: 1px 3px; }}"
            # headers are data, not decoration: the top row IS the column name
            f"QHeaderView::section {{ background-color: {t['raised']}; "
            f"  color: {t['btn_text']}; font-weight: bold; padding: 1px 4px; "
            f"  {self._bevel(t)} }}"
            # T-1462 Stage 6: QPushButton replaces QLabel for accessible add
            # controls. Both selectors kept so existing label uses still work.
            f"QLabel#table_add {{ background-color: {t['raised']}; "
            f"  color: {t['btn_text']}; {self._bevel(t)} padding: 1px 6px; }}"
            f"QLabel#table_add:hover {{ background-color: {t['pressed']}; }}"
            f"QPushButton#table_add {{ background-color: {t['raised']}; "
            f"  color: {t['btn_text']}; {self._bevel(t)} padding: 1px 6px; "
            f"  border: 1px solid {t['dark']}; }}"
            f"QPushButton#table_add:hover {{ background-color: {t['pressed']}; }}"
            f"QPushButton#table_add:focus {{ border: 2px solid {t['accent']}; }}"
        )
