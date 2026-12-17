"""Silo drag preview + selected-group tint controls.

Plain drag must show a soft landing band; Ctrl drag must highlight the row
that will receive the silo as a child. A selected/active silo tints its row
and the descendants nested inside it so the group reads as one unit.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QPointF, Qt
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter
from fastprompter.ui.snippet_panel import (
    FP_INTERNAL_DRAG_MIME,
    _encode_internal_drag,
)

NAMES = ["alpha", "bravo", "charlie", "delta", "echo"]


class _Mime:
    def __init__(self, kind="silo", slot=0):
        self.kind = kind
        self.slot = slot

    def hasFormat(self, fmt):
        return fmt == FP_INTERNAL_DRAG_MIME

    def data(self, _fmt):
        return _encode_internal_drag(self.kind, "", self.slot)


class _DragEvent:
    def __init__(self, pos):
        self._pos = QPointF(pos)
        self.accepted = False

    def mimeData(self):
        return _Mime()

    def position(self):
        return self._pos

    def acceptProposedAction(self):
        self.accepted = True


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("silo_highlight")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(tmp / f"r_{profile_id}.db")
    backup_mod.run_portable_backup = lambda data, profile_id=1, **_kw: None
    originals = {name: getattr(FastPrompter, name) for name in (
        "setup_single_instance_server", "register_all_hotkeys",
        "unregister_all_hotkeys")}
    for name in originals:
        setattr(FastPrompter, name, lambda self, *a, **k: None)
    w = FastPrompter()
    w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    w.resize(360, 820)
    w.show()
    _APP.processEvents()
    w._initializing_ui = False
    w._suspend_temp_sync = False
    try:
        yield w
    finally:
        for name in ("auto_save_timer", "topmost_timer", "_cache_timer"):
            timer = getattr(w, name, None)
            if timer is not None:
                timer.stop()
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


@pytest.fixture
def w(win):
    win.data["temp_presets"][:] = list(NAMES)
    win.data["silo_gaps"][:] = []
    win.data["silo_gap_names"] = {}
    win.data["silo_gap_names_all"] = {win.get_current_category(): {}}
    win.data["pinned_silos"][:] = []
    win.data["silo_children"] = {}
    win.data["silo_collapsed"][:] = []
    win.data["silo_selected"] = []
    win.active_temp_slot = 0
    win.active_is_archive = False
    win.silo_docs[:] = []
    win.silo_page = 0
    win._silo_selection_source = None
    win._switch_to_slot(0, initial=True)
    _APP.processEvents()
    win.refresh_temp_presets()
    _APP.processEvents()
    return win


def _visible_buttons(w):
    return [b for b in w.silo_buttons if not b.isHidden() and b.global_idx >= 0]


def test_plain_drag_shows_landing_highlight_above_rows(w, monkeypatch):
    drop = w.silos_widget
    btns = _visible_buttons(w)
    assert len(btns) >= 2
    monkeypatch.setattr(QApplication, "keyboardModifiers",
                        staticmethod(lambda: Qt.KeyboardModifier.NoModifier))
    ev = _DragEvent(btns[1].geometry().center())
    drop.dragMoveEvent(ev)

    assert ev.accepted
    assert drop._drop_state[0] == "move"
    overlay = drop._drop_overlay
    assert overlay is not None and overlay.isVisible()
    assert overlay.geometry() == drop.rect()
    img = QImage(overlay.size(), QImage.Format.Format_ARGB32)
    img.fill(0)
    overlay.render(img)
    assert any(img.pixelColor(x, y).alpha() > 0
               for x in range(0, img.width(), 4)
               for y in range(0, img.height(), 4))

    drop.dragLeaveEvent(object())
    assert drop._drop_state is None
    assert not overlay.isVisible()


def test_ctrl_drag_highlights_the_nest_target_row(w, monkeypatch):
    drop = w.silos_widget
    btns = _visible_buttons(w)
    assert len(btns) >= 2
    monkeypatch.setattr(QApplication, "keyboardModifiers",
                        staticmethod(
                            lambda: Qt.KeyboardModifier.ControlModifier))
    target = btns[1]
    ev = _DragEvent(target.geometry().center())
    drop.dragMoveEvent(ev)

    assert ev.accepted
    mode, rect = drop._drop_state
    assert mode == "nest"
    assert rect == target.geometry()
    overlay = drop._drop_overlay
    assert overlay is not None and overlay.isVisible()
    img = QImage(overlay.size(), QImage.Format.Format_ARGB32)
    img.fill(0)
    overlay.render(img)
    inside = target.geometry().center()
    assert img.pixelColor(inside).alpha() > 0
    # the whole row is outlined, not merely the tiny insertion line
    assert img.pixelColor(target.geometry().left() + 2,
                          target.geometry().center().y()).alpha() > 0


def _row_bg(btn):
    import re
    m = re.search(r"background-color:\s*(#[0-9a-fA-F]{6})", btn.styleSheet())
    return m.group(1).lower() if m else None


def test_selected_parent_tints_its_nested_children_only(w):
    # parent 0, child 1, grandchild 2, unrelated 3
    w.data["silo_children"] = {"0": [1], "1": [2]}
    w.active_temp_slot = 3
    w.data["silo_selected"] = []
    w._silo_selection_source = None
    w.refresh_temp_presets()
    _APP.processEvents()
    by_idx = {b.global_idx: b for b in _visible_buttons(w)}
    plain = _row_bg(by_idx[4])
    assert _row_bg(by_idx[1]) == plain
    assert _row_bg(by_idx[2]) == plain

    w.toggle_silo_selection(0)
    _APP.processEvents()
    by_idx = {b.global_idx: b for b in _visible_buttons(w)}
    assert _row_bg(by_idx[1]) != plain, "child of selected silo lacks tint"
    assert _row_bg(by_idx[2]) != plain, "grandchild of selected silo lacks tint"
    assert _row_bg(by_idx[4]) == plain, "unrelated row must not be tinted"
    assert "3px solid #ffd54a" in by_idx[0].styleSheet()

    w.clear_silo_selection()
    _APP.processEvents()
    by_idx = {b.global_idx: b for b in _visible_buttons(w)}
    assert _row_bg(by_idx[1]) == plain
    assert _row_bg(by_idx[2]) == plain


def test_active_parent_tints_its_children(w):
    w.data["silo_children"] = {"0": [1], "2": []}
    w.active_temp_slot = 0
    w.data["silo_selected"] = []
    w._silo_selection_source = None
    w.refresh_temp_presets()
    _APP.processEvents()
    by_idx = {b.global_idx: b for b in _visible_buttons(w)}
    assert _row_bg(by_idx[1]) != _row_bg(by_idx[4])
    assert w._silo_group_highlight(0) == 2
    assert w._silo_group_highlight(1) == 1
    assert w._silo_group_highlight(3) == 0
