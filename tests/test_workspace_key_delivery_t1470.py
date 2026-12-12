"""T-1470 — FPB6 post-closure: real key events reach the ACTIVE pane.

T-1469 proved focus delivery and direct calls to formatting methods, but
Ctrl+T stayed in VaultTextEdit.keyPressEvent, so a secondary pane's plain
QTextEdit had no strike path at all. These tests use QTest.keyPress on the
focused editor, then check the target document's text and that no other
pane moved — the end-to-end proof the handoff demands.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter


@pytest.fixture(scope="function")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1470_keys")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(
        tmp / f"t1470_keys_{profile_id}.db")
    backup_mod.run_portable_backup = lambda data, profile_id=1, **_kw: None
    originals = {
        name: getattr(FastPrompter, name)
        for name in ("setup_single_instance_server", "register_all_hotkeys",
                     "unregister_all_hotkeys")
    }
    FastPrompter.setup_single_instance_server = lambda self: None
    FastPrompter.register_all_hotkeys = lambda self: None
    FastPrompter.unregister_all_hotkeys = lambda self: None
    w = FastPrompter()
    w.show()
    for _ in range(5):
        _APP.processEvents()
    w._initializing_ui = False
    w._suspend_temp_sync = False
    w._workspace_restore_from_settings()
    _APP.processEvents()
    try:
        yield w
    finally:
        for timer_name in ("auto_save_timer", "topmost_timer", "_cache_timer"):
            timer = getattr(w, timer_name, None)
            if timer is not None:
                timer.stop()
        w.silo_workspace.shutdown()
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


def _cat(win):
    names = list(win.data.get("categories") or {})
    return [n for n in names if n in (win.data.get("temp_presets_all") or {})][0]


def _open(win, pane, slot, text):
    cat = _cat(win)
    win.data["temp_presets_all"].setdefault(cat, [])
    while len(win.data["temp_presets_all"][cat]) <= slot:
        win.data["temp_presets_all"][cat].append("")
    win.data["temp_presets_all"][cat][slot] = text
    sid = win.state.silo_id_for(cat, False, slot)
    if not sid or str(sid).startswith("pending::"):
        import uuid
        win.state.silo_identities[(cat, False, slot)] = uuid.uuid4().hex
    assert win._workspace_open_slot(pane, slot, is_archive=False, category=cat)


def _focus(win, pane):
    editor = (win.text_area if pane == 1
              else win.silo_workspace.pane(pane).editor)
    QTest.mouseClick(editor, Qt.MouseButton.LeftButton)
    for _ in range(5):
        _APP.processEvents()
    assert win._workspace_active_editor() is editor
    return editor


def _select_word(editor, word):
    doc = editor.document()
    cur = doc.find(word)
    assert not cur.isNull()
    editor.setTextCursor(cur)
    editor.setFocus()
    return cur


def test_ctrl_t_strike_secondary_pane(win):
    win._workspace_set_mode("quadro")
    try:
        _open(win, 2, 5, "alpha bravo")
        _open(win, 3, 6, "charlie delta")
        editor2 = _focus(win, 2)
        assert win._workspace_active_editor() is editor2
        _select_word(editor2, "bravo")
        before3 = win.silo_workspace.pane(3).document.toPlainText()
        QTest.keyClick(editor2, Qt.Key.Key_T, Qt.KeyboardModifier.ControlModifier)
        for _ in range(5):
            _APP.processEvents()
        assert "~~bravo~~" in editor2.toPlainText(), (
            f"Ctrl+T did not strike the focused pane: {editor2.toPlainText()!r}")
        assert win.silo_workspace.pane(3).document.toPlainText() == before3, (
            "Ctrl+T modified an unrelated pane")
    finally:
        win._workspace_set_mode("single")


def test_ctrl_i_secondary_pane_real_key(win):
    win._workspace_set_mode("duo_h")
    try:
        _open(win, 2, 7, "zulu")
        editor = _focus(win, 2)
        _select_word(editor, "zulu")
        before1 = win.text_area.toPlainText()
        assert any(s.key().toString() == "Ctrl+I" for s in win._app_shortcuts), (
            "Ctrl+I shortcut was not registered")
        QTest.keyClick(win, Qt.Key.Key_I, Qt.KeyboardModifier.ControlModifier)
        for _ in range(5):
            _APP.processEvents()
        assert "*zulu*" in editor.toPlainText()
        assert win.text_area.toPlainText() == before1
    finally:
        win._workspace_set_mode("single")


def test_ctrl_return_checkbox_secondary_pane(win):
    """Smart checkbox lists (Ctrl+Return) reach a secondary pane's own
    document, never the legacy pane."""
    win._workspace_set_mode("duo_h")
    try:
        _open(win, 2, 9, "todo item")
        editor = _focus(win, 2)
        _select_word(editor, "todo")
        before1 = win.text_area.toPlainText()
        QTest.keyClick(editor, Qt.Key.Key_Return,
                       Qt.KeyboardModifier.ControlModifier)
        for _ in range(5):
            _APP.processEvents()
        assert "[ ]" in editor.toPlainText(), (
            f"Ctrl+Return did not toggle a checkbox: {editor.toPlainText()!r}")
        assert win.text_area.toPlainText() == before1
    finally:
        win._workspace_set_mode("single")


def test_ctrl_t_does_not_double_toggle_legacy(win):
    """The legacy editor owns Ctrl+T in its keyPressEvent; a global shortcut
    must not fire a second time on top of it."""
    win._workspace_set_mode("single")
    editor = _focus(win, 1)
    editor.setPlainText("legacy word")
    _select_word(editor, "word")
    QTest.keyClick(editor, Qt.Key.Key_T, Qt.KeyboardModifier.ControlModifier)
    for _ in range(5):
        _APP.processEvents()
    assert "~~word~~" in editor.toPlainText()
    assert "~~~~" not in editor.toPlainText(), (
        "Ctrl+T toggled strike twice on the legacy editor")
