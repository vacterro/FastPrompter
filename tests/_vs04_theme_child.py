"""Child process for VS04: theme repolish keeps typography (T-1628).

``change_theme`` -> ``apply_theme`` calls ``QApplication.setStyleSheet``, which
repolishes every widget the process has ever created. Standalone VS04 costs
~0.9 s; at 80 % of the full suite it exceeded the 300 s timeout and killed the
run (measured twice: first in the typography-restore fixture, then inside
``apply_theme`` itself).

This child owns a fresh QApplication, a fresh temp data root and one window, so
it measures the CONTRACT instead of the process's widget history. Every
assertion of VS04 is kept: after a theme repolish the canonical typography must
still be in place. A negative control runs in the same child and must be
detected, so a detector that silently stopped seeing drift fails here instead
of passing an empty check.

Exit codes: 0 clean, 3 typography drifted, 4 the negative control went blind,
5 the window could not be built.
"""

from __future__ import annotations

import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [os.path.join(ROOT, "tests"), os.path.join(ROOT, "src")]


def _settled(window) -> dict:
    """The VS04 facts: one font, one scale, a stylesheet, stable geometry."""
    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance()
    sheet = app.styleSheet() if app is not None else ""
    return {
        "font_size": window._font_size,
        "ui_scale": str(window._ui_scale),
        "theme": window.data.get("theme"),
        "stylesheet": bool(sheet),
        "stylesheet_len": len(sheet or ""),
        "text_w": window.text_area.width(),
    }


def _drifted(before: dict, after: dict) -> list[str]:
    """VS04 forbids TYPOGRAPHY drift across a repolish, not the theme change.

    The theme itself is the thing being changed, so it is deliberately absent;
    font size, UI scale, editor geometry and the presence of a stylesheet must
    all survive.
    """
    return [key for key in ("font_size", "ui_scale", "stylesheet", "text_w")
            if before.get(key) != after.get(key)]


def main() -> int:
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])

    import fastprompter.core.state as state_mod
    import fastprompter.utils.portable_backup as backup_mod
    from fastprompter.main import FastPrompter

    tmp = tempfile.mkdtemp(prefix="fp_vs04_child_")
    state_mod.get_db_path = lambda profile_id=1: os.path.join(
        tmp, f"vs04_{profile_id}.db")
    backup_mod.run_portable_backup = lambda data, profile_id=1, **_kw: None

    originals = {name: getattr(FastPrompter, name) for name in (
        "setup_single_instance_server", "register_all_hotkeys",
        "unregister_all_hotkeys")}
    for name in originals:
        setattr(FastPrompter, name, lambda self, *a, **k: None)
    window = None
    try:
        window = FastPrompter()
        window.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        window.resize(1000, 700)
        window.show()
        app.processEvents()
        window._initializing_ui = False
        window._suspend_temp_sync = False

        before = _settled(window)
        window.change_theme("Golden Vintage")
        for _ in range(4):
            app.processEvents()
        after = _settled(window)

        drift = _drifted(before, after)
        if drift:
            print("VS04_DRIFT " + ",".join(drift), file=sys.stderr)
            return 3
        if not after["stylesheet"]:
            print("VS04_NO_STYLESHEET", file=sys.stderr)
            return 3

        # Negative control: the comparator must still detect a real change.
        mutated = dict(after, font_size=after["font_size"] + 1)
        if not _drifted(after, mutated):
            print("VS04_NEGATIVE_CONTROL_MISSING", file=sys.stderr)
            return 4

        print("VS04_OK")
        return 0
    except Exception as exc:                            # noqa: BLE001
        import traceback
        print(f"VS04_BUILD_FAILED {type(exc).__name__}: {exc}", file=sys.stderr)
        traceback.print_exc()
        return 5
    finally:
        if window is not None:
            try:
                for name in ("auto_save_timer", "topmost_timer", "_cache_timer"):
                    timer = getattr(window, name, None)
                    if timer is not None:
                        timer.stop()
                service = getattr(window, "limit_service", None)
                if service is not None:
                    service.shutdown()
                window._in_physical_teardown = True
                window._push_shutdown()
                if getattr(window, "state", None) is not None:
                    window.state.conn = None
                window.close()
                from _qt_retire import retire
                retire(window)
            except Exception:                           # noqa: BLE001
                pass
        for name, value in originals.items():
            setattr(FastPrompter, name, value)
        sys.stdout.flush()
        sys.stderr.flush()


if __name__ == "__main__":
    raise SystemExit(main())
