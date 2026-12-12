"""T-1470 — FPB6 post-closure: sidebar collapse/lifecycle is one contract.

T-1469 set `setChildrenCollapsible(False)` yet `apply_sidebar_position()`
still called `setCollapsible(sidebar_idx, True)`; that per-child override wins.
The persisted collapse flag was written but never read at restore, and a
collapse wrote a zero width into the ordinary splitter-size setting.

These tests drive the real splitter and a real save/reopen cycle: a drag may
never collapse the sidebar, an explicit collapse must survive restart, and
reopening must come back at the last usable width from either side.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter


@pytest.fixture(scope="function")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1470_sidebar")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(
        tmp / f"t1470_sidebar_{profile_id}.db")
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


def _sizes(win):
    idx = win.splitter.indexOf(win.left_panel)
    return win.splitter.sizes(), idx


def test_per_child_collapsible_override_is_gone(win):
    """Both sides, with and without the files dock in the splitter."""
    for right in (False, True):
        win.data["sidebar_right"] = "True" if right else "False"
        win.apply_sidebar_position()
        idx = win.splitter.indexOf(win.left_panel)
        assert idx >= 0
        assert not win.splitter.isCollapsible(idx), (
            f"per-child collapsible overrides the global policy (right={right})")
        centre = win.splitter.indexOf(win.center_panel)
        assert not win.splitter.isCollapsible(centre), (
            "centre panel must remain non-collapsible")


def test_drag_to_zero_cannot_collapse_visible_sidebar(win):
    """A zero drag clamps to the minimum and never hides the sidebar."""
    win.data["sidebar_right"] = "False"
    win.apply_sidebar_position()
    _sizes_before, idx = _sizes(win)
    sizes = list(win.splitter.sizes())
    sizes[idx] = 0
    win.splitter.setSizes(sizes)
    win.on_splitter_moved(0, idx)
    after, idx2 = _sizes(win)
    assert after[idx2] >= win._sidebar_min_width(), (
        f"drag collapsed the sidebar: {after}")
    assert win.sidebar_visible is True


def test_explicit_collapse_keeps_expanded_width_and_restores(win):
    win.data["sidebar_right"] = "False"
    win.apply_sidebar_position()
    win._set_sidebar_collapsed(False)
    _, idx = _sizes(win)
    expanded = win.splitter.sizes()[idx]
    assert expanded > 0
    win._set_sidebar_collapsed(True)
    assert win.data.get("sidebar_collapsed") == "True"
    assert win.sidebar_visible is False
    assert win.splitter.sizes()[idx] == 0
    # the ordinary width field must NOT keep the collapsed zero geometry
    key = "splitter_sizes_right" if win._sidebar_right else "splitter_sizes_left"
    saved = win.data.get(key)
    assert saved and int(saved[idx]) > 0, (
        f"collapse persisted a zero ordinary width: {saved}")
    win._set_sidebar_collapsed(False)
    assert win.sidebar_visible is True
    assert win.splitter.sizes()[idx] == expanded


def test_collapse_survives_reopen_from_both_sides(win):
    for right in (False, True):
        win.data["sidebar_right"] = "True" if right else "False"
        win.apply_sidebar_position()
        win._set_sidebar_collapsed(False)
        _, idx = _sizes(win)
        expanded = win.splitter.sizes()[idx]
        win._set_sidebar_collapsed(True)
        # simulate restart: restore reads persisted intent, not pane sizes
        win.apply_sidebar_position()
        assert win.data.get("sidebar_collapsed") == "True"
        assert win.sidebar_visible is False, (
            f"restart reopened a collapsed sidebar (right={right})")
        assert win.splitter.sizes()[idx] == 0
        win._set_sidebar_collapsed(False)
        assert win.splitter.sizes()[idx] == expanded, (
            f"reopen lost the last usable width (right={right})")


def test_ordinary_drag_state_is_not_mistaken_for_collapse(win):
    win.data["sidebar_right"] = "False"
    win.apply_sidebar_position()
    win._set_sidebar_collapsed(False)
    _, idx = _sizes(win)
    sizes = list(win.splitter.sizes())
    widths = sizes[idx] + 40
    sizes[idx] = widths
    win.splitter.setSizes(sizes)
    win.on_splitter_moved(0, idx)
    assert win.data.get("sidebar_collapsed") in (None, "False")
    assert win.sidebar_visible is True
    win.apply_sidebar_position()
    assert win.sidebar_visible is True


@pytest.mark.parametrize("bad", ["abc", "12.5"])
def test_corrupt_last_expanded_width_never_breaks_the_toggle(win, bad):
    """T-1581: the collapse/reopen branches parsed the stored width raw."""
    win._set_sidebar_collapsed(False)
    win.data["sidebar_last_expanded_width"] = bad
    win._set_sidebar_collapsed(True)
    win._set_sidebar_collapsed(False)
    sizes, idx = _sizes(win)
    assert sizes[idx] >= win._sidebar_min_width()


def test_corrupt_saved_size_list_does_not_break_collapse(win):
    """T-1581: a corrupt element in the persisted size list is coerced."""
    win._set_sidebar_collapsed(False)
    key = "splitter_sizes_right" if win._sidebar_right else "splitter_sizes_left"
    win.data[key] = ["x", 1, 2]
    win._set_sidebar_collapsed(True)
    win._set_sidebar_collapsed(False)
    sizes, idx = _sizes(win)
    assert sizes[idx] >= win._sidebar_min_width()
