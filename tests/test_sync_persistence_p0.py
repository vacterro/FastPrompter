"""P0: synchronization configuration must persist and survive a profile switch.

The operator reported that the sync configuration does not survive a restart.
The storage was never the problem — ``sync_mode`` and ``sync_path`` are written
and read by the profile store. The defect was in the widget layer:
``_resync_profile_widgets`` re-stamped every persisted widget EXCEPT
``combo_sync_mode`` and ``btn_sync_path``, so on a profile switch the new
profile's save read the OLD profile's widget values and wrote them into it.

The controls here are the same ones the incident requires: the persisted value
must win over whatever the widget currently shows, and the widget must never be
the authority.
"""

from __future__ import annotations

import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QTimer  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402

import fastprompter.core.state as state_mod  # noqa: E402
from fastprompter.main import FastPrompter  # noqa: E402

_app = QApplication.instance() or QApplication([])
_tmpdir = tempfile.mkdtemp(prefix="fastprompter_syncpersist_")


@pytest.fixture(scope="module")
def window():
    import fastprompter.utils.portable_backup as backup_mod

    saved = [
        (state_mod, "get_db_path",
         lambda profile_id=1: os.path.join(_tmpdir, f"sync_{profile_id}.db")),
        (backup_mod, "run_portable_backup",
         lambda data, profile_id=1, **_kw: None),
        (FastPrompter, "setup_single_instance_server", lambda self: None),
        (FastPrompter, "register_all_hotkeys", lambda self: None),
        (FastPrompter, "unregister_all_hotkeys", lambda self: None),
    ]
    _MISSING = object()
    originals = [(owner, name, getattr(owner, name, _MISSING))
                 for owner, name, _ in saved]
    for owner, name, replacement in saved:
        setattr(owner, name, replacement)

    w = FastPrompter()
    w.resize(1024, 640)
    w.show()
    _app.processEvents()
    w.mini_settings_frame.setVisible(True)
    _app.processEvents()

    yield w

    # a timer still armed when the C++ side goes away takes pytest down
    for timer in w.findChildren(QTimer):
        try:
            timer.stop()
        except RuntimeError:
            pass
    for owner, name, original in originals:
        if original is _MISSING:
            continue
        setattr(owner, name, original)


def test_sync_widgets_exist_and_carry_legacy_tokens(window):
    combo = getattr(window, "combo_sync_mode", None)
    assert combo is not None, "the sync mode combo must exist in settings"
    tokens = {combo.itemData(i) for i in range(combo.count())}
    # legacy stored values must keep resolving, or existing profiles lose scope
    assert {"Off", "Silo", "Hierarchy"} <= tokens
    # and the explicit all-project scope must be offered
    assert "All" in tokens
    assert hasattr(window, "btn_sync_path")


def test_resync_restores_persisted_sync_configuration(window):
    """RED before the fix: the combo kept whatever it showed and the save then
    wrote that stale value into the newly active profile."""
    window.data["sync_mode"] = "Hierarchy"
    window.data["sync_path"] = r"V:\sync-target"
    window._ensure_settings_built() if hasattr(
        window, "_ensure_settings_built") else None

    combo = window.combo_sync_mode
    # simulate the stale state a profile switch used to leave behind
    combo.setCurrentIndex(combo.findData("Off"))
    window.btn_sync_path.setToolTip("stale tooltip")

    window._resync_profile_widgets()
    _app.processEvents()

    assert combo.currentData() == "Hierarchy", (
        "the persisted sync mode must win over the widget's current value")
    assert window.btn_sync_path.toolTip() == r"V:\sync-target"

    # the resync must not have written the widget's stale value back
    assert window.data["sync_mode"] == "Hierarchy"
    assert window.data["sync_path"] == r"V:\sync-target"


def test_resync_handles_an_unknown_legacy_mode_without_crashing(window):
    """An unknown stored token must degrade to Off, not raise, and must not be
    silently rewritten to a different scope."""
    window.data["sync_mode"] = "SomeRemovedScope"
    window.data["sync_path"] = ""
    window._resync_profile_widgets()
    _app.processEvents()
    assert window.combo_sync_mode.currentData() == "Off"
    assert window.combo_sync_mode.currentIndex() == 0


def test_selecting_all_projects_persists_the_scope(window):
    combo = window.combo_sync_mode
    idx = combo.findData("All")
    assert idx >= 0
    window.data["sync_mode"] = "Off"
    combo.setCurrentIndex(idx)          # real user gesture: signal must fire
    _app.processEvents()
    assert window.data["sync_mode"] == "All"
