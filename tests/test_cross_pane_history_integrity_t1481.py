"""T-1481: history-domain ownership across panes.

P0-A: a `text` redo marker must never execute global data-redo.
P0-B: a secondary-pane undo must not prune pane 1's interaction history.
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter
from fastprompter.ui.interaction_undo import (
    CursorSelectionState,
    SelectionInteractionRecord,
    get_document_interaction_history,
)


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1481_history")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(
        tmp / f"t1481_history_{profile_id}.db")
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
        win.state.silo_identities[(cat, False, slot)] = uuid.uuid4().hex
    assert win._workspace_open_slot(pane, slot, is_archive=False, category=cat)
    return win.silo_workspace.pane(pane)


def _record(doc):
    before = CursorSelectionState(0, 0)
    after = CursorSelectionState(0, 3)
    return SelectionInteractionRecord(
        before=before, after=after, doc_id=id(doc),
        doc_generation=getattr(doc, "_fastprompter_generation", 0),
        text_length=max(0, doc.characterCount() - 1),
        text_undo_steps=doc.availableUndoSteps(), action_seq=1)


def test_P0_A_text_redo_never_runs_global_data_redo(win, monkeypatch):
    ws = win.silo_workspace
    a = _cats(win)[0]
    win._workspace_set_mode("quadro")
    ws.set_active_pane(1)
    try:
        _open(win, 2, a, 13, "PANE2_REDO_DOMAIN")
        ws.set_active_pane(2)
        monkeypatch.setattr(ws, "pane_available",
                            lambda n: False if n == 2 else True)
        kinds = win._undo_kinds()
        kinds.clear()
        kinds.append("text")
        before = list(kinds)

        calls = {"data_redo": 0}
        monkeypatch.setattr(win, "redo_action",
                            lambda: calls.__setitem__("data_redo", calls["data_redo"] + 1) or True)
        win._smart_redo()
        assert calls["data_redo"] == 0, "text redo fell through to global data-redo"
        assert list(kinds) == before, "failed text redo consumed its kind"
    finally:
        win._undo_kinds().clear()
        win._workspace_set_mode("single")


def test_P0_B_secondary_undo_preserves_pane1_interaction_history(win, monkeypatch):
    ws = win.silo_workspace
    a = _cats(win)[0]
    win._workspace_set_mode("quadro")
    ws.set_active_pane(1)
    try:
        doc1 = win.text_area.document()
        h1 = get_document_interaction_history(doc1)
        h1.clear()
        h1.push(_record(doc1))
        assert len(h1.undo_stack) == 1

        p2 = _open(win, 2, a, 14, "PANE2_INTERACTION")
        ws.set_active_pane(2)
        doc2 = p2.editor.document()
        # Pane 2 has its own, unrelated history (or none).
        h2 = get_document_interaction_history(doc2)
        h2.clear()

        win._smart_undo()
        _APP.processEvents()
        assert len(h1.undo_stack) == 1, "pane2 undo pruned pane1 interaction history"
        assert h2.undo_stack == [], "pane2 undo created or consumed unrelated history"
    finally:
        get_document_interaction_history(win.text_area.document()).clear()
        win._workspace_set_mode("single")
