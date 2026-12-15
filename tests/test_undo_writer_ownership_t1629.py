"""SAIHANDOFF XX Wave C: undo-writer ownership is one-way and per-window.

T-1627 stopped the writer on discard, but the static audit found the seam still
left races:

* ``stop_undo_writer`` did not cancel ``_undo_timer`` or clear
  ``_undo_pending_jobs``; a pending debounce could dispatch after retirement.
* It returned True immediately when no writer had started, although pending
  work could still be armed.
* ``_qt_retire.retire`` ignored a False result and destroyed the object anyway.
* The regression test asserted ``_live_writers() == [] or True`` (vacuous) and
  used process-global thread enumeration instead of this window's writer.

These deterministic controls exercise the ownership states without sleeping on
the real 1 s debounce: the timer is armed by the production arm path and the
dispatch is invoked directly.
"""

from __future__ import annotations

import json
import os
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QObject, Qt
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter

WRITER = "fastprompter-undo-write"


def _own_writer(window):
    writer = getattr(window, "_undo_save_writer", None)
    return writer if writer is not None and writer.is_alive() else None


def _undo_path(window):
    return os.path.splitext(window.state.db_path)[0] + "_undo.json"


def _arm(window):
    """Arm the real debounce path without waiting for its 1 s timeout."""
    window.add_data_undo_state("probe")
    window._save_undo_state()
    timer = getattr(window, "_undo_timer", None)
    assert timer is not None and timer.isActive()
    assert window._undo_pending_jobs, "the debounce did not capture a job"
    return _undo_path(window)


def _dispatch(window):
    window._dispatch_undo_save()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and _own_writer(window) is None:
        time.sleep(0.01)


@pytest.fixture
def window(tmp_path):
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(tmp_path / f"r_{profile_id}.db")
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


def test_pending_debounce_without_writer_is_cancelled(window):
    undo_path = _arm(window)
    assert _own_writer(window) is None, "arming alone must not start a writer"

    assert window.stop_undo_writer(timeout_s=2.0) is True

    timer = window._undo_timer
    assert timer.isActive() is False
    assert window._undo_pending_jobs == {}
    assert _own_writer(window) is None
    assert os.path.exists(undo_path) is False, "a discarded debounce published"


def test_retirement_before_dispatch_never_starts_a_writer(window):
    _arm(window)
    assert window.stop_undo_writer(timeout_s=2.0) is True

    window._dispatch_undo_save()
    # A stale callback is allowed to fire; it must not recreate the writer.
    window._undo_timer.timeout.emit()
    _APP.processEvents()
    assert _own_writer(window) is None
    assert window._undo_save_writer is None
    assert window._undo_writer_retired is True


def test_dispatch_concurrent_with_retirement_leaves_no_worker(window):
    _arm(window)
    barrier = threading.Barrier(2)
    result = {"stop": None}

    def retire():
        barrier.wait()
        result["stop"] = window.stop_undo_writer(timeout_s=5.0)

    thread = threading.Thread(target=retire, name="t1629-retire")
    thread.start()
    barrier.wait()
    for _ in range(50):
        window._dispatch_undo_save()
    thread.join(5.0)

    assert thread.is_alive() is False
    assert result["stop"] is True
    assert window._undo_save_writer is None
    assert window._undo_writer_retired is True


def test_a_blocked_writer_is_not_silently_destroyed(window):
    _arm(window)
    entered = threading.Event()
    release = threading.Event()
    original = window._write_undo_file

    def blocked(undo_path, job):
        entered.set()
        release.wait(5.0)
        return original(undo_path, job)

    window._write_undo_file = blocked
    try:
        _dispatch(window)
        assert entered.wait(5.0), "the writer never reached the publication seam"
        assert _own_writer(window) is not None
        assert window.stop_undo_writer(timeout_s=0.05) is False
        assert _own_writer(window) is not None, (
            "a live worker must be retained, not destroyed")
        release.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and _own_writer(window) is not None:
            time.sleep(0.01)
        assert _own_writer(window) is None
        assert window.stop_undo_writer(timeout_s=2.0) is True
    finally:
        release.set()
        window._write_undo_file = original


def test_repeated_retirement_is_stable(window):
    _arm(window)
    assert window.stop_undo_writer(timeout_s=2.0) is True
    assert window.stop_undo_writer(timeout_s=2.0) is True
    assert window.stop_undo_writer(timeout_s=2.0) is True
    assert _own_writer(window) is None


def test_two_windows_own_two_independent_writers(window, tmp_path_factory):
    second_root = tmp_path_factory.mktemp("t1629_second")
    orig_db = state_mod.get_db_path
    state_mod.get_db_path = lambda profile_id=1: str(second_root / f"s_{profile_id}.db")
    try:
        second = FastPrompter()
    finally:
        state_mod.get_db_path = orig_db
    second.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    second.resize(900, 600)
    second.show()
    _APP.processEvents()
    second._initializing_ui = False
    second._suspend_temp_sync = False
    try:
        _arm(window)
        _arm(second)
        _dispatch(window)
        _dispatch(second)
        first_writer = _own_writer(window)
        second_writer = _own_writer(second)
        assert first_writer is not None and second_writer is not None
        assert first_writer is not second_writer

        assert window.stop_undo_writer(timeout_s=5.0) is True
        assert first_writer.is_alive() is False
        assert _own_writer(second) is second_writer
        assert second_writer.is_alive() is True

        assert second.stop_undo_writer(timeout_s=5.0) is True
        assert second_writer.is_alive() is False
    finally:
        for name in ("auto_save_timer", "topmost_timer", "_cache_timer"):
            timer = getattr(second, name, None)
            if timer is not None:
                timer.stop()
        second._in_physical_teardown = True
        second._push_shutdown()
        if getattr(second, "state", None) is not None:
            second.state.conn = None
        second.close()
        from _qt_retire import retire
        retire(second)


def test_retired_writer_cannot_overwrite_newer_profile_state(window):
    undo_path = _arm(window)
    entered = threading.Event()
    release = threading.Event()
    original = window._write_undo_file

    def blocked(path, job):
        entered.set()
        release.wait(5.0)
        return original(path, job)

    window._write_undo_file = blocked
    try:
        _dispatch(window)
        assert entered.wait(5.0)
        assert window.stop_undo_writer(timeout_s=0.05) is False
        # A replacement window has already published newer state for the same
        # profile while the old writer was blocked.
        newer = {"undo": [["NEWER_PROFILE_STATE"]], "redo": []}
        with open(undo_path, "w", encoding="utf-8") as handle:
            json.dump(newer, handle)
        release.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and _own_writer(window) is not None:
            time.sleep(0.01)
        assert _own_writer(window) is None
        with open(undo_path, encoding="utf-8") as handle:
            assert json.load(handle) == newer, (
                "a retired writer overwrote the newer profile state")
    finally:
        release.set()
        window._write_undo_file = original


def test_clean_shutdown_still_publishes_undo_history(window):
    undo_path = _arm(window)
    assert window._wait_for_undo_saves(timeout_s=5.0) is True
    assert os.path.exists(undo_path)
    with open(undo_path, encoding="utf-8") as handle:
        payload = json.load(handle)
    assert payload.get("undo"), "clean drain published no undo history"
    assert window._undo_writer_retired is False


def test_qt_retire_refuses_an_object_with_a_live_worker():
    from _qt_retire import retire

    obj = QObject()
    obj.stop_undo_writer = lambda timeout_s=2.0: False
    with pytest.raises(RuntimeError, match="still owns a live undo writer"):
        retire(obj)


def test_retirement_during_retry_backoff_stops_the_next_replace(window, monkeypatch):
    """T-1616: the retirement check belongs at the publication boundary.

    A transient os.replace failure starts a bounded backoff. A retirement that
    lands during that backoff must win over the next attempt: the retired
    writer may not call os.replace again and must drop its temp file.
    """
    import errno as _errno

    import fastprompter.main as main_mod

    undo_path = _undo_path(window)
    newer = {"undo": [["NEWER_PROFILE_STATE"]], "redo": []}
    with open(undo_path, "w", encoding="utf-8") as handle:
        json.dump(newer, handle)

    calls = []

    def flaky_replace(src, dst):
        calls.append((src, dst))
        exc = OSError("sharing violation")
        exc.errno = _errno.EACCES  # 13 -> transient, enters the backoff
        raise exc

    def retire_during_backoff(_seconds):
        window._undo_writer_retired = True

    monkeypatch.setattr(os, "replace", flaky_replace)
    monkeypatch.setattr(main_mod.time, "sleep", retire_during_backoff)
    try:
        window._write_undo_file(
            undo_path, {"undo": [["OLD_PROFILE_STATE"]], "redo": []})
    finally:
        window._undo_writer_retired = False
        monkeypatch.undo()

    assert len(calls) == 1, "retired writer attempted a replace after retirement"
    assert os.path.exists(calls[0][0]) is False, "temp file was not dropped"
    with open(undo_path, encoding="utf-8") as handle:
        assert json.load(handle) == newer
