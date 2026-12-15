"""T-1625: opening AI Limit Settings must not preload the whole sound library.

Operator report: "AI Limit settings открывается 7 секунд и другие подобные
дополнительные окна. Нужно ускорить."

Measured cause: every alert row built a QComboBox and pushed ~530 sound
entries into it while the dialog was being constructed. With one low and one
reset picker per row and ~19 rows that was ~20,000 item insertions before the
window could paint.

These controls pin the contract, not a stopwatch: rows must show their own
selected sound immediately, the full inventory must load on demand, and no
combo may carry the whole library before a popup is opened.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from _qt_retire import retire
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication, QComboBox

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter
from fastprompter.ui.limit_settings_dialog import LazySoundCombo

INVENTORY = (
    [("Notification event", "notify")]
    + [(f"sound {i}", f"file:user:s{i}.wav") for i in range(120)]
)


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1625_limit_open")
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
    w.resize(1200, 800)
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


def test_a_lazy_combo_shows_the_selected_sound_before_popup():
    combo = LazySoundCombo(lambda: INVENTORY, "file:user:s7.wav")

    assert combo.count() == 1
    assert combo.currentData() == "file:user:s7.wav"
    # The row shows the inventory's readable label, not the storage ref.
    assert combo.currentText() == "sound 7"


def test_the_full_inventory_loads_on_demand_and_keeps_the_selection():
    combo = LazySoundCombo(lambda: INVENTORY, "file:user:s7.wav")

    combo.ensure_populated()

    assert combo.count() == len(INVENTORY)
    assert combo.currentData() == "file:user:s7.wav"
    assert combo.findData("file:user:s99.wav") >= 0


def test_populating_twice_is_idempotent():
    combo = LazySoundCombo(lambda: INVENTORY, "notify")
    combo.ensure_populated()
    first = combo.count()
    combo.ensure_populated()
    assert combo.count() == first


def test_an_unknown_sound_still_reads_back_verbatim():
    """A rule naming a sound that is no longer installed must not be lost."""
    combo = LazySoundCombo(lambda: INVENTORY, "file:user:deleted.wav")
    assert combo.currentData() == "file:user:deleted.wav"

    combo.ensure_populated()

    assert combo.currentData() == "file:user:deleted.wav"


def test_the_dialog_does_not_preload_the_library(win):
    from fastprompter.ui.limit_settings_dialog import LimitSettingsDialog

    dialog = LimitSettingsDialog(win)
    try:
        _APP.processEvents()
        # T-1639: only the Limits page exists at construction; the alert
        # rows (with their sound pickers) build on first tab activation.
        assert 2 not in dialog._built_tabs
        assert dialog.findChildren(LazySoundCombo) == []
        dialog.tabs.setCurrentIndex(2)   # Notifications
        _APP.processEvents()
        assert 2 in dialog._built_tabs
        heavy = [c for c in dialog.findChildren(QComboBox)
                 if c.count() > len(INVENTORY)]
        assert heavy == [], [c.count() for c in heavy]
        # Every sound picker present is the lazy kind and still collapsed.
        lazy = dialog.findChildren(LazySoundCombo)
        assert lazy, "no sound pickers were built"
        assert all(not combo._populated for combo in lazy)
    finally:
        retire(dialog)
        _APP.processEvents()


def test_a_row_keeps_its_own_sound_selection(win):
    from fastprompter.ui.limit_settings_dialog import LimitSettingsDialog

    dialog = LimitSettingsDialog(win)
    try:
        _APP.processEvents()
        dialog.tabs.setCurrentIndex(2)   # Notifications (lazy, T-1639)
        _APP.processEvents()
        lazy = dialog.findChildren(LazySoundCombo)
        assert lazy
        for combo in lazy:
            ref = combo.currentData()
            assert ref is not None
            # The visible label must describe the stored ref, never a blank row.
            if ref:
                assert combo.currentText().strip()
    finally:
        retire(dialog)
        _APP.processEvents()
