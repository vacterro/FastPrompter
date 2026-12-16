"""Tests for Audio Hub / Sound Settings dialog latency and lazy loading.

Verifies:
1. Fast constructor / time-to-first-paint (< 1000 ms).
2. Progressive row loading: initial rows built immediately, remaining rows populated asynchronously.
3. Hub tabs (Presets, Playback, Voice, Ambience) are lazy-loaded on demand.
4. External operations (filter, auto level all) never force a synchronous
   full build; rows streaming in respect the active filter.
5. STOP ALL SOUND calls controller.stop_runtime_only(), keeping remembered ambience preference.
"""

from __future__ import annotations

import os
import sys
import time

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtWidgets import QApplication, QWidget

from fastprompter.core.audio_hub import AudioHub, FakeMultiChannelTransport
from fastprompter.core.sound_manager import EVENT_LABELS, SoundManager
from fastprompter.ui.sound_settings_dialog import (
    _INITIAL_EVENT_ROWS,
    SoundSettingsDialog,
)

_APP = None


def _ensure_app():
    global _APP
    _APP = QApplication.instance() or QApplication([])
    return _APP


@pytest.fixture()
def sound_setup(tmp_path, monkeypatch):
    _ensure_app()
    monkeypatch.setattr("fastprompter.utils.paths.get_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(
        "fastprompter.core.sound_library.managed_root",
        lambda: str(tmp_path / "sound_library"),
    )
    host = QWidget()
    data = {"sound_ui": "True"}
    manager = SoundManager(host, data)
    transport = FakeMultiChannelTransport()
    manager._hub = AudioHub(transport=transport)
    try:
        yield host, data, manager
    finally:
        from _qt_retire import retire
        retire(host)


def test_dialog_fast_initialization_and_chunked_rows(sound_setup):
    host, data, manager = sound_setup

    t0 = time.perf_counter()
    dialog = SoundSettingsDialog(host, data, manager)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    try:
        # Hard ceiling: construction must be well under 1000 ms (typically ~200-300 ms)
        assert elapsed_ms < 1000.0, f"Construction too slow: {elapsed_ms:.1f} ms"
        assert dialog._timings["constructor_total"] < 1000.0
        assert dialog._timings["get_available_sounds"] >= 0.0
        assert dialog._timings["build"] >= 0.0
        assert dialog._timings["load_settings"] >= 0.0

        # T-1639: only the first screenful builds before the dialog shows;
        # the rest streams on time-sliced event-loop turns.
        assert dialog._built_events_count == _INITIAL_EVENT_ROWS
        assert len(dialog._rows) == _INITIAL_EVENT_ROWS
        assert _INITIAL_EVENT_ROWS < len(EVENT_LABELS)
        # The slice budget must stay under the interaction budget (50 ms).
        assert SoundSettingsDialog._ROW_BUILD_SLICE_S <= 0.02

        # Process pending Qt events to let singleShot background loader finish all chunks
        while dialog._built_events_count < len(EVENT_LABELS):
            QApplication.processEvents()

        # All events should now be populated
        total_events = len(EVENT_LABELS)
        assert dialog._built_events_count == total_events
        assert len(dialog._rows) == total_events
    finally:
        from _qt_retire import retire
        retire(dialog)


def test_lazy_tab_instantiation(sound_setup):
    host, data, manager = sound_setup
    dialog = SoundSettingsDialog(host, data, manager)
    try:
        # Initially, pages 1, 2, 3, 4 are placeholder QWidgets
        assert dialog._presets_page_instance is None
        assert dialog._playback_page_instance is None
        assert dialog._voice_page_instance is None
        assert dialog._ambience_page_instance is None

        # Accessing property transparently instantiates the real page
        presets = dialog.presets_page
        from fastprompter.ui.audio_hub_pages import PresetsPage
        assert isinstance(presets, PresetsPage)
        assert dialog._presets_page_instance is presets

        # Switching tabs instantiates page via _on_tab_changed
        from fastprompter.ui.audio_hub_pages import PlaybackPage
        dialog.pages.setCurrentIndex(2)  # Playback tab
        assert isinstance(dialog.playback_page, PlaybackPage)
        assert dialog._voice_page_instance is None
        assert dialog._ambience_page_instance is None

        dialog.pages.setCurrentIndex(3)  # Voice page builds without inline scan
        from fastprompter.ui.audio_hub_pages import VoicePage
        assert isinstance(dialog.voice_page, VoicePage)
        assert dialog.voice_page._status_busy is True
        assert "Scanning" in dialog.voice_page.lbl_status.text()
    finally:
        from _qt_retire import retire
        retire(dialog)


def test_voice_scan_rejects_stale_result_after_close(sound_setup, monkeypatch):
    host, data, manager = sound_setup
    dialog = SoundSettingsDialog(host, data, manager)
    page = dialog.voice_page
    try:
        page.close()
        before = page.lbl_status.text()
        page._on_pack_status_ready(page._status_generation - 1, {})
        assert page.lbl_status.text() == before
    finally:
        from _qt_retire import retire
        retire(dialog)


def test_voice_scan_completes_on_gui_thread(sound_setup):
    host, data, manager = sound_setup
    dialog = SoundSettingsDialog(host, data, manager)
    try:
        page = dialog.voice_page
        for _ in range(500):
            QApplication.processEvents()
            if not page._status_busy:
                break
        assert page._status_busy is False
        assert page.lbl_status.text() != "Scanning voice packs..."
    finally:
        from _qt_retire import retire
        retire(dialog)


def test_filter_does_not_force_sync_build_and_streams_filtered(sound_setup):
    host, data, manager = sound_setup
    dialog = SoundSettingsDialog(host, data, manager)
    try:
        # Initially only the first screenful
        assert dialog._built_events_count == _INITIAL_EVENT_ROWS

        # Applying a filter immediately must NOT build every remaining row
        # synchronously on the GUI thread.
        dialog._apply_filter("save")
        assert dialog._built_events_count == _INITIAL_EVENT_ROWS

        # Rows stream in on the deferred timer and each respects the filter.
        deadline = time.perf_counter() + 5.0
        while (dialog._built_events_count < len(EVENT_LABELS)
               and time.perf_counter() < deadline):
            QApplication.processEvents()
            time.sleep(0.002)
        assert dialog._built_events_count == len(EVENT_LABELS)
        assert len(dialog._rows) == len(EVENT_LABELS)

        visible_events = []
        for event, row in dialog._rows.items():
            if not dialog.table.isRowHidden(row):
                visible_events.append(event)
        assert "save" in visible_events
        assert all("save" in event or "save" in dialog.table.item(
            row, 0).text().lower() for event, row in dialog._rows.items()
            if not dialog.table.isRowHidden(row))

        # Clearing the filter reveals every built row again.
        dialog._apply_filter("")
        assert all(
            not dialog.table.isRowHidden(row)
            for row in dialog._rows.values())
    finally:
        from _qt_retire import retire
        retire(dialog)


def test_close_cancels_deferred_row_building(sound_setup):
    host, data, manager = sound_setup
    dialog = SoundSettingsDialog(host, data, manager)
    try:
        assert dialog._built_events_count == _INITIAL_EVENT_ROWS
        dialog.done(0)
        assert not dialog._build_timer.isActive()
        deadline = time.perf_counter() + 0.2
        while time.perf_counter() < deadline:
            QApplication.processEvents()
            time.sleep(0.002)
        assert dialog._built_events_count == _INITIAL_EVENT_ROWS
    finally:
        from _qt_retire import retire
        retire(dialog)


def test_library_refresh_does_not_force_full_build(sound_setup):
    host, data, manager = sound_setup
    dialog = SoundSettingsDialog(host, data, manager)
    try:
        assert dialog._built_events_count == _INITIAL_EVENT_ROWS
        dialog.reload_sound_library()
        assert dialog._built_events_count == _INITIAL_EVENT_ROWS
        assert dialog._sound_model.rowCount() == len(dialog._available)
    finally:
        from _qt_retire import retire
        retire(dialog)


def test_stop_all_sound_preserves_ambience_desired_preference(sound_setup):
    host, data, manager = sound_setup

    class DummyAmbienceController:
        def __init__(self):
            self.stop_called = False
            self.stop_runtime_only_called = False

        def stop(self):
            self.stop_called = True

        def stop_runtime_only(self):
            self.stop_runtime_only_called = True

    dummy_controller = DummyAmbienceController()
    host.ambience_controller = dummy_controller

    dialog = SoundSettingsDialog(host, data, manager)
    try:
        dialog._on_stop_all_sound()
        # Must call stop_runtime_only, NOT stop!
        assert dummy_controller.stop_runtime_only_called is True
        assert dummy_controller.stop_called is False
    finally:
        from _qt_retire import retire
        retire(dialog)
