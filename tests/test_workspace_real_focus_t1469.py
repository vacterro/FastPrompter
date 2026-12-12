"""T-1469 — FPB6: REAL Qt focus delivery, not direct eventFilter calls.

F5 of the handoff: T-1466 only proved `ws.eventFilter(win.text_area, ev)`
internal logic. This suite sends actual FocusIn/MouseButtonPress events
through Qt's event-filter chain (QTest / spontaneous delivery) and verifies
the active pane still resolves to the editor that owns the caret.

Also covers: focus moving to toolbar/header and back; selection preserved
per view; shared Silo two views with independent cursors.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter


@pytest.fixture(scope="function")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1469_focus")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(
        tmp / f"t1469_focus_{profile_id}.db")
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


def _cats(win):
    names = list(win.data.get("categories") or {})
    return [n for n in names if n in (win.data.get("temp_presets_all") or {})]


def _open(win, pane, slot, text):
    cat = _cats(win)[0]
    win.data["temp_presets_all"].setdefault(cat, [])
    while len(win.data["temp_presets_all"][cat]) <= slot:
        win.data["temp_presets_all"][cat].append("")
    win.data["temp_presets_all"][cat][slot] = text
    sid = win.state.silo_id_for(cat, False, slot)
    if not sid or str(sid).startswith("pending::"):
        import uuid
        win.state.silo_identities[(cat, False, slot)] = uuid.uuid4().hex
    assert win._workspace_open_slot(pane, slot, is_archive=False, category=cat)
    return win.silo_workspace.pane(pane)


@pytest.mark.parametrize("pane,slot", [(2, 300), (3, 301), (4, 302)])
def test_real_focus_in_sets_active_pane(win, pane, slot):
    ws = win.silo_workspace
    win._workspace_set_mode("quadro")
    ws.set_active_pane(1)
    try:
        p = _open(win, pane, slot, f"FOCUS_PANE_{pane}")
        # a REAL Qt focus event delivered through the installed filter
        QTest.mouseClick(p.editor, Qt.MouseButton.LeftButton)
        _APP.processEvents()
        assert ws.active_pane == pane, f"focus click did not activate pane {pane}"
        assert win._workspace_active_editor() is p.editor
    finally:
        win._workspace_set_mode("single")


def test_real_focus_in_main_editor_sets_pane1(win):
    ws = win.silo_workspace
    win._workspace_set_mode("duo_h")
    _open(win, 2, 303, "FOCUS_BACK_TO_1")
    try:
        ws.set_active_pane(2)
        assert ws.active_pane == 2
        QTest.mouseClick(win.text_area, Qt.MouseButton.LeftButton)
        _APP.processEvents()
        assert ws.active_pane == 1, "real click in main editor did not restore pane 1"
        assert win._workspace_active_editor() is win.text_area
    finally:
        win._workspace_set_mode("single")


def test_focus_survives_toolbar_button_focus(win):
    ws = win.silo_workspace
    win._workspace_set_mode("duo_h")
    p2 = _open(win, 2, 304, "TOOLBAR_FOCUS")
    try:
        QTest.mouseClick(p2.editor, Qt.MouseButton.LeftButton)
        _APP.processEvents()
        assert ws.active_pane == 2
        # a toolbar button takes focus briefly, then the command fires
        win.btn_header.setFocus()
        _APP.processEvents()
        assert ws.active_pane == 2, "toolbar focus lost the active pane target"
    finally:
        win._workspace_set_mode("single")


def test_header_focus_activates_pane(win):
    ws = win.silo_workspace
    win._workspace_set_mode("duo_h")
    p2 = _open(win, 2, 305, "HEADER_FOCUS")
    try:
        ws.set_active_pane(1)
        QTest.mouseClick(p2.header, Qt.MouseButton.LeftButton)
        _APP.processEvents()
        assert ws.active_pane == 2, "clicking the pane header did not activate it"
    finally:
        win._workspace_set_mode("single")


def test_deferred_delete_after_real_focus_cycles(win):
    from PyQt6 import sip
    from PyQt6.QtCore import QCoreApplication
    ws = win.silo_workspace
    win._workspace_set_mode("quadro")
    p2 = _open(win, 2, 307, "FOCUS_CYCLE")
    for _ in range(8):
        for mode in ("single", "duo_h", "quadro"):
            win._workspace_set_mode(mode)
            _APP.processEvents()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            _APP.processEvents()
    assert not sip.isdeleted(p2)
    assert ws.pane(2) is p2
    win._workspace_set_mode("single")


def test_shared_document_independent_cursors(win):
    cat = _cats(win)[0]
    win.data["temp_presets_all"].setdefault(cat, [])
    while len(win.data["temp_presets_all"][cat]) <= 306:
        win.data["temp_presets_all"][cat].append("")
    win.data["temp_presets_all"][cat][306] = "SHARED_LINE_ONE\nSHARED_LINE_TWO"
    sid = win.state.silo_id_for(cat, False, 306)
    if not sid or str(sid).startswith("pending::"):
        win.state.silo_identities[(cat, False, 306)] = "shared-focus-id"
    win.commit_current_text()
    win._switch_to_slot(306, initial=True)
    _APP.processEvents()
    p2 = _open(win, 2, 306, "SHARED_LINE_ONE\nSHARED_LINE_TWO")
    try:
        # T-1485: one Silo, view-local documents with independent cursors.
        assert win.text_area.document() is not p2.editor.document()
        assert (win.text_area.document()._fastprompter_owner
                == p2.editor.document()._fastprompter_owner)
        c1 = win.text_area.textCursor()
        c1.movePosition(c1.MoveOperation.End)
        win.text_area.setTextCursor(c1)
        c2 = p2.editor.textCursor()
        c2.movePosition(c2.MoveOperation.Start)
        p2.editor.setTextCursor(c2)
        assert c1.position() != c2.position()
        assert win.text_area.document() is not p2.editor.document()
    finally:
        win._workspace_set_mode("single")


