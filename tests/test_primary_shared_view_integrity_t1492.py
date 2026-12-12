"""T-1492 -- primary shared-Silo synchronization and persistence oracles.

Every route that can publish pane-1 text must enforce the same accepted
revision boundary, and a genuine pane-1 edit must reach the other live views
without waiting for the cache debounce.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    import fastprompter.core.state as state_mod
    import fastprompter.utils.portable_backup as backup_mod
    from fastprompter.main import FastPrompter

    tmp = tmp_path_factory.mktemp("primary_view_integrity")
    old_db, old_backup = state_mod.get_db_path, backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(tmp / f"pvi_{profile_id}.db")
    backup_mod.run_portable_backup = lambda *a, **k: None
    originals = {name: getattr(FastPrompter, name) for name in (
        "setup_single_instance_server", "register_all_hotkeys",
        "unregister_all_hotkeys")}
    for name in originals:
        setattr(FastPrompter, name, lambda self, *a, **k: None)
    w = FastPrompter()
    for _ in range(6):
        _APP.processEvents()
    w._initializing_ui = False
    w._suspend_temp_sync = False
    w._workspace_restore_from_settings()
    _APP.processEvents()
    try:
        yield w
    finally:
        for name in ("auto_save_timer", "topmost_timer", "_cache_timer"):
            timer = getattr(w, name, None)
            if timer is not None:
                timer.stop()
        w.silo_workspace.shutdown()
        w._in_physical_teardown = True
        w._push_shutdown()
        if getattr(w, "state", None) is not None:
            w.state.conn = None
        w.close()
        from _qt_retire import retire
        retire(w)
        for name, value in originals.items():
            setattr(FastPrompter, name, value)
        state_mod.get_db_path, backup_mod.run_portable_backup = old_db, old_backup


def _cat(win):
    return next(n for n in win.data.get("categories", {})
                if n in (win.data.get("temp_presets_all") or {}))


def _open(win, slot, text, next_slot=None):
    cat = _cat(win)
    texts = win.data["temp_presets_all"].setdefault(cat, [])
    while len(texts) <= max(slot, next_slot or slot):
        texts.append("")
    if next_slot is not None:
        if texts[next_slot] != "NEXT_SILO":
            texts[next_slot] = "NEXT_SILO"
            if not win.state.silo_id_for(cat, False, next_slot):
                win.state.silo_identities[(cat, False, next_slot)] = f"t1492-{next_slot}"
    if not win.state.silo_id_for(cat, False, slot):
        win.state.silo_identities[(cat, False, slot)] = f"t1492-{slot}"
    if texts[slot] != text:
        texts[slot] = text
        win.commit_current_text()
        win._switch_to_slot(slot, initial=True)
        _APP.processEvents()
    win._workspace_set_mode("duo_h")
    assert win._workspace_open_slot(2, slot, is_archive=False, category=cat)
    _APP.processEvents()
    return cat, win.silo_workspace.pane(2)


def _accepted_rev(win, cat, slot):
    return win._workspace_view_revision((cat, False, slot))


def _make_primary_stale(win, cat, slot):
    """Model a view stranded at its old base when newer content was accepted."""
    primary = win.text_area.document()
    key = win._workspace_identity_key((cat, False, slot))
    win._workspace_silo_revisions[key] = 1
    win._workspace_accepted_content[key] = {
        "revision": 1, "text": "REMOTE_NEWER"}
    win.data["temp_presets_all"][cat][slot] = "REMOTE_NEWER"
    primary._fastprompter_view_revision = 0
    primary._fastprompter_view_identity = key
    primary._fastprompter_loaded_text_token = "STALE_PRIMARY"
    # T-1497: the content shown really is based on the older snapshot. A
    # newer keystroke on it is a genuine conflict, not automatically fresh.
    primary._fastprompter_base_text = "STALE_BASE"
    primary._fastprompter_flushed_rev = primary.revision()
    original_sync = win._workspace_sync_view_docs
    win._workspace_sync_view_docs = lambda *a, **k: None
    try:
        primary.setPlainText("STALE_PRIMARY")
    finally:
        win._workspace_sync_view_docs = original_sync
    _APP.processEvents()
    assert primary.toPlainText() == "STALE_PRIMARY"
    assert int(primary._fastprompter_view_revision or 0) == 0 \
        < _accepted_rev(win, cat, slot)
    return win.silo_workspace.pane(2)


def test_primary_edit_propagates_live_without_commit(win):
    cat, _p2 = _open(win, 500, "PRIMARY_BASE")
    try:
        win.text_area.setPlainText("PRIMARY_LIVE")
        _APP.processEvents()
        assert win.silo_workspace.pane(2).editor.toPlainText() == "PRIMARY_LIVE"
        win.commit_current_text()
        assert win.data["temp_presets_all"][cat][500] == "PRIMARY_LIVE"
        assert win.text_area.document()._fastprompter_view_revision \
            == win.silo_workspace.pane(2).editor.document()._fastprompter_view_revision
    finally:
        win._workspace_set_mode("single")


def test_primary_edit_after_remote_acceptance_is_not_stranded(win):
    cat, _p2 = _open(win, 501, "PRIMARY_REMOTE_BASE")
    try:
        _make_primary_stale(win, cat, 501)
        stale_base = int(win.text_area.document()._fastprompter_view_revision or 0)
        original_sync = win._workspace_sync_view_docs
        win._workspace_sync_view_docs = lambda *a, **k: None
        try:
            win.text_area.setPlainText("PRIMARY_USER_EDIT")
        finally:
            win._workspace_sync_view_docs = original_sync
        _APP.processEvents()
        win._workspace_sync_view_docs(1, win.text_area)
        p2 = win.silo_workspace.pane(2)
        # T-1497: a stale full snapshot must not become authoritative merely
        # because one key was typed. Both sides stay recoverable.
        assert p2.editor.toPlainText() == "PRIMARY_REMOTE_BASE"
        win.commit_current_text()
        assert win.data["temp_presets_all"][cat][501] == "REMOTE_NEWER"
        assert win.text_area.document()._fastprompter_view_revision == stale_base
    finally:
        win._workspace_set_mode("single")


def _assert_stale_recovery(win, slot):
    recovery = getattr(win, "_last_stale_flush_recovery", None)
    assert isinstance(recovery, dict)
    assert recovery.get("pane") == 1
    assert recovery.get("base_revision") == 0
    assert recovery.get("accepted_revision") >= 1


def test_cache_refuses_stale_primary_and_preserves_remote(win):
    cat, _p2 = _open(win, 502, "CACHE_BASE")
    try:
        _make_primary_stale(win, cat, 502)
        win.cache_current_text()
        assert win.data["temp_presets_all"][cat][502] == "REMOTE_NEWER"
        _assert_stale_recovery(win, 502)
    finally:
        win._workspace_set_mode("single")


def test_cache_accepts_legitimate_primary_edit_at_equal_revision(win):
    cat, _p2 = _open(win, 505, "CACHE_EQUAL_BASE")
    try:
        key = win._workspace_identity_key((cat, False, 505))
        win._workspace_silo_revisions[key] = 0
        win._workspace_accepted_content[key] = {
            "revision": 0, "text": "CACHE_EQUAL_BASE"}
        original_sync = win._workspace_sync_view_docs
        win._workspace_sync_view_docs = lambda *a, **k: None
        try:
            win.text_area.setPlainText("CACHE_EQUAL_NEW")
        finally:
            win._workspace_sync_view_docs = original_sync
        _APP.processEvents()
        assert int(getattr(win.text_area.document(),
                           "_fastprompter_view_revision", 0) or 0) == 0
        win.cache_current_text()
        assert win.data["temp_presets_all"][cat][505] == "CACHE_EQUAL_NEW"
    finally:
        win._workspace_set_mode("single")


def test_outgoing_switch_accepts_legitimate_primary_edit_at_equal_revision(win):
    cat, _p2 = _open(win, 506, "SWITCH_EQUAL_BASE", next_slot=507)
    original_snapshot = win._editor_text_snapshot
    try:
        key = win._workspace_identity_key((cat, False, 506))
        win._workspace_silo_revisions[key] = 0
        win._workspace_accepted_content[key] = {
            "revision": 0, "text": "SWITCH_EQUAL_BASE"}
        win._editor_text_snapshot = lambda: "SWITCH_EQUAL_NEW"
        win._switch_to_slot(507)
        _APP.processEvents()
        assert win.data["temp_presets_all"][cat][506] == "SWITCH_EQUAL_NEW"
    finally:
        win._editor_text_snapshot = original_snapshot
        win._workspace_set_mode("single")


def test_outgoing_switch_refuses_stale_primary_and_preserves_remote(win):
    cat, _p2 = _open(win, 503, "SWITCH_BASE", next_slot=504)
    original_snapshot = win._editor_text_snapshot
    try:
        _make_primary_stale(win, cat, 503)
        win._editor_text_snapshot = lambda: "STALE_SWITCH_PRIMARY"
        win._switch_to_slot(504)
        _APP.processEvents()
        assert win.data["temp_presets_all"][cat][503] == "REMOTE_NEWER"
        _assert_stale_recovery(win, 503)
    finally:
        win._editor_text_snapshot = original_snapshot
        win._workspace_set_mode("single")
