"""T-1627: a retired window must leave no undo-writer thread behind.

The XIX full-suite run aborted on a pytest-timeout thread dump. The dump was
not the cause, but it exposed one: **twelve live ``fastprompter-undo-write``
threads** in a process that had finished its tests. Each window that ever
queued an undo snapshot starts that writer, and only
``_wait_for_undo_saves`` sets the quit flag that lets it leave its
``cv.wait()``. ``_qt_retire.retire()`` — the path every test and every
non-clean shutdown uses — never calls it, so the thread waits forever inside
a process that is done with it.

These controls prove the leak and the repair without touching production
shutdown semantics: a window that has queued work must stop its writer when it
is retired, and a clean drain must stay exactly as it is.

SAIHANDOFF XX Wave C: ownership is checked on THIS window's writer object, not
by counting threads with a shared name — another test module may legitimately
own one in the same process. The old ``== [] or True`` assertion was vacuous
and is gone.
"""

from __future__ import annotations

import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter

WRITER = "fastprompter-undo-write"


def _live_writers() -> list[threading.Thread]:
    """Diagnostic only; assertions use the window's own writer reference."""
    return [thread for thread in threading.enumerate()
            if thread.name == WRITER and thread.is_alive()]


def _own_writer(window) -> threading.Thread | None:
    writer = getattr(window, "_undo_save_writer", None)
    return writer if writer is not None and writer.is_alive() else None


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1627_undo_writer")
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
    w.resize(900, 600)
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


def _queue_one_snapshot(w):
    """Arm the real debounce path, then force it, which starts the writer.

    ``add_data_undo_state`` alone does not queue an undo-file job: the debounce
    is armed by ``_save_undo_state``. The old helper dispatched an EMPTY queue
    and then passed only because the assertion counted writers from other
    tests in the same process.
    """
    w.add_data_undo_state("probe")
    w._save_undo_state()
    w._dispatch_undo_save()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and _own_writer(w) is None:
        time.sleep(0.01)
    assert _own_writer(w) is not None, (
        "no writer thread started for a queued snapshot")


def test_a_queued_snapshot_starts_this_windows_writer(win):
    assert _own_writer(win) is None, "the fixture window already owns a writer"
    _queue_one_snapshot(win)
    assert _own_writer(win) is not None


def test_a_clean_drain_still_reports_success(win):
    """The production drain is unchanged: queued work then a clean quit."""
    _queue_one_snapshot(win)
    assert win._wait_for_undo_saves(timeout_s=5.0) is True


def test_retiring_the_window_stops_its_writer(win):
    _queue_one_snapshot(win)
    before = _own_writer(win)
    assert before is not None

    stop = getattr(win, "stop_undo_writer", None)
    assert callable(stop), (
        "no writer-stop seam exists; retire() can never end the thread")
    assert stop(timeout_s=5.0) is True

    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and before.is_alive():
        time.sleep(0.02)
    assert before.is_alive() is False, (
        "the writer thread is still waiting after the window was retired")
    assert win._undo_save_writer is None
    assert win._undo_writer_retired is True
    timer = getattr(win, "_undo_timer", None)
    assert timer is None or timer.isActive() is False
    assert win._undo_pending_jobs == {}


def test_the_stop_seam_is_idempotent(win):
    stop = win.stop_undo_writer
    assert stop(timeout_s=5.0) is True
    assert stop(timeout_s=5.0) is True
    assert _own_writer(win) is None


def test_a_retired_window_cannot_resurrect_its_writer(win):
    """A stale debounce callback must not admit a new writer after retire."""
    win.add_data_undo_state("late")
    win._save_undo_state()
    win._dispatch_undo_save()
    _APP.processEvents()
    assert _own_writer(win) is None
    assert win._undo_pending_jobs == {}
    timer = getattr(win, "_undo_timer", None)
    assert timer is None or timer.isActive() is False


def test_the_module_teardown_leaves_no_owned_writer(win):
    """The point of the repair: this window carries no writer forward."""
    assert win._undo_save_writer is None
    assert win._undo_writer_retired is True
