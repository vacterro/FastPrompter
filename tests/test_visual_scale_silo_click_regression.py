"""T-1475 — visual scale drift repaired by a Silo click.

The reported defect: the editor/UI can render at the wrong scale until the
user clicks a Silo. A Silo switch reapplies the canonical font, so the click
MASKS the fault rather than causing the correct state.

These tests capture the FIRST invalid transition. They assert canonical
typography immediately after startup and after each lifecycle operation,
without any compensating Silo click.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from _isolated_run import ISOLATED_CHILD, run_isolated
from PyQt6.QtGui import QFontInfo, QFontMetrics
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])


def _snap(win):
    """Observable typography/geometry only — never note contents."""
    editor = win.text_area
    doc = editor.document()
    font = editor.font()
    info = QFontInfo(font)
    metrics = QFontMetrics(font)
    return {
        "font_size": int(win.data["font_size"]) if str(
            win.data.get("font_size", "")).lstrip("-").isdigit() else
            int(float(win.data["font_size"])),
        "spin": win.font_spin.value(),
        "editor_pt": font.pointSize(),
        "editor_px": font.pixelSize(),
        "doc_pt": doc.defaultFont().pointSize(),
        "resolved_px": info.pixelSize(),
        "metrics_h": metrics.height(),
        "text_w": metrics.horizontalAdvance("FastPrompter scale probe"),
        "ui_scale": float(win.data.get("ui_scale", 1)),
        "theme": str(win.data.get("theme", "")),
        "stylesheet_len": len(_APP.styleSheet()),
    }


def _assert_settled(win, label):
    s = _snap(win)
    assert s["spin"] == s["font_size"], f"{label}: spin {s['spin']} != {s['font_size']}"
    assert s["editor_pt"] == s["font_size"], f"{label}: editor {s['editor_pt']} pt"
    assert s["doc_pt"] == s["font_size"], f"{label}: document {s['doc_pt']} pt"
    assert s["metrics_h"] > 0
    return s


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    import fastprompter.core.state as state_mod
    import fastprompter.utils.portable_backup as backup_mod
    from fastprompter.main import FastPrompter

    tmp = tmp_path_factory.mktemp("visual_scale")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(tmp / f"vs_{profile_id}.db")
    backup_mod.run_portable_backup = lambda data, profile_id=1, **_kw: None
    originals = {
        n: getattr(FastPrompter, n)
        for n in ("setup_single_instance_server", "register_all_hotkeys",
                  "unregister_all_hotkeys")
    }
    for n in originals:
        setattr(FastPrompter, n, lambda self, *a, **k: None)
    window = FastPrompter()
    for _ in range(5):
        _APP.processEvents()
    window._initializing_ui = False
    window._suspend_temp_sync = False
    window._workspace_restore_from_settings()
    _APP.processEvents()
    try:
        yield window
    finally:
        for name in ("auto_save_timer", "topmost_timer", "_cache_timer"):
            timer = getattr(window, name, None)
            if timer is not None:
                timer.stop()
        window.silo_workspace.shutdown()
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
        for n, original in originals.items():
            setattr(FastPrompter, n, original)
        state_mod.get_db_path = orig_db
        backup_mod.run_portable_backup = orig_backup


def test_vs01_startup_is_settled_before_any_silo_click(win):
    """VS01: canonical typography holds at startup, no compensating click."""
    _assert_settled(win, "startup")


def test_vs02_click_active_silo_changes_no_scale_or_font(win):
    """VS02: clicking the already-active Silo must not repair or drift."""
    before = _assert_settled(win, "before active click")
    win._switch_to_slot(win.active_temp_slot, initial=True)
    _APP.processEvents()
    after = _assert_settled(win, "after active click")
    for key in ("ui_scale", "theme", "stylesheet_len", "text_w"):
        assert after[key] == before[key], f"{key} changed by active click"


def test_vs03_switch_silo_a_b_a_keeps_typography(win):
    """VS03: switching documents must not change the global preference."""
    base = _assert_settled(win, "base")
    slots = [i for i in range(3)]
    for slot in slots + [slots[0]]:
        win._switch_to_slot(slot, initial=True)
        _APP.processEvents()
        after = _assert_settled(win, f"slot {slot}")
        assert after["font_size"] == base["font_size"]
        assert after["ui_scale"] == base["ui_scale"]


def test_vs04_theme_repolish_keeps_typography_without_click():
    """VS04: a stylesheet repolish must not undo the canonical font.

    T-1628: this test runs in a CHILD PROCESS. ``change_theme`` ->
    ``apply_theme`` calls ``QApplication.setStyleSheet``, which repolishes every
    widget the process has ever created: ~0.9 s standalone, but past the 300 s
    timeout at 80 % of the full suite, where it killed two runs. Standing in a
    fresh interpreter measures the contract instead of the process's widget
    history. Every assertion moved with it, and the child also runs a negative
    control so a comparator that stopped noticing drift fails here.
    """
    import subprocess
    import sys

    child = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "_vs04_theme_child.py")
    proc = subprocess.run([sys.executable, child], capture_output=True,
                          text=True, timeout=300)
    detail = (proc.stdout or "") + (proc.stderr or "")
    assert proc.returncode == 0, detail[-2000:]
    assert "VS04_OK" in detail


def test_vs06_font_change_does_not_mutate_ui_scale(win):
    """VS06: editor font and UI scale are independent knobs."""
    before = _snap(win)
    win.change_font_size(17)
    _APP.processEvents()
    after = _assert_settled(win, "font 17")
    assert after["ui_scale"] == before["ui_scale"]
    win.change_font_size(11)
    _APP.processEvents()


def test_vs07_ui_scale_change_does_not_mutate_editor_font(win):
    """VS07: scaling UI must not rewrite the editor font preference.

    T-1628: ``_set_unified_scale`` calls ``apply_font`` -> ``setStyleSheet``,
    which repolishes every widget the process owns. Five scales at 80 % of the
    full suite is the same unbounded cost that killed the run in VS04.
    """
    if os.environ.get(ISOLATED_CHILD) != "1":
        run_isolated(
            "tests/test_visual_scale_silo_click_regression.py::"
            "test_vs07_ui_scale_change_does_not_mutate_editor_font")
        return
    win.change_font_size(17)
    _APP.processEvents()
    before = _assert_settled(win, "before scale")
    for scale in (0.5, 0.75, 1.0, 1.25, 1.5):
        win._set_unified_scale(scale)
        _APP.processEvents()
        after = _assert_settled(win, f"scale {scale}")
        assert after["font_size"] == before["font_size"]
    win._set_unified_scale(1.0)
    win.change_font_size(11)
    _APP.processEvents()


def test_vs15_deferred_events_after_theme_cannot_undo_typography(win):
    """VS15: deferred Qt events after a theme must not undo the font.

    T-1628: ``change_theme`` repolishes the process; isolated like VS04/VS07.
    """
    if os.environ.get(ISOLATED_CHILD) != "1":
        run_isolated(
            "tests/test_visual_scale_silo_click_regression.py::"
            "test_vs15_deferred_events_after_theme_cannot_undo_typography")
        return
    win.change_font_size(17)
    win.change_theme("Golden Default")
    from PyQt6.QtCore import QCoreApplication, QEvent
    for _ in range(4):
        _APP.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _assert_settled(win, "after deferred events")
    win.change_font_size(11)


def test_vs10_profiles_keep_independent_font_scale_and_language(tmp_path, monkeypatch):
    """VS10: two profiles with different language/font/scale stay isolated."""
    import fastprompter.core.state as state_mod
    import fastprompter.utils.portable_backup as backup_mod
    from fastprompter.core.state import FastPrompterState

    paths = {
        1: str(tmp_path / "vs_profile_en.db"),
        2: str(tmp_path / "vs_profile_et.db"),
    }
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: paths[profile_id]
    backup_mod.run_portable_backup = lambda *a, **k: None
    try:
        expected = {
            1: {"font_size": 17, "ui_scale": "1.00", "language": "EN"},
            2: {"font_size": 11, "ui_scale": "0.75", "language": "ET"},
        }
        for pid, vals in expected.items():
            st = FastPrompterState(profile_id=pid)
            st.data.update(vals)
            st.save_data_to_db("", ui_settings=vals, force=True)
            st.conn.close()
        for pid, vals in expected.items():
            st = FastPrompterState(profile_id=pid)
            for key, want in vals.items():
                got = st.data.get(key)
                if key == "font_size":
                    got = int(got)
                assert got == want, f"profile {pid} {key}: {got!r} != {want!r}"
            st.conn.close()
    finally:
        state_mod.get_db_path = orig_db
        backup_mod.run_portable_backup = orig_backup


def test_vs08_sidebar_toggle_does_not_drift_typography(win):
    """VS08: sidebar geometry changes must not change any font metric."""
    win.change_font_size(17)
    before = _assert_settled(win, "before sidebar toggle")
    win.toggle_sidebar_visibility()
    _APP.processEvents()
    mid = _assert_settled(win, "sidebar toggled")
    win.toggle_sidebar_visibility()
    _APP.processEvents()
    after = _assert_settled(win, "sidebar restored")
    for s in (mid, after):
        assert s["font_size"] == before["font_size"]
        assert s["metrics_h"] == before["metrics_h"]
        assert s["text_w"] == before["text_w"]
    win.change_font_size(11)


def test_vs23_highlighter_bound_at_startup_without_silo_click(tmp_path, monkeypatch):
    """The first bad transition: Markdown formatting absent until a click."""

    import fastprompter.core.state as state_mod
    import fastprompter.main as main_mod
    import fastprompter.utils.portable_backup as backup_mod

    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(tmp_path / "hl.db")
    backup_mod.run_portable_backup = lambda *a, **k: None
    originals = {
        n: getattr(main_mod.FastPrompter, n)
        for n in ("setup_single_instance_server", "register_all_hotkeys",
                  "unregister_all_hotkeys")
    }
    for n in originals:
        setattr(main_mod.FastPrompter, n, lambda self, *a, **k: None)
    win = None
    try:
        win = main_mod.FastPrompter()
        for _ in range(6):
            _APP.processEvents()
        win._initializing_ui = False
        # A Markdown document must be highlighted immediately after normal
        # startup, without any compensating Silo click.
        doc = win.text_area.document()
        assert win.highlighter.document() is doc, (
            "highlighter detached at startup; only a Silo click reattaches it")
        win.text_area.setPlainText("# VISUAL PROBE\n\nparagraph")
        for _ in range(3):
            _APP.processEvents()
        formats = doc.begin().layout().formats()
        assert any(f.format.fontWeight() > 400 for f in formats), (
            "H1 not formatted at startup without a Silo click")
        win._switch_to_slot(win.active_temp_slot, initial=True)
    finally:
        if win is not None:
            win.close()
        for n, original in originals.items():
            setattr(main_mod.FastPrompter, n, original)
        state_mod.get_db_path = orig_db
        backup_mod.run_portable_backup = orig_backup
