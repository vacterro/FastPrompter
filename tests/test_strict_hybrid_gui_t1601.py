"""XI §4: strict_rust must launch the hybrid GUI, never crash it.

strict_rust refuses only what a function CLAIMS to execute natively
(``dispatch`` probes for native-capable work). Deliberately
Python-owned routing (``dispatch_to_python``) answers the canon in
every mode, recording ``python_intentional`` — a production hybrid
launch must not die on topbar defaults, timer formatting, themes or
shortcut tooltips just because those paths are measured < 1.20x.

Covers: first launch with empty settings, topbar initialization,
shortcut tooltip creation, timer formatting, theme generation,
settings/topbar-dialog opening, damaged-config recovery, and a
cold-profile window construction in strict mode.
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

import fastprompter.core.state as state_mod
from fastprompter.core import duration as D
from fastprompter.core import native_backend
from fastprompter.core import topbar_visibility as T
from fastprompter.main import FastPrompter
from fastprompter.theme import themes as TH
from fastprompter.ui import shortcut_display as SD

_app = QApplication.instance() or QApplication([])
NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")


@pytest.fixture()
def strict_mode(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    assert native_backend.mode() == "strict_rust"
    native_backend.reset_diagnostics()
    yield
    native_backend.reset_diagnostics()


@requires_native
def test_topbar_init_empty_settings_strict(strict_mode):
    assert T.normalize_topbar_visibility({}) == \
        T._py_normalize_topbar_visibility({})
    default = T.default_topbar_visibility()
    assert default == T._py_default_topbar_visibility()
    counts = native_backend.receipts()["topbar_visibility.default"]
    assert counts.get("python_intentional", 0) >= 1
    assert counts.get("native", 0) == 0
    assert counts.get("refused", 0) == 0


@requires_native
def test_topbar_damaged_config_heals_strict(strict_mode):
    damaged = {"version": 999,
               "items": {"btn_copy": {"priority": "bad",
                                      "wide": "bananas"}},
               "breakpoints": [{"id": "narrow", "min": float("inf")}]}
    assert T.normalize_topbar_visibility(damaged) == \
        T._py_normalize_topbar_visibility(damaged)
    healed = T.normalize_topbar_visibility(
        {"version": 1,
         "breakpoints": [{"id": "narrow", "min": float("inf")},
                         {"id": "medium", "min": 900},
                         {"id": "wide", "min": 1280}]})
    mins = {e["id"]: e["min"] for e in healed["breakpoints"]}
    assert (mins["narrow"], mins["medium"], mins["wide"]) == (600, 900, 1280)


@requires_native
def test_timer_theme_shortcut_paths_strict(strict_mode):
    assert D.format_remaining(125) == D._py_format_remaining(125)
    theme = TH.generate_custom_theme({"accent": "#123456"})
    assert theme["stylesheet"] == \
        TH._py_generate_custom_theme({"accent": "#123456"})["stylesheet"]
    assert SD.tooltip_with_shortcut("New ({})", "Ctrl+N") == \
        SD._py_tooltip_with_shortcut("New ({})", "Ctrl+N")
    receipts = native_backend.receipts()
    for fn in ("duration.format_remaining", "themes.generate_custom_theme",
               "shortcut_display.tooltip"):
        assert receipts[fn].get("python_intentional", 0) >= 1, fn
        assert receipts[fn].get("native", 0) == 0, fn
        assert receipts[fn].get("refused", 0) == 0, fn


@requires_native
def test_strict_still_refuses_what_it_claims(monkeypatch):
    # The native contract is NOT weakened: a dispatch()-claimed,
    # unrepresentable input still refuses in strict mode.
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported):
        TH.hex_to_rgb("#12\ud80034")


@pytest.fixture()
def strict_window(monkeypatch):
    """Real main window on an isolated DB, strict mode, hotkeys/IPC off."""
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    tmpdir = tempfile.mkdtemp(prefix="fastprompter_strict_gui_")
    originals = {}
    absent = object()

    def _swap(obj, name, value):
        originals[(id(obj), name)] = (obj, getattr(obj, name, absent))
        setattr(obj, name, value)

    _swap(state_mod, "get_db_path",
          lambda profile_id=1: os.path.join(tmpdir, f"strict_{profile_id}.db"))
    _swap(state_mod, "run_portable_backup", lambda data, profile_id=1: None)
    _swap(FastPrompter, "setup_single_instance_server", lambda self: None)
    _swap(FastPrompter, "register_all_hotkeys", lambda self: None)
    _swap(FastPrompter, "unregister_all_hotkeys", lambda self: None)
    _swap(FastPrompter, "_init_limit_service", lambda self: None)
    native_backend.reset_diagnostics()

    w = FastPrompter()
    w.resize(960, 540)
    w.show()
    _app.processEvents()

    yield w

    w.auto_save_timer.stop()
    w.topmost_timer.stop()
    w.date_timer.stop()
    w._cache_timer.stop()
    if getattr(w, "state", None) is not None:
        w.state.conn = None
    w.conn = None
    w.close()
    from _qt_retire import retire
    retire(w)
    _app.processEvents()
    for (_key, (obj, old)) in originals.items():
        name = _key[1]
        if old is absent:
            try:
                delattr(obj, name)
            except AttributeError:
                pass
        else:
            setattr(obj, name, old)
    native_backend.reset_diagnostics()


@requires_native
def test_strict_window_constructs_and_paints(strict_window):
    w = strict_window
    assert w.isVisible()
    receipts = native_backend.receipts()
    # Python-owned paths ran intentionally during construction (a fresh
    # profile takes the versioned-config path, so `default` may not
    # fire — `normalize` executing natively proves the window built).
    intentional = sum(c.get("python_intentional", 0)
                      for c in receipts.values())
    assert intentional >= 1, receipts
    # ...and nothing was refused along the way.
    refused = {fn: c["refused"] for fn, c in receipts.items()
               if c.get("refused")}
    assert refused == {}, refused


@requires_native
def test_strict_window_topbar_dialog_opens(strict_window, monkeypatch):
    # The dialog is exec()'d (modal): close it from a timer so the call
    # returns; construction itself is the strict-mode proof.
    from fastprompter.ui.topbar_visibility_dialog import TopbarVisibilityDialog

    w = strict_window
    monkeypatch.setattr(TopbarVisibilityDialog, "exec",
                        lambda self: 0)
    w.open_topbar_visibility_dialog()
    _app.processEvents()
    assert native_backend.receipts().get(
        "topbar_visibility.default", {}).get("refused", 0) == 0
