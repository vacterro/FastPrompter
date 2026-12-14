"""T-1624: dragging a silo row must start an internal silo drag.

Operator report (2026-12-14): "Не работает перетасовка silos перетягиванием" —
dragging a silo row does not reorder it.

The existing controls (T-1506, T-1313) drive ``SiloDropWidget.dropEvent``
directly, so they prove the DROP side while saying nothing about whether a
real mouse gesture ever produces a drag.  These controls drive the gesture:
press on the row, move past ``startDragDistance``, and require a QDrag whose
MIME payload decodes to this row's slot.

Synthetic profile only. No user data.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QMimeData, QPoint, QPointF, Qt
from PyQt6.QtGui import QDrag, QDropEvent
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter
from fastprompter.ui.snippet_panel import (
    FP_INTERNAL_DRAG_MIME,
    _decode_internal_drag,
    _encode_internal_drag,
)

NAMES = ["alpha", "bravo", "charlie", "delta"]


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1624_silo_drag")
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
    win.active_temp_slot = 0
    win.active_is_archive = False
    win.silo_docs[:] = []
    win.silo_page = 0
    win._switch_to_slot(0, initial=True)
    _APP.processEvents()
    win.refresh_temp_presets()
    _APP.processEvents()
    return win


def _first_visible_button(w):
    rows = [b for b in w.silo_buttons if not b.isHidden() and b.global_idx >= 0]
    assert rows, "no visible silo rows"
    return rows[0]


def _drive_drag(w, button, monkeypatch):
    """Press, move past the drag threshold, and capture any QDrag started."""
    started: list[dict] = []

    real_exec = QDrag.exec

    def fake_exec(self, *args, **kwargs):
        mime = self.mimeData()
        started.append({
            "has_internal": mime.hasFormat(FP_INTERNAL_DRAG_MIME),
            "decoded": _decode_internal_drag(mime),
            "urls": [url.toLocalFile() for url in mime.urls()],
        })
        return Qt.DropAction.IgnoreAction

    monkeypatch.setattr(QDrag, "exec", fake_exec)
    try:
        from PyQt6.QtGui import QMouseEvent

        local = QPoint(button.width() // 3, button.height() // 2)
        press = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            QPointF(local), QPointF(button.mapToGlobal(local)),
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier)
        button.mousePressEvent(press)
        move = QMouseEvent(
            QMouseEvent.Type.MouseMove,
            QPointF(local + QPoint(40, 40)),
            QPointF(button.mapToGlobal(local + QPoint(40, 40))),
            Qt.MouseButton.NoButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier)
        button.mouseMoveEvent(move)
    finally:
        monkeypatch.setattr(QDrag, "exec", real_exec)
    return started


def test_a_silo_row_starts_an_internal_drag(w, monkeypatch):
    button = _first_visible_button(w)

    started = _drive_drag(w, button, monkeypatch)

    assert started, "dragging a silo row did not start any QDrag"
    assert started[0]["has_internal"] is True
    kind, _category, slot = started[0]["decoded"]
    assert kind == "silo"
    assert slot == button.global_idx


def test_the_drag_payload_round_trips_through_the_drop_decoder(w, monkeypatch):
    button = _first_visible_button(w)
    started = _drive_drag(w, button, monkeypatch)
    assert started and started[0]["decoded"] is not None

    mime = QMimeData()
    mime.setData(FP_INTERNAL_DRAG_MIME,
                 _encode_internal_drag(*started[0]["decoded"]))
    assert _decode_internal_drag(mime) == started[0]["decoded"]


def test_a_locked_window_does_not_start_a_drag(w, monkeypatch):
    w.is_locked = True
    try:
        started = _drive_drag(w, _first_visible_button(w), monkeypatch)
    finally:
        w.is_locked = False
    assert started == []


def test_a_press_without_motion_opens_the_silo_instead(w, monkeypatch):
    """A click must stay a click: no drag, and the slot becomes active."""
    button = _first_visible_button(w)
    started: list[dict] = []
    real_exec = QDrag.exec
    monkeypatch.setattr(
        QDrag, "exec",
        lambda self, *a, **k: started.append({"ran": True}))
    try:
        from PyQt6.QtGui import QMouseEvent

        local = QPoint(button.width() // 2, button.height() // 2)
        button.mousePressEvent(QMouseEvent(
            QMouseEvent.Type.MouseButtonPress, QPointF(local),
            QPointF(button.mapToGlobal(local)), Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
        button.mouseReleaseEvent(QMouseEvent(
            QMouseEvent.Type.MouseButtonRelease, QPointF(local),
            QPointF(button.mapToGlobal(local)), Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
    finally:
        monkeypatch.setattr(QDrag, "exec", real_exec)
    assert started == []
    assert w.active_temp_slot == button.global_idx


def test_a_drop_on_a_line_reorders_the_silo(w, monkeypatch):
    """End to end: gesture payload in, raw order out."""
    first = _first_visible_button(w)
    rows = [b for b in w.silo_buttons if not b.isHidden() and b.global_idx >= 0]
    assert len(rows) >= 2
    target_bottom = rows[1].geometry().bottom()
    drag = _drive_drag(w, first, monkeypatch)
    assert drag and drag[0]["decoded"] is not None

    mime = QMimeData()
    mime.setData(FP_INTERNAL_DRAG_MIME,
                 _encode_internal_drag(*drag[0]["decoded"]))
    event = QDropEvent(
        QPointF(20, target_bottom - 1), Qt.DropAction.MoveAction, mime,
        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    w.silos_widget.dropEvent(event)
    _APP.processEvents()

    raw = list(w.data["temp_presets"])
    assert raw != list(NAMES), "the drop did not change the silo order"
    assert raw.index("alpha") > 0


def test_the_visible_row_order_follows_a_reorder(w, monkeypatch):
    """The drop changes raw data; the sidebar must redraw in the new order.

    ``refresh_temp_presets`` caches the hierarchy walk by
    (pinned, children, collapsed, total).  A plain reorder changes only the
    RAW order, so a stale cache would hand back the old index sequence while
    the data underneath moved -- the operator sees the drop do nothing.
    """
    first = _first_visible_button(w)
    rows = [b for b in w.silo_buttons if not b.isHidden() and b.global_idx >= 0]
    target_bottom = rows[1].geometry().bottom()
    drag = _drive_drag(w, first, monkeypatch)
    mime = QMimeData()
    mime.setData(FP_INTERNAL_DRAG_MIME,
                 _encode_internal_drag(*drag[0]["decoded"]))
    w.silos_widget.dropEvent(QDropEvent(
        QPointF(20, target_bottom - 1), Qt.DropAction.MoveAction, mime,
        Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier))
    _APP.processEvents()

    visible = [(b.global_idx, b.full_name) for b in w.silo_buttons
               if not b.isHidden() and b.global_idx >= 0]
    # Rows are slot-ordered by construction, so the rendered ORDER is the
    # preprocessing of names: compare it with the raw sequence.
    shown = [name.split(": ", 1)[-1] for _idx, name in visible]
    raw = list(w.data["temp_presets"])
    assert shown == raw, (shown, raw)
    # The active row must still be the same CONTENT after the reorder: its
    # slot index moved with the data, so a stale owner would show another silo.
    active = next((idx for idx, _name in visible
                   if idx == w.active_temp_slot), None)
    assert active is not None
    assert w.data["temp_presets"][w.active_temp_slot] == "alpha"


def test_drop_after_a_real_gesture_moves_the_row_on_screen(w, monkeypatch):
    """Full operator path with geometry that the drop classifier can see.

    The gesture starts from row 0; the drop lands in the LOWER half of row 2,
    which by the placement contract inserts after row 2.  The check reads the
    RENDERED order, so a data-only change with a stale view cannot pass.
    """
    first = _first_visible_button(w)
    rows = [b for b in w.silo_buttons if not b.isHidden() and b.global_idx >= 0]
    assert len(rows) >= 3
    target = rows[2].geometry()
    drag = _drive_drag(w, first, monkeypatch)
    payload = drag[0]["decoded"]
    mime = QMimeData()
    mime.setData(FP_INTERNAL_DRAG_MIME, _encode_internal_drag(*payload))
    w.silos_widget.dropEvent(QDropEvent(
        QPointF(target.center().x(), target.bottom() - 2),
        Qt.DropAction.MoveAction, mime, Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier))
    _APP.processEvents()

    shown = [b.full_name.split(": ", 1)[-1] for b in w.silo_buttons
             if not b.isHidden() and b.global_idx >= 0]
    assert shown == ["bravo", "charlie", "alpha", "delta"], shown


def test_a_drop_works_in_the_tab_strip_too(w, monkeypatch):
    """Tab mode uses the same widgets on the other axis; the drop must follow."""
    w.apply_silo_tabs_mode(True)
    _APP.processEvents()
    try:
        first = _first_visible_button(w)
        rows = [b for b in w.silo_buttons
                if not b.isHidden() and b.global_idx >= 0]
        assert len(rows) >= 3
        target = rows[2].geometry()
        drag = _drive_drag(w, first, monkeypatch)
        mime = QMimeData()
        mime.setData(FP_INTERNAL_DRAG_MIME,
                     _encode_internal_drag(*drag[0]["decoded"]))
        w.silos_widget.dropEvent(QDropEvent(
            QPointF(target.right() - 2, target.center().y()),
            Qt.DropAction.MoveAction, mime, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier))
        _APP.processEvents()
        raw = list(w.data["temp_presets"])
        assert raw.index("alpha") == 2, raw
    finally:
        w.apply_silo_tabs_mode(False)
        _APP.processEvents()


def test_the_tab_strip_shows_more_than_one_silo(w):
    """T-1624 root cause: capacity was computed from HEIGHT only.

    The tab strip is a horizontal row 21 px tall, so the old formula answered
    1 and the strip rendered a single tab — dragging then had nowhere to go.
    """
    w.apply_silo_tabs_mode(True)
    _APP.processEvents()
    try:
        visible = [b for b in w.silo_buttons if not b.isHidden()]
        assert len(visible) > 1, len(visible)
        assert w._visible_silos > 1, w._visible_silos
    finally:
        w.apply_silo_tabs_mode(False)
        _APP.processEvents()


def test_sidebar_capacity_is_unchanged_by_the_tab_fix(w):
    """The column keeps measuring height; only the row measures width."""
    visible = [b for b in w.silo_buttons if not b.isHidden()]
    assert len(visible) == 4, len(visible)
    assert w.silos_widget.horizontal is False
