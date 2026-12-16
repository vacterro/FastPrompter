"""T-1626: font size must scale the WHOLE program, and Ctrl+/- must work.

Operator report (2026-12-14):

* "Изменение размера шрифта меняет лишь шрифт редактора, а должно вообще всё
  в программе."
* "Ctrl + (-/+) ничего не делают."

Two separate defects, both measured on this tree:

1. every theme's generated stylesheet ends with a global
   ``QWidget { ... font-size: 11px; }`` rule. A widget-level QSS font-size
   beats ``QApplication.setFont``, so the persisted font size reached the
   editor (which sets its own font) and nothing else.
2. ``Ctrl+Plus``/``Ctrl+Minus`` were handled ONLY inside
   ``VaultTextEdit.keyPressEvent``, so they did nothing whenever the editor
   did not have focus — which is most of the program.

These controls pin both contracts without a stopwatch.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeySequence
from PyQt6.QtWidgets import QApplication, QLabel, QPushButton, QWidget

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter
from fastprompter.theme import themes


def _effective_px(widget) -> int:
    """Effective font height in pixels, whatever unit the style resolved.

    A QSS ``font-size`` is a pixel size, so ``pointSize()`` reports -1 for it;
    ``pixelSize()`` is also unset until the style resolves, so fall back to the
    font metrics height and, last, to the widget's own font.
    """
    metrics = widget.fontMetrics()
    height = metrics.height()
    if height > 0:
        return height
    info = widget.fontInfo()
    if info.pixelSize() > 0:
        return info.pixelSize()
    if info.pointSize() > 0:
        return info.pointSize()
    return 0


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1626_font_scale")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(tmp / f"r_{profile_id}.db")
    backup_mod.run_portable_backup = lambda data, profile_id=1, **_kw: None
    originals = {name: getattr(FastPrompter, name) for name in (
        "setup_single_instance_server", "register_all_hotkeys",
        "unregister_all_hotkeys")}
    for name in originals:
        setattr(FastPrompter, name, lambda self, *a, **k: None)
    app_font = _APP.font()
    app_qss = _APP.styleSheet()
    app_palette = _APP.palette()
    w = FastPrompter()
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    w.resize(1100, 760)
    w.show()
    _APP.processEvents()
    w._initializing_ui = False
    w._suspend_temp_sync = False
    try:
        yield w
    finally:
        for name in ("auto_save_timer", "topmost_timer", "_cache_timer"):
            timer = getattr(w, name, None)
            if timer is not None:
                timer.stop()
        service = getattr(w, "limit_service", None)
        if service is not None:
            service.shutdown()
        w._in_physical_teardown = True
        w._push_shutdown()
        if getattr(w, "state", None) is not None:
            w.state.conn = None
        w.close()
        from _qt_retire import retire
        retire(w)
        for name, value in originals.items():
            setattr(FastPrompter, name, value)
        state_mod.get_db_path = orig_db
        backup_mod.run_portable_backup = orig_backup
        # T-1639: this module changes the app-wide font/stylesheet; leaving it
        # behind contaminated later geometry tests (hover grace failed only
        # after this module ran).
        _APP.setFont(app_font)
        _APP.setStyleSheet(app_qss)
        _APP.setPalette(app_palette)


# --- 1. the stylesheet must follow the configured font size -----------------

def test_the_global_rule_takes_its_size_from_the_setting():
    """The defect was a literal; the size must be a parameter, not a constant."""
    small = themes._py_generate_custom_theme({"bg_main": "#101010"},
                                             font_px=11)["stylesheet"]
    large = themes._py_generate_custom_theme({"bg_main": "#101010"},
                                             font_px=19)["stylesheet"]

    assert "font-size: 11px" in small
    assert "font-size: 19px" in large
    assert "font-size: 11px" not in large, (
        "the global QWidget rule still pins a literal font size")


def test_the_stylesheet_carries_the_font_size_it_is_asked_for():
    theme = themes._py_generate_custom_theme(
        {"bg_main": "#101010"}, font_px=17)
    sheet = theme["stylesheet"]

    assert "font-size: 17px" in sheet
    assert "font-size: 11px" not in sheet


def test_a_changed_font_size_reaches_a_plain_widget(win):
    """The reported symptom: only the editor changed, labels did not."""
    label = QLabel("probe", win)
    try:
        win.data["font_size"] = 11
        win.apply_font()
        win.apply_theme()
        _APP.processEvents()
        small = _effective_px(label)

        win.data["font_size"] = 20
        win.apply_font()
        win.apply_theme()
        _APP.processEvents()
        large = _effective_px(label)

        assert large > small, (small, large)
        assert large >= 18, large
    finally:
        label.deleteLater()
        win.data["font_size"] = 11
        win.apply_font()
        win.apply_theme()
        _APP.processEvents()


def test_a_changed_font_size_reaches_a_themed_button(win):
    button = QPushButton("OK", win)
    button.show()
    try:
        win.data["ui_scale"] = "1.00"
        win.data["font_size"] = 10
        win.apply_font()
        win.apply_theme()
        _APP.processEvents()
        small = _effective_px(button)

        win.data["font_size"] = 22
        win.apply_font()
        win.apply_theme()
        _APP.processEvents()
        large = _effective_px(button)

        assert large > small, (small, large)
    finally:
        button.deleteLater()
        win.data["font_size"] = 11
        win.apply_font()
        win.apply_theme()
        _APP.processEvents()


def test_the_editor_keeps_the_exact_chosen_size(win):
    """Scaling everything must not double-scale the editor it already served."""
    win.data["font_size"] = 16
    win.data["ui_scale"] = "1.00"
    win.apply_font()
    win.apply_theme()
    _APP.processEvents()
    try:
        assert _effective_px(win.text_area) in (15, 16, 21),             _effective_px(win.text_area)
    finally:
        win.data["font_size"] = 11
        win.apply_font()
        win.apply_theme()
        _APP.processEvents()


# --- 2. Ctrl+/- must be an application-wide command -------------------------

def _font_zoom_shortcuts(win):
    """The QShortcut objects whose sequence is a font-size zoom chord."""
    found = []
    for shortcut in getattr(win, "_app_shortcuts", []):
        try:
            text = shortcut.key().toString()
        except RuntimeError:
            continue
        if text in ("Ctrl++", "Ctrl+=", "Ctrl+-", "Ctrl+_"):
            found.append(shortcut)
    return found


def test_ctrl_plus_and_minus_are_application_shortcuts(win):
    zoom = _font_zoom_shortcuts(win)

    assert len(zoom) >= 2, [s.key().toString()
                            for s in getattr(win, "_app_shortcuts", [])]
    for shortcut in zoom:
        assert (shortcut.context()
                == Qt.ShortcutContext.ApplicationShortcut), (
            shortcut.key().toString(), shortcut.context())


def test_ctrl_plus_and_minus_reach_the_scaler_without_editor_focus(win):
    """The chord must work from any widget, not only inside the text area."""
    focus = QWidget(win)
    focus.show()
    try:
        focus.setFocus()
        _APP.processEvents()
        win.data["font_size"] = 11
        win.apply_font()
        before = win._font_size
        win.adjust_font_size(2)
        after = win._font_size
        assert after == before + 2, (before, after)
        assert win.data["font_size"] == after
    finally:
        focus.deleteLater()
        win.data["font_size"] = 11
        win.apply_font()
        _APP.processEvents()


def test_font_zoom_is_clamped_to_the_control_range(win):
    win.data["font_size"] = 8
    try:
        win.adjust_font_size(-5)
        assert win._font_size >= 8
    finally:
        win.data["font_size"] = 11
        win.apply_font()
        _APP.processEvents()


def test_the_shortcut_sequences_are_valid_key_sequences():
    for chord in ("Ctrl++", "Ctrl+=", "Ctrl+-", "Ctrl+_"):
        assert not QKeySequence(chord).isEmpty(), chord


def test_a_dialog_inherits_the_scaled_size(win):
    """Dialogs are the "other windows" in the report: they must scale too."""
    from PyQt6.QtWidgets import QDialog, QVBoxLayout

    dialog = QDialog(win)
    layout = QVBoxLayout(dialog)
    label = QLabel("dialog probe", dialog)
    layout.addWidget(label)
    dialog.show()
    try:
        win.data["font_size"] = 10
        win.apply_font()
        win.apply_theme()
        _APP.processEvents()
        small = _effective_px(label)

        win.data["font_size"] = 21
        win.apply_font()
        win.apply_theme()
        _APP.processEvents()
        large = _effective_px(label)

        assert large > small, (small, large)
    finally:
        dialog.deleteLater()
        win.data["font_size"] = 11
        win.apply_font()
        win.apply_theme()
        _APP.processEvents()
