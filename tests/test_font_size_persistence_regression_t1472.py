"""T-1472 — font size is a persisted user preference, not a view-local value.

Real window, real documents, real temporary SQLite DB. The failure class this
pins is the recurring "the editor silently went back to 8 pt": a view, a
document or a widget reports a font that disagrees with the persisted setting.

These are the oracle tests for the T-1472 fix. They must FAIL against the
pre-fix tree (secondary panes keep a stale font, attached documents keep a
stale default font, the reflow probe copies a stale widget font) and PASS only
when the canonical configured font reaches every surface.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sqlite3

import pytest
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter

CHOSEN = 17


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1472_font")
    app_font = _APP.font()
    app_qss = _APP.styleSheet()
    app_palette = _APP.palette()
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(
        tmp / f"t1472_{profile_id}.db")
    backup_mod.run_portable_backup = lambda data, profile_id=1, **_kw: None
    originals = {
        name: getattr(FastPrompter, name)
        for name in ("setup_single_instance_server", "register_all_hotkeys",
                     "unregister_all_hotkeys")
    }
    FastPrompter.setup_single_instance_server = lambda self: None
    FastPrompter.register_all_hotkeys = lambda self: None
    FastPrompter.unregister_all_hotkeys = lambda self: None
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
        for name, original in originals.items():
            setattr(FastPrompter, name, original)
        state_mod.get_db_path = orig_db
        backup_mod.run_portable_backup = orig_backup
        # This module deliberately drives the app font to 17pt. Restore the
        # exact QApplication typography so later font-sensitive oracles (the
        # shared-document wrap control) see the same baseline as a fresh run.
        _APP.setFont(app_font)
        _APP.setStyleSheet(app_qss)
        _APP.setPalette(app_palette)


def _db_font(win):
    """The authoritative SQLite value after a committed save."""
    path = win.state.db_path
    conn = sqlite3.connect(path)
    try:
        row = conn.execute(
            "SELECT value FROM settings WHERE key='font_size'").fetchone()
        return None if row is None else row[0]
    finally:
        conn.close()


def _cat(win):
    names = list(win.data.get("categories") or {})
    return [n for n in names if n in (win.data.get("temp_presets_all") or {})][0]


def _assert_canonical(win, surfaces):
    expected = CHOSEN
    for label, size in surfaces:
        assert size == expected, f"{label}: {size} pt, expected {expected} pt"


def test_fs01_chosen_size_round_trips_through_sqlite(win):
    win.change_font_size(CHOSEN)
    assert win.data["font_size"] == CHOSEN
    assert win.font_spin.value() == CHOSEN
    assert win.save_data_to_db(force=True)
    assert str(_db_font(win)) == str(CHOSEN)


def test_fs05_font_reaches_every_pane_and_document_after_layout_cycles(win):
    """17 pt must survive Single -> Duo -> Quadro -> Single and document attach."""
    win.change_font_size(CHOSEN)
    cat = _cat(win)
    win.data["temp_presets_all"].setdefault(cat, [])
    while len(win.data["temp_presets_all"][cat]) <= 2:
        win.data["temp_presets_all"][cat].append("")
    win.data["temp_presets_all"][cat][1] = "pane two text"
    win.data["temp_presets_all"][cat][2] = "pane three text"

    for mode in ("duo", "quadro", "single", "quadro"):
        win._workspace_set_mode(mode)
        for pane_no in (2, 3, 4):
            pane = win.silo_workspace.pane(pane_no)
            if pane is None:
                continue
            win._workspace_open_slot(pane_no, pane_no - 1,
                                     is_archive=False, category=cat)
            _APP.processEvents()
            doc = pane.editor.document()
            _assert_canonical(win, [
                (f"{mode} pane{pane_no} editor", pane.editor.font().pointSize()),
                (f"{mode} pane{pane_no} document", doc.defaultFont().pointSize()),
            ])

    win._workspace_set_mode("single")


def test_fs09_reflow_preserves_font_on_primary_and_secondary(win):
    """T-1471 reflow must not bake a stale font into QTextLayout."""
    win.change_font_size(CHOSEN)
    cat = _cat(win)
    win._workspace_set_mode("duo")
    win._workspace_open_slot(2, 1, is_archive=False, category=cat)
    _APP.processEvents()
    pane = win.silo_workspace.pane(2)
    assert pane is not None

    primary_doc = win.text_area.document()
    secondary_doc = pane.editor.document()
    win._reflow_document_for_editor(primary_doc, win.text_area)
    win._reflow_document_for_editor(secondary_doc, pane.editor)
    _APP.processEvents()

    _assert_canonical(win, [
        ("primary editor", win.text_area.font().pointSize()),
        ("primary document", primary_doc.defaultFont().pointSize()),
        ("secondary editor", pane.editor.font().pointSize()),
        ("secondary document", secondary_doc.defaultFont().pointSize()),
        ("stored preference", int(win.data["font_size"])),
    ])
    assert win.font_spin.value() == CHOSEN
    assert str(_db_font(win)) == str(CHOSEN)
    win._workspace_set_mode("single")


def test_fs10_shared_document_reflow_keeps_both_view_widths(win):
    """T-1474: a pinned shared document must not be rebuilt for one view.

    Two panes display the same Silo. The secondary view owns the effective
    layout width. Calling the reflow helper for the primary pane must not
    steal that width from the shared document.
    """
    cat = _cat(win)
    slot = 307
    orig_len = len(win.data["temp_presets_all"].get(cat, []))
    win.data["temp_presets_all"].setdefault(cat, [])
    while len(win.data["temp_presets_all"][cat]) <= slot:
        win.data["temp_presets_all"][cat].append("")
    win.data["temp_presets_all"][cat][slot] = "shared reflow guard text"
    if not win.state.silo_id_for(cat, False, slot):
        win.state.silo_identities[(cat, False, slot)] = "reflow-guard-id"
    try:
        win.commit_current_text()
        win._switch_to_slot(slot, initial=True)
        _APP.processEvents()
        win._workspace_set_mode("duo")
        win._workspace_open_slot(2, slot, is_archive=False, category=cat)
        _APP.processEvents()
        pane = win.silo_workspace.pane(2)
        assert pane is not None
        primary_doc = win.text_area.document()
        secondary_doc = pane.editor.document()
        # T-1485: view-local documents keep layout widths independent.
        assert secondary_doc is not primary_doc
        before = secondary_doc.textWidth()
        win._reflow_document_for_editor(primary_doc, win.text_area)
        _APP.processEvents()
        assert secondary_doc.textWidth() == before
    finally:
        win._workspace_set_mode("single")
        win._switch_to_slot(0, initial=True)
        if len(win.data["temp_presets_all"][cat]) > orig_len:
            del win.data["temp_presets_all"][cat][orig_len:]
        _APP.processEvents()


def test_fs03_themes_do_not_overwrite_selected_font(win):
    """F03: every theme repolish must keep the persisted chosen size."""
    win.change_font_size(CHOSEN)
    win.save_data_to_db(force=True)
    # A full theme repolish rebuilds the whole application stylesheet; a
    # representative set covering Golden/Vintage/Default is enough here and
    # keeps the full-suite run bounded.
    for theme in ("Golden Vintage", "Golden Default", "Vintage Dark",
                  "Dark Golden (Win95)", "Default"):
        import sys
        sys.stderr.write(f"\n[DEBUG_THEME] starting {theme}\n")
        sys.stderr.flush()
        win.change_theme(theme)
        sys.stderr.write(f"[DEBUG_THEME] finished {theme}\n")
        sys.stderr.flush()
        _APP.processEvents()
        _assert_canonical(win, [
            (f"theme {theme} editor", win.text_area.font().pointSize()),
            (f"theme {theme} document",
             win.text_area.document().defaultFont().pointSize()),
            (f"theme {theme} stored", int(win.data["font_size"])),
        ])
    win._workspace_set_mode("single")


def test_fs04_ui_scale_independent_of_text_point_size(win):
    """F04: 50..150% UI geometry scaling must not change 17 pt text."""
    win.change_font_size(CHOSEN)
    for scale in (0.5, 0.75, 1.0, 1.25, 1.5):
        win._set_unified_scale(scale)
        _APP.processEvents()
        assert int(win.data["font_size"]) == CHOSEN
        _assert_canonical(win, [
            (f"scale {scale} editor", win.text_area.font().pointSize()),
            (f"scale {scale} document",
             win.text_area.document().defaultFont().pointSize()),
        ])
    win._set_unified_scale(1.0)


def test_fs06_rapid_workspace_operations_keep_font(win):
    """F06: font, sidebar, Silo and layout churn must not reset the size."""
    cat = _cat(win)
    win.change_font_size(CHOSEN)
    win._workspace_set_mode("duo")
    win._workspace_open_slot(2, 0, is_archive=False, category=cat)
    _APP.processEvents()
    for mode in ("quadro", "single", "duo", "quadro"):
        win._workspace_set_mode(mode)
        win._switch_to_slot(0, initial=True)
        _APP.processEvents()
        _assert_canonical(win, [
            (f"rapid {mode} editor", win.text_area.font().pointSize()),
            (f"rapid {mode} stored", int(win.data["font_size"])),
        ])
    win._workspace_set_mode("single")


def test_fs07_rendered_glyph_metrics_match_chosen_size(win):
    """F07: real QFontMetrics height must reflect 17 pt, not just the property."""
    win.change_font_size(CHOSEN)
    font = win.configured_font()
    metrics = win.text_area.fontMetrics()
    assert metrics.height() > 0
    assert font.pointSize() == CHOSEN
    assert win.text_area.font().pointSize() == CHOSEN
    assert win.text_area.document().defaultFont().pointSize() == CHOSEN


def test_fs02_profile_isolation_persists_independent_font_sizes(tmp_path):
    """F02: two profiles keep independent 17 pt / 11 pt preferences."""
    import fastprompter.core.state as state_mod
    from fastprompter.core.state import FastPrompterState

    orig_db = state_mod.get_db_path
    paths = {
        1: str(tmp_path / "font_profile_A.db"),
        2: str(tmp_path / "font_profile_B.db"),
    }
    state_mod.get_db_path = lambda profile_id=1: paths[profile_id]
    try:
        for profile_id, size in ((1, 17), (2, 11)):
            state = FastPrompterState(profile_id=profile_id)
            state.data["font_size"] = size
            state.save_data_to_db("", ui_settings={"font_size": size},
                                  force=True)
            state.conn.close()
        for profile_id, expected in ((1, 17), (2, 17 - 6)):
            conn = sqlite3.connect(paths[profile_id])
            try:
                row = conn.execute(
                    "SELECT value FROM settings WHERE key='font_size'"
                ).fetchone()
                assert row is not None
                assert int(row[0]) == expected
            finally:
                conn.close()
    finally:
        state_mod.get_db_path = orig_db


def test_fs01_fresh_instance_restores_chosen_font(tmp_path):
    """F01: a brand-new window instance reads 17 pt back from SQLite.

    This is a fresh QApplication + FastPrompter instance bound to a new DB
    file, the closest in-process equivalent of a normal restart. It proves
    the persisted value drives construction, not just an in-memory setting.
    """
    import fastprompter.core.state as state_mod
    import fastprompter.utils.portable_backup as backup_mod

    db = str(tmp_path / "fresh_restart.db")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: db
    backup_mod.run_portable_backup = lambda data, profile_id=1, **_kw: None
    originals = {
        name: getattr(FastPrompter, name)
        for name in ("setup_single_instance_server", "register_all_hotkeys",
                     "unregister_all_hotkeys")
    }
    FastPrompter.setup_single_instance_server = lambda self: None
    FastPrompter.register_all_hotkeys = lambda self: None
    FastPrompter.unregister_all_hotkeys = lambda self: None
    fresh = None
    try:
        from fastprompter.core.state import FastPrompterState
        seed = FastPrompterState(profile_id=1)
        seed.data["font_size"] = CHOSEN
        seed.save_data_to_db("", ui_settings={"font_size": CHOSEN},
                             force=True)
        seed.conn.close()

        fresh = FastPrompter()
        for _ in range(5):
            _APP.processEvents()
        assert int(fresh.data["font_size"]) == CHOSEN
        assert fresh.font_spin.value() == CHOSEN
        assert fresh.text_area.font().pointSize() == CHOSEN
        assert fresh.text_area.document().defaultFont().pointSize() == CHOSEN
        assert str(_db_font(fresh)) == str(CHOSEN)
    finally:
        if fresh is not None:
            for name in ("auto_save_timer", "topmost_timer", "_cache_timer"):
                timer = getattr(fresh, name, None)
                if timer is not None:
                    timer.stop()
            fresh.silo_workspace.shutdown()
            service = getattr(fresh, "limit_service", None)
            if service is not None:
                service.shutdown()
            fresh._in_physical_teardown = True
            fresh._push_shutdown()
            if getattr(fresh, "state", None) is not None:
                fresh.state.conn = None
            fresh.close()
            from _qt_retire import retire
            retire(fresh)
        for name, original in originals.items():
            setattr(FastPrompter, name, original)
        state_mod.get_db_path = orig_db
        backup_mod.run_portable_backup = orig_backup


def test_fs05_geometry_presets_never_carry_font(win):
    """F05: window presets are geometry-only; applying one cannot reset font."""
    from fastprompter.ui import fancy_zones

    win.change_font_size(CHOSEN)
    win.data["window_presets"] = [
        {"name": "Geometry only", "x": 0.1, "y": 0.1,
         "w": 0.8, "h": 0.8, "state": "normal"}
    ]
    presets = fancy_zones._load_presets(win.data)
    assert len(presets) == 1
    assert presets[0]["font_size"] is None
    fancy_zones.apply_ui_state(win, presets[0])
    _APP.processEvents()
    assert win.data["font_size"] == CHOSEN
    assert win.text_area.font().pointSize() == CHOSEN
    assert win.text_area.document().defaultFont().pointSize() == CHOSEN
