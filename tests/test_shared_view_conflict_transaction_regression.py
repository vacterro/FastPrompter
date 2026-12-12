"""T-1498 -- post-T-1497 atomic acceptance and conflict-lock oracles.

P0-A: an UNCHANGED stale view has no local edit to contribute, so neither a
direct sync nor an unedited flush may promote its old text into accepted state.
P0-B: one extra keystroke after an IME conflict is not an explicit resolution;
every rejected flush must leave accepted text, accepted revision, conflict
lock and SQLite untouched.

Real FastPrompter panes and QTextDocuments drive the production methods.
"""

from __future__ import annotations

import json
import os
import sqlite3

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QSignalBlocker
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    import fastprompter.core.state as state_mod
    import fastprompter.utils.portable_backup as backup_mod
    from fastprompter.main import FastPrompter

    tmp = tmp_path_factory.mktemp("conflict_transaction")
    old_db, old_backup = state_mod.get_db_path, backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(tmp / f"ct_{profile_id}.db")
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
    win._workspace_accepted_state((cat, False, slot))
    win._switch_to_slot(slot, initial=True)
    _APP.processEvents()
    win._workspace_set_mode("duo_h")
    assert win._workspace_open_slot(2, slot, is_archive=False, category=cat)
    _APP.processEvents()
    return cat, win.silo_workspace.pane(2), key


def _close(win):
    win._workspace_set_mode("single")
    _APP.processEvents()


def _db_text(win, cat, slot):
    with sqlite3.connect(str(win.state.db_path)) as conn:
        row = conn.execute(
            "SELECT content FROM temp_presets_v2 WHERE category=? AND slot=?",
            (cat, slot)).fetchone()
    return None if row is None else row[0]


def _set_doc_text(editor, text):
    doc = editor.document()
    blocker = QSignalBlocker(doc)
    try:
        editor.setPlainText(text)
    finally:
        del blocker
    _APP.processEvents()


def _stale(win, cat, slot, stale_text, remote_text, key, pane):
    """One stale, UNCHANGED view plus a newer authoritative accepted version."""
    win._workspace_silo_revisions[key] = 5
    states = getattr(win, "_workspace_accepted_content", None)
    if states is None:
        states = win._workspace_accepted_content = {}
    states[key] = {"revision": 5, "text": remote_text}
    win.data["temp_presets_all"][cat][slot] = remote_text
    win.mark_dirty("temp")
    other = win.text_area if pane == 2 else win.silo_workspace.pane(2).editor
    _set_doc_text(other, remote_text)
    editor = win.text_area if pane == 1 else win.silo_workspace.pane(2).editor
    doc = editor.document()
    doc._fastprompter_view_revision = 4
    doc._fastprompter_view_identity = key
    doc._fastprompter_base_text = stale_text
    _set_doc_text(editor, stale_text)
    doc._fastprompter_flushed_rev = doc.revision()
    return editor, doc


def _accepted(win, key):
    state = win._workspace_accepted_content[key]
    return state["revision"], state["text"]


def _conflict(win, cat, slot, key, pane, local_text, remote_text):
    """Publish a real IME conflict and append one later keystroke."""
    coords = (cat, False, slot)
    editor = win.text_area if pane == 1 else win.silo_workspace.pane(2).editor
    doc = editor.document()
    pending = {
        "identity": key,
        "base_text": "STALE_BASE",
        "revision": 5,
        "text": remote_text,
        "generation": getattr(doc, "_fastprompter_generation", 0),
        "profile_id": int(getattr(win.state, "profile_id", 1) or 1),
        "pane": int(pane),
    }
    win._workspace_publish_ime_conflict(
        pane, doc, pending, local_text, coords)
    doc._fastprompter_view_revision = 4
    _set_doc_text(editor, local_text + "+KEY")
    return editor, doc


class TestUnchangedStaleView:

    def test_rollback01_direct_sync_cannot_advance_accepted_revision(self, win):
        cat, p2, key = _open(win, 80, "STALE_BASE", "t1498-r1")
        try:
            editor, _doc = _stale(
                win, cat, 80, "STALE_BASE", "REMOTE_NEWER", key, 2)
            win._workspace_sync_view_docs(2, editor)
            assert _accepted(win, key) == (5, "REMOTE_NEWER")
        finally:
            _close(win)

    def test_rollback02_unedited_flush_cannot_roll_back_authoritative_text(
            self, win):
        cat, p2, key = _open(win, 81, "STALE_BASE", "t1498-r2")
        try:
            _stale(win, cat, 81, "STALE_BASE", "REMOTE_NEWER", key, 2)
            win._workspace_flush_pane(2)
            assert _accepted(win, key) == (5, "REMOTE_NEWER")
            assert win.data["temp_presets_all"][cat][81] == "REMOTE_NEWER"
        finally:
            _close(win)

    def test_rollback03_stale_view_receives_newer_version(self, win):
        cat, p2, key = _open(win, 82, "STALE_BASE", "t1498-r3")
        try:
            _editor, doc = _stale(
                win, cat, 82, "STALE_BASE", "REMOTE_NEWER", key, 2)
            # Presentation sync never rewrites a stale view; a no-op flush is
            # the only safe delivery point (no local edit can be lost there).
            win._workspace_flush_pane(2)
            assert doc.toPlainText() == "REMOTE_NEWER"
            assert doc._fastprompter_view_revision == 5
            assert win.data["temp_presets_all"][cat][82] == "REMOTE_NEWER"
        finally:
            _close(win)

    def test_rollback06_repeated_no_op_sync_keeps_revision(self, win):
        cat, p2, key = _open(win, 83, "SAME", "t1498-r6")
        try:
            _stale(win, cat, 83, "SAME", "SAME", key, 2)
            before = _accepted(win, key)
            for _ in range(5):
                win._workspace_sync_view_docs(2, p2.editor)
            assert _accepted(win, key) == before
        finally:
            _close(win)

    def test_rollback07_no_op_save_keeps_undo_history(self, win):
        cat, p2, key = _open(win, 84, "UNDO_BASE", "t1498-r7")
        try:
            doc = p2.editor.document()
            cursor = p2.editor.textCursor()
            cursor.insertText("transient")
            p2.editor.setTextCursor(cursor)
            _APP.processEvents()
            p2.editor.undo()
            _APP.processEvents()
            steps = doc.availableUndoSteps()
            rev, text = _accepted(win, key)
            win.save_data_to_db(force=True)
            assert _accepted(win, key) == (rev, "UNDO_BASE")
            assert doc.availableUndoSteps() == steps
            assert text == "UNDO_BASE"
        finally:
            _close(win)

    def test_rollback10_fresh_edits_still_persist(self, win):
        cat, p2, key = _open(win, 85, "FRESH", "t1498-r10")
        try:
            rev, _ = _accepted(win, key)
            p2.editor.setFocus()
            cursor = p2.editor.textCursor()
            cursor.movePosition(cursor.MoveOperation.End)
            cursor.insertText("_edited")
            p2.editor.setTextCursor(cursor)
            _APP.processEvents()
            win._workspace_flush_pane(2)
            win.save_data_to_db(force=True)
            assert win.data["temp_presets_all"][cat][85] == "FRESH_edited"
            assert _db_text(win, cat, 85) == "FRESH_edited"
            assert _accepted(win, key)[0] > rev
            assert win.text_area.toPlainText() == "FRESH_edited"
        finally:
            _close(win)

    def test_rollback11_revision_and_sqlite_stay_consistent(self, win):
        cat, p2, key = _open(win, 86, "CONSISTENT", "t1498-r11")
        try:
            win.save_data_to_db(force=True)
            assert _db_text(win, cat, 86) == _accepted(win, key)[1]
        finally:
            _close(win)


class TestAtomicConflictLock:

    def _setup(self, win, slot):
        cat, p2, key = _open(win, slot, "STALE_BASE", f"t1498-c{slot}")
        win._workspace_silo_revisions[key] = 5
        states = getattr(win, "_workspace_accepted_content", None)
        if states is None:
            states = win._workspace_accepted_content = {}
        states[key] = {"revision": 5, "text": "REMOTE_NEWER"}
        win.data["temp_presets_all"][cat][slot] = "REMOTE_NEWER"
        win.save_data_to_db(force=True)
        editor, doc = _conflict(
            win, cat, slot, key, 2, "STALE_BASE+OLD_EDIT", "REMOTE_NEWER")
        return cat, p2, key, editor, doc

    def test_conflict01_one_keystroke_cannot_self_authorize(self, win):
        cat, p2, key, editor, doc = self._setup(win, 90)
        try:
            win._workspace_flush_pane(2)
            assert _accepted(win, key) == (5, "REMOTE_NEWER")
            assert isinstance(
                getattr(doc, "_fastprompter_ime_conflict", None), dict)
        finally:
            _close(win)

    def test_conflict02_and_04_rejected_flush_preserves_all_authority(self, win):
        cat, p2, key, editor, doc = self._setup(win, 91)
        try:
            win._workspace_flush_pane(2)
            assert _accepted(win, key) == (5, "REMOTE_NEWER")
            assert doc._fastprompter_view_revision == 4
            assert isinstance(doc._fastprompter_ime_conflict, dict)
            assert doc._fastprompter_ime_conflict["local_text"] == (
                "STALE_BASE+OLD_EDIT")
            assert getattr(doc, "_fastprompter_stale_rejected", None) is not None
        finally:
            _close(win)

    def test_conflict03_and_15_repeated_flush_cannot_bypass(self, win):
        cat, p2, key, editor, doc = self._setup(win, 92)
        try:
            for _ in range(4):
                win._workspace_flush_pane(2)
                win.save_data_to_db(force=True)
                assert _accepted(win, key) == (5, "REMOTE_NEWER")
                assert _db_text(win, cat, 92) == "REMOTE_NEWER"
                assert isinstance(doc._fastprompter_ime_conflict, dict)
        finally:
            _close(win)

    def test_conflict05_recoverable_local_text_is_published(self, win):
        cat, p2, key, editor, doc = self._setup(win, 93)
        try:
            win._workspace_flush_pane(2)
            rejected = getattr(doc, "_fastprompter_stale_rejected", None)
            assert rejected is not None
            assert rejected["text"] == "STALE_BASE+OLD_EDIT+KEY"
            assert rejected["artifact"]
            assert os.path.isfile(rejected["artifact"])
            registry = win.data["workspace_pending_conflicts"]
            assert any(r["local_text"] == "STALE_BASE+OLD_EDIT" for r in registry.values())
        finally:
            _close(win)

    def test_conflict14_registry_survives_restart(self, win):
        cat, p2, key, editor, doc = self._setup(win, 98)
        try:
            win.save_data_to_db(force=True)
            with sqlite3.connect(str(win.state.db_path)) as conn:
                row = conn.execute(
                    "SELECT value FROM settings WHERE key=?",
                    ("workspace_pending_conflicts",)).fetchone()
            assert row is not None
            import json
            stored = json.loads(row[0])
            assert any(r["local_text"] == "STALE_BASE+OLD_EDIT"
                       and r["remote_text"] == "REMOTE_NEWER"
                       for r in stored.values())
            win._workspace_restore_pending_conflicts()
            assert isinstance(doc._fastprompter_ime_conflict, dict)
            assert doc._fastprompter_ime_conflict["local_text"] == (
                "STALE_BASE+OLD_EDIT")
        finally:
            _close(win)

    def test_conflict16_malformed_registry_record_fails_closed(self, win):
        cat, p2, key, editor, doc = self._setup(win, 65)
        try:
            win.data["workspace_pending_conflicts"]["bad"] = {
                "schema_version": 1,
                "profile_id": int(getattr(win.state, "profile_id", 1) or 1),
                "coords": ["Code", False, "not-an-int"],
                "local_text": "bogus",
                "remote_text": "bogus",
            }
            win._workspace_restore_pending_conflicts()
            assert "bad" not in win.data["workspace_pending_conflicts"]
            assert isinstance(doc._fastprompter_ime_conflict, dict)
        finally:
            win.data["workspace_pending_conflicts"].pop("bad", None)
            win.data["workspace_pending_conflicts"].pop(
                win._workspace_pending_conflict_key(key, (cat, False, 65)), None)
            _close(win)

    def test_conflict15_resolution_clears_registry(self, win):
        cat, p2, key, editor, doc = self._setup(win, 99)
        try:
            assert win._workspace_resolve_ime_conflict(
                2, "remote") is True
            assert "t1498-c99" not in win.data["workspace_pending_conflicts"]
            win.save_data_to_db(force=True)
            with sqlite3.connect(str(win.state.db_path)) as conn:
                row = conn.execute(
                    "SELECT value FROM settings WHERE key=?",
                    ("workspace_pending_conflicts",)).fetchone()
            assert row is None or "t1498-c99" not in json.loads(row[0])
        finally:
            _close(win)

    def test_conflict06_explicit_remote_resolution_succeeds(self, win):
        cat, p2, key, editor, doc = self._setup(win, 94)
        try:
            assert win._workspace_resolve_ime_conflict(2, "remote") is True
            assert _accepted(win, key) == (5, "REMOTE_NEWER")
            assert getattr(doc, "_fastprompter_ime_conflict", None) is None
            assert doc.toPlainText() == "REMOTE_NEWER"
            win.save_data_to_db(force=True)
            assert _db_text(win, cat, 94) == "REMOTE_NEWER"
        finally:
            _close(win)

    def test_conflict07_explicit_local_resolution_succeeds(self, win):
        cat, p2, key, editor, doc = self._setup(win, 95)
        try:
            assert win._workspace_resolve_ime_conflict(
                2, "local", "USER_CHOSEN") is True
            assert _accepted(win, key)[1] == "USER_CHOSEN"
            assert _accepted(win, key)[0] > 5
            assert getattr(doc, "_fastprompter_ime_conflict", None) is None
            win.save_data_to_db(force=True)
            assert _db_text(win, cat, 95) == "USER_CHOSEN"
        finally:
            _close(win)

    def test_conflict10_save_all_cannot_consume_conflict(self, win):
        cat, p2, key, editor, doc = self._setup(win, 96)
        try:
            win._workspace_flush_all_panes()
            win.save_data_to_db(force=True)
            assert _accepted(win, key) == (5, "REMOTE_NEWER")
            assert _db_text(win, cat, 96) == "REMOTE_NEWER"
            assert isinstance(doc._fastprompter_ime_conflict, dict)
        finally:
            _close(win)

    def test_conflict12_identity_mismatch_rejects_resolution(self, win):
        cat, p2, key, editor, doc = self._setup(win, 97)
        try:
            doc._fastprompter_view_identity = (
                "other-profile", ("x", False, "some-other-silo"))
            assert win._workspace_resolve_ime_conflict(
                2, "local", "CROSS_SILO") is False
            assert _accepted(win, key) == (5, "REMOTE_NEWER")
            assert isinstance(doc._fastprompter_ime_conflict, dict)
        finally:
            _close(win)
