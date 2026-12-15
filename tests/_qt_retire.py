"""T-1260: actually destroy a Qt object a test is finished with.

``deleteLater()`` only POSTS a DeferredDelete event. Unit tests do not run an
event loop, so in ``pytest tests/`` that event is never delivered and the
object stays alive on the shared QApplication for the whole session. Measured:
``tests/test_audio_settings.py`` alone left 35 514 widgets behind (one full
``SoundSettingsDialog`` per test), and the session peaked at 37 488 live
widgets with 201 armed timers — which is how a later test's real 50 ms QTimer
missed a 5 s watchdog (``test_timer_fire``) and how a ``QTimer(self)`` inside
``VaultTextEdit.__init__`` took the interpreter down with an access violation.

Delivery is RECEIVER-SPECIFIC on purpose. ``sendPostedEvents(None, ...)``
would also destroy objects other test files still own.
"""

from PyQt6 import sip
from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QApplication


def retire(*objects):
    """deleteLater() each object AND deliver its DeferredDelete, now.

    Children go with their parent, so passing the top of a tree is enough.
    Already-destroyed objects are skipped instead of raising.

    T-1627: a main window owns a persistent ``fastprompter-undo-write``
    thread that only the clean-shutdown drain stops. Retiring the window
    without telling the thread leaves it parked in ``cv.wait()`` for the rest
    of the process — twelve were measured alive at the end of one full suite.
    ``stop_undo_writer`` is the discard path (bounded, best-effort) and is
    called here so a retired window owns nothing that outlives it.

    SAIHANDOFF XX Wave C: a False result is no longer ignored. Destroying an
    object whose worker is still alive hid the ownership violation and kept
    the thread parked anyway, so the failure surfaces here with the object's
    identity instead of becoming a silent leak.
    """
    for obj in objects:
        if obj is None:
            continue
        try:
            if sip.isdeleted(obj):
                continue
            stop = getattr(obj, "stop_undo_writer", None)
            if callable(stop):
                if stop(timeout_s=2.0) is False:
                    raise RuntimeError(
                        "refusing to destroy an object that still owns a live "
                        f"undo writer: {type(obj).__name__}")
            try:
                obj.deleteLater()
                QApplication.sendPostedEvents(obj, QEvent.Type.DeferredDelete)
            except (RuntimeError, TypeError):
                continue
        except TypeError:
            # A non-Qt object passed by mistake: nothing to deliver.
            continue
