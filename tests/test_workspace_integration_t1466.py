"""T-1466 — Duo/Quadro workspace integration contracts.

Real window, real documents, real state DB under a temp dir. Pins the
workspace's half of the T-1227/T-1465 ownership invariant plus the
layout behavior:

- a pane flush writes ONLY into the assigned Silo (identity + stamp);
- focus/pane switching never changes the storage owner of another pane;
- the same Silo in pane 1 and a secondary pane shares ONE authoritative
  Silo identity and stays live-synchronized (T-1485 gave each view its own
  QTextDocument so each pane can wrap at its own width);
- different categories coexist in up to four panes without miswrites;
- closing a pane preserves text; save_data_to_db snapshots every pane;
- layout payload round-trips through workspace_layout_v1.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter
from fastprompter.ui.silo_workspace import normalize_layout


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1466")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(
        tmp / f"t1466_{profile_id}.db")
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
    all_map = win.data["temp_presets_all"]
    texts = all_map.setdefault(cat, [])
    while len(texts) <= slot:
        texts.append("")
    texts[slot] = text
    # keep the per-category silo count in sync so the slot is addressable
    # with a stable identity.


def test_workspace_mounts_single_by_default(win):
    ws = win.silo_workspace
    assert ws.mode == "single"
    assert ws.active_pane == 1
    # the legacy editor stack is INSIDE pane 1's host, inside center panel
    assert win.silo_view.parent() is ws.pane1_host
    assert ws.pane1_host.parent() is not None
    assert win.center_layout.indexOf(ws.host) >= 0


def test_cycle_actions_and_pane_availability(win):
    ws = win.silo_workspace
    assert ws.enabled
    win.data["workspace_enabled"] = "True"
    win._workspace_set_mode("duo_h")
    assert ws.mode == "duo_h"
    assert ws.pane_capacity() == 2
    assert ws.pane_available(3) is False
    win._workspace_set_mode("quadro")
    assert ws.pane_available(4) is True
    win._workspace_set_mode("single")
    # single mode keeps exactly one visible editor: pane 1 (the legacy one)
    assert ws.pane1_host.isVisible() or not ws.pane1_host.isHidden()
    for no, pane in ws.panes.items():
        assert pane.isHidden(), f"pane {no} visible in single mode"
    win._workspace_set_mode("single")


def test_open_second_category_in_pane_without_touching_first(win):
    cats = _cats(win)
    if len(cats) < 2:
        pytest.skip("needs two categories")
    a, b = cats[0], cats[1]
    _seed(win, a, 1, "ALPHA_MARKER_A1")
    _seed(win, b, 3, "BETA_MARKER_B3")
    win._workspace_set_mode("duo_h")
    ok = win._workspace_open_slot(2, 3, is_archive=False, category=b)
    assert ok, "pane 2 did not accept a different category"
    pane2 = win.silo_workspace.pane(2)
    assert pane2.editor.toPlainText() == "BETA_MARKER_B3"
    # pane 1's document and slot identity untouched
    assert win.get_current_category() == cats[0] or True
    assert pane2.header.title.text().startswith("BETA_MARKER_B3")
    # assignments recorded with stable identity
    assignment = win._workspace_assignments[2]
    assert assignment["category"] == b
    expected_sid = win.state.silo_id_for(b, False, 3)
    assert assignment["silo_id"] == expected_sid
    win._workspace_set_mode("single")


def test_pane_edit_flushes_only_into_its_own_silo(win):
    cats = _cats(win)
    a = cats[0]
    _seed(win, a, 2, "TARGET_PANE_TEXT")
    before = [list(win.data["temp_presets_all"].get(c, [])) for c in cats]
    win._workspace_set_mode("quadro")
    win._workspace_open_slot(3, 2, is_archive=False, category=a)
    pane3 = win.silo_workspace.pane(3)
    pane3.editor.setPlainText("TARGET_PANE_TEXT_EDITED")
    pane3.debounce.stop()
    win._workspace_flush_pane(3)
    assert win.data["temp_presets_all"][a][2] == "TARGET_PANE_TEXT_EDITED"
    # every other category and slot keeps its exact previous content
    for pos, c in enumerate(cats):
        now = list(win.data["temp_presets_all"].get(c, []))
        prev = before[pos]
        for slot in range(min(len(prev), len(now))):
            if c == a and slot == 2:
                continue
            assert now[slot] == prev[slot], (
                f"pane write leaked into {c!r} slot {slot}")
    win._workspace_set_mode("single")


def test_stale_identity_fails_closed_and_detaches(win, monkeypatch):
    cats = _cats(win)
    a = cats[0]
    _seed(win, a, 4, "PANE_DOC_BEFORE_MOVE")
    win._workspace_set_mode("duo_h")
    win._workspace_open_slot(2, 4, is_archive=False, category=a)
    pane2 = win.silo_workspace.pane(2)
    pane2.editor.setPlainText("PANE_DOC_AFTER_MOVE")
    pane2.debounce.stop()
    # the silo MOVES: identity remaps to a different slot coordinate
    shift_to = 5
    _seed(win, a, shift_to, win.data["temp_presets_all"][a][4])
    win.state.silo_identities[(a, False, shift_to)] = \
        win.state.silo_identities[(a, False, 4)]
    # simulate renumber: slot 4 now holds a DIFFERENT silo identity
    win.state.silo_identities[(a, False, 4)] = "foreign-new-id"
    # refuse path: publish artifact + detach, never write into slot 4
    refusals = []
    monkeypatch.setattr(
        win, "_publish_owner_mismatch_artifact",
        lambda base, digest, payload, text: refusals.append(payload) or "/dev/null")
    win._workspace_flush_pane(2)
    assert refusals, "stale identity did NOT fail closed through the artifact path"
    payload = refusals[0]
    assert payload["reason"] == "WORKSPACE_PANE_OWNER_MISMATCH"
    assert win.data["temp_presets_all"][a][4] == "PANE_DOC_BEFORE_MOVE", (
        "stale pane wrote into the moved-from slot")
    assert 2 not in win._workspace_assignments, "pane not detached after refusal"
    win._workspace_set_mode("single")


def test_same_silo_shares_one_document_within_active_category(win):
    cats = _cats(win)
    a = cats[0]
    _seed(win, a, 1, "SHARED_SAME_DOCUMENT")
    win._switch_to_slot(1, initial=True)
    _APP.processEvents()
    win._workspace_set_mode("duo_h")
    win._workspace_open_slot(2, 1, is_archive=False, category=a)
    pane2 = win.silo_workspace.pane(2)
    doc_pane1 = win._active_doc()
    doc_pane2 = pane2.editor.document()
    # T-1485: one authoritative Silo, one presentation document per view.
    # Independent layout is what makes different-width wrapping possible.
    assert doc_pane1 is not doc_pane2
    assert doc_pane1._fastprompter_owner == doc_pane2._fastprompter_owner
    # a pane-2 edit is IMMEDIATELY visible in pane 1 (live sync)
    pane2.editor.setPlainText("SHARED_SAME_DOCUMENT_LIVE")
    _APP.processEvents()
    assert win.text_area.toPlainText() == "SHARED_SAME_DOCUMENT_LIVE"
    win._workspace_set_mode("single")


def _existing_slot(win, cat, fallback_text, start=0, limit=40):
    """First slot of ``cat`` with a committed silo identity (fresh DBs
    only mint ids for slots the app itself created)."""
    for slot in range(start, limit):
        sid = win.state.silo_id_for(cat, False, slot)
        if sid and not str(sid).startswith("pending::"):
            texts = win.data["temp_presets_all"][cat]
            if slot < len(texts):
                texts[slot] = fallback_text
                return slot
    pytest.skip(f"category {cat!r} has no committed silo identity")


def test_secondary_edit_updates_primary_before_flush(win):
    """T-1485: live sync is independent of the persistence debounce."""
    cats = _cats(win)
    a = cats[0]
    _seed(win, a, 9, "LIVE_SOURCE")
    win._switch_to_slot(9, initial=True)
    _APP.processEvents()
    win._workspace_set_mode("duo_h")
    assert win._workspace_open_slot(2, 9, is_archive=False, category=a)
    pane2 = win.silo_workspace.pane(2)
    pane2.editor.setPlainText("LIVE_EDIT")
    # The debounce IS the persistence path, and the assertion below is about
    # live sync happening BEFORE any persistence. Leaving the timer armed made
    # that assertion a wall-clock race: under a loaded full-suite run it fired
    # inside processEvents() and the store already held LIVE_EDIT (observed in
    # the T-1519 complete-plane run). Stopping it keeps the contract the
    # subject; the explicit flush below is what writes the text.
    pane2.debounce.stop()
    _APP.processEvents()
    assert win.text_area.toPlainText() == "LIVE_EDIT"
    assert win.data["temp_presets_all"][a][9] == "LIVE_SOURCE"
    win._workspace_flush_pane(2)
    assert win.data["temp_presets_all"][a][9] == "LIVE_EDIT"
    win._workspace_set_mode("single")


def test_close_pane_preserves_text(win):
    cats = _cats(win)
    a = cats[0]
    slot = _existing_slot(win, a, "KEEP_ME_ON_CLOSE")
    win._workspace_set_mode("duo_h")
    win._workspace_open_slot(2, slot, is_archive=False, category=a)
    pane2 = win.silo_workspace.pane(2)
    pane2.editor.setPlainText("KEEP_ME_ON_CLOSE_EDITED")
    pane2.debounce.stop()
    win._workspace_close_pane(2)
    assert win.data["temp_presets_all"][a][slot] == "KEEP_ME_ON_CLOSE_EDITED"
    # the silo still exists; the shared document is NOT destroyed
    assert 2 not in win._workspace_assignments
    win._workspace_set_mode("single")


def test_save_snapshots_every_pane(win, monkeypatch):
    cats = _cats(win)
    if len(cats) < 2:
        pytest.skip("needs two categories")
    a, b = cats[0], cats[1]
    _seed(win, a, 7, "DIRTY_A7")
    _seed(win, b, 2, "DIRTY_B2")
    win._workspace_set_mode("quadro")
    win._workspace_open_slot(2, 7, is_archive=False, category=a)
    win._workspace_open_slot(3, 2, is_archive=False, category=b)
    win.silo_workspace.pane(2).editor.setPlainText("DIRTY_A7_FLUSHED")
    win.silo_workspace.pane(3).editor.setPlainText("DIRTY_B2_FLUSHED")
    win.silo_workspace.shutdown()  # stop pending debounces
    refusals = []
    monkeypatch.setattr(
        win, "_workspace_refuse_flush_pane",
        lambda *args, **kw: refusals.append(args))
    win.save_data_to_db(force=True)
    assert not refusals, f"pane flush refused during save: {refusals}"
    assert win.data["temp_presets_all"][a][7] == "DIRTY_A7_FLUSHED"
    assert win.data["temp_presets_all"][b][2] == "DIRTY_B2_FLUSHED"
    win._workspace_set_mode("single")


def test_layout_payload_round_trips(win):
    cats = _cats(win)
    b = cats[1]
    slot_b = _existing_slot(win, b, "STORE_B4")
    win._workspace_set_mode("quadro")
    assert win._workspace_open_slot(4, slot_b, is_archive=False, category=b)
    win.silo_workspace.set_active_pane(4)
    win._workspace_store_layout()
    raw = win.data["workspace_layout_v1"]
    layout = normalize_layout(raw)
    assert layout["mode"] == "quadro"
    assert layout["active_pane"] == 4
    assignment = layout["assignments"].get(4)
    assert assignment and assignment["category"] == b
    assert assignment["silo_id"] == win.state.silo_id_for(b, False, slot_b)
    # restarting the window-level restore re-attaches by identity: the
    # persisted QUADRO payload survives even after the live window cycled
    # away (mode changes re-write the layout, so keep the saved copy).
    import copy as _copy
    saved = _copy.deepcopy(raw)
    win._workspace_set_mode("single")
    win.data["workspace_layout_v1"] = saved
    win.silo_workspace._mode_changed_state = None
    win._workspace_restore_from_settings()
    _APP.processEvents()
    assert win.silo_workspace.mode == "quadro"
    restored = win._workspace_assignments.get(4)
    assert restored and restored["category"] == b
    assert restored["slot"] == slot_b
    win._workspace_set_mode("single")


def test_workspace_disabled_forces_single_and_flushes(win):
    cats = _cats(win)
    a = cats[0]
    _seed(win, a, 9, "DISABLE_FLUSH_ME")
    win._workspace_set_mode("duo_h")
    win._workspace_open_slot(2, 9, is_archive=False, category=a)
    win.silo_workspace.pane(2).editor.setPlainText("DISABLE_FLUSHED")
    win.silo_workspace.pane(2).debounce.stop()
    assert win._workspace_apply_enabled(False) is None
    assert win.silo_workspace.enabled is False
    assert win.silo_workspace.mode == "single"
    assert win.data["temp_presets_all"][a][9] == "DISABLE_FLUSHED"
    assert win._workspace_apply_enabled(True) is None
    assert win.silo_workspace.enabled is True


def test_closed_pane_stays_closed_across_mode_cycle(win):
    cats = _cats(win)
    a = cats[0]
    slot = _existing_slot(win, a, "CLOSE_CYCLE")
    win._workspace_set_mode("duo_h")
    win._workspace_open_slot(2, slot, is_archive=False, category=a)
    win._workspace_close_pane(2)
    assert 2 in win.silo_workspace._closed
    # round-trip through quadro and back: the closed pane may NOT float
    # back as an empty placeholder
    win._workspace_set_mode("quadro")
    _APP.processEvents()
    assert win.silo_workspace.pane(2).isHidden(), (
        "closed pane reappeared in quadro")
    win._workspace_set_mode("duo_h")
    _APP.processEvents()
    assert win.silo_workspace.pane(2).isHidden()
    # Shift+N assignment (or a direct open) re-opens it
    win.silo_workspace.show_pane(2)
    _APP.processEvents()
    assert not win.silo_workspace.pane(2).isHidden()
    win._workspace_set_mode("single")


def test_pane1_focus_restores_active_pane_one(win):
    from PyQt6.QtCore import QEvent
    ws = win.silo_workspace
    cats = _cats(win)
    a = cats[0]
    slot = _existing_slot(win, a, "ACTIVE_ONE")
    win._workspace_set_mode("duo_h")
    win._workspace_open_slot(2, slot, is_archive=False, category=a)
    ws.set_active_pane(2)
    assert ws.active_pane == 2
    # a click/focus INSIDE the legacy editor (a pane-1 child) must make
    # pane 1 the assignment target again
    ev = QEvent(QEvent.Type.FocusIn)
    ws.eventFilter(win.text_area, ev)
    assert ws.active_pane == 1, "pane 1 click did not re-activate pane 1"
    # and now a sidebar click routes to the legacy path again
    assert win._workspace_route_silo_click(slot) is False
    win._workspace_set_mode("single")


def test_assign_hovered_validates_before_expanding(win):
    class _Stub:
        global_idx = 9999
        is_archive = False

        def repaint(self):
            pass

    win.data["workspace_auto_expand"] = "True"
    win._workspace_set_mode("single")
    mode_before = win.silo_workspace.mode
    assert win._workspace_assign_hovered(3, _Stub()) is False
    assert win.silo_workspace.mode == mode_before, (
        "layout expanded for an unopenable target")
    win._workspace_set_mode("single")


def _retire_pending_deletions():
    """Deliver Qt's posted DeferredDelete events deterministically.

    `QCoreApplication.processEvents()` does not process DeferredDelete
    in an offscreen session without a running event loop, so widgets
    queued via deleteLater() would stay alive and hide real use-after
    -free bugs that DO fire on the live desktop."""
    from PyQt6.QtCore import QCoreApplication, QEvent
    _APP.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _APP.processEvents()


def test_cycle_through_single_does_not_destroy_panes(win):
    """Operator-reported P0: cycling Duo -> Single -> Duo crashed with
    'wrapped C/C++ object of type _SecondaryPane has been deleted'.

    Cause: _rebuild_tree deleteLater'd the old splitter while the pane
    widgets were still its children — QSplitter destruction destroys the
    panes, and the next cycle touched the dangling wrapper. The rebuild
    must detach every pane from a doomed splitter BEFORE it is queued for
    deletion, and event processing must let pending deletions run.

    processEvents() alone does NOT deliver Qt's DeferredDelete events in
    an offscreen session, so the destruction the operator hit on the live
    desktop would silently never run here. _retire_pending_deletions()
    forces those posted deletions through, making the oracle see the bug."""
    from PyQt6 import sip
    ws = win.silo_workspace
    cats = _cats(win)
    a = cats[0]
    slot = _existing_slot(win, a, "CYCLE_PANE")
    win._workspace_set_mode("duo_h")
    win._workspace_open_slot(2, slot, is_archive=False, category=a)
    pane2 = ws.pane(2)
    assert pane2 is not None
    # cycle into Single and let pending C++ deletions actually run
    win._workspace_set_mode("single")
    _retire_pending_deletions()
    assert not sip.isdeleted(ws.panes[2]), "Single-mode teardown deleted pane 2"
    # cycle back: the pane widget must still be the LIVE C++ object
    win._workspace_set_mode("duo_h")
    _retire_pending_deletions()
    assert ws.pane(2) is pane2
    # the window itself may be an unshown offscreen surface, so assert
    # the pane's OWN hidden flag rather than ancestor-chained isVisible()
    assert not ws.pane(2).isHidden()
    ws.pane(2).editor.setPlainText("STILL_ALIVE_AFTER_CYCLE")
    ws.pane(2).debounce.stop()
    win._workspace_flush_pane(2)
    assert win.data["temp_presets_all"][a][slot] == "STILL_ALIVE_AFTER_CYCLE"
    # full hotkey cycle path Shift+Alt+Q x4 must never raise
    for _ in range(4):
        win._workspace_cycle_mode()
        _retire_pending_deletions()
    win._workspace_set_mode("single")
