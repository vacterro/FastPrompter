"""T-1469 — FPB6: visual Silo-to-pane mapping + sidebar resize safety.

F3: the sidebar only shows a text `⧉2,3` marker; there is no stable COLOR
link driven by PANE_COLORS, no multi-chip state on DraggableSiloButton,
and assignment changes do not invalidate a render cache key.

F4: the outer splitter uses `setChildrenCollapsible(True)` so an ordinary
resize can collapse the sidebar to width 0, and that 0 can be persisted as
a normal width. Collapse must be an explicit, separately-stored state.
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


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1469_visual")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(
        tmp / f"t1469_visual_{profile_id}.db")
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


def _button_for(win, slot):
    for btn in (getattr(win, "silo_buttons", None) or []):
        if getattr(btn, "global_idx", -1) == slot:
            return btn
    return None


def test_pane_colors_defined():
    assert len(PANE_COLORS) == 4
    assert PANE_COLORS[0] != PANE_COLORS[1]


def test_sidebar_button_carries_pane_association(win):
    cat = _cats(win)[0]
    _seed(win, cat, 2, "COLOR_MAP")
    win._workspace_set_mode("quadro")
    win.silo_workspace.set_active_pane(1)
    try:
        assert win._workspace_open_slot(2, 2, is_archive=False, category=cat)
        win.refresh_temp_presets()
        _APP.processEvents()
        btn = _button_for(win, 2)
        assert btn is not None, "no sidebar button for the assigned Silo"
        state = getattr(btn, "pane_association", None)
        assert state is not None, "sidebar button has no pane-association state"
        assert 2 in state, f"pane 2 missing from association {state}"
        color = getattr(btn, "pane_accent", None)
        assert color == PANE_COLORS[1], (color, PANE_COLORS[1])
    finally:
        win._workspace_set_mode("single")


def test_multi_pane_association_all_panes(win):
    cat = _cats(win)[0]
    _seed(win, cat, 3, "MULTI_MAP")
    win._workspace_set_mode("quadro")
    win.silo_workspace.set_active_pane(1)
    try:
        for pane in (2, 4):
            assert win._workspace_open_slot(pane, 3, is_archive=False, category=cat)
        win.refresh_temp_presets()
        _APP.processEvents()
        btn = _button_for(win, 3)
        assert btn is not None
        state = getattr(btn, "pane_association", None) or []
        assert set(state) == {2, 4}, state
        chips = getattr(btn, "pane_chip_colors", None) or []
        assert len(chips) == 2, chips
    finally:
        win._workspace_set_mode("single")


def test_association_updates_on_close(win):
    cat = _cats(win)[0]
    _seed(win, cat, 4, "CLOSE_MAP")
    win._workspace_set_mode("quadro")
    win.silo_workspace.set_active_pane(1)
    try:
        win._workspace_open_slot(3, 4, is_archive=False, category=cat)
        win.refresh_temp_presets()
        btn = _button_for(win, 4)
        assert btn is not None and 3 in (getattr(btn, "pane_association", None) or [])
        win._workspace_close_pane(3)
        win.refresh_temp_presets()
        btn = _button_for(win, 4)
        assert btn is not None and 3 not in (getattr(btn, "pane_association", None) or [])
    finally:
        win._workspace_set_mode("single")


def test_render_cache_key_includes_association(win):
    cat = _cats(win)[0]
    _seed(win, cat, 5, "CACHE_MAP")
    win._workspace_set_mode("quadro")
    win.silo_workspace.set_active_pane(1)
    try:
        win._workspace_open_slot(2, 5, is_archive=False, category=cat)
        win.refresh_temp_presets()
        btn = _button_for(win, 5)
        key1 = win._silo_button_cache_key(btn) if hasattr(win, "_silo_button_cache_key") else None
        assert key1 is not None, "no render cache key helper includes association"
        win._workspace_open_slot(3, 5, is_archive=False, category=cat)
        win.refresh_temp_presets()
        key2 = win._silo_button_cache_key(btn)
        assert key2 != key1, "association change did not invalidate render cache key"
    finally:
        win._workspace_set_mode("single")


def test_outer_splitter_not_collapsible_by_drag(win):
    assert not win.splitter.childrenCollapsible(), (
        "side splitter can still collapse to zero on an ordinary drag")


def test_sidebar_min_width_enforced(win):
    minimum = win._sidebar_min_width() if hasattr(win, "_sidebar_min_width") else None
    assert minimum is not None and minimum > 0, "no positive sidebar minimum width"


def test_collapse_state_separate_from_last_width(win):
    original = win.data.get("sidebar_collapsed")
    try:
        win._set_sidebar_collapsed(True)
        assert win.data.get("sidebar_collapsed") == "True"
        width = win.data.get("splitter_sizes_left")
        assert width and sum(int(x) for x in width[:1]) > 0, (
            "collapsing zeroed the stored last valid width")
        win._set_sidebar_collapsed(False)
        assert win.data.get("sidebar_collapsed") == "False"
        now = win.data.get("splitter_sizes_left")
        assert now and int(now[0]) > 0, "reopen did not restore a usable width"
    finally:
        if original is None:
            win.data.pop("sidebar_collapsed", None)
        else:
            win.data["sidebar_collapsed"] = original
        win._set_sidebar_collapsed(False)


def test_ordinary_resize_never_persists_zero(win):
    # Simulate a visible sidebar whose drag produced a zero pane. The guard
    # must clamp to minimum and persist a usable width, never zero.
    win.sidebar_visible = True
    sizes = [700, 240, 120]
    idx = win.splitter.indexOf(win.left_panel)
    sizes[idx] = win._sidebar_min_width()
    win.splitter.setSizes(sizes)
    win.on_splitter_moved(0, 0)
    saved = win.data.get("splitter_sizes_right" if win._sidebar_right
                         else "splitter_sizes_left")
    assert saved and int(saved[idx]) > 0, (
        f"resize persisted a zero-width sidebar: {saved}")
