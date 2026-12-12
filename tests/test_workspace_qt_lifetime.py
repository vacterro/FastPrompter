"""T-1468 — FPB6 Phase F: Qt lifetime + multi-document stress.

The T-1467 crash ('wrapped C/C++ object of type _SecondaryPane has been
deleted') came from retiring a QSplitter while its pane widgets were still
children. Every new mode/view must respect Qt ownership. These stress
oracles use REAL DeferredDelete delivery (processEvents is not enough —
see KNOWLEDGE/cards/processevents-does-not-deliver-deferreddelete.md).

Also covers: four dirty documents at shutdown, same Silo in two views,
deleting a Silo used by an inactive pane, mode switching during layout
changes, and document ownership across all of it (T-1227/T-1465).
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1468_life")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(
        tmp / f"t1468_life_{profile_id}.db")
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


def _deliver_deferred():
    """Real Qt deferred deletion, not just processEvents."""
    _APP.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _APP.processEvents()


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


def test_rapid_mode_cycles_with_real_deferred_delete(win):
    from PyQt6 import sip
    ws = win.silo_workspace
    a = _cats(win)[0]
    win._workspace_set_mode("quadro")
    _open(win, 2, a, 40, "LIFE_P2")
    _open(win, 3, a, 41, "LIFE_P3")
    panes = {n: ws.pane(n) for n in (2, 3, 4)}
    try:
        for _ in range(12):
            for mode in ("single", "duo_h", "duo_v", "quadro"):
                win._workspace_set_mode(mode)
                _deliver_deferred()
        for n, pane in panes.items():
            assert not sip.isdeleted(pane), f"pane {n} wrapper destroyed"
            assert ws.pane(n) is pane
    finally:
        win._workspace_set_mode("single")
        _deliver_deferred()


def test_mode_switch_during_layout_change(win):
    from PyQt6 import sip
    a = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    p2 = _open(win, 2, a, 42, "MODE_DURING_LAYOUT")
    try:
        for mode in ("preview", "kanban", "table", "text"):
            win._workspace_set_pane_mode(2, mode)
            win._workspace_set_mode("quadro")
            _deliver_deferred()
            win._workspace_set_mode("duo_h")
            _deliver_deferred()
            assert not sip.isdeleted(p2)
            assert p2.editor.document().toPlainText() == "MODE_DURING_LAYOUT"
    finally:
        win._workspace_set_mode("single")


def test_close_pane_while_splitters_rebuild(win):
    from PyQt6 import sip
    ws = win.silo_workspace
    a = _cats(win)[0]
    win._workspace_set_mode("quadro")
    p2 = _open(win, 2, a, 43, "CLOSE_DURING_REBUILD")
    try:
        win._workspace_close_pane(2)
        win._workspace_set_mode("duo_h")
        _deliver_deferred()
        assert not sip.isdeleted(p2)
        assert ws.pane(2).isHidden()
        ws.show_pane(2)
        _deliver_deferred()
        assert not sip.isdeleted(ws.pane(2))
    finally:
        win._workspace_set_mode("single")


def test_same_silo_two_views_lifetime_and_sync(win):
    from PyQt6 import sip
    a = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    _seed(win, a, 44, "SHARED_TWO_VIEWS")
    win.commit_current_text()
    win._switch_to_slot(44, initial=True)
    _APP.processEvents()
    p2 = _open(win, 2, a, 44, "SHARED_TWO_VIEWS")
    try:
        doc = p2.editor.document()
        assert doc is not win.text_area.document()
        assert doc._fastprompter_owner == win.text_area.document()._fastprompter_owner
        for _ in range(6):
            win._workspace_set_mode("single")
            _deliver_deferred()
            win._workspace_set_mode("duo_h")
            _deliver_deferred()
        assert not sip.isdeleted(p2)
        assert p2.editor.document() is doc
        p2.editor.setPlainText("SHARED_TWO_VIEWS_EDIT")
        assert win.text_area.toPlainText() == "SHARED_TWO_VIEWS_EDIT"
    finally:
        win._workspace_set_mode("single")


def test_four_dirty_documents_flush_at_shutdown(win):
    cats = _cats(win)
    a = cats[0]
    b = cats[1] if len(cats) > 1 else a
    win._workspace_set_mode("quadro")
    try:
        p2 = _open(win, 2, a, 45, "DIRTY_2")
        p3 = _open(win, 3, b, 46, "DIRTY_3")
        p4 = _open(win, 4, a, 47, "DIRTY_4")
        p2.editor.setPlainText("DIRTY_2_SAVED")
        p3.editor.setPlainText("DIRTY_3_SAVED")
        p4.editor.setPlainText("DIRTY_4_SAVED")
        # shutdown flushes every assigned pane, not just the focused one
        win.save_data_to_db(force=True)
        assert win.data["temp_presets_all"][a][45] == "DIRTY_2_SAVED"
        assert win.data["temp_presets_all"][b][46] == "DIRTY_3_SAVED"
        assert win.data["temp_presets_all"][a][47] == "DIRTY_4_SAVED"
    finally:
        win._workspace_set_mode("single")


def test_deleted_silo_in_inactive_pane_fails_closed(win, monkeypatch):
    a = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, a, 48, "DELETE_ME_SILO")
        p2.editor.setPlainText("UNSAVED_BEFORE_DELETE")
        p2.debounce.stop()
        # simulate deletion: identity now points elsewhere
        old_id = win.state.silo_identities.get((a, False, 48))
        win.state.silo_identities[(a, False, 48)] = "deleted-silo-id"
        refusals = []
        monkeypatch.setattr(
            win, "_publish_owner_mismatch_artifact",
            lambda base, digest, payload, text: refusals.append(payload) or "/dev/null")
        win._workspace_flush_pane(2)
        assert refusals and refusals[0]["reason"] == "WORKSPACE_PANE_OWNER_MISMATCH"
        assert 2 not in win._workspace_assignments
        assert win.data["temp_presets_all"][a][48] == "DELETE_ME_SILO"
        # restore identity so later tests stay clean
        win.state.silo_identities[(a, False, 48)] = old_id
    finally:
        win._workspace_set_mode("single")


def test_visual_widgets_destroyed_on_pane_teardown(win):
    from PyQt6 import sip
    a = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    p2 = _open(win, 2, a, 49, "# Heading\n\n## Col\n- [ ] card\n")
    try:
        win._workspace_set_pane_mode(2, "kanban")
        assert p2.kanban_view is not None
        for mode in ("preview", "table", "kanban", "text"):
            win._workspace_set_pane_mode(2, mode)
        _deliver_deferred()
        assert not sip.isdeleted(p2)
        assert p2.editor.document().toPlainText().startswith("# Heading")
    finally:
        win._workspace_set_mode("single")


def test_profile_reset_detaches_every_pane(win):
    from PyQt6 import sip
    ws = win.silo_workspace
    a = _cats(win)[0]
    win._workspace_set_mode("quadro")
    try:
        p2 = _open(win, 2, a, 50, "PROFILE_RESET_2")
        p3 = _open(win, 3, a, 51, "PROFILE_RESET_3")
        win._workspace_reset_for_profile()
        _deliver_deferred()
        assert not win._workspace_assignments
        assert not sip.isdeleted(p2) and not sip.isdeleted(p3)
        assert ws.mode == "single"
    finally:
        win._workspace_set_mode("single")
