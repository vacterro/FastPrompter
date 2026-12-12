"""T-1468 — FPB6 Phase F: real per-pane visual modes.

Secondary panes must display the same modes the main pane supports:
Text, Markdown/Live Preview, Reading, Kanban and Table. The old delivery
showed an explanatory note instead ("Kanban/Table opens in the main
pane"), which prevents a mixed-mode Quadro workflow.

Ownership stays intact: the pane keeps ONE source document (the QTextDocument
from the window allocator). A visual view edits that source through the
guarded region write-back, never a second writable copy, and the pane's
silo_id is unchanged across mode switches.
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
    tmp = tmp_path_factory.mktemp("t1468_modes")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(
        tmp / f"t1468_modes_{profile_id}.db")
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
    sid = win.state.silo_id_for(cat, False, slot)
    if not sid or str(sid).startswith("pending::"):
        import uuid
        sid = uuid.uuid4().hex
        win.state.silo_identities[(cat, False, slot)] = sid
    return sid


BOARD = "# Roadmap\n\n## Todo\n- [ ] First card\n- [x] Done card\n"
TABLE = "# Data\n\n| Name | Qty |\n|---|---|\n| Alpha | 2 |\n| Beta | 3 |\n"
MD = "# Heading\n\nSome **bold** text and a [link](https://example.com).\n"


def _open_mode(win, pane, cat, slot, text, mode):
    _seed(win, cat, slot, text)
    assert win._workspace_open_slot(pane, slot, is_archive=False, category=cat)
    win._workspace_set_pane_mode(pane, mode)
    return win.silo_workspace.pane(pane)


def test_preview_mode_in_secondary_pane(win):
    a = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open_mode(win, 2, a, 20, MD, "preview")
        assert p2.mode == "preview"
        assert p2.preview_view is not None
        assert p2.editor.document() is not None
        # the shared source document identity is unchanged
        assert p2.document is p2.editor.document()
        assert p2.editor.document().toPlainText() == MD
    finally:
        win._workspace_set_mode("single")


def test_kanban_mode_in_secondary_pane(win):
    a = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open_mode(win, 2, a, 21, BOARD, "kanban")
        assert p2.mode == "kanban"
        board = p2.kanban_view
        assert board is not None
        assert len(board.columns) == 1
        assert [c.title for c in board.columns[0].cards] == ["First card", "Done card"]
        # no source conversion
        assert p2.editor.document().toPlainText() == BOARD
    finally:
        win._workspace_set_mode("single")


def test_table_mode_in_secondary_pane(win):
    a = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open_mode(win, 2, a, 22, TABLE, "table")
        assert p2.mode == "table"
        assert p2.table_view is not None
        assert p2.editor.document().toPlainText() == TABLE
    finally:
        win._workspace_set_mode("single")


def test_kanban_edit_writes_back_to_own_document(win):
    a = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open_mode(win, 2, a, 23, BOARD, "kanban")
        p1_before = win.text_area.toPlainText()
        # rename first card through the board widget
        board = p2.kanban_view
        card = board.columns[0].cards[0]
        card.title = "Renamed via board"
        serialized = board.serialize()
        assert "Renamed via board" in serialized, serialized
        # exercise the real coalesced write-back path
        board._do_serialize()
        _APP.processEvents()
        assert "Renamed via board" in p2.editor.document().toPlainText()
        assert "First card" not in p2.editor.document().toPlainText()
        assert win.text_area.toPlainText() == p1_before
        p2.debounce.stop()
        win._workspace_flush_pane(2)
        assert "Renamed via board" in win.data["temp_presets_all"][a][23]
    finally:
        win._workspace_set_mode("single")


def test_mode_switch_preserves_identity_and_content(win):
    a = _cats(win)[0]
    win._workspace_set_mode("quadro")
    try:
        p2 = _open_mode(win, 2, a, 24, BOARD, "kanban")
        doc = p2.document
        assignment = dict(win._workspace_assignments[2])
        for mode in ("text", "preview", "table", "kanban", "text"):
            win._workspace_set_pane_mode(2, mode)
            assert p2.mode == mode
            assert p2.document is doc, f"mode {mode} replaced the source document"
            assert win._workspace_assignments[2] == assignment
            assert p2.editor.document().toPlainText() == BOARD
    finally:
        win._workspace_set_mode("single")


def test_mixed_mode_quadro(win):
    cats = _cats(win)
    a = cats[0]
    b = cats[1] if len(cats) > 1 else a
    win._workspace_set_mode("quadro")
    try:
        p2 = _open_mode(win, 2, a, 25, MD, "preview")
        p3 = _open_mode(win, 3, a, 26, BOARD, "kanban")
        p4 = _open_mode(win, 4, b, 27, TABLE, "table")
        assert (p2.mode, p3.mode, p4.mode) == ("preview", "kanban", "table")
        # each pane owns a distinct document and assignment
        docs = {p2.document, p3.document, p4.document}
        assert len(docs) == 3
        assert len({win._workspace_assignments[n]["silo_id"]
                    for n in (2, 3, 4)}) == 3
    finally:
        win._workspace_set_mode("single")


def test_text_only_pane_still_editable_after_mode_cycle(win):
    a = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open_mode(win, 2, a, 28, "plain", "text")
        for mode in ("preview", "kanban", "table", "text"):
            win._workspace_set_pane_mode(2, mode)
        cursor = p2.editor.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertText(" EDIT")
        p2.editor.setTextCursor(cursor)
        p2.debounce.stop()
        win._workspace_flush_pane(2)
        assert win.data["temp_presets_all"][a][28] == "plain EDIT"
    finally:
        win._workspace_set_mode("single")
