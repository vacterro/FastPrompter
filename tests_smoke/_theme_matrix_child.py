"""Child process for the theme x scale clipping matrix (T-1509).

The matrix is expensive because `apply_theme` repolishes every widget in the
process, and by the time the smoke plane reaches it the shared process has
created and retired thousands of widgets. Measured: ~17 s in a fresh process
versus ~140-200 s at the same point of the full suite. This child owns a fresh
QApplication, a fresh temp data root and one window, so the test measures the
theme/scale contract instead of the accumulated process history.

It also runs the deliberately-clipped negative control in the SAME child: if
the detector stopped reporting a squeezed button, the parent test fails with
NEGATIVE_CONTROL_MISSING instead of silently passing an empty matrix.

Exit codes: 0 = matrix clean and control detected; 3 = clipped labels found;
4 = negative control did not fire (the guard has gone blind).
"""

from __future__ import annotations

import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE, os.path.join(ROOT, "tests"), os.path.join(ROOT, "src")]

from _smoke_support import SmokeEnv, SmokeWindowFactory, mute_sound_at_device  # noqa: E402
from PyQt6.QtWidgets import QApplication, QPushButton  # noqa: E402
from test_app_smoke import _clipped_buttons  # noqa: E402

SCALES = ("0.5", "1.0", "1.5")


def main() -> int:
    app = QApplication.instance() or QApplication([])
    mute_sound_at_device()
    env = SmokeEnv(root=tempfile.mkdtemp(prefix="fp_theme_matrix_"))
    factory = SmokeWindowFactory(env)
    window = None
    try:
        # NOT shown: the canonical fresh_win fixture hands the test a constructed
        # but hidden window, and showing it resolves a different native font
        # baseline (measured: 61 findings appear solely because of show()).
        window = factory.create(size=(1400, 700))
        from fastprompter.theme.themes import THEMES

        failures: list[str] = []
        for theme in THEMES:
            for scale in SCALES:
                window.data["ui_scale"] = scale
                window.change_theme(theme)
                window.apply_scaled_ui()
                app.processEvents()
                for bad in _clipped_buttons(window):
                    failures.append(f"{theme} @{scale}: {bad}")
            print(f"probed {theme}", flush=True)

        # Negative control: the guard must still be able to fail. The squeeze
        # happens after the window's own fit pass, so nothing grows it back.
        control = QPushButton("X", window)
        control.setProperty("fp_icon_button", True)
        control.show()
        app.processEvents()
        control.setText("W" * 24)
        control.setFixedSize(8, 8)
        detected = any("WWWW" in entry for entry in _clipped_buttons(window))

        print(f"clip_findings={len(failures)} negative_control={'detected' if detected else 'MISSING'}")
        if failures:
            print("\n".join(failures[:20]))
            return 3
        if not detected:
            print("NEGATIVE_CONTROL_MISSING: a squeezed button was not reported")
            return 4
        print("MATRIX_OK")
        print("NEGATIVE_CONTROL_OK")
        return 0
    finally:
        if window is not None:
            factory.retire(window)
        env.finalize()


if __name__ == "__main__":
    raise SystemExit(main())
