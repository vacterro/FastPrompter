"""Session-finish Qt teardown.

Separate from ``conftest.py`` on purpose. The per-test isolation net
(``_timer_isolation``) is forbidden from draining deferred deletions, because
doing that mid-suite destroys objects other tests still own; that constraint is
pinned by ``tests/test_editor_timer_isolation.py``. Session teardown is a
different phase — no test follows it — so it is allowed to retire widgets
properly instead of leaving thousands of live Qt objects for interpreter
finalization to walk.

Why it matters: measured on this suite, a run reaching ~99 % with zero failures
then aborted silently (no summary, exit 127) because CPython finalization ran
over a live offscreen ``QApplication`` holding widgets, timers and deferred
deletions accumulated by 7 000+ tests. The abort lost the summary, not
correctness — but a run you cannot read is a run you cannot trust.

Delivering posted events process-wide remains forbidden everywhere: it acts on
objects the caller does not own. This module only retires widgets it can prove
are still alive.
"""

from __future__ import annotations


def retire_qt_session() -> None:
    """Stop timers, close and retire widgets, drain deletions, quit the app."""
    try:
        from PyQt6 import sip
    except Exception:
        return
    try:
        from PyQt6.QtCore import QTimer
        from PyQt6.QtWidgets import QApplication
    except Exception:
        return
    app = QApplication.instance()
    if app is None:
        return

    def alive(widget) -> bool:
        try:
            return not sip.isdeleted(widget)
        except Exception:
            return False

    try:
        for widget in list(app.allWidgets()):
            if not alive(widget):
                continue
            for timer in widget.findChildren(QTimer):
                try:
                    timer.stop()
                except Exception:
                    pass
        for top in list(app.topLevelWidgets()):
            if not alive(top):
                continue
            try:
                top.close()
                top.deleteLater()
            except Exception:
                pass
        for _ in range(3):
            app.processEvents()
        app.quit()
        app.processEvents()
    except Exception:
        # teardown is best-effort: every test outcome is already recorded
        pass
