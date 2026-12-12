"""T-1506 -- reordering a Silo at a page boundary must stay on that page.

The sidebar shows one page of rows. Dragging a row below the last VISIBLE row
draws the insertion line under that row; the drop must insert exactly there.
It used to call `move_temp_to_index(..., len(presets) - 1)`, so on any page but
the last the Silo teleported to the end of the whole list -- off the page the
user was looking at. A user-placed gap on the last visible row must not change
that answer: the gap belongs to its row, and the dropped Silo lands below it.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QMimeData, QPointF, Qt
from PyQt6.QtGui import QDropEvent
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter
from fastprompter.ui.snippet_panel import (
    FP_INTERNAL_DRAG_MIME,
    SiloGapBar,
    _encode_internal_drag,
)

NAMES = ["alpha", "bravo", "charlie", "delta", "echo",
         "foxtrot", "golf", "hotel", "india", "juliet", "kilo", "lima"]
PAGE = 4
PAGE_TWO_FIRST = 4
PAGE_TWO_LAST = 7


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1506_reorder")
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
    w.resize(320, 760)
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
    win._switch_to_slot(0, initial=True)
    _APP.processEvents()
    # Four visible rows, then page 2 (slots 4..7).
    row = max(14, win.silo_buttons[0].sizeHint().height())
    win.silos_widget.setFixedHeight(PAGE * row + (PAGE - 1) * 2 + 2)
    win.refresh_temp_presets()
    _APP.processEvents()
    win.silo_page = 1
    win.refresh_temp_presets()
    _APP.processEvents()
    assert win._visible_silos == PAGE, win._visible_silos
    return win


def _visible_slots(win):
    return [b.global_idx for b in win.silo_buttons
            if not b.isHidden() and b.global_idx >= 0]


def _drop_below_last(win, source_idx):
    btns = [b for b in win.silo_buttons if not b.isHidden()]
    last = btns[-1]
    mime = QMimeData()
    mime.setData(FP_INTERNAL_DRAG_MIME,
                 _encode_internal_drag("silo", "", source_idx))
    event = QDropEvent(
        QPointF(20, last.geometry().bottom() + 4), Qt.DropAction.MoveAction,
        mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
    win.silos_widget.dropEvent(event)
    _APP.processEvents()


def test_page_bottom_drop_lands_after_the_last_visible_row(w):
    assert _visible_slots(w) == list(range(4, 8))
    _drop_below_last(w, PAGE_TWO_FIRST)          # echo
    raw = list(w.data["temp_presets"])
    assert raw == ["alpha", "bravo", "charlie", "delta",
                   "foxtrot", "golf", "hotel", "echo",
                   "india", "juliet", "kilo", "lima"], raw
    # Still on the page the user was looking at: echo is now its last row.
    assert _visible_slots(w) == list(range(PAGE_TWO_FIRST,
                                           PAGE_TWO_FIRST + PAGE))
    echo_btn = next(b for b in w.silo_buttons
                    if not b.isHidden() and b.global_idx == PAGE_TWO_LAST)
    assert "echo" in getattr(echo_btn, "full_name", "")


def test_page_bottom_drop_with_a_gap_under_the_last_row(w):
    w.toggle_silo_gap(PAGE_TWO_LAST)             # gap belongs to hotel
    w.refresh_temp_presets()
    _APP.processEvents()
    btns = [b for b in w.silo_buttons if not b.isHidden()]
    gap = next(g for g in w.silos_widget.findChildren(SiloGapBar)
               if g.isVisibleTo(w.silos_widget) and g.slot_idx >= 0)
    # The preview line must be after the gap, exactly where the drop lands.
    line = w.silos_widget._insert_line_coordinate(len(btns))
    assert line > gap.geometry().bottom(), (line, gap.geometry())
    _drop_below_last(w, PAGE_TWO_FIRST)          # echo
    raw = list(w.data["temp_presets"])
    assert raw == ["alpha", "bravo", "charlie", "delta",
                   "foxtrot", "golf", "hotel", "echo",
                   "india", "juliet", "kilo", "lima"], raw
    # hotel moved from 7 to 6; its gap rides with it, and echo lands below it.
    assert list(w.data["silo_gaps"] or []) == [6]
    gap = next(g for g in w.silos_widget.findChildren(SiloGapBar)
               if g.isVisibleTo(w.silos_widget) and g.slot_idx >= 0)
    hotel = next(b for b in w.silo_buttons if b.global_idx == 6)
    echo = next(b for b in w.silo_buttons if b.global_idx == 7)
    assert gap.geometry().top() >= hotel.geometry().bottom()
    assert echo.geometry().top() >= gap.geometry().bottom()


def test_preview_target_and_result_agree_at_the_page_bottom(w):
    btns = [b for b in w.silo_buttons if not b.isHidden()]
    last = btns[-1]
    mode, target = w.silos_widget._drop_target_at(
        QPointF(20, last.geometry().bottom() + 4).toPoint())
    assert (mode, target) == ("move", len(btns))
    _drop_below_last(w, PAGE_TWO_FIRST)
    raw = list(w.data["temp_presets"])
    assert raw.index("echo") == raw.index("hotel") + 1, raw


def test_reorder_does_not_promote_a_stale_primary_view(w):
    """A reorder is not an authority for the text it flushes first."""
    from PyQt6.QtCore import QSignalBlocker

    w.silos_widget.setFixedHeight(760)
    w.data["temp_presets"][:] = ["ACCEPTED", "OTHER", "THIRD"]
    w.data["silo_gaps"][:] = []
    w.data["pinned_silos"][:] = []
    w.data["silo_children"] = {}
    w.silo_docs[:] = []
    w.silo_page = 0
    w.active_temp_slot = 0
    w._switch_to_slot(0, initial=True)
    _APP.processEvents()
    cat = w.get_current_category()
    coords = (cat, False, 0)
    key = w._workspace_identity_key(coords)
    revisions = getattr(w, "_workspace_silo_revisions", None)
    if revisions is None:
        revisions = w._workspace_silo_revisions = {}
    revisions[key] = 2
    states = getattr(w, "_workspace_accepted_content", None)
    if states is None:
        states = w._workspace_accepted_content = {}
    states[key] = {"revision": 2, "text": "ACCEPTED"}
    doc = w.text_area.document()
    doc._fastprompter_view_revision = 0
    doc._fastprompter_view_identity = key
    doc._fastprompter_base_text = "ACCEPTED"
    blocker = QSignalBlocker(doc)
    try:
        doc.setPlainText("STALE")
    finally:
        del blocker
    _APP.processEvents()
    assert w.move_temp_to_index(1, 2) is True
    assert w.data["temp_presets"][0] == "ACCEPTED", (
        "the reorder flush promoted a stale primary view over accepted content")
