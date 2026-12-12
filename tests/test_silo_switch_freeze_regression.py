"""T-1491 Silo-switch freeze regression: batch snapshot ownership and reentrancy.

The user-visible defect is a window that stays visually frozen after switching
between Silos.  These tests pin the two confirmed method-level failure modes:

* nested batch updates overwrite a single snapshot slot, orphaning the first
  overlay and re-enabling paints before the outer batch finishes;
* reflow pumps Qt events inside an open batch, so queued work can reenter the
  batch/switch transaction.

Qt objects are created with a disposable profile; no user data is touched.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QCoreApplication, QEvent, Qt
from PyQt6.QtWidgets import QApplication, QLabel

import fastprompter.core.state as state_mod

_APP = QApplication.instance() or QApplication([])


def _flush_deferred_delete():
    """Offscreen processEvents does not deliver deleteLater (T-1467 card)."""
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _APP.processEvents()


def _snapshot_labels(win):
    """Snapshot overlays by behaviour, so the oracle works before the fix."""
    panel = win.left_panel
    found = []
    for child in panel.findChildren(QLabel):
        pixmap = child.pixmap()
        if (pixmap is not None and not pixmap.isNull()
                and child.geometry() == panel.rect()
                and child.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                and child.isVisible()):
            found.append(child)
    return found


def _depth(win):
    return getattr(win, "_batch_update_depth", 0)


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    import fastprompter.utils.portable_backup as backup_mod
    from fastprompter.main import FastPrompter

    tmp = tmp_path_factory.mktemp("freeze_t1491")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    originals = {
        name: getattr(FastPrompter, name)
        for name in (
            "setup_single_instance_server",
            "register_all_hotkeys",
            "unregister_all_hotkeys",
        )
    }
    state_mod.get_db_path = lambda profile_id=1: str(tmp / f"freeze_{profile_id}.db")
    backup_mod.run_portable_backup = lambda data, profile_id=1, **_kw: None
    FastPrompter.setup_single_instance_server = lambda self: None
    FastPrompter.register_all_hotkeys = lambda self: None
    FastPrompter.unregister_all_hotkeys = lambda self: None

    window = FastPrompter()
    window.show()
    window._visible_silos = 5
    for _ in range(6):
        _APP.processEvents()
    window._initializing_ui = False
    window._suspend_temp_sync = False
    try:
        yield window
    finally:
        for name in (
            "auto_save_timer", "topmost_timer", "_cache_timer",
            "_typo_timer", "_sync_push_timer", "_code_run_debounce",
        ):
            timer = getattr(window, name, None)
            if timer is not None:
                timer.stop()
        ws = getattr(window, "silo_workspace", None)
        if ws is not None:
            ws.shutdown()
        service = getattr(window, "limit_service", None)
        if service is not None:
            service.shutdown()
        window._in_physical_teardown = True
        try:
            window._push_shutdown()
        except Exception:
            pass
        if getattr(window, "state", None) is not None:
            window.state.conn = None
        window.close()
        from _qt_retire import retire

        retire(window)
        for name, original in originals.items():
            setattr(FastPrompter, name, original)
        state_mod.get_db_path = orig_db
        backup_mod.run_portable_backup = orig_backup


@pytest.fixture
def w(win):
    win.data["temp_presets"][:] = ["alpha", "bravo", "charlie", "delta", "echo"]
    win.active_temp_slot = 0
    win.active_is_archive = False
    win._switch_to_slot(0, initial=True)
    _flush_deferred_delete()
    assert _depth(win) == 0
    assert not _snapshot_labels(win)
    return win


def test_freeze01_single_batch_leaves_no_overlay(w):
    before = w.updatesEnabled()
    w._begin_batch_update()
    assert len(_snapshot_labels(w)) == 1
    w._end_batch_update()
    _flush_deferred_delete()
    assert _depth(w) == 0
    assert _snapshot_labels(w) == []
    assert w.updatesEnabled() == before


def test_freeze02_nested_batch_leaves_no_overlay(w):
    before = w.updatesEnabled()
    w._begin_batch_update()
    first = w._sidebar_snap
    w._begin_batch_update()
    w._begin_batch_update()
    w._end_batch_update()
    assert _depth(w) == 2
    assert _snapshot_labels(w) == [first]
    w._end_batch_update()
    w._end_batch_update()
    _flush_deferred_delete()
    assert _depth(w) == 0
    assert _snapshot_labels(w) == []
    assert w.updatesEnabled() == before


def test_freeze03_snapshot_failure_restores_painting(w, monkeypatch):
    """A grab() exception must never leave painting disabled."""
    before = w.updatesEnabled()

    def broken_grab(_rect=None):
        raise RuntimeError("grab failed")

    monkeypatch.setattr(w.left_panel, "grab", broken_grab)
    with pytest.raises(RuntimeError, match="grab failed"):
        w._begin_batch_update()
    assert _depth(w) == 0
    assert w.updatesEnabled() == before
    assert _snapshot_labels(w) == []


def test_freeze04_end_never_invents_painting_or_negative_depth(w):
    """Stray end calls must be inert diagnostics, not state corruption."""
    before = w.updatesEnabled()
    w._end_batch_update()
    _APP.processEvents()
    assert _depth(w) == 0
    assert w.updatesEnabled() == before


def test_freeze05_preexisting_painting_disabled_stays_disabled(w):
    """Restore the state observed on entry, not an unconditional True."""
    w.setUpdatesEnabled(False)
    w._begin_batch_update()
    w._begin_batch_update()
    w._end_batch_update()
    w._end_batch_update()
    _flush_deferred_delete()
    assert _depth(w) == 0
    assert w.updatesEnabled() is False
    w.setUpdatesEnabled(True)


def test_freeze06_queued_nested_batch_during_switch_cleans_up(w):
    """Mid-switch reentrant batches must not orphan a snapshot."""
    from PyQt6.QtCore import QTimer

    fired = []

    def nested_batch():
        fired.append(True)
        w._begin_batch_update()
        w._begin_batch_update()
        w._end_batch_update()
        w._end_batch_update()

    before = w.updatesEnabled()
    QTimer.singleShot(0, nested_batch)
    w._switch_to_slot(2)
    _flush_deferred_delete()

    assert fired, "timer callback must run"
    assert w.active_temp_slot == 2
    assert w.text_area.toPlainText() == w.data["temp_presets"][2]
    assert _depth(w) == 0
    assert _snapshot_labels(w) == []
    assert w.updatesEnabled() == before


def test_freeze06b_reentrant_batch_inside_switch_cleans_up(w):
    """Nested batch entered from inside the switch transaction must unwind."""
    fired = []
    original = w.refresh_temp_presets

    def reenter():
        original()
        if not fired:
            fired.append(True)
            w._begin_batch_update()
            w._begin_batch_update()
            w._end_batch_update()
            w._end_batch_update()

    before = w.updatesEnabled()
    w.refresh_temp_presets = reenter
    try:
        w._switch_to_slot(2)
    finally:
        w.refresh_temp_presets = original
    _flush_deferred_delete()

    assert fired, "reentrant batch must really run during switch"
    assert w.active_temp_slot == 2
    assert w.text_area.toPlainText() == w.data["temp_presets"][2]
    assert _depth(w) == 0
    assert _snapshot_labels(w) == []
    assert w.updatesEnabled() == before


def test_freeze07_repeated_switches_do_not_accumulate_overlays(w):
    """Stress repeated navigation with interleaved nested batches."""
    from PyQt6.QtCore import QTimer

    def nested_batch():
        w._begin_batch_update()
        w._end_batch_update()

    for step in range(40):
        if step % 2:
            QTimer.singleShot(0, nested_batch)
        w._switch_to_slot(step % 3 + 1)
        _APP.processEvents()
    _flush_deferred_delete()
    assert _depth(w) == 0
    assert _snapshot_labels(w) == []
    assert w.active_temp_slot in (1, 2, 3)
    assert w.text_area.toPlainText() == w.data["temp_presets"][w.active_temp_slot]


def test_freeze08_queued_switches_keep_only_last_intent(w):
    """Reentrant clicks must not strand a half-swapped document transaction."""
    reentered = []

    def reenter():
        reentered.append(True)
        w._switch_to_slot(2)
        w._switch_to_slot(4)

    original = w.refresh_temp_presets

    def once():
        original()
        if not reentered:
            reenter()

    w.refresh_temp_presets = once
    try:
        w._switch_to_slot(1)
    finally:
        w.refresh_temp_presets = original
    _flush_deferred_delete()

    assert reentered, "reentrant click must really fire"
    assert w.active_temp_slot == 4
    assert w.text_area.toPlainText() == w.data["temp_presets"][4]
    assert not getattr(w, "_switch_in_progress", False)
    assert getattr(w, "_pending_switch", None) is None
    assert _depth(w) == 0
    assert _snapshot_labels(w) == []


def test_freeze09_stale_deferred_reflow_is_rejected(w):
    """Deferred layout work bound to an old switch must be refused."""
    doc = w.text_area.document()
    generation = w._switch_generation
    w._switch_to_slot(2)
    assert not w._reflow_is_current(doc, generation)
    assert w._reflow_is_current(w.text_area.document(), w._switch_generation)


def test_freeze10_reflow_has_no_unconditional_event_pump():
    """The layout rebuild must not deliver unrelated queued events."""
    import ast
    from pathlib import Path

    source = Path(__file__).parents[1] / "src/fastprompter/main.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    method = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and node.name == "_reflow_document_for_editor"
    )
    pumped = [
        node for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "processEvents"
    ]
    assert not pumped, "reflow must not call QApplication.processEvents()"


def test_freeze11_reflow_rebuilds_layout_without_event_pump(w):
    """The replacement must still force a real QTextLayout rebuild."""
    doc = w.text_area.document()
    before = doc.textWidth()
    try:
        w._reflow_document_for_editor(doc, w.text_area)
        after = doc.textWidth()
        assert after > 0
        assert after == pytest.approx(w.text_area.viewport().width())
    finally:
        if before > 0:
            doc.setTextWidth(before)
