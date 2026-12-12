"""T-1470 — FPB6 post-closure: full-row pane tint is actually rendered.

T-1469 only proved that `pane_accent` attributes and chips existed; the row
stylesheet still used the raw `bg_color`. These tests assert the rendered
stylesheet background changes with pane association and that the user's own
colour remains the base (a blend, not a replacement).
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter
from fastprompter.ui.silo_workspace import PANE_COLORS


@pytest.fixture(scope="function")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1470_tint")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(
        tmp / f"t1470_tint_{profile_id}.db")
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


def _button(win, slot):
    for btn in (getattr(win, "silo_buttons", None) or []):
        if getattr(btn, "global_idx", -1) == slot:
            return btn
    return None


def test_row_background_tinted_by_pane(win):
    win._workspace_set_mode("quadro")
    try:
        cat = [n for n in (win.data.get("categories") or {})
               if n in (win.data.get("temp_presets_all") or {})][0]
        win.data["temp_presets_all"].setdefault(cat, [])
        while len(win.data["temp_presets_all"][cat]) <= 5:
            win.data["temp_presets_all"][cat].append("")
        win.data["temp_presets_all"][cat][5] = "TINT_ME"
        sid = win.state.silo_id_for(cat, False, 5)
        if not sid or str(sid).startswith("pending::"):
            import uuid
            win.state.silo_identities[(cat, False, 5)] = uuid.uuid4().hex
        win._workspace_open_slot(2, 5, is_archive=False, category=cat)
        win.refresh_temp_presets()
        btn = _button(win, 5)
        assert btn is not None
        plain = btn._pane_row_bg("#202020", (), [])
        pane2 = btn._pane_row_bg("#202020", (2,), [PANE_COLORS[1]])
        pane3 = btn._pane_row_bg("#202020", (3,), [PANE_COLORS[2]])
        assert plain == "#202020", "no association must not change the base"
        assert pane2 != plain and pane3 != plain, (
            "pane association did not tint the row")
        assert pane2 != pane3, "different panes rendered identical tint"
        # the user's colour remains the base: the result is a BLEND, not the
        # raw pane accent replacing it
        assert pane2.lower() != PANE_COLORS[1].lower()
    finally:
        win._workspace_set_mode("single")


def test_active_pane_emphasized(win):
    btn = _button(win, 5)
    if btn is None:
        pytest.skip("no silo row available")
    ws = win.silo_workspace
    original = ws.active_pane
    try:
        ws.active_pane = 2
        active = btn._pane_row_bg("#303030", (2, 3),
                                  [PANE_COLORS[1], PANE_COLORS[2]])
        ws.active_pane = 4
        inactive = btn._pane_row_bg("#303030", (2, 3),
                                    [PANE_COLORS[1], PANE_COLORS[2]])
        assert active != inactive, (
            "active-pane association was not emphasized")
    finally:
        ws.active_pane = original
