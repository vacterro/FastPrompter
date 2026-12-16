import json
import os
import threading

# --- mandatory storage isolation ------------------------------------------
# This must run before ANY fastprompter import: modules in the tree resolve and
# cache storage paths at import time, and a path cached from a production root
# stays production for the rest of the session. The sandbox is a positively
# identified directory (marker file with a nonce) and every storage resolver
# refuses to answer a production path while it is absent or invalid.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FASTPROMPTER_TEST_MODE", "1")
# The background backup scheduler is a production concern. A test run drives
# it explicitly (publish_scheduled) instead of letting daemon threads publish
# into the shared sandbox while hundreds of unrelated tests execute; that
# interference made timing-sensitive smoke tests order-dependent.
os.environ.setdefault("FASTPROMPTER_DISABLE_SCHEDULED_BACKUP", "1")

# Every child process this session starts must be tree-killable on timeout.
# Python's subprocess.run kills only the direct child, so a grandchild keeps the
# pipe open and one hung test aborts the whole run with no summary (measured).
from _sandbox import install_bounded_subprocess  # noqa: E402

install_bounded_subprocess()

from fastprompter.utils.storage_context import (  # noqa: E402
    ENV_ROOT,
    create_sandbox,
    install,
)

if not os.environ.get(ENV_ROOT):
    _SANDBOX = install(create_sandbox("pytest"))
    # One shared root for the run keeps a single file inventory to assert on;
    # tests that spawn children hand each child a *fresh* sandbox by name.
    os.environ.setdefault("FASTPROMPTER_TEST_SANDBOX", _SANDBOX.root)

# --- verification-subject guard (T-1620) ----------------------------------
# The project .venv carries an editable-install finder that pins the MAIN
# worktree.  A pytest run started in a linked worktree (integrate/0.8.76) then
# executes main's source while its log claims the linked tree -- measured: the
# same 18 tests read as 13 failed / 5 passed instead of 18 passed.  Results
# must never be attributed to a tree that did not produce them.
import pathlib as _pathlib  # noqa: E402

import fastprompter as _fastprompter  # noqa: E402

_TREE_ROOT = _pathlib.Path(__file__).resolve().parent.parent

try:
    _pathlib.Path(_fastprompter.__file__).resolve().relative_to(_TREE_ROOT)
except ValueError:
    raise RuntimeError(
        "fastprompter resolves to "
        f"{_fastprompter.__file__}, outside this tree ({_TREE_ROOT}). "
        "The test run would describe a DIFFERENT worktree; run pytest with "
        "this tree's src first on sys.path and without the foreign editable "
        "finder (use this tree's own .venv)."
    ) from None

# Personal-audio mode is OFF by default so the public behaviour is what a
# clean install gets. Tests that exercise the operator's personal
# configuration must set FASTPROMPTER_PERSONAL_AUDIO themselves
# (see test_t1437_personal_audio_red_controls.py); otherwise that branch of
# resolve_sound_ref would never execute in this tree.
os.environ.setdefault("FASTPROMPTER_PERSONAL_AUDIO", "0")

from unittest.mock import patch

import pytest
from _timer_isolation import abandoned_idle_timer
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

_QT_LIFETIME_TRACE = os.environ.get("FASTPROMPTER_QT_LIFETIME_TRACE") == "1"


def _qt_lifetime_record(nodeid):
    """Bounded teardown metadata for T-1288 placement work; never user data."""
    app = QApplication.instance()
    if app is None:
        return None
    try:
        widgets = app.allWidgets()
        tops = app.topLevelWidgets()
    except RuntimeError:
        return None
    histogram = {}
    for widget in widgets:
        try:
            name = type(widget).__name__
        except RuntimeError:
            continue
        histogram[name] = histogram.get(name, 0) + 1
    known = {
        "FastPrompter": histogram.get("FastPrompter", 0),
        "VaultTextEdit": histogram.get("VaultTextEdit", 0),
        "SoundSettingsDialog": histogram.get("SoundSettingsDialog", 0),
        "TimerToast": histogram.get("TimerToast", 0),
        "QTimer(reachable from top-level widgets)": sum(
            len(t.findChildren(QTimer)) for t in tops
        ),
    }
    return {
        "nodeid": nodeid,
        "widgets": len(widgets),
        "top_level_widgets": len(tops),
        "visible_top_level_widgets": sum(1 for t in tops if t.isVisible()),
        "known": known,
        "object_classes": dict(
            sorted(histogram.items(), key=lambda kv: -kv[1])[:15]
        ),
        "threads": threading.active_count(),
    }


@pytest.fixture(scope="session")
def qapp():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def _disarm_abandoned_editor_idle_timers():
    """T-1260: no test may leave an armed timer whose callback cannot run.

    ``VaultTextEdit`` arms a 2 s single-shot idle timer on every scroll
    (editor.py:368) and its timeout calls ``main_win.capture_silo_state()``
    (editor.py:2664). Eleven test files build an editor over a
    ``SimpleNamespace`` main-window double that has no such method, scroll it,
    and walk away. The widget stays alive on the shared QApplication with the
    timer still armed, and PyQt6 turns an exception raised inside a slot into
    ``qFatal()`` -- so the next test that pumps the event loop for longer than
    two seconds does not fail, it ABORTS THE INTERPRETER: measured as
    ``Fatal Python error: Aborted`` at 76 %% of ``pytest tests/``, inside
    ``tests/test_timer_fire.py::_wait_until``, with no summary and no failing
    test name. Twenty-two such timers were armed and abandoned by the time the
    run reached ``tests/test_logging.py``.

    The selection rule is ``_timer_isolation.abandoned_idle_timer`` and is
    covered by ``tests/test_editor_timer_isolation.py``: a production-shaped
    owner is never disarmed, unrelated objects are never touched, and nothing
    process-wide is drained or cleared. Widgets are left alive -- module-scoped
    fixtures legitimately keep editors -- only the abandoned timer is stopped.
    """
    yield
    if QApplication.instance() is None:
        return
    for widget in QApplication.allWidgets():
        timer = abandoned_idle_timer(widget)
        if timer is not None:
            timer.stop()
    try:
        from fastprompter.ui import sound_settings_dialog as _ssd
        if getattr(_ssd, "SoundSettingsDialog", None) is not None:
            _ssd.SoundSettingsDialog._LAST_INSTANCE = None
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _qt_lifetime_trace(request):
    """T-1288 opt-in ownership trace: FASTPROMPTER_QT_LIFETIME_TRACE=1 writes
    one bounded metadata line per test; no production behavior depends on it."""
    yield
    if not _QT_LIFETIME_TRACE:
        return
    record = _qt_lifetime_record(request.node.nodeid)
    if record is None:
        return
    path = os.environ.get(
        "FASTPROMPTER_QT_LIFETIME_TRACE_FILE", "qt_lifetime_trace.jsonl"
    )
    try:
        with open(path, "a", encoding="utf-8") as sink:
            sink.write(json.dumps(record) + "\n")
    except OSError:
        pass


@pytest.fixture(autouse=True, scope="module")
def _restore_app_typography():
    """Isolate shared-QApplication typography between test modules.

    Building the real FastPrompter window changes the application font,
    stylesheet and palette; closing it undoes none of them. Leaked state
    reflows later QTextDocuments (hover geometry, word-wrap controls) and
    changes dialog layouts. Retire any top-level windows the module leaked
    first so restoring the stylesheet repolishes only live widgets instead of
    the accumulated history of the whole suite.
    """
    from PyQt6 import sip
    from PyQt6.QtCore import QEvent
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        yield
        return
    font, sheet, palette = app.font(), app.styleSheet(), app.palette()
    before_tops = set(app.topLevelWidgets())
    try:
        yield
    finally:
        try:
            for widget in list(app.topLevelWidgets()):
                if widget in before_tops or sip.isdeleted(widget):
                    continue
                try:
                    widget.close()
                    widget.deleteLater()
                except Exception:
                    pass
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        except Exception:
            pass
        try:
            if app.palette() != palette:
                app.setPalette(palette)
            if app.font() != font:
                app.setFont(font)
            if app.styleSheet() != sheet:
                app.setStyleSheet(sheet)
        except RuntimeError:
            pass


@pytest.fixture(autouse=True, scope="session")
def mute_sounds():
    """Silence all tests by mocking the underlying audio players."""
    patches = []
    
    try:
        __import__("winsound")
        patches.append(patch("fastprompter.core.sound_manager.winsound"))
    except ImportError:
        pass

    try:
        from PyQt6.QtMultimedia import QSoundEffect
        patches.append(patch.object(QSoundEffect, 'play'))
    except ImportError:
        pass
        
    for p in patches:
        try:
            p.start()
        except Exception:
            pass
            
    yield
    
    for p in reversed(patches):
        try:
            p.stop()
        except Exception:
            pass


def pytest_sessionfinish(session, exitstatus):
    """Retire the session's Qt state before interpreter finalization.

    The work lives in ``_qt_session_teardown`` so this file keeps holding none
    of the primitives the per-test isolation guard forbids (see
    ``tests/test_editor_timer_isolation.py``). Measured: without this, a run
    reaching ~99 % with zero failures aborts silently during finalization.
    """
    from _qt_session_teardown import retire_qt_session
    retire_qt_session()
