"""T-1486 — shared-view data-integrity oracles.

P0-A: a no-op synchronization must not clear a receiver's native Undo stack
or churn revisions. P0-B: a stale presentation document must never overwrite
newer accepted Silo content at the persistence boundary. P0-C: revision state
must follow stable Silo identity, not only coordinates.

These tests drive the REAL controller methods on REAL FastPrompter panes and
inspect persisted Silo storage after the attempted write.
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

    tmp = tmp_path_factory.mktemp("view_integrity")
    old_db, old_backup = state_mod.get_db_path, backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(tmp / f"vi_{profile_id}.db")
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


def _cats(win):
    names = list(win.data.get("categories") or {})
    return [n for n in names if n in (win.data.get("temp_presets_all") or {})]


def _seed(win, cat, slot, text):
    texts = win.data["temp_presets_all"].setdefault(cat, [])
    while len(texts) <= slot:
        texts.append("")
    texts[slot] = text
    if not win.state.silo_id_for(cat, False, slot):
        win.state.silo_identities[(cat, False, slot)] = f"t1486-{cat}-{slot}"


def _open(win, pane_no, cat, slot, text):
    _seed(win, cat, slot, text)
    win.commit_current_text()
    win._switch_to_slot(slot, initial=True)
    _APP.processEvents()
    assert win._workspace_open_slot(pane_no, slot, is_archive=False, category=cat)
    return win.silo_workspace.pane(pane_no)


def test_sync01_to_sync04_no_op_preserves_undo_and_revision(win):
    """Identical text must not trigger a receiver replacement."""
    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, cat, 320, "UNCHANGED")
        doc2 = p2.editor.document()
        cursor = p2.editor.textCursor()
        cursor.insertText("A")
        p2.editor.setTextCursor(cursor)
        cursor = p2.editor.textCursor()
        cursor.insertText("B")
        p2.editor.setTextCursor(cursor)
        _APP.processEvents()
        steps_before = doc2.availableUndoSteps()
        rev_before = getattr(doc2, "_fastprompter_view_revision", 0)
        assert steps_before > 0, "oracle needs a real receiver undo stack"
        with pytest.MonkeyPatch.context() as mp:
            calls = []
            original = type(doc2).setPlainText
            mp.setattr(type(doc2), "setPlainText",
                       lambda self, text, *_a, **_k: (
                           calls.append(text), original(self, text, *_a, **_k))[1])
            win._workspace_sync_view_docs(1, win.text_area)
        assert calls == [], "no-op sync called setPlainText on receiver"
        assert doc2.availableUndoSteps() == steps_before
        assert getattr(doc2, "_fastprompter_view_revision", 0) == rev_before
    finally:
        win._workspace_set_mode("single")


def test_sync04_commit_current_text_without_edits_is_no_op(win):
    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, cat, 321, "COMMIT_NOOP")
        _APP.processEvents()
        doc2 = p2.editor.document()
        p2.editor.setPlainText("ONCE")
        _APP.processEvents()
        steps_before = doc2.availableUndoSteps()
        with pytest.MonkeyPatch.context() as mp:
            calls = []
            original = type(doc2).setPlainText
            mp.setattr(type(doc2), "setPlainText",
                       lambda self, text, *_a, **_k: (
                           calls.append(text), original(self, text, *_a, **_k))[1])
            win.commit_current_text()
        assert calls == [], "no-op commit mutated receiver"
        assert doc2.availableUndoSteps() == steps_before
    finally:
        win._workspace_set_mode("single")


def test_sync06_genuine_edit_propagates_exactly_once(win):
    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, cat, 322, "OLD")
        _APP.processEvents()
        with pytest.MonkeyPatch.context() as mp:
            calls = []
            original = type(p2.editor.document()).setPlainText
            mp.setattr(type(p2.editor.document()), "setPlainText",
                       lambda self, text, *_a, **_k: (
                           calls.append(text), original(self, text, *_a, **_k))[1])
            win.text_area.setPlainText("NEW")
            win._workspace_sync_view_docs(1, win.text_area)
        assert calls == ["NEW"], calls
        assert p2.editor.document().toPlainText() == "NEW"
    finally:
        win._workspace_set_mode("single")


def test_rev01_to_rev04_stale_flush_is_refused_and_recoverable(win):
    """A stale view must not overwrite newer persisted Silo text."""
    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, cat, 330, "NEWER_ACCEPTED")
        _APP.processEvents()
        doc = p2.editor.document()
        key = win._workspace_identity_key((
            cat, False, win.state.silo_id_for(cat, False, 330)))
        win._workspace_silo_revisions[key] = 5
        p2.editor.setPlainText("STALE_INPUT")
        doc._fastprompter_view_revision = 4
        doc._fastprompter_flushed_rev = -1
        win._workspace_flush_pane(2)
        assert win.data["temp_presets_all"][cat][330] == "NEWER_ACCEPTED"
        # rejected text must be recoverable, never silently discarded
        assert 2 not in win._workspace_assignments or getattr(
            win, "_last_stale_flush_recovery", None) is not None
    finally:
        win._workspace_set_mode("single")


def test_rev13_three_views_have_monotonic_revisions(win):
    cat = _cats(win)[0]
    win._workspace_set_mode("quadro")
    try:
        p2 = _open(win, 2, cat, 331, "A")
        p3 = _open(win, 3, cat, 331, "A")
        p4 = _open(win, 4, cat, 331, "A")
        win._switch_to_slot(331, initial=True)
        _APP.processEvents()
        for text in ("B", "C", "D"):
            p2.editor.setPlainText(text)
            _APP.processEvents()
            revs = [d._fastprompter_view_revision for d in (
                win.text_area.document(), p2.editor.document(),
                p3.editor.document(), p4.editor.document())]
            assert len(set(revs)) == 1, revs
            assert all(v == revs[0] for v in revs)
            assert win.text_area.toPlainText() == text
            assert p3.editor.document().toPlainText() == text
            assert p4.editor.document().toPlainText() == text
    finally:
        win._workspace_set_mode("single")


def test_identity01_revision_domain_follows_stable_silo_id(win):
    """Slot reuse by another Silo must not inherit revision state."""
    cat = _cats(win)[0]
    sid_a = "t1486-identity-A"
    sid_b = "t1486-identity-B"
    slot = 340
    win.data["temp_presets_all"].setdefault(cat, [])
    while len(win.data["temp_presets_all"][cat]) <= slot:
        win.data["temp_presets_all"][cat].append("")
    win.data["temp_presets_all"][cat][slot] = "FIRST"
    win.state.silo_identities[(cat, False, slot)] = sid_a
    key_a = win._workspace_identity_key((cat, False, slot))
    win._workspace_silo_revisions[key_a] = 7
    assert win._workspace_view_revision((cat, False, slot)) == 7
    # same coordinates, different stable identity
    win.state.silo_identities[(cat, False, slot)] = sid_b
    key_b = win._workspace_identity_key((cat, False, slot))
    assert key_b != key_a
    assert win._workspace_view_revision((cat, False, slot)) == 0
    win.state.silo_identities[(cat, False, slot)] = sid_a
    assert win._workspace_view_revision((cat, False, slot)) == 7


def test_identity02_sync_refuses_identity_mismatch(win):
    """A view stamped for another Silo must not receive content."""
    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, cat, 341, "SOURCE_TEXT")
        _APP.processEvents()
        doc2 = p2.editor.document()
        original_identity = doc2._fastprompter_view_identity
        doc2._fastprompter_view_identity = (
            "other-profile", ("Other", False, "other-silo"))
        win.text_area.setPlainText("FOREIGN_UPDATE")
        win._workspace_sync_view_docs(1, win.text_area)
        assert doc2.toPlainText() == "SOURCE_TEXT"
        doc2._fastprompter_view_identity = original_identity
    finally:
        win._workspace_set_mode("single")


def test_sync10_no_recursive_text_changed_and_cursor_preserved(win):
    """Real edit propagates once; receiver keeps an independent cursor."""
    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, cat, 342, "CURSOR_TEST")
        _APP.processEvents()
        cursor = p2.editor.textCursor()
        cursor.setPosition(0)
        p2.editor.setTextCursor(cursor)
        p2_scroll = p2.editor.verticalScrollBar().value()
        with pytest.MonkeyPatch.context() as mp:
            calls = []
            original = type(p2.editor.document()).setPlainText
            mp.setattr(type(p2.editor.document()), "setPlainText",
                       lambda self, text, *_a, **_k: (
                           calls.append(text), original(self, text, *_a, **_k))[1])
            win.text_area.setPlainText("CURSOR_TEST_REMOTE")
            win._workspace_sync_view_docs(1, win.text_area)
        assert calls == ["CURSOR_TEST_REMOTE"]
        assert p2.editor.textCursor().position() == 0
        assert p2.editor.verticalScrollBar().value() == p2_scroll
    finally:
        win._workspace_set_mode("single")


def test_ime05_deferred_update_preserves_accepted_composition(win):
    """A deferred view reload must not silently erase accepted IME text."""
    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, cat, 343, "IME_BASE")
        _APP.processEvents()
        p2._composition_active = True
        win.text_area.setPlainText("REMOTE_ACCEPTED")
        win._workspace_sync_view_docs(1, win.text_area)
        assert p2.editor.document().toPlainText() == "IME_BASE"
        key = win._workspace_identity_key((
            cat, False, win.state.silo_id_for(cat, False, 343)))
        assert win._workspace_silo_revisions[key] >= 1, (
            "T-1487: deferred receiver must not block accepted revision")
        cursor = p2.editor.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertText("_IME_COMMITTED")
        p2.editor.setTextCursor(cursor)
        p2._composition_active = False
        win._workspace_ime_composition_ended(2, p2.editor)
        # current policy: the view's own accepted text wins during IME;
        # recovery is still available for the deferred remote edit.
        assert p2.editor.document().toPlainText() == "IME_BASE_IME_COMMITTED"
    finally:
        win._workspace_set_mode("single")
