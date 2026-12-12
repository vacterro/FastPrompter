"""T-1489 Child Silo post-closure correction and real GUI acceptance suite.

Covers all post-closure requirements from
SAIHANDOFF-FASTPROMPTER-CHILD-SILO-POST-CLOSURE-CORRECTION-REAL-2.md:

- P1-A (LABEL01..LABEL10): Top-level Silo never gets child arrow on incremental
  refresh; full and incremental renderers agree on hierarchy prefixes, text,
  pagination, and restart.
- P1-B (SYNC-LABEL01..SYNC-LABEL08): Synced Silo preserves link indicator across
  incremental refresh, coexists with pane chips, never duplicates, updates when
  sync changes, and mutates no unrelated settings.
- P1-C: Real Qt debounce timer (_on_text_changed -> _cache_timer -> _on_cache_timer
  -> cache_current_text -> _update_active_silo_ui) without manual cache calls,
  including bursts, pre-debounce switch, off-page, collapse/expand, hide/show,
  20KB/50KB debounce thresholds, and autosave overlap.
- P1-D: Real UI child-creation routes (real QContextMenuEvent -> QMenu action
  trigger for New Child Silo; real QTest Ctrl+Alt+Click on btn_new).
- P1-E: Physical window close + fresh FastPrompter instance startup on the same
  disposable SQLite DB, continued live typing after reopen, fresh subprocess
  restart, and independent raw SQLite oracle.
- P1-G: T-1487 data-safety regression with Child Silo insertions while secondary
  workspace panes are open (slot shift, shared-silo views, child in secondary
  pane, IME composition conflict preservation, pane close with deferred edit).
"""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QContextMenuEvent, QInputMethodEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMenu

import fastprompter.core.state as state_mod

_APP = QApplication.instance() or QApplication([])

NAMES = [
    "alpha", "bravo", "charlie", "delta", "echo",
    "foxtrot", "golf", "hotel", "india", "juliet",
]
PAGE = 5


def _wait_until(predicate, timeout_ms=3500, step_ms=20, desc="condition"):
    """Poll the real Qt event loop until predicate() becomes truthy."""
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        _APP.processEvents()
        if predicate():
            return True
        QTest.qWait(step_ms)
    _APP.processEvents()
    return bool(predicate())


def _create_isolated_window(db_path, page_size=PAGE):
    """Instantiate a real FastPrompter window wired to a disposable DB."""
    import fastprompter.utils.portable_backup as backup_mod
    from fastprompter.main import FastPrompter

    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    orig_methods = {
        name: getattr(FastPrompter, name)
        for name in (
            "setup_single_instance_server",
            "register_all_hotkeys",
            "unregister_all_hotkeys",
        )
    }

    state_mod.get_db_path = lambda profile_id=1, p=str(db_path): p
    backup_mod.run_portable_backup = lambda data, profile_id=1, **_kw: None
    FastPrompter.setup_single_instance_server = lambda self: None
    FastPrompter.register_all_hotkeys = lambda self: None
    FastPrompter.unregister_all_hotkeys = lambda self: None

    w = FastPrompter()
    w._visible_silos = page_size
    for _ in range(6):
        _APP.processEvents()
    w._initializing_ui = False
    w._suspend_temp_sync = False

    def cleanup(save=False):
        try:
            if save:
                w.save_data_to_db()
        finally:
            for tname in (
                "auto_save_timer", "topmost_timer", "_cache_timer",
                "_typo_timer", "_sync_push_timer", "_code_run_debounce",
                "_silo_resize_debounce_timer",
            ):
                timer = getattr(w, tname, None)
                if timer is not None:
                    timer.stop()
            ws = getattr(w, "silo_workspace", None)
            if ws is not None:
                for p in ws.panes.values():
                    if getattr(p, "debounce", None) is not None:
                        p.debounce.stop()
            service = getattr(w, "limit_service", None)
            if service is not None:
                service.shutdown()
            w._in_physical_teardown = True
            for fn in (
                "_watcher_shutdown",
                "_watcher_arm_shutdown",
                "typo_worker_shutdown",
                "_sync_shutdown",
                "_push_shutdown",
                "_bundle_ops_retire",
                "_remove_app_event_filters",
            ):
                try:
                    f = getattr(w, fn, None)
                    if callable(f):
                        f()
                except Exception:
                    pass
            try:
                w._wait_for_undo_saves(timeout_s=0.2)
            except Exception:
                pass
            sound = getattr(w, "sound_manager", None)
            if sound is not None and hasattr(sound, "shutdown"):
                try:
                    sound.shutdown()
                except Exception:
                    pass
            if getattr(w, "state", None) is not None:
                try:
                    if getattr(w.state, "conn", None) is not None:
                        w.state.conn.close()
                except Exception:
                    pass
                w.state.conn = None
            w.close()
            from _qt_retire import retire
            retire(w)
            for name, val in orig_methods.items():
                setattr(FastPrompter, name, val)
            state_mod.get_db_path = orig_db
            backup_mod.run_portable_backup = orig_backup

    return w, cleanup


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("child_post_closure_t1489")
    w, cleanup = _create_isolated_window(tmp_path / "t1489_main.db")
    try:
        yield w
    finally:
        cleanup(save=False)


@pytest.fixture
def w(win):
    ws = getattr(win, "silo_workspace", None)
    if ws is not None:
        win._workspace_reset_for_profile()
        ws.set_enabled(False)
    win.cat_combo.setCurrentIndex(0)
    win.on_tab_changed(0)
    win._visible_silos = PAGE
    win.data["temp_presets"][:] = list(NAMES)
    win.data["silo_children"].clear()
    win.data["pinned_silos"][:] = []
    win.data["silo_collapsed"][:] = []
    win.data["silo_colors"] = {}
    win.data["silo_ticked"] = []
    win.data["silo_gaps"][:] = []
    win.data["silo_gaps_all"] = {win.get_current_category(): []}
    win.data["silo_last_edited"] = {}
    win.data["silo_links"] = {}
    win.data["silo_links_all"] = {win.get_current_category(): win.data["silo_links"]}
    win.data["project_sync"] = {}
    win.data["project_sync_all"] = {win.get_current_category(): win.data["project_sync"]}
    win.data["project_sync_map"] = {}
    win.data["project_sync_map_all"] = {
        win.get_current_category(): win.data["project_sync_map"]
    }
    win.active_temp_slot = 0
    win.active_is_archive = False
    win.editing_snippet = None
    win._cmap_norm_id = None
    win._hierarchy_cache = None
    win._hierarchy_cache_key = None
    win.silo_page = 0
    win._cache_timer.stop()
    for tname in ("auto_save_timer", "_sync_push_timer", "_typo_timer", "_code_run_debounce"):
        t = getattr(win, tname, None)
        if t is not None:
            t.stop()
    win.refresh_temp_presets()
    win._switch_to_slot(0, initial=True)
    win._initializing_ui = False
    win._suspend_cache = False
    _APP.processEvents()
    return win


def button_for(win, slot):
    for btn in win.silo_buttons:
        if getattr(btn, "global_idx", -1) == slot and not btn.isHidden():
            return btn
    return None


def display_slots(win):
    return [btn.global_idx for btn in win.silo_buttons if not btn.isHidden()]


def sha256_text(text):
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


# =========================================================================
# P1-A: TOP-LEVEL SILO LABEL CORRECTNESS (LABEL01 .. LABEL10)
# =========================================================================


def test_label01_nonempty_top_level_silo_never_gets_child_arrow(w):
    """LABEL01: Nonempty top-level Silo must never receive child prefix."""
    w._switch_to_slot(2)
    w.text_area.setPlainText("Hello")
    w._update_active_silo_ui()
    btn = button_for(w, 2)
    assert btn is not None
    assert not btn.full_name.startswith("↳"), f"false child arrow: {btn.full_name!r}"
    assert btn.full_name == "3: Hello"


def test_label02_empty_top_level_silo_remains_ordinary(w):
    """LABEL02: Empty top-level Silo stays ordinary without child prefix."""
    w._switch_to_slot(2)
    w.text_area.setPlainText("")
    w._update_active_silo_ui()
    btn = button_for(w, 2)
    assert btn is not None
    assert not btn.full_name.startswith("↳"), f"false child arrow: {btn.full_name!r}"
    assert btn.full_name == "3"


def test_label03_nonempty_child_silo_retains_arrow(w):
    """LABEL03: Nonempty Child Silo retains child arrow prefix."""
    w.new_child_silo(2)
    child = w.active_temp_slot
    w.text_area.setPlainText("Child Hello")
    w._update_active_silo_ui()
    btn = button_for(w, child)
    assert btn is not None
    assert btn.full_name == "↳ 3.1: Child Hello"


def test_label04_empty_child_silo_retains_arrow(w):
    """LABEL04: Empty Child Silo retains child arrow prefix."""
    w.new_child_silo(2)
    child = w.active_temp_slot
    w.text_area.setPlainText("")
    w._update_active_silo_ui()
    btn = button_for(w, child)
    assert btn is not None
    assert btn.full_name == "↳ 3.1"


def test_label05_grandchild_numbering_remains_correct(w):
    """LABEL05: Grandchild numbering (1.1.1) stays identical across renderers."""
    w.new_child_silo(0)
    child = w.active_temp_slot
    w.new_child_silo(child)
    grandchild = w.active_temp_slot
    w.text_area.setPlainText("Grand Body")
    w.cache_current_text()
    fast_label = button_for(w, grandchild).full_name
    w.refresh_temp_presets()
    full_label = button_for(w, grandchild).full_name
    assert fast_label == "↳ 1.1.1: Grand Body"
    assert full_label == fast_label


def test_label06_editing_ordinary_silo_does_not_convert_to_child(w):
    """LABEL06: Typing in an ordinary Silo via cache path never marks it child."""
    w._switch_to_slot(1)
    w.text_area.setPlainText("Edited Top Level")
    w.cache_current_text()
    btn = button_for(w, 1)
    assert btn is not None
    assert btn.full_name == "2: Edited Top Level"
    assert btn._last_state[10] is False
    assert w.silo_parent_of(1) is None


def test_label07_full_and_incremental_refresh_identical_semantics(w):
    """LABEL07: Full refresh and incremental refresh produce identical labels."""
    # Top-level nonempty
    w._switch_to_slot(2)
    w.text_area.setPlainText("Parity Top")
    w.cache_current_text()
    inc_top = button_for(w, 2).full_name
    w.refresh_temp_presets()
    full_top = button_for(w, 2).full_name
    assert inc_top == full_top == "3: Parity Top"

    # Top-level empty
    w.text_area.setPlainText("")
    w.cache_current_text()
    inc_empty = button_for(w, 2).full_name
    w.refresh_temp_presets()
    full_empty = button_for(w, 2).full_name
    assert inc_empty == full_empty == "3"

    # Child nonempty
    w.new_child_silo(2)
    child = w.active_temp_slot
    w.text_area.setPlainText("Parity Child")
    w.cache_current_text()
    inc_child = button_for(w, child).full_name
    w.refresh_temp_presets()
    full_child = button_for(w, child).full_name
    assert inc_child == full_child == "↳ 3.1: Parity Child"


def test_label08_visual_update_never_modifies_hierarchy_data(w):
    """LABEL08: Incremental visual update never mutates silo_children."""
    w.new_child_silo(0)
    before = {k: list(v) for k, v in w.data["silo_children"].items()}
    w._switch_to_slot(2)
    w.text_area.setPlainText("Top untouched hierarchy")
    w._update_active_silo_ui()
    assert w.data["silo_children"] == before


def test_label09_silo_label_correct_after_pagination(w):
    """LABEL09: Top-level Silo on page 2 keeps ordinary label after edit."""
    needed = max(25, w._visible_silos + 5)
    while len(w.data["temp_presets"]) < needed:
        w.data["temp_presets"].append(f"page-extra-{len(w.data['temp_presets'])}")
    w.refresh_temp_presets()
    target = w._visible_silos + 1
    w._switch_to_slot(target)
    assert w.silo_page >= 1
    w.text_area.setPlainText("Page Two Top")
    w.cache_current_text()
    btn = button_for(w, target)
    assert btn is not None
    expected = f"{target + 1}: Page Two Top"
    assert btn.full_name == expected
    w.refresh_temp_presets()
    assert button_for(w, target).full_name == expected


def test_label10_silo_label_correct_after_restart(tmp_path):
    """LABEL10: Top-level and Child Silo labels survive full app restart."""
    db = tmp_path / "label10_restart.db"
    w1, clean1 = _create_isolated_window(db)
    try:
        w1.data["temp_presets"][:] = ["Top One", "Top Two", "Top Three"]
        w1.data["silo_children"].clear()
        w1._hierarchy_cache = None
        w1._hierarchy_cache_key = None
        w1.refresh_temp_presets()
        w1._switch_to_slot(0, initial=True)
        w1.text_area.setPlainText("Top One Updated")
        w1.cache_current_text()
        assert button_for(w1, 0).full_name == "1: Top One Updated"
        w1.new_child_silo(0)
        child_slot = w1.active_temp_slot
        w1.text_area.setPlainText("Child One Updated")
        w1.cache_current_text()
        assert button_for(w1, child_slot).full_name == "↳ 1.1: Child One Updated"
    finally:
        clean1(save=True)

    w2, clean2 = _create_isolated_window(db)
    try:
        w2._switch_to_slot(0)
        assert button_for(w2, 0).full_name == "1: Top One Updated"
        w2.text_area.setPlainText("Top One After Restart")
        w2.cache_current_text()
        assert button_for(w2, 0).full_name == "1: Top One After Restart"
        assert not button_for(w2, 0).full_name.startswith("↳")
    finally:
        clean2(save=False)


# =========================================================================
# P1-B: SYNCHRONIZED SILO LINK INDICATOR (SYNC-LABEL01 .. SYNC-LABEL08)
# =========================================================================


def _bind_link(w, slot, path):
    cat = w.get_current_category() or ""
    links = w.data.setdefault("silo_links", {})
    w.data.setdefault("silo_links_all", {})[cat] = links
    abs_path = os.path.abspath(str(path))
    links[str(slot)] = abs_path
    cur = w.data["temp_presets"][slot] if 0 <= slot < len(w.data["temp_presets"]) else ""
    path.write_text(cur, encoding="utf-8")
    key = w._sync_baseline_key(slot, abs_path)
    w._sync_last_applied[key] = w._sync_side_digest(cur)


def test_sync_label01_synced_top_level_keeps_link_after_typing(w, tmp_path):
    """SYNC-LABEL01: Synced top-level Silo keeps link icon after typing."""
    f = tmp_path / "synced_top.md"
    f.write_text("initial", encoding="utf-8")
    _bind_link(w, 2, f)
    w.refresh_temp_presets()
    w._switch_to_slot(2)
    assert button_for(w, 2).full_name.endswith(" 🔗")

    w.text_area.setPlainText("Updated Synced Top")
    w._update_active_silo_ui()
    btn = button_for(w, 2)
    assert btn is not None
    assert btn.full_name == "3: Updated Synced Top 🔗"


def test_sync_label02_synced_child_keeps_link_after_typing(w, tmp_path):
    """SYNC-LABEL02: Synced Child Silo keeps link icon after typing."""
    f = tmp_path / "synced_child.md"
    f.write_text("child init", encoding="utf-8")
    w.new_child_silo(0)
    child = w.active_temp_slot
    _bind_link(w, child, f)
    w.refresh_temp_presets()
    assert "🔗" in button_for(w, child).full_name

    w.text_area.setPlainText("Synced Child Title")
    w._update_active_silo_ui()
    assert button_for(w, child).full_name == "↳ 1.1: Synced Child Title 🔗"


def test_sync_label03_unsynced_silo_never_gains_false_link(w):
    """SYNC-LABEL03: Unsynced Silo must never display a link icon."""
    w._switch_to_slot(1)
    w.text_area.setPlainText("Plain Unsynced")
    w._update_active_silo_ui()
    assert "🔗" not in button_for(w, 1).full_name
    assert button_for(w, 1).full_name == "2: Plain Unsynced"


def test_sync_label04_pane_indicators_coexist_with_sync_link(w, tmp_path):
    """SYNC-LABEL04: Pane chips and sync link coexist in full and fast paths."""
    f = tmp_path / "pane_and_sync.md"
    f.write_text("duo synced", encoding="utf-8")
    w.new_child_silo(0)
    child = w.active_temp_slot
    _bind_link(w, child, f)
    w._workspace_assignments = {
        2: {
            "pane": 2,
            "category": w.get_current_category(),
            "is_archive": False,
            "slot": child,
            "silo_id": f"child-{child}",
        }
    }
    w.silo_workspace.enabled = True
    w.silo_workspace.mode = "duo_h"
    w._switch_to_slot(child)
    w.refresh_temp_presets()
    full_label = button_for(w, child).full_name

    w.text_area.setPlainText("Duo Synced Edit")
    w.cache_current_text()
    fast_label = button_for(w, child).full_name
    w.refresh_temp_presets()
    full_after = button_for(w, child).full_name

    assert "⧉1,2" in fast_label
    assert fast_label.endswith(" 🔗")
    assert fast_label == full_after
    assert "🔗" in full_label


def test_sync_label05_changing_sync_config_updates_row(w, tmp_path):
    """SYNC-LABEL05: Linking and unlinking updates row indicator accurately."""
    f = tmp_path / "toggle_sync.md"
    f.write_text("toggle", encoding="utf-8")
    w._switch_to_slot(2)
    w.text_area.setPlainText("Toggleable")
    w.cache_current_text()
    assert "🔗" not in button_for(w, 2).full_name

    _bind_link(w, 2, f)
    w._update_active_silo_ui()
    assert button_for(w, 2).full_name == "3: Toggleable 🔗"

    w._unlink_silo_file(2)
    assert "🔗" not in button_for(w, 2).full_name
    w.text_area.setPlainText("Toggleable After Unlink")
    w._update_active_silo_ui()
    assert button_for(w, 2).full_name == "3: Toggleable After Unlink"


def test_sync_label06_full_and_incremental_renderers_agree(w, tmp_path):
    """SYNC-LABEL06: Full and incremental renderers match on project_sync too."""
    sync_root = tmp_path / "proj_sync"
    sync_root.mkdir()
    note_path = sync_root / "note.md"
    note_path.write_text(w.data["temp_presets"][1], encoding="utf-8")
    cat = w.get_current_category() or ""
    w.data["project_sync"] = {"root": str(sync_root)}
    w.data["project_sync_all"] = {cat: w.data["project_sync"]}
    w.data["project_sync_map"] = {"1": "note.md"}
    w.data["project_sync_map_all"] = {cat: w.data["project_sync_map"]}
    key = w._sync_baseline_key(1, os.path.abspath(str(note_path)))
    w._sync_last_applied[key] = w._sync_side_digest(w.data["temp_presets"][1])

    w._switch_to_slot(1)
    w.text_area.setPlainText("Project Synced Body")
    w.cache_current_text()
    fast_label = button_for(w, 1).full_name
    w.refresh_temp_presets()
    full_label = button_for(w, 1).full_name
    assert fast_label == full_label == "2: Project Synced Body 🔗"


def test_sync_label07_no_duplicate_link_on_repeated_updates(w, tmp_path):
    """SYNC-LABEL07: Repeated incremental refreshes never duplicate link icon."""
    f = tmp_path / "repeat_sync.md"
    f.write_text("repeat", encoding="utf-8")
    _bind_link(w, 0, f)
    w.refresh_temp_presets()
    w._switch_to_slot(0)
    for step in ("One", "One Two", "One Two Three", "One Two Three Four"):
        w.text_area.setPlainText(step)
        w._update_active_silo_ui()
        lbl = button_for(w, 0).full_name
        assert lbl.count("🔗") == 1, f"duplicate/missing link in {lbl!r}"


def test_sync_label08_no_unrelated_persisted_setting_changes(w, tmp_path):
    """SYNC-LABEL08: Incremental update touches no unrelated settings."""
    f = tmp_path / "settings_guard.md"
    f.write_text("guard", encoding="utf-8")
    _bind_link(w, 0, f)
    w.refresh_temp_presets()
    w._switch_to_slot(0)
    snapshot = {
        "silo_links": dict(w.data["silo_links"]),
        "silo_children": dict(w.data["silo_children"]),
        "pinned_silos": list(w.data["pinned_silos"]),
        "silo_collapsed": list(w.data["silo_collapsed"]),
        "theme": w.data.get("theme"),
        "ui_scale": w.data.get("ui_scale"),
    }
    w.text_area.setPlainText("Guard Edit")
    w._update_active_silo_ui()
    assert w.data["silo_links"] == snapshot["silo_links"]
    assert w.data["silo_children"] == snapshot["silo_children"]
    assert w.data["pinned_silos"] == snapshot["pinned_silos"]
    assert w.data["silo_collapsed"] == snapshot["silo_collapsed"]
    assert w.data.get("theme") == snapshot["theme"]
    assert w.data.get("ui_scale") == snapshot["ui_scale"]


# =========================================================================
# P1-C: REAL DEBOUNCE TIMER VERIFICATION (NO MANUAL cache_current_text())
# =========================================================================


def test_p1c_real_debounce_updates_child_title_without_manual_cache(w):
    """P1-C: Real QTest typing fires real _cache_timer and updates child row."""
    w.new_child_silo(0)
    child = w.active_temp_slot
    child_id = w.state.silo_id_for(w.get_current_category(), False, child)
    parent_before = w.data["temp_presets"][0]
    sibling_before = w.data["temp_presets"][2]

    editor = w.text_area
    editor.setFocus()
    QTest.keyClicks(editor, "Debounce One")
    assert w._cache_timer.isActive(), "_on_text_changed must arm _cache_timer"
    assert w._cache_timer.interval() == 800

    # Wait for the real Qt debounce timer to fire (NO manual cache_current_text!)
    fired = _wait_until(
        lambda: (button_for(w, child) is not None
                 and "Debounce One" in button_for(w, child).full_name),
        timeout_ms=3000,
    )
    assert fired, f"real debounce did not update row: {getattr(button_for(w, child), 'full_name', None)!r}"
    assert button_for(w, child).full_name == "↳ 1.1: Debounce One"

    # Second consecutive typing burst
    QTest.keyClick(editor, Qt.Key.Key_Space)
    QTest.keyClicks(editor, "Two")
    assert w._cache_timer.isActive()
    fired2 = _wait_until(
        lambda: (button_for(w, child) is not None
                 and "Debounce One Two" in button_for(w, child).full_name),
        timeout_ms=3000,
    )
    assert fired2, f"second burst did not update row: {getattr(button_for(w, child), 'full_name', None)!r}"
    assert button_for(w, child).full_name == "↳ 1.1: Debounce One Two"
    assert w.data["temp_presets"][child] == "Debounce One Two"
    assert w.state.silo_id_for(w.get_current_category(), False, child) == child_id
    assert w.data["temp_presets"][0] == parent_before
    assert w.data["temp_presets"][2] == sibling_before


def test_p1c_switch_before_debounce_preserves_child_and_isolates_target(w):
    """P1-C: Switching away before debounce fires never leaks text to target."""
    w.new_child_silo(0)
    child = w.active_temp_slot
    cat = w.get_current_category()
    child_id = w.state.silo_id_for(cat, False, child)
    target_slot = 3
    target_id = w.state.silo_id_for(cat, False, target_slot)
    target_hash_before = sha256_text(w.data["temp_presets"][target_slot])

    w.text_area.setFocus()
    QTest.keyClicks(w.text_area, "Before Switch Text")
    assert w._cache_timer.isActive()

    # Switch BEFORE debounce expires
    w._switch_to_slot(target_slot)
    assert not w._cache_timer.isActive(), "_switch_to_slot must disarm stale debounce"

    # Let more than one debounce interval elapse while on target_slot
    QTest.qWait(950)
    _APP.processEvents()

    assert sha256_text(w.data["temp_presets"][target_slot]) == target_hash_before
    assert w.state.silo_id_for(cat, False, target_slot) == target_id
    assert w.data["temp_presets"][child] == "Before Switch Text"
    assert w.state.silo_id_for(cat, False, child) == child_id

    # Return to child and verify title + continued live debounce
    w._switch_to_slot(child)
    assert button_for(w, child).full_name == "↳ 1.1: Before Switch Text"


def test_p1c_debounce_off_page_collapse_hide_and_size_thresholds(w):
    """P1-C: Off-page, collapse/expand, hide/show, 20KB/50KB thresholds, autosave."""
    w.new_child_silo(0)
    child = w.active_temp_slot

    # 20KB and 50KB document boundaries choose expected real debounce intervals
    w.text_area.setPlainText("A" * 21000)
    assert w._cache_timer.interval() == 1500
    w.text_area.setPlainText("B" * 51000)
    assert w._cache_timer.interval() == 2500
    w.text_area.setPlainText("Short")
    assert w._cache_timer.interval() == 800
    w._cache_timer.stop()

    # Sidebar on another page while typing: ensure real page count > 1
    needed = max(25, w._visible_silos + 5)
    while len(w.data["temp_presets"]) < needed:
        w.data["temp_presets"].append(f"extra-{len(w.data['temp_presets'])}")
    w.silo_page = 1
    w.refresh_temp_presets()
    assert w.silo_page == 1
    assert button_for(w, child) is None
    w.text_area.setPlainText("OffPage Real Debounce")
    fired = _wait_until(
        lambda: w.data["temp_presets"][child] == "OffPage Real Debounce",
        timeout_ms=3000,
    )
    assert fired
    w.silo_page = 0
    w.refresh_temp_presets()
    assert button_for(w, child).full_name == "↳ 1.1: OffPage Real Debounce"

    # Parent collapsed then expanded
    w.toggle_silo_collapse(0)
    assert child not in display_slots(w)
    w.toggle_silo_collapse(0)
    assert child in display_slots(w)
    assert button_for(w, child).full_name == "↳ 1.1: OffPage Real Debounce"

    # Hide / show + autosave overlap
    w.hide()
    _APP.processEvents()
    w.show()
    _APP.processEvents()
    w.text_area.setPlainText("After Hide Show")
    w._auto_save_tick()
    fired2 = _wait_until(
        lambda: (button_for(w, child) is not None
                 and button_for(w, child).full_name == "↳ 1.1: After Hide Show"),
        timeout_ms=3000,
    )
    assert fired2


# =========================================================================
# P1-D: REAL CHILD-CREATION UI ROUTES (CONTEXT MENU + CTRL+ALT+CLICK NEW)
# =========================================================================


def test_p1d_route_a_real_context_menu_creates_child_and_debounces(w):
    """P1-D Route A: Real QContextMenuEvent -> QMenu -> trigger New Child Silo."""
    w.show()
    _APP.processEvents()
    parent_btn = button_for(w, 0)
    assert parent_btn is not None
    seen = {"found": False, "enabled": False, "visible": False, "triggered": False}

    def pick_child_action():
        popup = QApplication.activePopupWidget()
        if isinstance(popup, QMenu):
            for act in popup.actions():
                txt = act.text() or ""
                if "New Child Silo" in txt or ("↳" in txt and "Children" not in txt):
                    seen["found"] = True
                    seen["enabled"] = act.isEnabled()
                    seen["visible"] = act.isVisible()
                    rect = popup.actionGeometry(act)
                    seen["triggered"] = True
                    QTest.mouseClick(popup, Qt.MouseButton.LeftButton, pos=rect.center())
                    return
            popup.close()

    QTimer.singleShot(30, pick_child_action)
    center = parent_btn.rect().center()
    ev = QContextMenuEvent(
        QContextMenuEvent.Reason.Mouse,
        center,
        parent_btn.mapToGlobal(center),
    )
    QApplication.sendEvent(parent_btn, ev)
    _APP.processEvents()

    assert seen["found"], "context menu missing New Child Silo action"
    assert seen["visible"] and seen["enabled"] and seen["triggered"]
    child = w.active_temp_slot
    assert child in (w.data["silo_children"].get(0) or [])
    assert button_for(w, child) is not None

    # Real typing + real debounce after context-menu creation
    w.text_area.setFocus()
    QTest.keyClicks(w.text_area, "Via Real Menu")
    fired = _wait_until(
        lambda: (button_for(w, child) is not None
                 and button_for(w, child).full_name == "↳ 1.1: Via Real Menu"),
        timeout_ms=3000,
    )
    assert fired, f"label did not update after menu route: {getattr(button_for(w, child), 'full_name', None)!r}"


def test_p1d_route_b_real_ctrl_alt_click_new_creates_child_and_debounces(w):
    """P1-D Route B: Real QTest Ctrl+Alt+Click on btn_new creates child."""
    w.show()
    _APP.processEvents()
    w._switch_to_slot(1)
    w.save_data_to_db()
    parent_id = w.state.silo_id_for(w.get_current_category(), False, 1)
    assert parent_id
    assert w.btn_new.isVisible() and w.btn_new.isEnabled()

    mods = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
    QTest.mouseClick(w.btn_new, Qt.MouseButton.LeftButton, mods)
    _APP.processEvents()

    child = w.active_temp_slot
    assert child != 1
    assert child in (w.data["silo_children"].get(1) or [])
    w.save_data_to_db()
    assert w.state.silo_id_for(w.get_current_category(), False, 1) == parent_id
    child_id = w.state.silo_id_for(w.get_current_category(), False, child)
    assert child_id and child_id != parent_id

    # Real typing + real debounce
    w.text_area.setFocus()
    QTest.keyClicks(w.text_area, "Via CtrlAlt NEW")
    fired = _wait_until(
        lambda: (button_for(w, child) is not None
                 and button_for(w, child).full_name == "↳ 2.1: Via CtrlAlt NEW"),
        timeout_ms=3000,
    )
    assert fired, f"label did not update after Ctrl+Alt+NEW: {getattr(button_for(w, child), 'full_name', None)!r}"


# =========================================================================
# P1-E: PHYSICAL WINDOW REOPEN & FRESH PROCESS RESTART
# =========================================================================


def test_p1e_physical_window_reopen_and_fresh_process_restart(tmp_path):
    """P1-E: Close window, construct second FastPrompter, then fresh process."""
    db = tmp_path / "p1e_reopen.db"

    # 1. First window: create parent + child, edit via real debounce, save, close
    w1, clean1 = _create_isolated_window(db)
    try:
        w1.show()
        _APP.processEvents()
        w1.data["temp_presets"][:] = ["Parent Body", "Second Top", "Third Top"]
        w1.data["silo_children"].clear()
        w1._hierarchy_cache = None
        w1._hierarchy_cache_key = None
        w1.refresh_temp_presets()
        w1._switch_to_slot(0, initial=True)
        w1.new_child_silo(0)
        child_slot = w1.active_temp_slot
        cat = w1.get_current_category()
        w1.save_data_to_db()
        child_id = w1.state.silo_id_for(cat, False, child_slot)
        assert child_id

        w1.text_area.setFocus()
        QTest.keyClicks(w1.text_area, "First Session Child")
        assert _wait_until(
            lambda: (button_for(w1, child_slot) is not None
                     and button_for(w1, child_slot).full_name == "↳ 1.1: First Session Child"),
            timeout_ms=3000,
        )
    finally:
        clean1(save=True)

    # 2. Brand-new FastPrompter window against the same SQLite DB
    w2, clean2 = _create_isolated_window(db)
    try:
        w2.show()
        _APP.processEvents()
        assert child_slot in (w2.data["silo_children"].get(0) or [])
        assert w2.state.silo_id_for(cat, False, child_slot) == child_id
        # Navigate to the child via UI button click
        btn = button_for(w2, child_slot)
        assert btn is not None
        assert btn.full_name == "↳ 1.1: First Session Child"
        QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
        _APP.processEvents()
        assert w2.active_temp_slot == child_slot
        assert w2.text_area.toPlainText() == "First Session Child"

        # Continue typing in the reopened window and verify real debounce works
        w2.text_area.setFocus()
        w2.text_area.setPlainText("Reopened Session Child")
        assert _wait_until(
            lambda: (button_for(w2, child_slot) is not None
                     and button_for(w2, child_slot).full_name == "↳ 1.1: Reopened Session Child"),
            timeout_ms=3000,
        )
    finally:
        clean2(save=True)

    # 3. Fresh Python subprocess reading & editing via a third FastPrompter process
    probe = f"""
import json, os, sys
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from PyQt6.QtWidgets import QApplication
from PyQt6.QtTest import QTest
app = QApplication([])
import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter
state_mod.get_db_path = lambda profile_id=1: {str(db)!r}
backup_mod.run_portable_backup = lambda data, profile_id=1, **kw: None
for n in ("setup_single_instance_server", "register_all_hotkeys", "unregister_all_hotkeys"):
    setattr(FastPrompter, n, lambda self, *a, **k: None)
w = FastPrompter()
for _ in range(6):
    app.processEvents()
w._initializing_ui = False
w._switch_to_slot({child_slot})
app.processEvents()
btn = next((b for b in w.silo_buttons if getattr(b, "global_idx", -1) == {child_slot} and not b.isHidden()), None)
out = {{
    "text": w.text_area.toPlainText(),
    "label": btn.full_name if btn else None,
    "silo_id": w.state.silo_id_for(w.get_current_category(), False, {child_slot}),
    "children": w.data.get("silo_children"),
}}
w.text_area.setPlainText("Third Process Live")
import time
deadline = time.monotonic() + 3.0
while time.monotonic() < deadline:
    app.processEvents()
    b2 = next((b for b in w.silo_buttons if getattr(b, "global_idx", -1) == {child_slot} and not b.isHidden()), None)
    if b2 and b2.full_name == "↳ 1.1: Third Process Live":
        out["live_after_restart"] = b2.full_name
        break
    QTest.qWait(20)
w.save_data_to_db()
for tname in ("auto_save_timer", "topmost_timer", "_cache_timer", "_typo_timer", "_sync_push_timer", "_code_run_debounce", "_silo_resize_debounce_timer"):
    t = getattr(w, tname, None)
    if t is not None:
        t.stop()
ws = getattr(w, "silo_workspace", None)
if ws is not None:
    ws.shutdown()
w._in_physical_teardown = True
try:
    w._push_shutdown()
except Exception:
    pass
if getattr(w, "limit_service", None):
    w.limit_service.shutdown()
if getattr(w, "state", None) and getattr(w.state, "conn", None):
    w.state.conn.close()
    w.state.conn = None
w.close()
app.processEvents()
from PyQt6.QtCore import QEvent
w.deleteLater()
QApplication.sendPostedEvents(w, QEvent.Type.DeferredDelete)
app.processEvents()
del w
print(json.dumps(out), flush=True)
"""
    env = dict(os.environ)
    env["PYTHONPATH"] = os.path.abspath("src")
    res = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        timeout=30,
        env=env,
    )
    assert res.returncode == 0, f"subprocess failed: {res.stderr}\n{res.stdout}"
    data = json.loads(res.stdout.strip().splitlines()[-1])
    assert data["text"] == "Reopened Session Child"
    assert data["label"] == "↳ 1.1: Reopened Session Child"
    assert data["silo_id"] == child_id
    assert data.get("live_after_restart") == "↳ 1.1: Third Process Live"

    # 4. Independent SQLite persistence oracle
    conn = sqlite3.connect(str(db))
    try:
        row = conn.execute(
            "SELECT content FROM temp_presets_v2 WHERE category=? AND slot=?",
            (cat, child_slot),
        ).fetchone()
        assert row is not None and row[0] == "Third Process Live"
        id_row = conn.execute(
            "SELECT silo_id FROM silo_identity_v1 WHERE category=? AND is_archive=0 AND slot=?",
            (cat, child_slot),
        ).fetchone()
        assert id_row is not None and id_row[0] == child_id
    finally:
        conn.close()


# =========================================================================
# P1-G: T-1487 DATA SAFETY WITH CHILD SILO INSERTIONS + SECONDARY PANES
# =========================================================================


def test_p1g_child_insertion_before_assigned_secondary_pane_fails_closed(w):
    """P1-G: Inserting a child before a pane-2 slot never corrupts wrong slot."""
    cat = w.get_current_category()
    w.silo_workspace.set_enabled(True)
    w.silo_workspace.set_mode("duo_h")
    w.save_data_to_db()

    # Open slot 3 ("delta") in Pane 2
    assert w._workspace_open_slot(2, 3, False, category=cat)
    silo3_id = w.state.silo_id_for(cat, False, 3)
    silo2_text_before = w.data["temp_presets"][2]

    # Insert a child under slot 0 -> inserts at slot 1, shifting old slot 3 to 4!
    w.new_child_silo(0)
    assert w.state.silo_id_for(cat, False, 4) == silo3_id
    assert w.data["temp_presets"][4] == "delta"

    # Now edit Pane 2 (which still held pre-shift slot=3, silo_id=silo3_id) and flush
    pane2 = w.silo_workspace.pane(2)
    assert pane2 is not None
    pane2.editor.setPlainText("pane2 stale edit after shift")
    w._workspace_flush_pane(2)

    # CRITICAL INVARIANT: slot 3 (now "charlie", old slot 2) MUST NOT be overwritten!
    assert w.data["temp_presets"][3] == silo2_text_before, (
        "cross-silo corruption: shifted slot 3 overwritten by pane 2!"
    )
    # Old slot 4 ("delta") stays intact with its stable ID
    assert w.state.silo_id_for(cat, False, 4) == silo3_id


def test_p1g_shared_silo_two_views_and_child_in_secondary_pane_and_ime(w):
    """P1-G: Child in secondary pane, shared views, and IME conflict preservation."""
    cat = w.get_current_category()
    w.silo_workspace.set_enabled(True)
    w.silo_workspace.set_mode("duo_h")
    w.new_child_silo(0)
    child = w.active_temp_slot
    w.text_area.setPlainText("Shared Child Base")
    w.cache_current_text()
    w.save_data_to_db()

    # Open the same Child Silo in Pane 2 as well
    assert w._workspace_open_slot(2, child, False, category=cat)
    pane2 = w.silo_workspace.pane(2)
    assert pane2 is not None
    assert pane2.text() == "Shared Child Base"

    # Begin IME preedit in Pane 2 while Pane 1 accepts a newer edit
    preedit = QInputMethodEvent("kanji", [])
    QApplication.sendEvent(pane2.editor, preedit)
    _APP.processEvents()

    w.text_area.setPlainText("Pane 1 Accepted Newer")
    _APP.processEvents()
    w.commit_current_text()
    assert w.data["temp_presets"][child] == "Pane 1 Accepted Newer"

    # Commit IME in Pane 2 -> must NOT silently overwrite Pane 1's accepted text
    commit = QInputMethodEvent()
    commit.setCommitString("IME_COMMIT")
    QApplication.sendEvent(pane2.editor, commit)
    _APP.processEvents()
    w._workspace_flush_pane(2)
    assert w.data["temp_presets"][child] == "Pane 1 Accepted Newer"

    # Close Pane 2 safely without losing Pane 1's accepted text
    w._workspace_close_pane(2)
    assert w.data["temp_presets"][child] == "Pane 1 Accepted Newer"
