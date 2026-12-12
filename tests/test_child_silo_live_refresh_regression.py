"""Child Silo live refresh / hierarchy navigation regression (SAIHANDOFF 23.11.26).

The operator complaint: after creating a child, later edits stop showing in the
sidebar until the interface is reopened. Four independent defects are pinned
here, each observed against the real FastPrompter window and the real sidebar
refresh path:

* navigation uses the raw slot index instead of the hierarchy display order;
* a newly created child under a collapsed parent stays invisible;
* the debounced row update abandons an active row that is not currently pooled;
* the incremental update drops pane-association metadata present on full refresh.

All fixtures are synthetic and owned; no real profile or clipboard is used.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

import fastprompter.core.state as state_mod

_APP = QApplication.instance() or QApplication([])

NAMES = ["alpha", "bravo", "charlie", "delta", "echo",
         "foxtrot", "golf", "hotel", "india", "juliet"]
PAGE = 5


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("child_live_refresh")
    original_db = state_mod.get_db_path
    state_mod.get_db_path = lambda profile_id=1: str(tmp_path / f"t_{profile_id}.db")
    import fastprompter.utils.portable_backup as backup_mod
    original_backup = backup_mod.run_portable_backup
    backup_mod.run_portable_backup = lambda data, profile_id=1, **_kw: None

    from fastprompter.main import FastPrompter
    originals = {name: getattr(FastPrompter, name) for name in (
        "setup_single_instance_server", "register_all_hotkeys",
        "unregister_all_hotkeys")}
    FastPrompter.setup_single_instance_server = lambda self: None
    FastPrompter.register_all_hotkeys = lambda self: None
    FastPrompter.unregister_all_hotkeys = lambda self: None
    w = FastPrompter()
    w._visible_silos = PAGE
    try:
        yield w
    finally:
        for name in ("auto_save_timer", "topmost_timer", "_cache_timer",
                     "_typo_timer", "_sync_push_timer", "_code_run_debounce"):
            timer = getattr(w, name, None)
            if timer is not None:
                timer.stop()
        service = getattr(w, "limit_service", None)
        if service is not None:
            service.shutdown()
        if getattr(w, "state", None) is not None:
            w.state.conn = None
        w.close()
        for name, value in originals.items():
            setattr(FastPrompter, name, value)
        state_mod.get_db_path = original_db
        backup_mod.run_portable_backup = original_backup


@pytest.fixture
def w(win):
    win.cat_combo.setCurrentIndex(0)
    win.on_tab_changed(0)
    win._visible_silos = PAGE
    win.data["temp_presets"][:] = list(NAMES)
    win.data["silo_children"] = {}
    win.data["pinned_silos"][:] = []
    win.data["silo_collapsed"][:] = []
    win.data["silo_colors"] = {}
    win.data["silo_ticked"] = []
    win.data["silo_gaps"][:] = []
    win.data["silo_gaps_all"] = {win.get_current_category(): []}
    win.data["silo_last_edited"] = {}
    win.active_temp_slot = 0
    win.active_is_archive = False
    win._cmap_norm_id = None
    win._hierarchy_cache = None
    win._hierarchy_cache_key = None
    win.silo_page = 0
    win._hierarchy_cache = None
    win._hierarchy_cache_key = None
    win.refresh_temp_presets()
    # Rebinding the editor must also reset the accepted-revision cache: the
    # module-scoped window otherwise carries the previous test's stable Silo
    # revisions into a freshly seeded slot, and the authoritative write gate
    # correctly refuses those stale edits.
    getattr(win, "_workspace_silo_revisions", {}).clear()
    getattr(win, "_workspace_accepted_content", {}).clear()
    # Rebind the editor to the freshly seeded slot 0 so the owner stamp and
    # the QTextDocument agree with the synthetic preset data.
    win._switch_to_slot(0, initial=True)
    doc = win.text_area.document()
    cat = win.get_current_category()
    key = win._workspace_identity_key((cat, False, 0))
    doc._fastprompter_view_identity = key
    doc._fastprompter_view_revision = 0
    doc._fastprompter_base_text = win.data["temp_presets"][0]
    doc._fastprompter_flushed_rev = doc.revision()
    win._initializing_ui = False
    return win


def display_slots(win):
    return [btn.global_idx for btn in win.silo_buttons if not btn.isHidden()]


def button_for(win, slot):
    for btn in win.silo_buttons:
        if getattr(btn, "global_idx", -1) == slot and not btn.isHidden():
            return btn
    return None


# -- CH05 / F1: display-order pagination -----------------------------------

def test_display_position_and_page_use_hierarchy_order(w):
    """The canonical resolver must not confuse raw slot with visual row."""
    w.data["pinned_silos"][:] = [8]
    w.data["temp_presets"].insert(9, "child")
    w.data["silo_children"] = {8: [9]}
    w._cmap_norm_id = None
    w._hierarchy_cache = None
    w._hierarchy_cache_key = None
    w.refresh_temp_presets()
    cache_order = w._hierarchy_cache[0]
    assert cache_order[:2] == [8, 9]
    assert w._silo_display_position(8) == 0
    assert w._silo_display_position(9) == 1
    assert w._silo_display_position(0) == 2
    rows = max(1, w._visible_silos)
    assert w._silo_display_page(9) == 1 // rows


def test_navigating_pinned_parent_child_uses_display_page(w):
    """Pinned parent slot 8 + child slot 9: child is visually first page.

    Raw-index pagination computes 9 // 5 = 1 (wrong); display order puts the
    child at visual position 1, i.e. page 0.
    """
    parent = 8
    w.data["pinned_silos"][:] = [parent]
    # Parent owns a child at raw slot 9 after an insertion at the end.
    w.data["temp_presets"].insert(9, "child")
    w.data["silo_children"] = {parent: [9]}
    w._cmap_norm_id = None
    w._hierarchy_cache = None
    w._hierarchy_cache_key = None
    w.refresh_temp_presets()
    assert display_slots(w)[:2] == [8, 9]
    w._switch_to_slot(9)
    assert w.silo_page == 0, "child of pinned parent must be on display page 0"
    assert 9 in display_slots(w), "child row must be visible after navigating to it"


# -- CH07 / F4: reveal new child under collapsed parent --------------------

def test_new_child_under_collapsed_parent_is_revealed(w):
    w.data["silo_children"] = {0: [1]}
    w.data["silo_collapsed"][:] = [0]
    w._cmap_norm_id = None
    w._hierarchy_cache = None
    w._hierarchy_cache_key = None
    w.refresh_temp_presets()
    assert 1 not in display_slots(w)          # child hidden before creation
    w.new_child_silo(0)
    child = w.active_temp_slot
    assert child in display_slots(w), "new child must be visible after creation"
    assert w.data["silo_collapsed"] == [], "only the created parent's chain expands"


# -- CH02/CH03 / F2: live title updates ------------------------------------

def test_child_title_updates_after_each_settled_edit(w):
    w.new_child_silo(0)
    child = w.active_temp_slot
    for title in ("Alpha", "Alpha Beta", "Alpha Beta Gamma"):
        w.text_area.setPlainText(title)             # emits textChanged
        w.cache_current_text()                      # the settled debounce path
        btn = button_for(w, child)
        assert btn is not None
        assert title in btn.full_name, f"row label missing {title!r}"


def test_child_title_updates_from_real_key_events(w):
    """CH02 with actual QTest key delivery, not setPlainText."""
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest

    w.new_child_silo(0)
    child = w.active_temp_slot
    editor = w.text_area
    editor.setFocus()
    QTest.keyClicks(editor, "Typed")
    QTest.qWait(0)
    assert editor.toPlainText() == "Typed"
    w.cache_current_text()
    btn = button_for(w, child)
    assert btn is not None
    assert "Typed" in btn.full_name
    QTest.keyClick(editor, Qt.Key.Key_Space)
    QTest.keyClicks(editor, "Again")
    QTest.qWait(0)
    w.cache_current_text()
    assert "Typed Again" in button_for(w, child).full_name


def test_child_edit_never_changes_parent_text(w):
    w._initializing_ui = False
    w.text_area.setPlainText("parent body")
    w.cache_current_text()
    parent_text = w.data["temp_presets"][0]
    assert parent_text == "parent body"
    w.new_child_silo(0)
    child = w.active_temp_slot
    assert child != 0
    w.text_area.setPlainText("child body")
    w.cache_current_text()
    assert w.data["temp_presets"][0] == parent_text
    assert w.data["temp_presets"][child] == "child body"


def test_off_page_edit_still_persists_and_reappears(w):
    """F2: a hidden active row must not lose its accepted text.

    When the active child is temporarily outside the visible widget pool the
    fast updater returns; the debounced cache still owns the text, and the
    next full refresh must render the newest title.
    """
    w.new_child_silo(0)
    child = w.active_temp_slot
    btn = button_for(w, child)
    assert btn is not None
    btn.hide()                       # simulate an off-page pooled button
    w.text_area.setPlainText("Persisted Off Page")
    w.cache_current_text()
    assert w.data["temp_presets"][child] == "Persisted Off Page"
    w.refresh_temp_presets()
    assert "Persisted Off Page" in button_for(w, child).full_name


# -- CH11 / F3: incremental row state keeps pane metadata ------------------

def test_incremental_update_preserves_pane_indicator(w):
    w.new_child_silo(0)
    child = w.active_temp_slot
    w._workspace_assignments = {2: {
        "pane": 2, "category": w.get_current_category(), "is_archive": False,
        "slot": child, "silo_id": f"child-{child}",
    }}
    w.silo_workspace.enabled = True
    w.silo_workspace.mode = "duo"
    # Keep the legacy pane-1 marker off this row so the assertion isolates the
    # secondary-pane chip; pane 1 follows active_temp_slot by design.
    w.active_temp_slot = 0
    w.refresh_temp_presets()
    full = button_for(w, child)
    assert full is not None
    assert 2 in full.pane_association
    assert "⧉" in full.full_name and "2" in full.full_name

    w._switch_to_slot(child)
    w.text_area.setPlainText("renamed")
    w._update_active_silo_ui()
    fast = button_for(w, child)
    assert fast is not None
    assert 2 in fast.pane_association, "incremental path dropped pane chip"
    assert "renamed" in fast.full_name
