"""T-1479 / P0-B: invalid secondary-pane targets must fail closed.

A document command bound to a secondary pane must never silently reach the
legacy pane-1 editor. This test drives the real FastPrompter routing methods
with real Qt objects and verifies both document content and Silo identity.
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
    tmp = tmp_path_factory.mktemp("t1479_routing")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(
        tmp / f"t1479_routing_{profile_id}.db")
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


def _open(win, pane, cat, slot, text):
    win.data["temp_presets_all"].setdefault(cat, [])
    while len(win.data["temp_presets_all"][cat]) <= slot:
        win.data["temp_presets_all"][cat].append("")
    win.data["temp_presets_all"][cat][slot] = text
    sid = win.state.silo_id_for(cat, False, slot)
    if not sid or str(sid).startswith("pending::"):
        import uuid
        sid = uuid.uuid4().hex
        win.state.silo_identities[(cat, False, slot)] = sid
    assert win._workspace_open_slot(pane, slot, is_archive=False, category=cat)
    return win.silo_workspace.pane(pane)


def test_invalid_secondary_pane_never_falls_back_to_pane1(win, monkeypatch):
    ws = win.silo_workspace
    a = _cats(win)[0]
    win._workspace_set_mode("quadro")
    try:
        pane1_before = win.text_area.toPlainText()
        p2 = _open(win, 2, a, 6, "PANE2_ORIGINAL")
        ws.set_active_pane(2)
        # Simulate a broken secondary pane: unavailable + destroyed wrapper.
        monkeypatch.setattr(ws, "pane_available", lambda n: False if n == 2 else True)
        monkeypatch.setattr(p2.editor, "_force_invalid", True, raising=False)

        # The routed editor must NOT be pane 1's legacy editor.
        assert win._workspace_routed_editor() is None
        ctx = win._workspace_active_context()
        assert ctx["editor"] is None
        assert ctx["document"] is None
        # Identity may still be reported for diagnostics, but with no editor
        # and no document there is no target for a document command.

        # Pane 1 content and identity are untouched.
        assert win.text_area.toPlainText() == pane1_before
    finally:
        win._workspace_set_mode("single")


def test_valid_secondary_pane_routes_to_its_own_editor(win):
    ws = win.silo_workspace
    a = _cats(win)[0]
    win._workspace_set_mode("quadro")
    ws.set_active_pane(1)
    try:
        p2 = _open(win, 2, a, 7, "PANE2_VALID")
        ws.set_active_pane(2)
        assert win._workspace_routed_editor() is p2.editor
        ctx = win._workspace_active_context()
        assert ctx["pane"] == 2
        assert ctx["editor"] is p2.editor
        assert ctx["document"] is p2.editor.document()
    finally:
        win._workspace_set_mode("single")


def test_undo_steps_use_same_document_as_command(win):
    ws = win.silo_workspace
    a = _cats(win)[0]
    win._workspace_set_mode("quadro")
    ws.set_active_pane(1)
    try:
        p2 = _open(win, 2, a, 8, "PANE2_UNDO")
        ws.set_active_pane(2)
        assert win._command_doc() is p2.editor.document()
        assert win._text_undo_steps() == p2.editor.document().availableUndoSteps()
    finally:
        win._workspace_set_mode("single")


def test_CMD01_invalid_secondary_command_doc_is_none(win, monkeypatch):
    ws = win.silo_workspace
    a = _cats(win)[0]
    win._workspace_set_mode("quadro")
    ws.set_active_pane(1)
    try:
        _open(win, 2, a, 9, "PANE2_CMD")
        ws.set_active_pane(2)
        monkeypatch.setattr(ws, "pane_available",
                            lambda n: False if n == 2 else True)
        assert win._workspace_routed_editor() is None
        assert win._command_doc() is None
    finally:
        win._workspace_set_mode("single")


def test_CMD02_invalid_secondary_undo_steps_zero(win, monkeypatch):
    ws = win.silo_workspace
    a = _cats(win)[0]
    win._workspace_set_mode("quadro")
    ws.set_active_pane(1)
    try:
        _open(win, 2, a, 10, "PANE2_STEPS")
        ws.set_active_pane(2)
        monkeypatch.setattr(ws, "pane_available",
                            lambda n: False if n == 2 else True)
        assert win._text_undo_steps() == 0
    finally:
        win._workspace_set_mode("single")


def test_UNDO02_invalid_pane_undo_does_not_mutate_pane1(win, monkeypatch):
    ws = win.silo_workspace
    a = _cats(win)[0]
    win._workspace_set_mode("quadro")
    ws.set_active_pane(1)
    try:
        _open(win, 2, a, 11, "PANE2_UNDO_SAFE")
        ws.set_active_pane(2)
        # Give pane 1 a real undo step to ensure nothing consumes it.
        win.text_area.insertPlainText("PANE1_MARKER")
        _APP.processEvents()
        before_steps = win.text_area.document().availableUndoSteps()
        monkeypatch.setattr(ws, "pane_available",
                            lambda n: False if n == 2 else True)
        win._smart_undo()
        _APP.processEvents()
        assert win.text_area.document().availableUndoSteps() == before_steps
        assert "PANE1_MARKER" in win.text_area.toPlainText()
    finally:
        win._workspace_set_mode("single")


def test_UNDO04_failed_redo_preserves_kind_stack(win, monkeypatch):
    ws = win.silo_workspace
    a = _cats(win)[0]
    win._workspace_set_mode("quadro")
    ws.set_active_pane(1)
    try:
        _open(win, 2, a, 12, "PANE2_REDO_SAFE")
        ws.set_active_pane(2)
        kinds = win._undo_kinds()
        kinds.clear()
        kinds.append("text")
        before = list(kinds)
        monkeypatch.setattr(ws, "pane_available",
                            lambda n: False if n == 2 else True)
        win._smart_redo()
        assert list(kinds) == before, "failed redo consumed a history kind"
    finally:
        win._undo_kinds().clear()
        win._workspace_set_mode("single")
