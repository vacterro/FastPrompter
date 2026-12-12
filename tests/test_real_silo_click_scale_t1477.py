"""T-1477: real QTest sidebar click must not change typography or scale.

The earlier T-1475 oracle called ``_switch_to_slot()`` directly. This one
delivers a real mouse press/release to the sidebar ``SnippetWidget`` row and
records the first event (DPI, stylesheet, font, geometry) that diverges.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtGui import QFontInfo, QFontMetrics
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])


def _snap(win):
    ed = win.text_area
    f = ed.font()
    doc = ed.document()
    return {
        "font_family": f.family(),
        "font_pt": f.pointSize(),
        "doc_pt": doc.defaultFont().pointSize(),
        "resolved_px": QFontInfo(f).pixelSize(),
        "metrics_h": QFontMetrics(f).height(),
        "editor_w": ed.viewport().width(),
        "dpi": _APP.primaryScreen().logicalDotsPerInchX() if _APP.primaryScreen() else 0,
        "qss_len": len(_APP.styleSheet()),
        "font_size": str(win.data.get("font_size")),
        "ui_scale": str(win.data.get("ui_scale")),
        "language": str(win.data.get("language")),
        "theme": str(win.data.get("theme")),
        "sidebar": bool(getattr(win, "sidebar_visible", True)),
    }


def _row(win, idx):
    from fastprompter.ui.snippet_panel import DraggableSiloButton
    for row in win.findChildren(DraggableSiloButton):
        if getattr(row, "global_idx", None) == idx and not getattr(row, "is_archive", False):
            return row
    return None


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    import fastprompter.core.state as state_mod
    import fastprompter.utils.portable_backup as backup_mod
    from fastprompter.main import FastPrompter

    tmp = tmp_path_factory.mktemp("real_click")
    od, ob = state_mod.get_db_path, backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(tmp / f"rc_{profile_id}.db")
    backup_mod.run_portable_backup = lambda *a, **k: None
    orig = {n: getattr(FastPrompter, n) for n in (
        "setup_single_instance_server", "register_all_hotkeys",
        "unregister_all_hotkeys")}
    for n in orig:
        setattr(FastPrompter, n, lambda self, *a, **k: None)
    w = FastPrompter()
    for _ in range(6):
        _APP.processEvents()
    w._initializing_ui = False
    w._suspend_temp_sync = False
    w._workspace_restore_from_settings()
    _APP.processEvents()
    try:
        yield w
    finally:
        w.silo_workspace.shutdown()
        w._in_physical_teardown = True
        w._push_shutdown()
        if getattr(w, "state", None) is not None:
            w.state.conn = None
        w.close()
        from _qt_retire import retire
        retire(w)
        for n, v in orig.items():
            setattr(FastPrompter, n, v)
        state_mod.get_db_path, backup_mod.run_portable_backup = od, ob


def test_real_click_active_silo_changes_nothing(win):
    """VS02 with a real mouse click on the sidebar row."""
    idx = win.active_temp_slot
    row = _row(win, idx)
    assert row is not None, "active silo row not found"
    before = _snap(win)
    QTest.mouseClick(row, Qt.MouseButton.LeftButton, pos=QPoint(4, 8))
    for _ in range(4):
        _APP.processEvents()
    after = _snap(win)
    typography = ("font_family", "font_pt", "doc_pt", "resolved_px",
                  "metrics_h", "font_size", "ui_scale", "language", "theme")
    for key in typography:
        assert after[key] == before[key], f"real click changed {key}: {before[key]} -> {after[key]}"


def test_real_click_other_silo_changes_no_global_prefs(win):
    """A different Silo may change content, never global font/scale/theme."""
    idx = win.active_temp_slot
    other = next((i for i in range(min(3, len(win.data.get("temp_presets") or [])))
                  if i != idx), None)
    if other is None:
        pytest.skip("no second Silo available")
    row = _row(win, other)
    assert row is not None
    before = _snap(win)
    QTest.mouseClick(row, Qt.MouseButton.LeftButton, pos=QPoint(4, 8))
    for _ in range(4):
        _APP.processEvents()
    after = _snap(win)
    for key in ("font_size", "ui_scale", "language", "theme", "qss_len", "dpi"):
        assert after[key] == before[key], f"click changed {key}: {before[key]} -> {after[key]}"
    # return to original
    row = _row(win, idx)
    if row is not None:
        QTest.mouseClick(row, Qt.MouseButton.LeftButton, pos=QPoint(4, 8))
        _APP.processEvents()
