"""T-1468 — FPB6 Phase F: pane arrangement interactions.

The T-1466 delivery had splitters and close buttons but no pane-header
rearrangement, no direct Silo drag-to-pane assignment, no Open-in-Pane
actions, no swap, no maximize/restore and no explicit move/copy selection.

Distinct MIME types dispatch silo references, pane rearrangement and text
selection so dragging a PANE HEADER never retargets the underlying Silo.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QMimeData
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter
from fastprompter.ui.silo_workspace import (
    MIME_PANE_HEADER,
    MIME_PANE_TEXT,
    MIME_SILO_REF,
)


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1468_dnd")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(
        tmp / f"t1468_dnd_{profile_id}.db")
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
    if cat == win.get_current_category():
        win.data["temp_presets"][slot] = text
        if slot == win.active_temp_slot:
            doc = win._active_doc()
            if doc is not None:
                doc.setPlainText(text)
                doc._fastprompter_loaded_text_token = text
                doc._fastprompter_flushed_rev = doc.revision()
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


def test_mime_types_are_distinct():
    assert MIME_SILO_REF != MIME_PANE_HEADER
    assert MIME_SILO_REF != MIME_PANE_TEXT
    assert MIME_PANE_HEADER != MIME_PANE_TEXT


def test_open_in_pane_actions(win):
    ws = win.silo_workspace
    a = _cats(win)[0]
    win._workspace_set_mode("quadro")
    ws.set_active_pane(1)
    before = {n: dict(dict(win._workspace_assignments).get(n, {}))
              for n in (2, 3)}
    try:
        _seed(win, a, 30, "OPEN_IN_4")
        win._workspace_open_in_pane(4, a, 30)
        p4 = ws.pane(4)
        assert p4.editor.toPlainText() == "OPEN_IN_4"
        assert win._workspace_assignments[4]["slot"] == 30
        # other panes keep whatever assignments they already had
        for n in (2, 3):
            assert win._workspace_assignments.get(n) == (before[n] or None)
    finally:
        win._workspace_set_mode("single")


def test_swap_panes_keeps_assignments_and_text(win):
    ws = win.silo_workspace
    a = _cats(win)[0]
    win._workspace_set_mode("quadro")
    ws.set_active_pane(1)
    try:
        p2 = _open(win, 2, a, 31, "SWAP_P2")
        p3 = _open(win, 3, a, 32, "SWAP_P3")
        before2 = dict(win._workspace_assignments[2])
        before3 = dict(win._workspace_assignments[3])
        assert win._workspace_swap_panes(2, 3)
        # `pane` names the POSITION (widget), so it stays 2/3. The Silo
        # identity/category/slot travel between the positions.
        for n, before in ((2, before3), (3, before2)):
            now = win._workspace_assignments[n]
            assert now["pane"] == n
            assert now["category"] == before["category"]
            assert now["slot"] == before["slot"]
            assert now["silo_id"] == before["silo_id"]
        # editors show their NEW silos
        assert p2.editor.toPlainText() == "SWAP_P3"
        assert p3.editor.toPlainText() == "SWAP_P2"
        # the underlying silos were NOT modified
        assert win.data["temp_presets_all"][a][31] == "SWAP_P2"
        assert win.data["temp_presets_all"][a][32] == "SWAP_P3"
    finally:
        win._workspace_set_mode("single")


def test_swap_rejects_same_pane_and_invalid(win):
    assert win._workspace_swap_panes(2, 2) is False
    assert win._workspace_swap_panes(1, 2) is False
    assert win._workspace_swap_panes(2, 9) is False


def test_pane_maximize_restore_ratios(win):
    ws = win.silo_workspace
    a = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    ws.set_active_pane(1)
    try:
        _open(win, 2, a, 33, "MAXIMIZE")
        before = dict(ws._ratios.get("duo_h", {}))
        assert win._workspace_maximize_pane(2)
        assert ws.maximized_pane == 2
        # restoring brings the previous ratios back
        assert win._workspace_restore_panes()
        assert ws.maximized_pane is None
        assert ws._ratios.get("duo_h", {}) == before
    finally:
        win._workspace_set_mode("single")


def test_silo_ref_drop_opens_in_target_pane(win):
    ws = win.silo_workspace
    a = _cats(win)[0]
    win._workspace_set_mode("quadro")
    ws.set_active_pane(1)
    try:
        _seed(win, a, 34, "DROPPED_SILO")
        mime = QMimeData()
        mime.setData(MIME_SILO_REF, f"{a}|34|0".encode())
        before = dict(win._workspace_assignments.get(2))
        assert win._workspace_handle_drop(4, mime)
        assert ws.pane(4).editor.toPlainText() == "DROPPED_SILO"
        assert win._workspace_assignments[4]["slot"] == 34
        # source pane 2 assignment unchanged
        assert win._workspace_assignments.get(2) == (before or None)
    finally:
        win._workspace_set_mode("single")


def test_pane_header_drop_rearranges_without_touching_silos(win):
    ws = win.silo_workspace
    a = _cats(win)[0]
    win._workspace_set_mode("quadro")
    ws.set_active_pane(1)
    try:
        _open(win, 2, a, 35, "HEADER_P2")
        _open(win, 3, a, 36, "HEADER_P3")
        before2 = dict(win._workspace_assignments[2])
        before3 = dict(win._workspace_assignments[3])
        mime = QMimeData()
        mime.setData(MIME_PANE_HEADER, b"2")
        assert win._workspace_handle_drop(3, mime)
        # pane 3 now holds pane 2's Silo identity; silos untouched
        for n, before in ((2, before3), (3, before2)):
            now = win._workspace_assignments[n]
            assert now["pane"] == n
            assert now["category"] == before["category"]
            assert now["slot"] == before["slot"]
            assert now["silo_id"] == before["silo_id"]
        assert win.data["temp_presets_all"][a][35] == "HEADER_P2"
        assert win.data["temp_presets_all"][a][36] == "HEADER_P3"
    finally:
        win._workspace_set_mode("single")


def test_external_file_drop_is_not_a_silo_reference(win):
    win._workspace_set_mode("duo_h")
    try:
        mime = QMimeData()
        mime.setText("/some/external/file.txt")
        before = dict(win._workspace_assignments)
        assert win._workspace_handle_drop(2, mime) is False
        assert win._workspace_assignments == before
    finally:
        win._workspace_set_mode("single")


def test_text_move_is_transactional_on_failed_destination(win):
    ws = win.silo_workspace
    a = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    ws.set_active_pane(1)
    try:
        p2 = _open(win, 2, a, 37, "MOVE_ME")
        mime = QMimeData()
        mime.setData(MIME_PANE_TEXT, b"SELECTED")
        # with a failing destination write the source selection survives
        original = win._workspace_assignments[2]
        del win._workspace_assignments[2]
        assert win._workspace_handle_drop(2, mime) is False
        win._workspace_assignments[2] = original
        assert p2.editor.toPlainText() == "MOVE_ME"
    finally:
        win._workspace_set_mode("single")
