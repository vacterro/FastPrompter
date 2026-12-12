"""T-1468 — FPB6 Phase F: every document-scoped command targets the ACTIVE pane.

The T-1466 evidence recorded "Search/replace/toolbar targets pane 1" as a
known limitation. FPB6 requires that focusing pane 3, selecting text and
triggering a formatting/search/undo command changes ONLY pane 3: pane 1
stays byte-for-byte unchanged, only pane 3's Silo is marked dirty and the
change lands in that pane's own document/undo stack.

The routing surface is an explicit active-pane editing context
(``_workspace_active_editor()``), not a global swap of ``self.text_area``:
callbacks capture the pane, and the window resolves its editor at fire time.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1468_cmd")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(
        tmp / f"t1468_cmd_{profile_id}.db")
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


def _seed(win, cat, slot, text):
    win.data["temp_presets_all"].setdefault(cat, [])
    while len(win.data["temp_presets_all"][cat]) <= slot:
        win.data["temp_presets_all"][cat].append("")
    win.data["temp_presets_all"][cat][slot] = text
    # Slots created by the app itself have committed identities; seed one
    # for any slot beyond the profile default so the guarded open accepts it.
    sid = win.state.silo_id_for(cat, False, slot)
    if not sid or str(sid).startswith("pending::"):
        import uuid
        sid = uuid.uuid4().hex
        win.state.silo_identities[(cat, False, slot)] = sid
    return sid


def _open(win, pane, cat, slot, text):
    _seed(win, cat, slot, text)
    assert win._workspace_open_slot(pane, slot, is_archive=False, category=cat)
    return win.silo_workspace.pane(pane)


def test_active_editor_context_resolves_each_pane(win):
    ws = win.silo_workspace
    cats = _cats(win)
    a = cats[0]
    win._workspace_set_mode("quadro")
    ws.set_active_pane(1)
    try:
        p2 = _open(win, 2, a, 4, "PANE2_CONTEXT")
        p3 = _open(win, 3, a, 5, "PANE3_CONTEXT")
        assert win._workspace_active_editor() is win.text_area
        ws.set_active_pane(2)
        assert win._workspace_active_editor() is p2.editor
        ws.set_active_pane(3)
        assert win._workspace_active_editor() is p3.editor
        # pane 2 -> text-only view; unsupported view modes must be explicit
        assert win._workspace_active_context()["pane"] == 3
        assert win._workspace_active_context()["silo_id"] == \
            win._workspace_assignments[3]["silo_id"]
    finally:
        win._workspace_set_mode("single")


def test_format_command_targets_focused_pane_only(win):
    ws = win.silo_workspace
    cats = _cats(win)
    a = cats[0]
    win._workspace_set_mode("quadro")
    try:
        p2 = _open(win, 2, a, 6, "format me")
        p3 = _open(win, 3, a, 7, "format me")
        p1_before = win.text_area.toPlainText()
        p2_before = p2.editor.toPlainText()
        ws.set_active_pane(3)
        cursor = p3.editor.textCursor()
        cursor.select(cursor.SelectionType.Document)
        p3.editor.setTextCursor(cursor)
        win.apply_format("bold")
        assert p3.editor.toPlainText() == "**format me**"
        assert p2.editor.toPlainText() == p2_before
        assert win.text_area.toPlainText() == p1_before
        # the right undo stack owns the change
        assert p3.editor.document().isUndoAvailable()
        p3.editor.undo()
        assert p3.editor.toPlainText() == "format me"
    finally:
        win._workspace_set_mode("single")


def test_search_replace_targets_focused_pane_only(win, monkeypatch):
    # Offscreen QMessageBox.exec() blocks without a visible window; the
    # routing under test is the document edit, not the modal confirmation.
    monkeypatch.setattr(
        "fastprompter.ui.search_mixin.QMessageBox.information",
        lambda *a, **kw: None)
    ws = win.silo_workspace
    cats = _cats(win)
    a = cats[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, a, 8, "find me\nfind me")
        p1_before = win.text_area.toPlainText()
        ws.set_active_pane(2)
        win.search_input.setText("find")
        win.replace_input.setText("FOUND")
        win.replace_all()
        assert p2.editor.toPlainText() == "FOUND me\nFOUND me"
        assert win.text_area.toPlainText() == p1_before
        # flush goes to pane 2's Silo and nothing else
        p2.debounce.stop()
        win._workspace_flush_pane(2)
        assert win.data["temp_presets_all"][a][8] == "FOUND me\nFOUND me"
    finally:
        win._workspace_set_mode("single")


def test_undo_targets_focused_pane_only(win):
    ws = win.silo_workspace
    cats = _cats(win)
    a = cats[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, a, 9, "undo me")
        p1_before = win.text_area.toPlainText()
        ws.set_active_pane(2)
        cursor = p2.editor.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertText(" + edit")
        p2.editor.setTextCursor(cursor)
        assert p2.editor.document().isUndoAvailable()
        win._smart_undo()
        assert p2.editor.toPlainText() == "undo me"
        assert win.text_area.toPlainText() == p1_before
    finally:
        win._workspace_set_mode("single")


def test_timestamp_and_insert_target_focused_pane(win):
    ws = win.silo_workspace
    cats = _cats(win)
    a = cats[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, a, 10, "stamp")
        p1_before = win.text_area.toPlainText()
        ws.set_active_pane(2)
        cursor = p2.editor.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        p2.editor.setTextCursor(cursor)
        win._insert_into_editor(" INSERTED")
        assert p2.editor.toPlainText() == "stamp INSERTED"
        assert win.text_area.toPlainText() == p1_before
    finally:
        win._workspace_set_mode("single")


def test_routing_falls_back_to_legacy_editor_for_pane1(win):
    ws = win.silo_workspace
    ws.set_active_pane(1)
    assert win._workspace_active_editor() is win.text_area
    assert win._workspace_active_context()["pane"] == 1
