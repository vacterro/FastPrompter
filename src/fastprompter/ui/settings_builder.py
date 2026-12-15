"""Lazy settings tabs builder for FastPrompter.

Constructs Window, Editor, Clock, and Data settings pages on first reveal,
avoiding startup overhead and stylesheet re-polishing on unshown widgets.
"""

from __future__ import annotations

import copy
import os

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
)

from fastprompter.core.logging import logger
from fastprompter.core.profile_flags import profile_flag
from fastprompter.core.translations import tr
from fastprompter.main import (
    SETTINGS_TAB_TITLES,
    _SettingsGroupBox,
    _SettingsPage,
    _SettingsScroll,
)
from fastprompter.ui.flow_layout import FlowLayout, flow_widget
from fastprompter.ui.qt_lifetime import weak_qt_callback


def select_text_file_paste_style(combo, data) -> str:
    """Show the canonical paste preference and repair malformed data in place.

    The editor already falls back to ``path`` for an unsupported value; the
    combo must show the SAME choice instead of silently sitting on its first
    item (content). The stored value is normalized too, so the next save
    persists the documented fallback.
    """
    from fastprompter.core.state import normalize_text_file_paste_style
    before = data.get("text_file_paste_style")
    style = normalize_text_file_paste_style(before)
    if before != style:
        data["text_file_paste_style"] = style
    index = combo.findData(style)
    if index >= 0:
        combo.setCurrentIndex(index)
    return style


def _tr_label(text, lang):
    """A QLabel that remembers its English source so it can be retranslated.

    Without `_en_text` the retranslate pass has to guess the base from the
    label's *current* text, which is a one-way trip: once the label reads
    Arabic there is no way back to English.
    """
    lbl = QLabel(tr(text, lang))
    lbl._en_text = text
    return lbl


def _tr_button(text, lang):
    """A QPushButton that remembers its English source (`_tr_label`'s
    contract). A button translated only at build time kept the language it
    was built in, so a live switch left e.g. Estonian buttons in a Russian
    panel; `_apply_settings_language` retranslates anything stamped."""
    btn = QPushButton(tr(text, lang))
    btn._en_text = text
    return btn


def _set_tr_tooltip(widget, tooltip, lang):
    """setToolTip(tr(...)) that also stamps `_en_tooltip` for retranslation."""
    widget.setToolTip(tr(tooltip, lang))
    widget._en_tooltip = tooltip


def _bake_blocked_text(plan, lang):
    return tr(
        "Bake blocked: %d sound references cannot ship. "
        "Apply is disabled until they are resolved; see Details.", lang
    ) % len(plan.refused)


def _bake_preview_rows(preview, lang):
    """Short, bounded list of what the explicit omission would change."""
    lines = [tr("Omit unsupported sound overrides:", lang)]
    for row in preview[:20]:
        lines.append(f"  {row['label']}: {row['from']} -> "
                     f"{row['to']} [{row['status']}]")
    if len(preview) > 20:
        lines.append(f"  ... +{len(preview) - 20}")
    unresolved = [row for row in preview if not row["shippable"]]
    if unresolved:
        lines.append(tr(
            "%d repository defaults are also unshippable; those settings "
            "remain blocked.", lang) % len(unresolved))
    return "\n".join(lines)


def confirm_bake_plan(plan, parent, lang) -> bool:
    """Show the bounded bake preview; True only on explicit Apply (T-1298).

    A refused plan never writes on its own. The dialog offers an explicit,
    previewed choice to omit unsupported sound overrides and keep the shipped
    repository value; the reference preview is refreshed and Apply is
    revalidated after that choice.
    """
    from tools.set_default_from_current import format_bake_preview

    box = QMessageBox(parent)
    box.setWindowTitle(tr("Set Defaults from Current", lang))
    text = tr("Bake the current profile into repository DEFAULT_PROFILE?",
              lang)
    apply_btn = box.addButton(tr("Apply", lang),
                              QMessageBox.ButtonRole.AcceptRole)
    box.addButton(tr("Cancel", lang), QMessageBox.ButtonRole.RejectRole)
    omit = None
    preview = []
    original_state = copy.deepcopy(plan.__dict__)

    def refresh():
        if plan.ok:
            box.setText(text)
            apply_btn.setEnabled(True)
        else:
            blocked = _bake_blocked_text(plan, lang)
            box.setText(text + "\n\n" + blocked)
            apply_btn.setEnabled(False)
            apply_btn.setToolTip(blocked)
        report = format_bake_preview(plan)
        if preview:
            report += "\n\n" + _bake_preview_rows(preview, lang)
        box.setDetailedText(report)

    if not plan.ok and plan.refused:
        omit = QCheckBox(tr(
            "Omit unsupported sound overrides (keep repository defaults)",
            lang))
        omit.setToolTip(tr(
            "Only the listed sound preferences revert to the shipped "
            "default. No file is copied and no Silo text is changed.", lang))
        box.setCheckBox(omit)

        def on_omit(state):
            preview.clear()
            if omit.isChecked():
                from fastprompter.core.sound_library import managed_root, packaged_root
                preview.extend(plan.omit_refused_assets(
                    builtin_root=packaged_root(), user_root=managed_root()))
            else:
                # Restore the complete submitted plan, including derived
                # fields -- a toggle is a preview choice, never a partial
                # one-way mutation of the user's bake.
                plan.__dict__.update(copy.deepcopy(original_state))
            refresh()
            del state

        omit.stateChanged.connect(on_omit)

    refresh()
    box.exec()
    return box.clickedButton() is apply_btn


def build_settings_tabs(self):
    # T-1639: apply the frame stylesheet BEFORE the ~300 child widgets exist.
    # Setting it at the end re-polished the whole populated subtree (measured
    # ~65 ms of the first-open cost); applied to the empty frame it costs ~1 ms
    # and every later child picks it up when it is created.
    if hasattr(self, "_theme_cache") and self._theme_cache:
        mini_qss = self._theme_cache.get("mini_settings", "")
        if self.mini_settings_frame.styleSheet() != mini_qss:
            self.mini_settings_frame.setStyleSheet(mini_qss)

    def create_footer_cb(text, tooltip, checked, callback):
        cb = QCheckBox(text)
        cb.setToolTip(tooltip)
        cb.setChecked(checked)
        if callback:
            cb.toggled.connect(self.play_tick_sound)
            cb.toggled.connect(callback)
        cb._en_text = text
        cb._en_tooltip = tooltip
        return cb

    self.cb_top = create_footer_cb(
        "📌 Always on Top",
        "Keep the window above all others",
        self.data.get("always_on_top", "True") == "True",
        self.toggle_aot,
    )
    self.cb_lock_window = create_footer_cb(
        "🔒 Lock Window",
        "Freeze the window's position and size",
        self.data.get("window_locked", "False") == "True",
        self.set_lock_state,
    )
    self.cb_normal_window = create_footer_cb(
        "🪟 Normal Window",
        "Use a standard OS window frame and taskbar entry",
        self.data.get("normal_window", "False") == "True",
        self.apply_window_flags,
    )
    self.cb_tray = create_footer_cb(
        "📉 Tray Icon",
        "Keep an icon in the system tray",
        self.data.get("tray_visible", "True") == "True",
        self.on_tray_toggled,
    )
    self.cb_sidebar = create_footer_cb(
        "▶ Sidebar Right",
        "Move the snippet/silo sidebar to the right side",
        self.data.get("sidebar_right", "False") == "True",
        self.toggle_sidebar_position,
    )
    self.cb_custom_cursors = create_footer_cb(
        "\u2196 My Cursors",
        "Use the cursor set the program has copied.\n"
        "First time on, it copies your current Windows set.\n"
        "Animated cursors keep their default shape - Qt cannot read them.",
        self.data.get("custom_cursors", "False") == "True",
        self.toggle_custom_cursors,
    )
    self.cb_static_cursor = create_footer_cb(
        "\u2b1a Static Cursor",
        "Keep one pointer image everywhere.\n"
        "No I-beam over text, no hand over links or buttons -\n"
        "the arrow never changes shape while the app is focused.",
        self.data.get("static_cursor", "False") == "True",
        self.toggle_static_cursor,
    )
    self.cb_focus = create_footer_cb(
        "👁 Hide on Click-Out",
        "Hide the window when you click outside of it\nGlobal toggle: Alt+A",
        self.data.get("close_on_focus_loss", "True") == "True",
        self.mark_dirty,
    )
    self.cb_tray_activate = create_footer_cb(
        "🔼 Tray Click Activates",
        "When on, clicking the tray icon always brings the window to focus.\nWhen off, clicking hides it (like Alt+X).",
        self.data.get("tray_click_activates", "True") == "True",
        self.mark_dirty,
    )
    self.cb_snippet_arrows = create_footer_cb(
        "↕ Snippet Arrows",
        "Show the ▲ ▶ ▼ paste buttons on snippet rows\n"
        "(insert at top / at cursor / at bottom)",
        self.data.get("snippet_arrows", "False") == "True",
        lambda checked: (
            self.data.update({"snippet_arrows": "True" if checked else "False"})
            or self.mark_dirty()
            or self.refresh_snippets_panel()
        ),
    )
    self.cb_silo_ticks = create_footer_cb(
        "✅ Silo Ticks",
        "Show the ✅ done-mark button when hovering a silo.\n"
        "Off by default — Ctrl+Shift+click a silo toggles its tick either way.",
        self.data.get("silo_ticks_enabled", "False") == "True",
        lambda checked: (
            self.data.update({"silo_ticks_enabled": "True" if checked else "False"})
            or self.mark_dirty()
            or self.refresh_temp_presets()
        ),
    )
    self.cb_ctrl_c = create_footer_cb(
        "📋 Ctrl+C Hides",
        "Copying with Ctrl+C also hides the window\n(copy & get back to work in one stroke)",
        self.data.get("ctrl_c_closes", "True") == "True",
        self.mark_dirty,
    )
    self.cb_lock_cursor = create_footer_cb(
        "🖱 Open at Cursor",
        "The hotkey opens the window at your mouse cursor",
        self.data.get("lock_to_cursor", "False") == "True",
        self.on_lock_cursor_toggled,
    )
    self.cb_customize_toolbar = create_footer_cb(
        "🧩 Customize Toolbar",
        "Drag the top-bar buttons to reorder them. Dashed boxes are\n"
        "flexible gaps — drop a button on either side to move it between\n"
        "the left / centre / right zones. Use the ↺ button (or right-click\n"
        "this text) to reset to the default order.",
        self.data.get("customize_toolbar", "False") == "True",
        self.on_customize_toolbar_toggled,
    )
    self.btn_topbar_visibility = _tr_button("Top bar button visibility", self._current_lang)
    _set_tr_tooltip(self.btn_topbar_visibility,
        "Choose which top-bar items appear in each editable width range.",
        self._current_lang)
    self.btn_topbar_visibility.clicked.connect(
        self.open_topbar_visibility_dialog)
    self.cb_numbox_tabs = create_footer_cb(
        "# Number Tabs",
        "Show numbered boxes instead of the project dropdown",
        self.data.get("numbox_tabs", "False") == "True",
        self._toggle_numbox_mode,
    )
    # Number-box geometry. With the project cap at 100 these are what keep
    # the row from running off the header, so they live beside the toggle.
    self.spin_numbox_per_row = QSpinBox()
    self.spin_numbox_per_row.setRange(1, 100)
    self.spin_numbox_per_row.setToolTip(tr(
        "How many number boxes per row before they wrap", self._current_lang))
    self.spin_numbox_per_row.setValue(self.numbox_per_row())
    self.spin_numbox_per_row.valueChanged.connect(
        lambda v: self._on_numbox_geometry_changed("numbox_per_row", v))
    self.spin_numbox_size = QSpinBox()
    self.spin_numbox_size.setRange(14, 40)
    self.spin_numbox_size.setSuffix(" px")
    self.spin_numbox_size.setToolTip(tr(
        "Size of one number box", self._current_lang))
    self.spin_numbox_size.setValue(self.numbox_button_size())
    self.spin_numbox_size.valueChanged.connect(
        lambda v: self._on_numbox_geometry_changed("numbox_btn_size", v))
    numbox_row = QHBoxLayout()
    numbox_row.setContentsMargins(0, 0, 0, 0)
    numbox_row.setSpacing(4)
    numbox_row.addWidget(_tr_label("Per row:", self._current_lang))
    numbox_row.addWidget(self.spin_numbox_per_row)
    numbox_row.addWidget(_tr_label("Size:", self._current_lang))
    numbox_row.addWidget(self.spin_numbox_size)
    numbox_row.addStretch(1)

    self.cb_window_presets = create_footer_cb(
        "🗔 Ctrl+Q Presets",
        "Add a 'Presets' page to the Ctrl+Q picker holding your own\n"
        "saved window positions (S saves, Del removes, 1-0 applies)",
        self.data.get("window_presets_enabled", "True") == "True",
        lambda checked: (
            self.data.update(
                {"window_presets_enabled": "True" if checked else "False"})
            or self.mark_dirty()
        ),
    )
    self.cb_files_dock = create_footer_cb(
        "🗂 Files Sidebar",
        "Keep the silo file panel docked as a collapsible sidebar on the\n"
        "side opposite the silo list, instead of a separate window.\n"
        "The 📁 button then opens and closes it.",
        self.data.get("file_panel_docked", "False") == "True",
        self._on_files_dock_toggled,
    )
    self.cb_toolbar_bottom = create_footer_cb(
        "⬇ Toolbar at Bottom",
        "Put the toolbar under the editor instead of above it.\n"
        "Same buttons, same order — only the side changes.",
        self.data.get("toolbar_position", "top") == "bottom",
        self.apply_toolbar_position,
    )
    self.cb_fast_zones = create_footer_cb(
        "⚡ Fast Ctrl+Q",
        "Skip the zone picker: every Ctrl+Q jumps straight to the next\n"
        "zone of the page chosen below and cycles through them",
        self.data.get("fancyzones_fast", "False") == "True",
        lambda checked: (
            self.data.update(
                {"fancyzones_fast": "True" if checked else "False"})
            or self.mark_dirty()
        ),
    )
    # T-1466 Duo/Quadro workspace switches.
    self.cb_workspace = create_footer_cb(
        "◫ Multi-pane workspace",
        "Duo/Quadro: show two or four Silos side by side.\n"
        "Shift+Alt+Q cycles Single → Duo → Duo vertical → Quadro.\n"
        "Shift+1..4 over a Silo row opens it in that pane.",
        self.data.get("workspace_enabled", "True") == "True",
        lambda checked: (
            self.data.update(
                {"workspace_enabled": "True" if checked else "False"})
            or self.mark_dirty()
            or self._workspace_apply_enabled(checked)
        ),
    )
    self.cb_workspace_expand = create_footer_cb(
        "⤢ Auto-expand on Shift+N",
        "Shift+1..4 grows the layout when the target pane does not\n"
        "exist yet (Single → Duo, Duo → Quadro)",
        self.data.get("workspace_auto_expand", "True") == "True",
        lambda checked: (
            self.data.update(
                {"workspace_auto_expand": "True" if checked else "False"})
            or self.mark_dirty()
        ),
    )
    self.cb_workspace_duo_v = create_footer_cb(
        "↕ Duo vertical by default",
        "The Duo layout stacks the two panes instead of placing them\n"
        "side by side",
        self.data.get("workspace_duo_vertical", "False") == "True",
        lambda checked: (
            self.data.update(
                {"workspace_duo_vertical": "True" if checked else "False"})
            or self.mark_dirty()
        ),
    )
    self.cb_fast_zone_page = QComboBox()
    self.cb_fast_zone_page.setToolTip(tr(
        "Which page Fast mode cycles through", self._current_lang))
    self._reload_fast_zone_pages()
    self.cb_fast_zone_page.currentIndexChanged.connect(
        self._on_fast_zone_page_changed)
    fast_row = QHBoxLayout()
    fast_row.setContentsMargins(0, 0, 0, 0)
    fast_row.setSpacing(4)
    fast_row.addWidget(_tr_label("Fast page:", self._current_lang))
    fast_row.addWidget(self.cb_fast_zone_page)
    fast_row.addStretch(1)

    self.btn_manage_presets = _tr_button("Manage presets", self._current_lang)
    _set_tr_tooltip(self.btn_manage_presets,
        "Reorder, rename, re-capture or delete your Ctrl+Q window presets",
        self._current_lang)
    self.btn_manage_presets.clicked.connect(self.open_window_presets)
    self.cb_customize_toolbar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    self.cb_customize_toolbar.customContextMenuRequested.connect(
        lambda _p: self.reset_toolbar_order())
    self.cb_silo_remember_scroll = create_footer_cb(
        "💾 Remember Silo Scroll Position",
        "Reopen a silo where you left off instead of at the top",
        self.data.get("silo_remember_scroll", "True") == "True",
        self.on_silo_remember_scroll_toggled,
    )
    self.cb_portable_backup = create_footer_cb(
        "💾 Auto Backup (.md)",
        "Mirror silos & snippets as Markdown files to Documents\\.fastprompter\\",
        self.data.get("portable_backup_enabled", "True") == "True",
        lambda checked: (
            self.data.update({"portable_backup_enabled": "True" if checked else "False"})
            or self.mark_dirty()
        ),
    )
    self.cb_wrap = create_footer_cb(
        "↩ Word Wrap",
        "Wrap long lines instead of scrolling horizontally",
        self.data.get("word_wrap", "True") == "True",
        self.on_wrap_toggled,
    )
    self.cb_line_heat = create_footer_cb(
        "🌡 Line Heat",
        "Tint lines you edited recently, cooling as they age.\n"
        "Shows at a glance where you have just been working.",
        self.data.get("line_heat", "False") == "True",
        lambda checked: (
            self.data.update({"line_heat": "True" if checked else "False"})
            or self.mark_dirty()
            or self.text_area.viewport().update()
        ),
    )
    self.cb_hover_line = create_footer_cb(
        "🖱 Hover Line",
        "Faintly brighten the line under the mouse cursor",
        self.data.get("hover_line", "True") == "True",
        lambda checked: (
            self.data.update({"hover_line": "True" if checked else "False"})
            or self.mark_dirty()
            or self.text_area.viewport().update()
        ),
    )
    self.cb_code_monospace = create_footer_cb(
        "⌨ Monospace Code",
        "Render `code` and ``` blocks in Consolas.\n"
        "Off: use the editor's own font instead.",
        self.data.get("code_monospace", "True") == "True",
        lambda checked: (
            self.data.update({"code_monospace": "True" if checked else "False"})
            or self.mark_dirty()
            or self._apply_code_font()
        ),
    )
    self.cb_line_numbers = create_footer_cb(
        "🔢 Line Numbers",
        "Show a line-number gutter\n(click it to place colored margin marks)",
        self.data.get("show_line_numbers", "False") == "True",
        self.set_line_numbers,  # routes through the single source of truth
    )
    self.cb_code_gutter = create_footer_cb(
        "🔢 Auto # on Code",
        "Auto-show line numbers inside ``` code blocks even when the gutter\n"
        "is off. Off by default so the Line Numbers toggle stays a clean on/off.",
        self.data.get("code_auto_gutter", "False") == "True",
        lambda checked: (
            self.data.update({"code_auto_gutter": "True" if checked else "False"})
            or self.mark_dirty()
            or self.text_area.update_line_number_area_width()
            or self.text_area.line_number_area.update()
        ),
    )
    # keep the header pin button in sync with the always-on-top checkbox
    self.cb_top.toggled.connect(
        lambda c: hasattr(self, "btn_pin_top") and self.btn_pin_top.setChecked(c))

    self.cb_line_marks = create_footer_cb(
        "🔴 Line Marks",
        "Enable click-to-mark in line numbers (Red dot, Yellow Rhombus, Blue square)",
        self.data.get("line_marks", "False") == "True",
        lambda checked: self.data.update({"line_marks": "True" if checked else "False"})
                        or self.mark_dirty()
                        or (self.text_area.line_number_area.update() if hasattr(self, "text_area") and hasattr(self.text_area, "line_number_area") else None)
    )

    self.cb_pack_coverage = create_footer_cb(
        "📦 Pack Coverage",
        "Visual indicators for bundled vs fresh requirements\n(subtle gutter marks; never alters text or files)",
        self.data.get("show_pack_coverage", "False") == "True",
        self.toggle_pack_coverage,
    )

    self.cb_token_count = create_footer_cb(
        "\ud83d\udd22 Token Counter",
        "Show an estimated input-token count beside the line count",
        self.data.get("show_token_count", "False") == "True",
        lambda checked: (
            self.data.update(
                {"show_token_count": "True" if checked else "False"})
            or self._update_token_count_label()
            or self.mark_dirty()
        ),
    )
    self.cb_token_mode = QComboBox()
    self.cb_token_mode.addItem(tr("chars", self._current_lang), "chars")
    self.cb_token_mode.addItem(tr("words", self._current_lang), "words")
    mode = self.data.get("token_mode", "chars")
    self.cb_token_mode.setCurrentIndex(1 if mode == "words" else 0)
    self.cb_token_mode.setToolTip(tr(
        "How the estimate is weighted: characters per token,\n"
        "or tokens per word", self._current_lang))
    self.cb_token_mode.currentIndexChanged.connect(self._on_token_mode_changed)
    self.spin_token_weight = QDoubleSpinBox()
    self.spin_token_weight.setRange(0.1, 20.0)
    self.spin_token_weight.setSingleStep(0.1)
    self.spin_token_weight.setDecimals(2)
    self.spin_token_weight.setToolTip(tr(
        "Chars per token (chars mode) or tokens per word (words mode).\n"
        "Defaults: 4.0 and 1.33", self._current_lang))
    try:
        self.spin_token_weight.setValue(float(self.data.get("token_weight", 4.0)))
    except (TypeError, ValueError):
        self.spin_token_weight.setValue(4.0)
    self.spin_token_weight.valueChanged.connect(self._on_token_weight_changed)
    token_row = QHBoxLayout()
    token_row.setContentsMargins(0, 0, 0, 0)
    token_row.setSpacing(4)
    token_row.addWidget(_tr_label("Tokens by:", self._current_lang))
    token_row.addWidget(self.cb_token_mode)
    token_row.addWidget(self.spin_token_weight)
    token_row.addStretch(1)

    # "\u2192 Ctrl+E Center" used to live here. It was the two-state face of
    # an alignment that is now chosen per line - title, rule and bullet
    # each on their own - in the Ctrl+E\u2026 dialog, and a checkbox has
    # nowhere to put right or justified. Two controls for one setting,
    # one of which could only ever tell half the truth. The ctrl_e_center
    # KEY is still read (see core/header.read_settings) so a profile
    # saved with it keeps its centring.
    self.cb_zebra = create_footer_cb(
        "🦓 Zebra Stripes",
        "Lightly shade every other line for readability",
        self.data.get("zebra_lines", "False") == "True",
        lambda checked: (
            self.data.update({"zebra_lines": "True" if checked else "False"})
            or self.text_area.viewport().update()
            or self.mark_dirty()
        ),
    )
    self.cb_hide_shortkeys = create_footer_cb(
        "⌨ Hide Key Hints",
        "Hide the F1-F10 shortcut labels on snippet buttons",
        self.data.get("hide_shortkeys", "False") == "True",
        self.on_hide_shortkeys_toggled,
    )
    # Text alignment combo
    self.lbl_align = _tr_label("Align:", self._current_lang)
    self.cb_align_combo = QComboBox()
    self.cb_align_combo.addItem(tr("Left", self._current_lang), "left")
    self.cb_align_combo.addItem(tr("Center", self._current_lang), "center")
    self.cb_align_combo.addItem(tr("Right", self._current_lang), "right")
    saved_align = self.data.get("text_align", "left")
    idx = self.cb_align_combo.findData(saved_align)
    if idx >= 0:
        self.cb_align_combo.setCurrentIndex(idx)
    self.cb_align_combo.currentIndexChanged.connect(self._on_align_changed)

    # How a pasted image lands. "Pill" is the collapsed golden chip you
    # can click to open; the other two are for people who want the raw
    # markdown or just the path.
    self.lbl_img_paste = _tr_label("Pasted image:", self._current_lang)
    self.cb_img_paste = QComboBox()
    self.cb_img_paste.addItem(tr("Pill (clickable)", self._current_lang), "pill")
    self.cb_img_paste.addItem(tr("Markdown link", self._current_lang), "link")
    self.cb_img_paste.addItem(tr("Plain path", self._current_lang), "path")
    self.cb_img_paste.setToolTip(tr(
        "Pill: ![](...) — collapses to a clickable chip\n"
        "Markdown link: [name](...) — plain link text\n"
        "Plain path: the file path on its own", self._current_lang))
    _idx = self.cb_img_paste.findData(self.data.get("image_paste_style", "pill"))
    if _idx >= 0:
        self.cb_img_paste.setCurrentIndex(_idx)
    self.cb_img_paste.currentIndexChanged.connect(
        lambda i: (self.data.update(
            {"image_paste_style": self.cb_img_paste.itemData(i) or "pill"})
            or self.mark_dirty()))

    # How a pasted text FILE lands: read its contents, or insert its path.
    # The default is the path because the operator asked for link-style
    # pastes; switching back to contents is one combo click away.
    self.lbl_text_file_paste = _tr_label("Paste", self._current_lang)
    self.cb_text_file_paste = QComboBox()
    self.cb_text_file_paste.addItem(
        tr("Insert Text", self._current_lang), "content")
    self.cb_text_file_paste.addItem(
        tr("Plain path", self._current_lang), "path")
    self.cb_text_file_paste.setToolTip(
        tr("Insert Text", self._current_lang) + " / "
        + tr("Plain path", self._current_lang))
    _before_style = self.data.get("text_file_paste_style")
    select_text_file_paste_style(self.cb_text_file_paste, self.data)
    if self.data.get("text_file_paste_style") != _before_style:
        self.mark_dirty()
    self.cb_text_file_paste.currentIndexChanged.connect(
        lambda i: (self.data.update(
            {"text_file_paste_style":
             self.cb_text_file_paste.itemData(i) or "path"})
            or self.mark_dirty()))

    # Silos down the side, or across the top as tabs.
    self.lbl_silo_mode = _tr_label("Silos:", self._current_lang)
    self.cb_silo_mode = QComboBox()
    self.cb_silo_mode.addItem(tr("Sidebar", self._current_lang), "sidebar")
    self.cb_silo_mode.addItem(tr("Horizontal tabs", self._current_lang), "tabs")
    self.cb_silo_mode.setToolTip(tr(
        "Sidebar: the usual column down the left\n"
        "Horizontal tabs: a strip above the editor — child silos have no\n"
        "room on a bar, so they move into the parent's right-click menu",
        self._current_lang))
    _idx = self.cb_silo_mode.findData(self.data.get("silo_tabs_mode", "sidebar"))
    if _idx >= 0:
        self.cb_silo_mode.setCurrentIndex(_idx)
    self.cb_silo_mode.currentIndexChanged.connect(
        lambda i: self.apply_silo_tabs_mode(
            (self.cb_silo_mode.itemData(i) or "sidebar") == "tabs"))

    # --- T-1494: Smart Links ------------------------------------------------
    # One compact section for the whole link system: what is recognised, what
    # the pointer does, and how Source view opens a link.
    self.lbl_source_link_click = _tr_label("Source click:", self._current_lang)
    self.cb_source_link_click = QComboBox()
    self.cb_source_link_click.addItem(
        tr("Single-click", self._current_lang), "Single-click")
    self.cb_source_link_click.addItem(
        tr("Ctrl+Click", self._current_lang), "Ctrl+Click")
    self.cb_source_link_click.setToolTip(tr(
        "Single-click: a click on a link in Source view opens it\n"
        "Ctrl+Click: only Ctrl+click opens it, so a plain click is free\n"
        "Alt+click always puts the caret inside a link without opening it",
        self._current_lang))
    _idx = self.cb_source_link_click.findData(
        str(self.data.get("source_link_click", "Single-click")))
    if _idx >= 0:
        self.cb_source_link_click.setCurrentIndex(_idx)
    self.cb_source_link_click.currentIndexChanged.connect(
        lambda i: (self.data.update(
            {"source_link_click": self.cb_source_link_click.itemData(i)
             or "Single-click"})
            or self.mark_dirty()))

    def _apply_smart_links(key, checked):
        """Store one Smart Links switch and push it to the Reading surface.

        T-1494: the switches live in the ONE settings authority, so Reading
        mode has to learn about a change at once -- not at the next render.
        """
        self.data.update({key: "True" if checked else "False"})
        self.mark_dirty()
        refresh = getattr(self, "refresh_preview_link_settings", None)
        if callable(refresh):
            refresh()

    self.cb_smart_links = create_footer_cb(
        "🔗 Smart Links",
        "Recognise links anywhere in a note: bare URLs, www hosts,\n"
        "mailto addresses, Markdown links and local files.\n"
        "Click one to open it, hover it to copy its destination.",
        self.data.get("smart_links_enabled", "True") == "True",
        lambda checked: _apply_smart_links("smart_links_enabled", checked),
    )
    self.cb_smart_links_copy = create_footer_cb(
        "📋 Copy on Hover",
        "Show a small Copy button next to the link under the pointer.\n"
        "It copies the destination only, query string and fragment included.",
        self.data.get("smart_links_copy_hover", "True") == "True",
        lambda checked: _apply_smart_links("smart_links_copy_hover", checked),
    )
    self.cb_smart_links_tooltip = create_footer_cb(
        "💡 Link Tooltips",
        "Show the destination of the link under the pointer.",
        self.data.get("smart_links_tooltip", "True") == "True",
        lambda checked: _apply_smart_links("smart_links_tooltip", checked),
    )
    self.cb_smart_links_feedback = create_footer_cb(
        "✅ Link Feedback",
        "Play the short confirmation sound when a link action runs.",
        self.data.get("smart_links_feedback", "True") == "True",
        lambda checked: _apply_smart_links("smart_links_feedback", checked),
    )

    self.cb_double_line = create_footer_cb(
        "⇕ Double-Space Lists",
        "With Auto-Bullet on, Enter after a list item adds a blank\n"
        "line before the next bullet — spaced, easy-to-read lists",
        self.data.get("bullet_double_line", "False") == "True",
        lambda checked: (
            self.data.update({"bullet_double_line": "True" if checked else "False"})
            or self.mark_dirty()
        ),
    )
    self.cb_bold_titles = create_footer_cb(
        "𝗕 Bold # Titles",
        "Bold the sidebar title of silos and snippets whose\n"
        "content starts with a '#' markdown header",
        self.data.get("bold_hash_titles", "True") == "True",
        lambda checked: (
            self.data.update({"bold_hash_titles": "True" if checked else "False"})
            or self.mark_dirty()
            or self.refresh_temp_presets()
            or self.refresh_snippets_panel()
            or self.refresh_archive_panel()
        ),
    )
    self.cb_silo_pinned_gap = create_footer_cb(
        "➖ Pinned Gap",
        "Show a visual separator between pinned and unpinned silos",
        self.data.get("silo_pinned_gap", "True") == "True",
        lambda checked: (
            self.data.update({"silo_pinned_gap": "True" if checked else "False"})
            or self.mark_dirty()
            or self.refresh_temp_presets()
            or self.refresh_snippets_panel()
        ),
    )
    self.cb_conceal = create_footer_cb(
        "👁 Hide Markup (Live)",
        "Obsidian-style Live Preview: hide **, *, __, ~~ and ` markers so\n"
        "the text reads as rendered. The line the caret is on still shows\n"
        "its markers, so it stays editable.",
        self.data.get("live_preview_conceal", "False") == "True",
        lambda checked: (
            self.data.update({"live_preview_conceal": "True" if checked else "False"})
            or self.mark_dirty()
            or self._apply_conceal_mode()
        ),
    )
    self.cb_hr_visual = create_footer_cb(
        "➖ Render HR Lines",
        "Render ---/***/___ dividers as crisp visual lines instead of raw text",
        self.data.get("hr_visual_line", "True") == "True",
        lambda checked: (
            self.data.update({"hr_visual_line": "True" if checked else "False"})
            or self.mark_dirty()
            or (getattr(self, "highlighter", None) and self.highlighter.update_hr_as_line(checked))
            or (hasattr(self, "text_area") and hasattr(self.text_area, "viewport") and self.text_area.viewport().update())
        ),
    )
    # Same key as the header editor's "follow last edit": the Ctrl+E header's
    # date + time are rewritten to the silo's last edit on every save.
    self.cb_header_follow = create_footer_cb(
        "🕒 Header follows last edit",
        "On: the date and time in Ctrl+E headers of the open silo move to\n"
        "its last edit, at the same moment the edit is saved.\n"
        "Off: the stamp stays where Ctrl+E put it.",
        self.data.get("ctrl_e_follow_edit", "False") == "True",
        lambda checked: (
            self.data.update({"ctrl_e_follow_edit": "True" if checked else "False"})
            or self.mark_dirty()
        ),
    )
    self.cb_date_rect = create_footer_cb(
        "📅 Show Date Widget",
        "Show a floating date and time rectangle in the top-right\n"
        "corner of the text editor",
        self.data.get("show_date_rect", "True") == "True",
        lambda checked: (
            self.data.update({"show_date_rect": "True" if checked else "False"})
            or self.mark_dirty()
        ),
    )
    self.cb_timer_minutes = create_footer_cb(
        "⏳ Timer Minutes",
        "Always show minutes in the top-right timer countdown\n"
        "(otherwise a long timer reads just '4d' or '2h')",
        self.data.get("timer_show_minutes", "False") == "True",
        lambda checked: (
            self.data.update(
                {"timer_show_minutes": "True" if checked else "False"})
            or self._update_timer_label()
            or self.mark_dirty()
        ),
    )
    self.cb_date_seconds = create_footer_cb(
        "⏱ Date Seconds",
        "Show seconds in the date widget (hh:mm:ss instead of hh:mm)",
        self.data.get("date_seconds", "True") == "True",
        lambda checked: (
            self.data.update({"date_seconds": "True" if checked else "False"})
            or self.mark_dirty()
        ),
    )
    self.cb_analog_clock = create_footer_cb(
        "🕒 Analog Clock",
        "Show a mini analog clock (hour + minute hands)\nnext to the date widget",
        self.data.get("analog_clock", "False") == "True",
        lambda checked: (
            self.data.update({"analog_clock": "True" if checked else "False"})
            or self.mark_dirty()
            or self._update_date_label()
        ),
    )
    self.cb_date_daypart = create_footer_cb(
        "🌞 Day Word",
        "Show the time-of-day word (Morning / Day / Evening / Night)\n"
        "after the clock in the date widget",
        profile_flag(self.data, "date_daypart"),
        lambda checked: (
            self.data.update({"date_daypart": "True" if checked else "False"})
            or self.mark_dirty()
            or self._update_date_label()
        ),
    )
    self.cb_date_emoji = create_footer_cb(
        "🎭 Emoji Day State",
        "Show an emoji (🌅/☀️/🌇/🌙) instead of the time-of-day word",
        profile_flag(self.data, "date_emoji"),
        lambda checked: (
            self.data.update({"date_emoji": "True" if checked else "False"})
            or self.mark_dirty()
            or self._update_date_label()
        ),
    )
    self.cb_date_text_month = create_footer_cb(
        "🔤 Text Month",
        "Show month as text instead of numbers (17 Jul instead of 17.07)",
        self.data.get("date_text_month", "False") == "True",
        lambda checked: (
            self.data.update({"date_text_month": "True" if checked else "False"})
            or self.mark_dirty()
            or self._update_date_label()
        ),
    )
    self.cb_date_ampm = create_footer_cb(
        "🕐 12-Hour Clock",
        "Show time as 09:05 PM instead of 21:05 — applies to the date\n"
        "widget, Ctrl+E headers and the end-of-line timestamp",
        self.data.get("date_ampm", "False") == "True",
        lambda checked: (
            self.data.update({"date_ampm": "True" if checked else "False"})
            or self.mark_dirty()
            or self._update_date_label()
        ),
    )
    self.cb_limit_gauges = create_footer_cb(
        "📊 AI Limit Gauges",
        "Show AI usage-limit bars (remaining quota per window) next to\n"
        "the timer. Auto-detects every Codex account, Claude and\n"
        "Antigravity install. Click the bars to refresh; hover for details.",
        self.data.get("limit_gauges",
                      self.data.get("codex_gauges", "False")) == "True",
        lambda checked: (
            self.data.update({"limit_gauges": "True" if checked else "False"})
            or self.mark_dirty()
            or self._update_date_label()
        ),
    )
    self.btn_limit_settings = _tr_button(
        "Limit settings…", self._current_lang)
    _set_tr_tooltip(self.btn_limit_settings,
        "Accounts, labels, providers and per-limit notifications",
        self._current_lang)
    self.btn_limit_settings.clicked.connect(
        self.open_limit_settings_dialog)
    self.cb_sound = create_footer_cb(
        "🔊 UI Sounds",
        "Play click sounds for buttons and actions.\n"
        "You can place your own .wav files in the 'sound' folder to override:\n"
        "• newbutton1.wav (New button)\n"
        "• savebutton1.wav (Save button)\n"
        "• button1.wav (Click/Silo)\n"
        "• button2.wav (Snippet)\n"
        "• tickbox1.wav (Checkbox)\n"
        "• delete1.wav (Delete)\n"
        "• clear1.wav (Clear)",
        self.data.get("sound_ui", "False") == "True",
        self.on_sound_toggled,
    )
    self.cb_typewriter = create_footer_cb(
        "⌨ Typewriter",
        "Play a typewriter tick for every typed character.\n"
        "Place 'type1.wav' in the 'sound' folder to use your own typing sound.",
        self.data.get("sound_typewriter", "False") == "True",
        self.on_typewriter_toggled,
    )
    # T-1244 master mute. Checkbox state is only an ECHO of
    # audio_global_muted: the hotkey writes the setting and calls
    # _sync_audio_mute_state(), which blocks the checkbox signal — both
    # entry points must land in on_audio_mute_toggled exactly once.
    # Checked == MUTED, and the adjacent state label says which — one
    # semantic everywhere, never "ON" meaning both mute and audio.
    self.cb_audio_mute = create_footer_cb(
        # T-1244 A3: canonical English source, NOT a pre-translated value.
        # create_footer_cb stamps `text` into `_en_text`, and the settings
        # retranslation pass re-derives the display text from that base —
        # storing a localized string there would make the label a one-way
        # trip once a real translation for this key exists.
        "🔇 Master Mute",
        "Global master mute for ALL sounds.\n"
        "Hotkey (default Ctrl+M) flips it from anywhere;\n"
        "this checkbox shows the current state.\n"
        "While muted only the mute/unmute confirmation cue is audible.",
        self.data.get("audio_global_muted", "False") == "True",
        self.on_audio_mute_toggled,
    )
    self.audio_mute_state_label = QLabel(
        tr("MUTED" if self.data.get("audio_global_muted", "False") == "True"
           else "SOUND ON", self._current_lang))
    self.audio_mute_state_label.setToolTip(tr(
        "Current master-mute state (toggled by hotkey or the checkbox)",
        self._current_lang))
    self.cb_trash_vision = create_footer_cb(
        "🗑 Trash Vision",
        "Show the Trash category for deleted snippets",
        self.data.get("trash_vision", "False") == "True",
        self.toggle_trash_vision,
    )
    self.cb_silo_color_box = create_footer_cb(
        "🎨 Silo Color Box",
        "Show the little clickable color box on '#' silos\n"
        "(click to cycle colors, right-click for the full picker)",
        self.data.get("silo_color_box", "True") == "True",
        lambda checked: (
            self.data.update({"silo_color_box": "True" if checked else "False"})
            or self.mark_dirty()
            or self.refresh_temp_presets()
        ),
    )
    self.cb_new_silo_paste_clipboard = create_footer_cb(
        "📋 Paste clipboard into new silo",
        "When NEW creates a silo, immediately copy the current TEXT\n"
        "clipboard contents into that newly created silo.\n"
        "Template (middle-click) NEW keeps its chosen template text\n"
        "and is never overwritten by the clipboard.",
        self.data.get("new_silo_paste_clipboard", "False") == "True",
        lambda checked: (
            self.data.update({
                "new_silo_paste_clipboard": "True" if checked else "False"})
            or self.mark_dirty()
        ),
    )
    self.cb_silo_random_color_on_new = create_footer_cb(
        "🎲 Random silo color on NEW",
        "When Silo Color Box is enabled, automatically give every newly\n"
        "created silo a random palette color. Does nothing while the\n"
        "Silo Color Box option is off.",
        self.data.get("silo_random_color_on_new", "False") == "True",
        lambda checked: (
            self.data.update({
                "silo_random_color_on_new": "True" if checked else "False"})
            or self.mark_dirty()
        ),
    )

    div_row = QHBoxLayout()
    div_row.setContentsMargins(0, 0, 0, 0)
    div_row.setSpacing(4)
    lbl_div = _tr_label("Line button gaps:", getattr(self, "_current_lang", "EN"))
    lbl_div._en_text = "Line button gaps:"
    lbl_div.setToolTip(tr(
        "Blank lines the Line button and the toolbar divider put around ---.\n"
        "Ctrl+W does NOT read these - it has its own per-scenario spacing in\n"
        "the Ctrl+W... dialog, which is why changing these here did nothing.",
        getattr(self, "_current_lang", "EN")))
    div_row.addWidget(lbl_div)
    self.spin_div_before = QSpinBox()
    self.spin_div_before.setRange(0, 6)
    self.spin_div_before.setToolTip(tr("Lines before ---", getattr(self, "_current_lang", "EN")))
    try:
        self.spin_div_before.setValue(int(self.data.get("divider_lines_before", 2)))
    except (TypeError, ValueError):
        self.spin_div_before.setValue(2)
    self.spin_div_before.valueChanged.connect(
        lambda v: (self.data.update({"divider_lines_before": str(v)}), self.mark_dirty())
    )
    div_row.addWidget(self.spin_div_before)
    self.spin_div_after = QSpinBox()
    self.spin_div_after.setRange(1, 6)
    self.spin_div_after.setToolTip(tr("Lines after --- (before the fresh bullet)", getattr(self, "_current_lang", "EN")))
    try:
        self.spin_div_after.setValue(int(self.data.get("divider_lines_after", 3)))
    except (TypeError, ValueError):
        self.spin_div_after.setValue(3)
    self.spin_div_after.valueChanged.connect(
        lambda v: (self.data.update({"divider_lines_after": str(v)}), self.mark_dirty())
    )
    div_row.addWidget(self.spin_div_after)
    div_row.addStretch(1)

    # ── Smart Ctrl+W — open full dialog ──
    ctrlw_btn_row = QHBoxLayout()
    ctrlw_btn_row.setContentsMargins(0, 0, 0, 0)
    ctrlw_btn_row.setSpacing(4)
    self.btn_ctrlw_settings = _tr_button("Ctrl+W…", getattr(self, "_current_lang", "EN"))
    _set_tr_tooltip(self.btn_ctrlw_settings,
        "Configure Smart Ctrl+W behavior per context scenario:\n"
        "• Divider insertion and bullet\n"
        "• Blank-line spacing (global or per scenario)\n"
        "• Action when pressing on an existing divider",
        getattr(self, "_current_lang", "EN"))
    self.btn_ctrlw_settings.clicked.connect(self.open_ctrlw_settings)
    ctrlw_btn_row.addWidget(self.btn_ctrlw_settings)
    self.btn_altw_settings = _tr_button("Alt+W…", getattr(self, "_current_lang", "EN"))
    _set_tr_tooltip(self.btn_altw_settings,
        "Alt+W is Ctrl+W turned around: the new point goes ABOVE the\n"
        "line you are on and the existing text moves down.\n"
        "Same settings, kept separately so the two directions can be\n"
        "tuned apart.",
        getattr(self, "_current_lang", "EN"))
    self.btn_altw_settings.clicked.connect(self.open_altw_settings)
    ctrlw_btn_row.addWidget(self.btn_altw_settings)
    ctrlw_btn_row.addStretch(1)

    files_row = QHBoxLayout()
    files_row.setContentsMargins(0, 0, 0, 0)
    files_row.setSpacing(4)
    self.btn_files_root = QPushButton(tr("Files Folder…", getattr(self, "_current_lang", "EN")))
    self.btn_files_root.setToolTip(tr(
        "Choose where silo file containers are stored.\n"
        "Default: data/files next to the app.",
        getattr(self, "_current_lang", "EN")))
    self.btn_files_root.clicked.connect(self.pick_files_root)
    files_row.addWidget(self.btn_files_root)
    btn_files_root_reset = QPushButton("↺")
    btn_files_root_reset.setToolTip(tr("Reset silo files location to the default data/files", getattr(self, "_current_lang", "EN")))
    btn_files_root_reset.setFixedWidth(24)
    btn_files_root_reset.clicked.connect(self.reset_files_root)
    files_row.addWidget(btn_files_root_reset)

    def _viewer_caption():
        lang = getattr(self, "_current_lang", "EN")
        mode = self.data.get("image_viewer_mode", "system")
        exe = self.data.get("image_viewer_path", "")
        if mode == "custom" and exe:
            return os.path.basename(exe)
        if mode == "internal":
            return tr("Built-in", lang)
        return tr("System default", lang)

    self._image_viewer_caption = _viewer_caption
    self.btn_image_viewer = QPushButton(
        f"🖼 {_viewer_caption()}")
    _set_tr_tooltip(
        self.btn_image_viewer,
        "Image Viewer\n"
        "Which program opens images from links and silo files:\n"
        "the Windows default, a program you pick, or the built-in preview.",
        getattr(self, "_current_lang", "EN"))

    def _pick_image_viewer():
        from PyQt6.QtWidgets import QFileDialog, QMenu
        lang = getattr(self, "_current_lang", "EN")
        menu = QMenu(self.btn_image_viewer)
        mode = self.data.get("image_viewer_mode", "system")

        def _set(new_mode, exe=None):
            self.data["image_viewer_mode"] = new_mode
            if exe is not None:
                self.data["image_viewer_path"] = exe
            self.mark_dirty()
            self.btn_image_viewer.setText(f"🖼 {_viewer_caption()}")

        def _choose():
            if hasattr(self, "_increment_focus_lock"):
                self._increment_focus_lock()
            try:
                exe, _ = QFileDialog.getOpenFileName(
                    self, tr("Choose image viewer", lang),
                    self.data.get("image_viewer_path", "") or "C:/Program Files",
                    "Programs (*.exe)")
            finally:
                if hasattr(self, "_decrement_focus_lock"):
                    self._decrement_focus_lock()
            if exe:
                _set("custom", os.path.normpath(exe))

        for key, label, fn in (
                ("system", tr("System default app", lang), lambda: _set("system")),
                ("custom", tr("Choose program…", lang), _choose),
                ("internal", tr("Built-in preview", lang), lambda: _set("internal"))):
            act = menu.addAction(label, fn)
            act.setCheckable(True)
            act.setChecked(key == mode)
        menu.exec(self.btn_image_viewer.mapToGlobal(
            self.btn_image_viewer.rect().bottomLeft()))

    self.btn_image_viewer.clicked.connect(_pick_image_viewer)
    files_row.addWidget(self.btn_image_viewer)
    files_row.addStretch(1)

    retention_row = QHBoxLayout()
    retention_row.setContentsMargins(0, 0, 0, 0)
    retention_row.setSpacing(6)
    retention_lbl = QLabel(tr("Silo bundle retention (versions)", getattr(self, "_current_lang", "EN")))
    self.spin_bundle_retention = QSpinBox()
    self.spin_bundle_retention.setRange(1, 50)
    try:
        self.spin_bundle_retention.setValue(int(self.data.get("silo_bundle_keep_versions", 5)))
    except (TypeError, ValueError):
        self.spin_bundle_retention.setValue(5)
    self.spin_bundle_retention.valueChanged.connect(
        lambda v: (self.data.update({"silo_bundle_keep_versions": str(v)}), self.mark_dirty())
    )
    self.spin_bundle_retention.setToolTip(tr(
        "How many recent bundle archives to keep per silo in its exports folder (1–50). Older archives are pruned after packing.",
        getattr(self, "_current_lang", "EN")))
    retention_row.addWidget(retention_lbl)
    retention_row.addWidget(self.spin_bundle_retention)
    retention_row.addStretch(1)

    dev_row = QHBoxLayout()
    dev_row.setContentsMargins(0, 0, 0, 0)
    dev_row.setSpacing(4)
    self.btn_set_defaults = _tr_button("Set Defaults from Current", getattr(self, "_current_lang", "EN"))
    self.btn_set_defaults.setToolTip(tr(
        "Developer tool: stamp current UI settings, themes, sounds and presets\n"
        "as repo base DEFAULT_PROFILE (excludes personal notes, text and silos).",
        getattr(self, "_current_lang", "EN")))

    def _on_set_defaults_clicked():
        from tools.set_default_from_current import (
            apply_bake_plan,
            build_bake_plan,
            is_frozen_build,
            snapshot_defaults_from_window,
        )
        lang = getattr(self, "_current_lang", "EN")
        if is_frozen_build():
            # SRC-029 §15: a onefile EXE must never pretend it can mutate
            # repository defaults.
            QMessageBox.information(
                self,
                tr("Set Defaults from Current", lang),
                tr("Set Defaults from Current edits repository source and is "
                   "available in\nsource development builds only. The "
                   "packaged build cannot change\nrepository defaults.", lang),
            )
            return
        try:
            plan = build_bake_plan(snapshot_defaults_from_window(self))
        except Exception as e:
            QMessageBox.critical(
                self, tr("Update Failed", lang), str(e))
            return
        # SRC-029 §12/§6: live snapshot first, bounded diff shown BEFORE any
        # write, explicit Apply required; a cancelled preview never writes.
        if not confirm_bake_plan(plan, self, lang):
            return
        try:
            res = apply_bake_plan(plan)
            QMessageBox.information(
                self,
                tr("Defaults Updated", lang),
                tr("Baked %d settings into DEFAULT_PROFILE.\n\n"
                   "Roundtrip verified: %s", lang)
                % (res.get("keys_count", 0), res.get("roundtrip_equal")),
            )
        except Exception as e:
            QMessageBox.critical(
                self, tr("Update Failed", lang), str(e))

    self.btn_set_defaults.clicked.connect(_on_set_defaults_clicked)
    try:
        from tools.set_default_from_current import is_frozen_build
        _frozen = is_frozen_build()
    except Exception:
        # tools/ may not be packaged into the onefile build: detect the frozen
        # runtime without it, so the dev button still cannot pretend.
        import sys as _sys
        _frozen = bool(getattr(_sys, "frozen", False)
                       or hasattr(_sys, "nuitka_version")
                       or "__compiled__" in globals())
    if _frozen:
        self.btn_set_defaults.setEnabled(False)
        self.btn_set_defaults.setToolTip(
            tr("Source development build only",
               getattr(self, "_current_lang", "EN")))
    dev_row.addWidget(self.btn_set_defaults)

    self.btn_exit_app = QPushButton(tr("Exit FastPrompter", getattr(self, "_current_lang", "EN")))
    self.btn_exit_app._en_text = "Exit FastPrompter"
    self.btn_exit_app.setToolTip(tr(
        "Exit FastPrompter (Ctrl+Alt+Shift+Q)\nSave all data and quit application.",
        getattr(self, "_current_lang", "EN")))
    self.btn_exit_app.clicked.connect(self.quit_app)
    dev_row.addWidget(self.btn_exit_app)
    dev_row.addStretch(1)

    vol_row = QHBoxLayout()
    vol_row.setContentsMargins(0, 0, 0, 0)
    vol_row.setSpacing(4)
    _lbl_vol = _tr_label("Volume:", getattr(self, "_current_lang", "EN"))
    _lbl_vol._en_text = "Volume:"
    vol_row.addWidget(_lbl_vol)
    vol_row.addWidget(self.spin_volume)
    vol_row.addStretch(1)

    # Sound settings button
    self.btn_sound_settings = QPushButton(tr("Sound Settings...", getattr(self, "_current_lang", "EN")))
    self.btn_sound_settings.clicked.connect(self.open_sound_settings_dialog)
    self.btn_sound_settings._en_text = "Sound Settings..."
    _sound_btn_tip = ("Every sound the app makes: pick the file, the volume "
                      "and whether it plays at all, per event")
    self.btn_sound_settings.setToolTip(
        tr(_sound_btn_tip, getattr(self, "_current_lang", "EN")))
    self.btn_sound_settings._en_tooltip = _sound_btn_tip

    # CS 1.6 UI style checkbox
    self.cb_cs_style = create_footer_cb(
        "CS 1.6 UI Style",
        "Use Counter-Strike 1.6 style sounds for silo interactions:\n"
        "• Hover: buttonrollover.wav\n"
        "• Click: buttonclick.wav\n"
        "• Release: buttonclickrelease.wav",
        self.data.get("cs_style", "False") == "True",
        self.on_cs_style_toggled,
    )
    self.cb_cs_style._en_text = "CS 1.6 UI Style"
    self.cb_cs_style._en_tooltip = "Use Counter-Strike 1.6 style sounds for silo interactions:\n• Hover: buttonrollover.wav\n• Click: buttonclick.wav\n• Release: buttonclickrelease.wav"

    self.spin_cursor_blink = QSpinBox()
    self.spin_cursor_blink.setRange(0, 2000)
    self.spin_cursor_blink.setSingleStep(50)
    self.spin_cursor_blink.setSuffix(" ms")
    self.spin_cursor_blink.setSpecialValueText(tr("No blink", self._current_lang))
    self.spin_cursor_blink.setToolTip(tr(
        "Cursor blink cycle (ms). 0 = solid, no blink.\n"
        "Default: 530 on Windows.", self._current_lang))
    try:
        self.spin_cursor_blink.setValue(int(self.data.get("cursor_blink_ms",
                                       QApplication.cursorFlashTime())))
    except (TypeError, ValueError):
        self.spin_cursor_blink.setValue(530)
    self.spin_cursor_blink.valueChanged.connect(self._on_cursor_blink_changed)
    blink_row = QHBoxLayout()
    blink_row.setContentsMargins(0, 0, 0, 0)
    blink_row.setSpacing(4)
    blink_row.addWidget(_tr_label("Cursor blink:", self._current_lang))
    blink_row.addWidget(self.spin_cursor_blink)
    blink_row.addStretch(1)

    hdr_row = QHBoxLayout()
    hdr_row.setContentsMargins(0, 0, 0, 0)
    hdr_row.setSpacing(4)
    lbl_hdr = _tr_label("Header Fmt:", getattr(self, "_current_lang", "EN"))
    lbl_hdr._en_text = "Header Fmt:"
    lbl_hdr.setToolTip(tr(
        "Template for the Ctrl+E header.\n"
        "{text} — the line's text\n{time} — timestamp\n"
        "{state} — Morning / Day / Evening / Night\n"
        "Markdown markers (** __ etc.) are yours to add or drop.",
        getattr(self, "_current_lang", "EN")))
    hdr_row.addWidget(lbl_hdr)
    self.le_hdr_fmt = QLineEdit()
    self.le_hdr_fmt.setPlaceholderText("{text} ({time})")
    self.le_hdr_fmt.setText(self.data.get("ctrl_e_format", "{text} ({time})"))
    self.le_hdr_fmt.textChanged.connect(
        lambda v: (self.data.update({"ctrl_e_format": v}), self.mark_dirty())
    )
    hdr_row.addWidget(self.le_hdr_fmt)
    btn_hdr_edit = _tr_button("Edit…", getattr(self, "_current_lang", "EN"))
    _set_tr_tooltip(btn_hdr_edit, "Open the header format editor (placeholders, presets, live preview)", getattr(self, "_current_lang", "EN"))
    # T-1639: translated labels vary in length ("Muuda…", "Редактировать…");
    # a fixed 44 px clipped them. Let the button take its text size hint.
    btn_hdr_edit.setMinimumWidth(44)
    btn_hdr_edit.clicked.connect(self.open_header_format_editor)
    hdr_row.addWidget(btn_hdr_edit)


    def _pair_captions(items):
        """Join each "Caption:" label with the control right after it.

        Cards put every item on its own line; a bare caption there would sit
        alone above its spin box / combo. Only short, non-wrapping labels
        ending in ":" count as captions - help text and status labels keep
        their own line.
        """
        out = []
        i = 0
        while i < len(items):
            item = items[i]
            nxt = items[i + 1] if i + 1 < len(items) else None
            caption = (getattr(item, "_en_text", None)
                       or (item.text() if isinstance(item, QLabel) else ""))
            if (isinstance(item, QLabel) and not item.wordWrap()
                    and str(caption).rstrip().endswith(":")
                    and nxt is not None and not isinstance(nxt, QLabel)):
                row = QHBoxLayout()
                row.setContentsMargins(0, 0, 0, 0)
                row.setSpacing(4)
                row.addWidget(item)
                if isinstance(nxt, QLayout):
                    row.addLayout(nxt)
                else:
                    row.addWidget(nxt)
                row.addStretch(1)
                out.append(row)
                i += 2
                continue
            out.append(item)
            i += 1
        return out

    def _settings_group(title, items, min_width=0):
        """A compact titled box of related controls.

        Each group keeps its own content height, including when a neighbouring
        group needs more rows. Controls wrap inside the available width.
        """
        box = _SettingsGroupBox()
        box.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        box.setObjectName("SettingsGroup")
        # Card + header QSS lives in the one app-level stylesheet now
        # (settings_group_qss(), T-1639); a per-widget setStyleSheet call
        # costs a full subtree re-polish, 63 of them per first open.
        col = QVBoxLayout(box)
        col.setContentsMargins(4, 2, 4, 3)
        col.setSpacing(2)
        col.setAlignment(Qt.AlignmentFlag.AlignTop)

        header = _tr_label(title, self._current_lang)
        header._en_text = title
        header.setObjectName("SettingsGroupHeader")
        header.setFixedHeight(16)
        header.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        col.addWidget(header)

        inner = flow_widget(_pair_captions(items), h_spacing=8, v_spacing=3,
                            one_per_line=True)
        if min_width:
            inner.setMinimumWidth(min_width)
        col.addWidget(inner)

        box._inner = inner
        box._chrome_h = header.height() + col.spacing() + 5
        policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        box.setSizePolicy(policy)
        box._weight = len(items)
        return box

    # --- UI gaps: silo spacing + splitter handle width ---
    gap_row = QHBoxLayout()
    gap_row.setContentsMargins(0, 0, 0, 0)
    gap_row.setSpacing(4)
    lbl_gap = _tr_label("UI Gaps:", self._current_lang)
    lbl_gap.setStyleSheet("color: #808080;")
    gap_row.addWidget(lbl_gap)

    self.spin_silo_gap = QSpinBox()
    self.spin_silo_gap.setRange(0, 50)
    self.spin_silo_gap.setToolTip(tr("Silo Gap Height", self._current_lang))
    try:
        self.spin_silo_gap.setValue(int(self.data.get("silo_gap_height", 8)))
    except (TypeError, ValueError):
        self.spin_silo_gap.setValue(8)

    def _update_gap(v):
        self.data.update({"silo_gap_height": str(v)})
        if hasattr(self, "silo_gap_widget"):
            self.silo_gap_widget.setFixedHeight(v)
        if hasattr(self, "sections_gap_widget"):
            self.sections_gap_widget.setFixedHeight(v)
        self.mark_dirty()
        # user-defined gaps (T-590) share this height, so repaint them too
        if self.data.get("silo_gaps"):
            self.refresh_temp_presets()

    self.spin_silo_gap.valueChanged.connect(_update_gap)
    gap_row.addWidget(self.spin_silo_gap)

    self.spin_drag_width = QSpinBox()
    self.spin_drag_width.setRange(1, 50)
    self.spin_drag_width.setToolTip(tr("Splitter Handle Width", self._current_lang))
    try:
        self.spin_drag_width.setValue(int(self.data.get("splitter_width", 1)))
    except (TypeError, ValueError):
        self.spin_drag_width.setValue(1)

    def _update_drag(v):
        self.data.update({"splitter_width": str(v)})
        if hasattr(self, "splitter"):
            self.splitter.setHandleWidth(v)
        self.mark_dirty()

    self.spin_drag_width.valueChanged.connect(_update_drag)
    gap_row.addWidget(self.spin_drag_width)
    gap_row.addStretch(1)

    # --- T-591: mirror silo text onto disk ---
    sync_row = QHBoxLayout()
    sync_row.setSpacing(4)
    lbl_sync = _tr_label("Sync to disk:", self._current_lang)
    lbl_sync.setStyleSheet("color: #808080;")
    sync_row.addWidget(lbl_sync)

    self.combo_sync_mode = QComboBox()
    # item text is honest about scope; itemData stays the persisted token so
    # every existing profile's stored value keeps resolving unchanged.
    self.combo_sync_mode.addItem(tr("Off", self._current_lang), "Off")
    self.combo_sync_mode.addItem(tr("Current Silo", self._current_lang), "Silo")
    self.combo_sync_mode.addItem(
        tr("Current project (this category)", self._current_lang), "Hierarchy")
    self.combo_sync_mode.addItem(
        tr("All projects", self._current_lang), "All")
    self.combo_sync_mode.setToolTip(tr(
        "Off: no mirror.\n"
        "Current Silo: keep a copy of the active silo on disk.\n"
        "Current project: mirror every silo of the ACTIVE project, children\n"
        "  in subfolders. Other projects are not included.\n"
        "All projects: mirror every silo of every visible project, one\n"
        "  folder per project; children nest inside the current project only.\n"
        "One-way (app to disk) — files are never read back or deleted.",
        self._current_lang))
    mode_now = self.data.get("sync_mode", "Off")
    _mode_idx = self.combo_sync_mode.findData(mode_now)
    if _mode_idx < 0:
        _mode_idx = 0          # unknown/legacy value: Off, and say so next save
    self.combo_sync_mode.setCurrentIndex(_mode_idx)
    self.combo_sync_mode.currentIndexChanged.connect(
        lambda _i: (self.data.update(
                        {"sync_mode": self.combo_sync_mode.currentData()}),
                    self.mark_dirty(),
                    self.sync_to_disk(force=True)))
    sync_row.addWidget(self.combo_sync_mode)

    self.btn_sync_path = _tr_button("Folder…", self._current_lang)
    self.btn_sync_path.setToolTip(self.data.get("sync_path", "") or tr("No folder chosen", self._current_lang))

    def _pick_sync_path():
        self.ignore_focus_loss = True
        try:
            d = QFileDialog.getExistingDirectory(
                self, tr("Choose sync folder", self._current_lang),
                self.data.get("sync_path", "") or "")
        finally:
            self.ignore_focus_loss = False
        if d:
            self.data.update({"sync_path": d})
            self.btn_sync_path.setToolTip(d)
            self.mark_dirty()
            self.sync_to_disk(force=True)

    self.btn_projects_mgr = _tr_button("Projects…", self._current_lang)
    _set_tr_tooltip(self.btn_projects_mgr,
        "Choose which projects appear in the tab list", self._current_lang)
    self.btn_projects_mgr.clicked.connect(self.open_projects_manager)
    sync_row.addWidget(self.btn_projects_mgr)
    self.btn_sync_path.clicked.connect(_pick_sync_path)
    sync_row.addWidget(self.btn_sync_path)
    sync_row.addStretch(1)

    # --- hover line + line heat tuning ---
    lbl_heat = _tr_label("Line tint:", self._current_lang)
    lbl_heat.setStyleSheet("color: #808080;")

    def _pct_spin(key, default, tip, suffix="%"):
        spin = QSpinBox()
        spin.setRange(1, 60)
        spin.setSuffix(suffix)
        spin.setToolTip(tr(tip, self._current_lang))
        try:
            spin.setValue(int(self.data.get(key, default)))
        except (TypeError, ValueError):
            spin.setValue(default)

        def _upd(v):
            self.data.update({key: str(v)})
            self.mark_dirty()
            self.text_area.viewport().update()

        spin.valueChanged.connect(_upd)
        return spin

    self.spin_hover_opacity = _pct_spin(
        "hover_line_opacity", 10, "Hover line opacity")
    self.spin_heat_strength = _pct_spin(
        "line_heat_strength", 18, "Line heat strength")

    self.spin_heat_minutes = QSpinBox()
    self.spin_heat_minutes.setRange(1, 43200)
    self.spin_heat_minutes.setSuffix(tr(" min", self._current_lang))
    self.spin_heat_minutes.setToolTip(tr(
        "How long a line stays tinted after you edit it", self._current_lang))
    try:
        self.spin_heat_minutes.setValue(int(self.data.get("line_heat_minutes", 1440)))
    except (TypeError, ValueError):
        self.spin_heat_minutes.setValue(1440)

    def _upd_minutes(v):
        self.data.update({"line_heat_minutes": str(v)})
        self.mark_dirty()
        self.text_area.viewport().update()

    self.spin_heat_minutes.valueChanged.connect(_upd_minutes)

    self.cb_heat_palette = QComboBox()
    self.cb_heat_palette.setToolTip(tr(
        "Colour spectrum for edited lines.\nAuto follows the theme accent.",
        self._current_lang))
    for label, val in (("Warm", "warm"), ("Cool", "cool"), ("Auto", "accent")):
        self.cb_heat_palette.addItem(tr(label, self._current_lang), val)
    cur_pal = self.data.get("line_heat_palette", "warm")
    pal_idx = self.cb_heat_palette.findData(cur_pal)
    if pal_idx >= 0:
        self.cb_heat_palette.setCurrentIndex(pal_idx)

    def _upd_pal(i):
        self.data.update({"line_heat_palette": self.cb_heat_palette.itemData(i)})
        self.mark_dirty()
        self.text_area.viewport().update()

    self.cb_heat_palette.currentIndexChanged.connect(_upd_pal)

    self.btn_hover_colour = _tr_button("Hover colour", self._current_lang)
    _set_tr_tooltip(self.btn_hover_colour,
        "Pick the hover highlight colour.\n"
        "Right-click to go back to following the theme.",
        self._current_lang)
    self.btn_hover_colour.clicked.connect(self.pick_hover_colour)
    self.btn_hover_colour.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    self.btn_hover_colour.customContextMenuRequested.connect(
        lambda _p: self.reset_hover_colour())

    # --- typecheck (typo checker): dictionary underlines, default OFF ---
    self.cb_typo_check = create_footer_cb(
        "✏ Typo check (dictionary)",
        "Underline words the built-in dictionary does not know, with "
        "right-click suggestions and an 'add to dictionary' entry.\n"
        "Off by default. Smart skips: code fences, URLs, identifiers, "
        "acronyms; non-Latin scripts are only judged once the "
        "dictionary covers them.",
        self.data.get("typo_check_enabled", "False") == "True",
        lambda checked: (self.data.update(
            {"typo_check_enabled": "True" if checked else "False"})
            or self.mark_dirty()
            or self._typo_check_tick()),
    )
    self.btn_typo_colour = QPushButton(tr("Underline colour", self._current_lang))
    self.btn_typo_colour.setToolTip(tr(
        "Pick the colour of the typo underlines", self._current_lang))
    self.btn_typo_colour.clicked.connect(self.pick_typo_colour)
    self.btn_typo_colour._en_text = "Underline colour"
    self.btn_typo_colour._en_tooltip = "Pick the colour of the typo underlines"
    self.btn_typo_clear = QPushButton(tr("Clear my words", self._current_lang))
    self.btn_typo_clear.setToolTip(tr(
        "Forget every word you added to the dictionary", self._current_lang))
    self.btn_typo_clear.clicked.connect(self.clear_typo_words)
    self.btn_typo_clear._en_text = "Clear my words"
    self.btn_typo_clear._en_tooltip = "Forget every word you added to the dictionary"

    # --- passed events: the date counter turns red when a set event's
    # time has passed and was not acknowledged (colour is user-pickable)
    self.cb_passed_alert = create_footer_cb(
        "⚠ Passed-event alert",
        "Colour the date/time counter when a calendar event's time has "
        "passed and was not acknowledged — so a missed event is not "
        "forgotten. Right-click the date label to clear it.",
        self.data.get("passed_alert_enabled", "True") == "True",
        lambda checked: (self.data.update(
            {"passed_alert_enabled": "True" if checked else "False"})
            or self.mark_dirty()
            or self._apply_date_alert_style()),
    )
    self.btn_passed_colour = QPushButton(
        tr("Alert colour", self._current_lang))
    self.btn_passed_colour.setToolTip(tr(
        "Colour of the date counter when an event has passed\n"
        "(right-click to reset to the default red)", self._current_lang))
    self.btn_passed_colour.clicked.connect(self.pick_passed_colour)
    self.btn_passed_colour.setContextMenuPolicy(
        Qt.ContextMenuPolicy.CustomContextMenu)
    self.btn_passed_colour.customContextMenuRequested.connect(
        lambda _p: self.reset_passed_colour())
    self.btn_passed_colour._en_text = "Alert colour"
    self.btn_passed_colour._en_tooltip = (
        "Colour of the date counter when an event has passed\n"
        "(right-click to reset to the default red)")

    # --- Sync-Project settings: include/exclude + live behaviour -------
    self.cb_sync_recursive = create_footer_cb(
        "📁 Include subfolders",
        "Watch the whole folder tree (on) or only the top folder (off)",
        self.data.get("sync_recursive", "True") == "True",
        self._save_sync_recursive,
    )
    self.cb_sync_live = create_footer_cb(
        "👁 Watch live",
        "Apply external file changes in real time. Off: the folder is "
        "only read when you convert or re-scan the project.",
        self.data.get("sync_live_watch", "True") == "True",
        lambda checked: (self.data.update(
            {"sync_live_watch": "True" if checked else "False"})
            or self.mark_dirty()
            or self._start_project_watcher()),
    )
    self.spin_sync_max_kb = QSpinBox()
    self.spin_sync_max_kb.setRange(8, 10240)
    self.spin_sync_max_kb.setSuffix(" KB")
    self.spin_sync_max_kb.setToolTip(tr(
        "Files larger than this are not synced", self._current_lang))
    try:
        self.spin_sync_max_kb.setValue(int(self.data.get("sync_max_kb", "512")))
    except (TypeError, ValueError):
        self.spin_sync_max_kb.setValue(512)

    def _upd_sync_max(v):
        self.data.update({"sync_max_kb": str(v)})
        if self._sync_config():
            self._rescan_project_sync()
        self.mark_dirty()

    self.spin_sync_max_kb.valueChanged.connect(_upd_sync_max)
    lbl_sync_max = _tr_label("Max file size:", self._current_lang)
    lbl_sync_max._en_text = "Max file size:"

    self.ed_sync_include = QLineEdit(self.data.get("sync_include", ""))
    self.ed_sync_include.setPlaceholderText(".txt .md .py .js …")
    self.ed_sync_include.setToolTip(tr(
        "File extensions treated as text, separated by spaces or commas",
        self._current_lang))
    self.ed_sync_include.setMaximumWidth(360)
    self.ed_sync_include.editingFinished.connect(self._save_sync_include)
    self.ed_sync_include._en_tooltip = (
        "File extensions treated as text, separated by spaces or commas")
    lbl_sync_inc = _tr_label("Include extensions:", self._current_lang)
    lbl_sync_inc._en_text = "Include extensions:"

    self.ed_sync_exclude = QLineEdit(self.data.get("sync_exclude", ""))
    self.ed_sync_exclude.setPlaceholderText("node_modules, .git, *.min.js …")
    self.ed_sync_exclude.setToolTip(tr(
        "Names or patterns never synced: directories by name, files via "
        "wildcards (e.g. *.min.js)", self._current_lang))
    self.ed_sync_exclude.setMaximumWidth(360)
    self.ed_sync_exclude.editingFinished.connect(self._save_sync_exclude)
    self.ed_sync_exclude._en_tooltip = (
        "Names or patterns never synced: directories by name, files via "
        "wildcards (e.g. *.min.js)")
    lbl_sync_exc = _tr_label("Exclude names/patterns:", self._current_lang)
    lbl_sync_exc._en_text = "Exclude names/patterns:"


    # Tabs instead of three side-by-side columns. Three columns need the
    # full panel width to be readable at all; one tab at a time stays
    # legible in a narrow window, and FlowLayout reflows each tab down to
    # a single column rather than clipping the right-hand side.

    def _tab(items):
        """Wrap content-sized groups; measure and arrange with the same layout."""
        inner = _SettingsPage()
        inner.setSizePolicy(QSizePolicy.Policy.Preferred,
                            QSizePolicy.Policy.Maximum)
        # T-1246: independent columns, not rows -- a row is as tall as its
        # tallest card, which left blank stripes under every short group.
        flow = FlowLayout(inner, margin=2, h_spacing=4, v_spacing=4,
                          stretch_items=True, columns=True)
        for item in items:
            flow.addWidget(item)
        inner.totalHeightForWidth = flow.heightForWidth
        # T-1639: the tab page is a scroll viewport; it shows the whole page
        # when the window can afford it and scrolls when the frame is bounded
        # against the viewport (see _settings_panel_budget).
        host = _SettingsScroll(inner)
        host.totalHeightForWidth = flow.heightForWidth
        return host

    # self.settings_tabs is already created on self
    self.settings_tabs.setDocumentMode(True)
    # Never taller than the tab actually needs. QTabWidget expands
    # vertically by default, so in a QVBoxLayout it happily swallowed
    # hundreds of pixels of empty panel below a single row of checkboxes.
    self.settings_tabs.setSizePolicy(QSizePolicy.Policy.Preferred,
                                     QSizePolicy.Policy.Maximum)
    # (attribute, english title) — kept for retranslation
    self._settings_tab_titles = SETTINGS_TAB_TITLES

    # Toolbar order had its own reset; splitter widths, sidebar side and
    # window size had none, so a window dragged somewhere unusable could
    # only be fixed by deleting the database.
    self.btn_copy_cursors = _tr_button("Copy my set", self._current_lang)
    _set_tr_tooltip(self.btn_copy_cursors,
        "Copy your current Windows cursors INTO the program.\n"
        "The program then keeps using them even if you change\n"
        "the system scheme later. Press again to re-copy.",
        self._current_lang)
    self.btn_copy_cursors.clicked.connect(lambda: self.capture_cursor_set())

    self.btn_install_cursors = _tr_button("Set in system", self._current_lang)
    _set_tr_tooltip(self.btn_install_cursors,
        "Install the program's copied set as the Windows default\n"
        "(asks first). Right-click: open the full cursor set online.",
        self._current_lang)
    self.btn_install_cursors.clicked.connect(self.install_cursors_to_system)

    def _cursor_btn_mouse(event):
        if event.button() == Qt.MouseButton.RightButton:
            from fastprompter.ui.cursor_theme import DEVIANTART_URL
            QDesktopServices.openUrl(QUrl(DEVIANTART_URL))
            event.accept()
            return
        QPushButton.mousePressEvent(self.btn_install_cursors, event)

    self.btn_install_cursors.mousePressEvent = _cursor_btn_mouse

    self.btn_reset_layout = _tr_button("Reset UI Layout", self._current_lang)
    _set_tr_tooltip(self.btn_reset_layout,
        "Put the toolbar, sidebar and window size back to defaults.\n"
        "Text, snippets and silos are not touched.", self._current_lang)
    self.btn_reset_layout.clicked.connect(self.reset_ui_layout)

    # Compact Sync-Project input rows so they don't bloat the Data tab vertically
    sync_max_row = QHBoxLayout()
    sync_max_row.setContentsMargins(0, 0, 0, 0)
    sync_max_row.setSpacing(4)
    sync_max_row.addWidget(lbl_sync_max)
    sync_max_row.addWidget(self.spin_sync_max_kb)
    sync_max_row.addStretch(1)

    sync_inc_row = QHBoxLayout()
    sync_inc_row.setContentsMargins(0, 0, 0, 0)
    sync_inc_row.setSpacing(4)
    sync_inc_row.addWidget(lbl_sync_inc)
    sync_inc_row.addWidget(self.ed_sync_include)

    sync_exc_row = QHBoxLayout()
    sync_exc_row.setContentsMargins(0, 0, 0, 0)
    sync_exc_row.setSpacing(4)
    sync_exc_row.addWidget(lbl_sync_exc)
    sync_exc_row.addWidget(self.ed_sync_exclude)

    cur_idx = self.settings_tabs.currentIndex()
    self.settings_tabs.blockSignals(True)
    while self.settings_tabs.count():
        self.settings_tabs.removeTab(0)

    # --- TAB 0: WINDOW ---
    self.settings_tabs.addTab(_tab([
        _settings_group("Window behaviour", [
            self.cb_top, self.cb_lock_window, self.cb_normal_window,
            self.cb_tray,
        ]),
        _settings_group("Layout", [
            self.cb_sidebar, self.cb_files_dock,
            self.cb_toolbar_bottom, self.btn_reset_layout,
        ]),
        _settings_group("Toolbar", [
            self.cb_customize_toolbar, self.btn_topbar_visibility,
            self.cb_numbox_tabs, numbox_row,
        ]),
        _settings_group("Window presets", [
            self.cb_window_presets, self.btn_manage_presets,
            self.cb_fast_zones, fast_row,
        ]),
        _settings_group("Workspace", [
            self.cb_workspace, self.cb_workspace_expand,
            self.cb_workspace_duo_v,
        ]),
        _settings_group("Silo look", [
            self.cb_silo_color_box, self.cb_trash_vision,
            self.cb_new_silo_paste_clipboard,
            self.cb_silo_random_color_on_new,
        ]),
        _settings_group("Mouse cursors", [
            self.cb_custom_cursors, self.cb_static_cursor,
            self.btn_copy_cursors, self.btn_install_cursors,
        ]),
    ]), tr("Window", self._current_lang))

    # --- TAB 1: EDITOR ---
    self.settings_tabs.addTab(_tab([
        _settings_group("Dividers & headers", [
            div_row, ctrlw_btn_row, hdr_row, self.cb_header_follow,
            self.cb_hr_visual, self.cb_conceal,
        ]),
        _settings_group("Typing", [
            self.cb_focus, self.cb_tray_activate, self.cb_wrap, self.cb_ctrl_c,
            self.cb_lock_cursor, self.cb_double_line, blink_row,
        ]),
        _settings_group("Line appearance", [
            self.cb_line_numbers, self.cb_line_marks, self.cb_pack_coverage, self.cb_zebra,
            self.cb_bold_titles, self.lbl_align, self.cb_align_combo,
        ]),
        _settings_group("Line metadata", [
            self.lbl_img_paste, self.cb_img_paste,
            self.lbl_text_file_paste, self.cb_text_file_paste,
            self.cb_token_count, token_row,
        ]),
        _settings_group("Line heat", [
            self.cb_line_heat, lbl_heat, self.spin_heat_strength,
            self.spin_heat_minutes, self.cb_heat_palette,
        ]),
        _settings_group("Hover line", [
            self.cb_hover_line, self.spin_hover_opacity,
            self.btn_hover_colour,
        ]),
        _settings_group("Code blocks", [
            self.cb_code_gutter, self.cb_code_monospace,
        ]),
        _settings_group("Typos", [
            self.cb_typo_check, self.btn_typo_colour,
            self.btn_typo_clear,
        ]),
        _settings_group("Smart Links", [
            self.cb_smart_links, self.cb_smart_links_copy,
            self.cb_smart_links_tooltip, self.cb_smart_links_feedback,
            self.lbl_source_link_click, self.cb_source_link_click,
        ]),
    ]), tr("Editor", self._current_lang))

    # --- TAB 2: CLOCK ---
    self.settings_tabs.addTab(_tab([
        _settings_group("Clock", [
            self.cb_analog_clock, self.cb_date_rect, self.cb_date_seconds,
            self.cb_date_ampm,
        ]),
        _settings_group("Date", [
            self.cb_date_daypart, self.cb_date_emoji,
            self.cb_date_text_month, self.cb_passed_alert, self.btn_passed_colour,
        ]),
        _settings_group("Passed events", [
            self.cb_timer_minutes, self.cb_limit_gauges, self.lbl_limit_status,
            self.btn_limit_settings,
        ]),
    ]), tr("Clock", self._current_lang))

    # --- TAB 3: DATA ---
    self.settings_tabs.addTab(_tab([
        _settings_group("Silo list", [
            self.cb_silo_remember_scroll, self.cb_silo_pinned_gap, self.cb_silo_ticks,
            self.cb_snippet_arrows, self.cb_hide_shortkeys, gap_row,
            self.lbl_silo_mode, self.cb_silo_mode,
        ]),
        _settings_group("Sound", [
            self.cb_sound, self.cb_typewriter, vol_row,
            self.cb_cs_style, self.btn_sound_settings,
        ]),
        _settings_group("Files & backup", [
            self.cb_portable_backup, files_row, retention_row, sync_row, dev_row,
        ]),
        _settings_group("Sync-Project", [
            self.cb_sync_live, self.cb_sync_recursive,
            sync_max_row, sync_inc_row, sync_exc_row,
        ]),
    ]), tr("Data", self._current_lang))

    # --- TAB 4: PROBLIP ---
    # The page BINDS to the application-owned controller; it never owns it,
    # so rebuilding the settings panel cannot restart Problip (C2.2).
    # T-1639: build the Problip page lazily on the first visit to its tab.
    # Constructing ProblipSettingsPage + reload() cost ~100-150 ms (12
    # setVisible calls re-polishing the page) and is invisible until the
    # operator clicks that tab.
    self.problip_page = None
    self._problip_tab_built = False

    def _build_problip_page():
        problip_groups = []
        controller = getattr(self, "problip_controller", None)
        if controller is not None:
            try:
                from fastprompter.ui.problip_settings import ProblipSettingsPage

                page = ProblipSettingsPage(self, controller, self._current_lang)
                self.problip_page = page
                problip_groups = [_settings_group(title, widgets)
                                  for title, widgets in page.groups()]
            except Exception:
                logger.debug("Problip settings page unavailable", exc_info=True)
                self.problip_page = None
        if not problip_groups:
            problip_groups = [_settings_group("Problip", [
                _tr_label("Problip is unavailable in this session.",
                          self._current_lang)])]
        return problip_groups

    def _ensure_problip_tab(index):
        if index != 4 or getattr(self, "_problip_tab_built", False):
            return
        self._problip_tab_built = True
        groups = _build_problip_page()
        page = _tab(groups)
        tabs = self.settings_tabs
        current = tabs.currentIndex()
        tabs.blockSignals(True)
        try:
            tabs.removeTab(4)
            tabs.insertTab(4, page, tr("Problip", self._current_lang))
            tabs.setCurrentIndex(current if current >= 0 else 4)
        finally:
            tabs.blockSignals(False)
        self._fit_settings_tabs(4)

    self.settings_tabs.addTab(_tab([]), tr("Problip", self._current_lang))
    self.settings_tabs.currentChanged.connect(_ensure_problip_tab)

    self.settings_tabs.setCurrentIndex(cur_idx if cur_idx >= 0 else 0)
    self.settings_tabs.blockSignals(False)
    if self.settings_tabs.currentIndex() == 4:
        _ensure_problip_tab(4)

    self._apply_settings_language()
    # T-1639: the fitter runs on the next event-loop turn (before the first
    # paint) instead of inside the build; the toggle path also fits the panel
    # when it shows. Saves a second full measurement inside the click.
    QTimer.singleShot(0, weak_qt_callback(
        self, lambda window: window._fit_settings_tabs()))
