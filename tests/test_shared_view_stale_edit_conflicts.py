"""T-1497 -- a keystroke in a stale full snapshot cannot become authority.

Fresh primary/secondary edits still synchronize; stale snapshots keep their
accepted newer content in SQLite. Real QTest keystrokes drive QTextDocument.
"""

from __future__ import annotations

import os
import sqlite3

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    import fastprompter.core.state as state_mod
    import fastprompter.utils.portable_backup as backup_mod
    from fastprompter.main import FastPrompter

    tmp = tmp_path_factory.mktemp("stale_view_acceptance")
    old_db, old_backup = state_mod.get_db_path, backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(tmp / f"sva_{profile_id}.db")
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
    # T-1577: FastPrompter.__init__ retries _workspace_restore_from_settings
    # every 200 ms while _initializing_ui is True. Under a warm full-suite
    # event loop the last retry fired MID-TEST and reopened the pane from
    # data, replacing the stale fixture text with the accepted REMOTE_NEWER.
    # Drain that retry now, while the window state is still clean: with
    # _initializing_ui False it executes once and stops rescheduling, so no
    # retry can land inside a test body.
    QTest.qWait(300)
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


def _open(win, slot, text, sid):
    cat = _cat(win)
    texts = win.data["temp_presets_all"].setdefault(cat, [])
    while len(texts) <= slot:
        texts.append("")
    texts[slot] = text
    win.data["temp_presets"] = texts
    win.state.silo_identities[(cat, False, slot)] = sid
    key = win._workspace_identity_key((cat, False, slot))
    getattr(win, "_workspace_silo_revisions", {}).pop(key, None)
    getattr(win, "_workspace_accepted_content", {}).pop(key, None)
    win._switch_to_slot(slot, initial=True)
    _APP.processEvents()
    win._workspace_set_mode("duo_h")
    assert win._workspace_open_slot(2, slot, is_archive=False, category=cat)
    _APP.processEvents()
    return cat, win.silo_workspace.pane(2)


def _db_text(win, cat, slot):
    with sqlite3.connect(str(win.state.db_path)) as conn:
        row = conn.execute(
            "SELECT content FROM temp_presets_v2 WHERE category=? AND slot=?",
            (cat, slot)).fetchone()
    return None if row is None else row[0]


def _make_stale(win, cat, slot, stale_text, remote_text, pane):
    key = win._workspace_identity_key((cat, False, slot))
    win._workspace_silo_revisions[key] = 1
    states = getattr(win, "_workspace_accepted_content", None)
    if states is None:
        states = win._workspace_accepted_content = {}
    states[key] = {"revision": 1, "text": remote_text}
    win.data["temp_presets_all"][cat][slot] = remote_text
    win.mark_dirty("temp")
    other = win.text_area if pane == 2 else win.silo_workspace.pane(2).editor
    if other.toPlainText() != remote_text:
        from PyQt6.QtCore import QSignalBlocker
        blocker = QSignalBlocker(other.document())
        try:
            other.setPlainText(remote_text)
        finally:
            del blocker
    editor = win.text_area if pane == 1 else win.silo_workspace.pane(2).editor
    doc = editor.document()
    doc._fastprompter_view_revision = 0
    doc._fastprompter_view_identity = key
    doc._fastprompter_base_text = stale_text
    original_sync = win._workspace_sync_view_docs
    win._workspace_sync_view_docs = lambda *a, **k: None
    try:
        editor.setPlainText(stale_text)
    finally:
        win._workspace_sync_view_docs = original_sync
    _APP.processEvents()


def _key(editor):
    editor.setFocus()
    cursor = editor.textCursor()
    cursor.movePosition(cursor.MoveOperation.End)
    editor.setTextCursor(cursor)
    _APP.processEvents()
    QTest.keyClick(editor, Qt.Key.Key_X)
    _APP.processEvents()


def test_stale_primary_keystroke_cannot_promote_full_snapshot(win):
    cat, pane2 = _open(win, 70, "STALE_BASE", "t1497-primary")
    try:
        _make_stale(win, cat, 70, "STALE_BASE", "REMOTE_NEWER", 1)
        _key(win.text_area)
        # The source view keeps its local keystroke; the receiver still holds
        # the newer accepted version. Neither is silently discarded.
        assert win.text_area.toPlainText() == "STALE_BASEx"
        assert pane2.editor.toPlainText() == "REMOTE_NEWER"
        win.cache_current_text()
        win.save_data_to_db()
        assert win.data["temp_presets_all"][cat][70] == "REMOTE_NEWER"
    finally:
        win._workspace_set_mode("single")


def test_stale_secondary_keystroke_cannot_promote_full_snapshot(win):
    cat, pane2 = _open(win, 71, "STALE_BASE", "t1497-secondary")
    try:
        _make_stale(win, cat, 71, "STALE_BASE", "REMOTE_NEWER", 2)
        _key(pane2.editor)
        assert pane2.editor.toPlainText() == "STALE_BASEx"
        assert win.text_area.toPlainText() == "REMOTE_NEWER"
        win._workspace_flush_pane(2)
        win.save_data_to_db()
        assert _db_text(win, cat, 71) == "REMOTE_NEWER"
    finally:
        win._workspace_set_mode("single")


def test_fresh_primary_edit_still_persists(win):
    cat, pane2 = _open(win, 72, "FRESH_BASE", "t1497-fresh")
    try:
        _key(win.text_area)
        assert pane2.editor.toPlainText() == "FRESH_BASEx"
        win.commit_current_text()
        win.save_data_to_db()
        assert _db_text(win, cat, 72) == "FRESH_BASEx"
    finally:
        win._workspace_set_mode("single")
