"""T-1468 — FPB6 Phase F: named layout presets + immediate settings import.

The old delivery persisted ONE anonymous layout in `workspace_layout_v1`.
FPB6 asks for Single / Duo H / Duo V / Quadro / Compare 2 and USER-saved
named presets. Presets store stable Silo references, never duplicated content.
Settings import must apply Workspace state immediately, not after a restart.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter
from fastprompter.ui.silo_workspace import BUILTIN_PRESETS, normalize_layout


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1468_presets")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(
        tmp / f"t1468_presets_{profile_id}.db")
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


def test_builtin_presets_defined():
    assert BUILTIN_PRESETS
    assert "Single" in BUILTIN_PRESETS
    assert "Duo Horizontal" in BUILTIN_PRESETS
    assert "Duo Vertical" in BUILTIN_PRESETS
    assert "Quadro" in BUILTIN_PRESETS
    assert "Compare 2" in BUILTIN_PRESETS


def test_save_apply_rename_delete_user_preset(win):
    win._workspace_set_mode("quadro")
    win._workspace_store_layout()
    win._workspace_save_preset("Night Compare")
    presets = win._workspace_presets()
    assert "Night Compare" in presets
    saved = presets["Night Compare"]
    # stores identity/reference, never duplicated Silo text
    assert "assignments" in saved
    assert "mode" in saved
    assert "text_presets_all" not in str(saved)
    # apply after changing layout
    win._workspace_set_mode("single")
    assert win._workspace_apply_preset("Night Compare")
    assert win.silo_workspace.mode == "quadro"
    # rename
    assert win._workspace_rename_preset("Night Compare", "Renamed")
    presets = win._workspace_presets()
    assert "Renamed" in presets and "Night Compare" not in presets
    # delete custom preset
    assert win._workspace_delete_preset("Renamed")
    assert "Renamed" not in win._workspace_presets()
    win._workspace_set_mode("single")


def test_builtin_preset_apply(win):
    assert win._workspace_apply_preset("Duo Vertical")
    assert win.silo_workspace.mode == "duo_v"
    assert win._workspace_apply_preset("Single")
    assert win.silo_workspace.mode == "single"
    assert win._workspace_apply_preset("Compare 2")
    assert win.silo_workspace.mode == "duo_h"


def test_preset_payload_is_normalized():
    layout = normalize_layout(BUILTIN_PRESETS["Quadro"])
    assert layout["mode"] == "quadro"
    assert layout["active_pane"] in range(1, 5)


def test_settings_import_applies_workspace_enabled_immediately(win):
    ws = win.silo_workspace
    # Simulate a settings import that replaces `data` and refreshes the
    # checkbox model with blocked signals (as the real import path does).
    original = dict(win.data)
    original_enabled = ws.enabled
    try:
        imported = dict(win.data)
        imported["workspace_enabled"] = "False" if original_enabled else "True"
        imported["workspace_layout_v1"] = normalize_layout(
            {"mode": "single", "active_pane": 1})
        win._apply_imported_settings(imported)
        assert ws.enabled == (imported["workspace_enabled"] == "True"), (
            "settings import changed the checkbox but did not apply Workspace state")
        # and no documents were reset by the import
        assert win.data.get("categories") == original.get("categories")
    finally:
        win._apply_imported_settings(original)
        win._workspace_apply_enabled(original_enabled)
