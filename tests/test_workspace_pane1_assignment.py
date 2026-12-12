"""T-1468 — FPB6 Phase F: Shift+1 assigns the hovered Silo to pane 1.

FPB6-FE7B730433F8 requires Shift+1..4 to assign the hovered Silo to
panes 1..4. The T-1466 delivery only accepted 2..4,
`_workspace_assign_hovered()` rejected pane 1, so Shift+1 did nothing.
Pane 1 is the MAIN editor: the assignment must open the Silo there
through the established safe `_switch_to_slot` workflow (flush + owner
checks + category switch), never by editing the hovered Silo and never
by disturbing already-assigned secondary panes. The oracle validates the
resulting stable silo_id, not merely the pane number.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication, QWidget

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1468_pane1")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(
        tmp / f"t1468_{profile_id}.db")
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


class _Hovered(QWidget):
    """Sidebar Silo row as the key filter sees it (global_idx carrier).

    A real QWidget: the production handler calls sip.isdeleted(button)."""

    def __init__(self, slot, is_archive=False):
        super().__init__()
        self.global_idx = slot
        self.is_archive = is_archive


def _cats(win):
    names = list(win.data.get("categories") or {})
    return [n for n in names if n in (win.data.get("temp_presets_all") or {})]


def _existing_slot(win, cat, fallback_text, start=0, limit=40):
    for slot in range(start, limit):
        sid = win.state.silo_id_for(cat, False, slot)
        if sid and not str(sid).startswith("pending::"):
            texts = win.data["temp_presets_all"][cat]
            if slot < len(texts):
                texts[slot] = fallback_text
                # The active category's live editor reads temp_presets, not
                # temp_presets_all. Keep both in step so a Shift+1 targeting
                # the already-open slot sees the same marker on screen.
                if cat == win.get_current_category():
                    win.data["temp_presets"][slot] = fallback_text
                    if slot == win.active_temp_slot:
                        doc = win._active_doc()
                        if doc is not None:
                            doc.setPlainText(fallback_text)
                            doc._fastprompter_loaded_text_token = fallback_text
                            doc._fastprompter_flushed_rev = doc.revision()
                return slot
    pytest.skip(f"category {cat!r} has no committed silo identity")


def test_shift1_opens_silo_in_main_pane(win):
    cats = _cats(win)
    a = cats[0]
    slot = _existing_slot(win, a, "SHIFT1_MAIN_TARGET")
    win._workspace_set_mode("duo_h")
    win.data["workspace_auto_expand"] = "True"
    other = _existing_slot(win, a, "SHIFT1_OTHER", start=slot + 1)
    win._workspace_open_slot(2, other, is_archive=False, category=a)
    before_2 = dict(win._workspace_assignments.get(2) or {})
    try:
        assert win._workspace_assign_hovered(1, _Hovered(slot)) is True, (
            "Shift+1 must assign the hovered Silo to pane 1")
        # the main editor really holds that Silo: identity, not pane number
        assert win.active_temp_slot == slot
        assert not win.active_is_archive
        assert win.text_area.toPlainText() == "SHIFT1_MAIN_TARGET"
        # stable identity of the opened silo matches the row
        current = win._active_doc()
        assert current is not None
        assert getattr(current, "_fastprompter_owner", None) == (a, False, slot)
        # the secondary pane keeps its own assignment untouched
        assert dict(win._workspace_assignments.get(2) or {}) == before_2
        pane2 = win.silo_workspace.pane(2)
        assert pane2 is not None and pane2.editor.toPlainText() == "SHIFT1_OTHER"
    finally:
        win._workspace_set_mode("single")


def test_shift1_invalid_slot_is_refused(win):
    before = win.active_temp_slot
    assert win._workspace_assign_hovered(1, _Hovered(9999)) is False
    assert win.active_temp_slot == before, "an invalid Shift+1 switched the editor"
    assert win._workspace_assign_hovered(1, _Hovered(-1)) is False


def test_shift1_when_the_silo_is_already_open(win):
    cats = _cats(win)
    a = cats[0]
    slot = _existing_slot(win, a, "SHIFT1_SAME")
    win._workspace_set_mode("duo_h")
    try:
        assert win._workspace_assign_hovered(1, _Hovered(slot)) is True
        first = win.text_area.toPlainText()
        assert first == "SHIFT1_SAME"
        # repeated assignment is a no-op, not a destructive re-switch
        assert win._workspace_assign_hovered(1, _Hovered(slot)) is True
        assert win.active_temp_slot == slot
        assert win.text_area.toPlainText() == "SHIFT1_SAME"
    finally:
        win._workspace_set_mode("single")


def test_shift2_through_4_assign_with_stable_ids(win):
    cats = _cats(win)
    a = cats[0]
    slots = [_existing_slot(win, a, f"SHIFTN_{n}", start=n) for n in (2, 3, 4)]
    win._workspace_set_mode("quadro")
    win.data["workspace_auto_expand"] = "False"
    try:
        for pane_no, slot in zip((2, 3, 4), slots):
            win.silo_workspace.set_active_pane(1)
            assert win._workspace_assign_hovered(pane_no, _Hovered(slot)) is True
            assignment = win._workspace_assignments[pane_no]
            assert assignment["category"] == a
            assert assignment["slot"] == slot
            assert assignment["silo_id"] == win.state.silo_id_for(
                a, False, slot), f"pane {pane_no} silo identity mismatch"
    finally:
        win._workspace_set_mode("single")


def test_disabled_auto_expand_still_refuses_higher_pane(win):
    cats = _cats(win)
    a = cats[0]
    slot = _existing_slot(win, a, "SHIFTN_NOEXPAND", start=10)
    win.data["workspace_auto_expand"] = "False"
    win._workspace_set_mode("duo_h")
    win._workspace_assignments.pop(4, None)
    try:
        assert win._workspace_assign_hovered(4, _Hovered(slot)) is False
        assert win.silo_workspace.mode == "duo_h"
        assert 4 not in win._workspace_assignments
    finally:
        win._workspace_set_mode("single")


def test_shift1_passes_through_when_workspace_disabled(win):
    ws = win.silo_workspace
    cat = _cats(win)[0]
    slot = _existing_slot(win, cat, "SHIFT1_DISABLED")
    ws.set_enabled(False)
    try:
        assert win._workspace_assign_hovered(1, _Hovered(slot)) is False
    finally:
        ws.set_enabled(True)
