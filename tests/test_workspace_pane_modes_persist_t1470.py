"""T-1470 — FPB6 post-closure: per-pane visual modes round-trip.

T-1469 stored only the overall workspace mode, assignments and ratios, so a
pane left in preview/kanban/table reverted to text on restart or when a
preset was applied. A mode is presentation, not Silo content: it must survive
identity resolution and be restorable independently of the Silo type.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter
from fastprompter.ui.silo_workspace import (
    PANE_MODES,
    default_layout,
    layout_to_jsonable,
    normalize_layout,
)


@pytest.fixture(scope="function")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1470_modes")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(
        tmp / f"t1470_modes_{profile_id}.db")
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


def test_pane_modes_round_trip_codec():
    raw = {"mode": "quadro", "pane_modes": {
        "2": "preview", "3": "kanban", "4": "table", "1": "text", "9": "text"}}
    norm = normalize_layout(raw)
    assert norm["pane_modes"] == {"2": "preview", "3": "kanban", "4": "table"}
    saved = layout_to_jsonable(norm)
    assert saved["pane_modes"] == norm["pane_modes"]
    assert "pane_modes" in default_layout(), (
        "new profiles have no pane_modes default")
    # malformed data fails safe
    bad = normalize_layout({"pane_modes": {"2": "bogus", 3: "text"}})
    assert bad["pane_modes"] == {"3": "text"}


def test_payload_captures_every_pane_mode(win):
    ws = win.silo_workspace
    win._workspace_set_mode("quadro")
    try:
        for pane_no, mode in ((2, "preview"), (3, "kanban"), (4, "table")):
            assert win._workspace_set_pane_mode(pane_no, mode)
        payload = ws.payload()
        assert payload["pane_modes"] == {
            "2": "preview", "3": "kanban", "4": "table"}
    finally:
        win._workspace_set_mode("single")


def test_restore_applies_modes_after_assignments(win):
    ws = win.silo_workspace
    win._workspace_set_mode("quadro")
    try:
        layout = {
            "mode": "quadro",
            "pane_modes": {"2": "table", "3": "preview", "4": "kanban"},
        }
        ws.restore(layout)
        assert ws.pane(2).mode == "table"
        assert ws.pane(3).mode == "preview"
        assert ws.pane(4).mode == "kanban"
        assert set(PANE_MODES) >= {"text", "preview", "kanban", "table"}
    finally:
        win._workspace_set_mode("single")
