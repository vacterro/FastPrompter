"""T-1487 — IME composition / accepted-revision data-integrity oracles.

P0-A: an accepted source edit must advance the authoritative revision even
when every receiver is deferred by IME composition. P0-B: finishing a
stale composition must never silently destroy locally committed text.

These tests drive the REAL window controller methods on REAL workspace panes
and inspect the persisted Silo store plus recovery artifacts.
"""

from __future__ import annotations

import json
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtGui import QInputMethodEvent
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    import fastprompter.core.state as state_mod
    import fastprompter.utils.portable_backup as backup_mod
    from fastprompter.main import FastPrompter

    tmp = tmp_path_factory.mktemp("ime_revision_conflicts")
    old_db, old_backup = state_mod.get_db_path, backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(tmp / f"irc_{profile_id}.db")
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


def _seed(win, cat, slot, text, silo_id):
    texts = win.data["temp_presets_all"].setdefault(cat, [])
    while len(texts) <= slot:
        texts.append("")
    texts[slot] = text
    win.data["temp_presets"] = texts
    win.state.silo_identities[(cat, False, slot)] = silo_id


def _open(win, pane_no, cat, slot, text, silo_id):
    _seed(win, cat, slot, text, silo_id)
    win._switch_to_slot(slot, initial=True)
    _APP.processEvents()
    assert win._workspace_open_slot(pane_no, slot, is_archive=False, category=cat)
    _APP.processEvents()
    return win.silo_workspace.pane(pane_no)


def _rev(win, cat, slot):
    return win._workspace_view_revision((
        cat, False, win.state.silo_id_for(cat, False, slot)))


def _remote(win, cat, slot):
    win.text_area.setPlainText("REMOTE_ACCEPTED")
    _APP.processEvents()
    # Real user flow: the primary editor's own commit drives both persistence
    # and presentation sync. The composed receiver must still be deferred.
    win.commit_current_text()


def _commit_local(p2):
    cursor = p2.editor.textCursor()
    cursor.movePosition(cursor.MoveOperation.End)
    cursor.insertText("_IME_COMMITTED")
    p2.editor.setTextCursor(cursor)
    _APP.processEvents()


def _artifact_text(path):
    if not path or not os.path.isfile(path):
        return ""
    with open(path, encoding="utf-8") as fh:
        return json.dumps(json.load(fh), ensure_ascii=False)


def test_ime01_deferred_receiver_does_not_block_accepted_revision(win):
    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, cat, 400, "IME_BASE", "t1487-silo-400")
        doc2 = p2.editor.document()
        p2._composition_active = True
        _remote(win, cat, 400)
        assert _rev(win, cat, 400) == 1, (
            "accepted revision must advance with ALL receivers deferred")
        assert doc2.toPlainText() == "IME_BASE"
        pending = getattr(doc2, "_fastprompter_pending_remote", None)
        assert pending is not None
        assert pending["revision"] == 1
        assert pending["text"] == "REMOTE_ACCEPTED"
        assert pending["base_text"] == "IME_BASE"
    finally:
        p2._composition_active = False
        win._workspace_set_mode("single")


def test_ime02_stale_ime_flush_cannot_overwrite_accepted_remote(win):
    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, cat, 401, "IME_BASE", "t1487-silo-401")
        p2._composition_active = True
        _remote(win, cat, 401)
        _commit_local(p2)
        p2._composition_active = False
        win._workspace_ime_composition_ended(2, p2.editor)
        win._workspace_flush_pane(2)
        assert win.data["temp_presets_all"][cat][401] == "REMOTE_ACCEPTED"
    finally:
        p2._composition_active = False
        win._workspace_set_mode("single")


def test_ime03_local_composition_does_not_disappear_silently(win):
    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, cat, 402, "IME_BASE", "t1487-silo-402")
        p2._composition_active = True
        _remote(win, cat, 402)
        _commit_local(p2)
        p2._composition_active = False
        win._workspace_ime_composition_ended(2, p2.editor)
        assert "IME_BASE_IME_COMMITTED" in p2.editor.document().toPlainText()
        conflict = getattr(win, "_last_ime_conflict", None)
        assert conflict is not None
        assert conflict["local_text"] == "IME_BASE_IME_COMMITTED"
    finally:
        p2._composition_active = False
        win._workspace_set_mode("single")


def test_ime04_both_versions_recoverable_in_conflict_artifact(win):
    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, cat, 403, "IME_BASE", "t1487-silo-403")
        p2._composition_active = True
        _remote(win, cat, 403)
        _commit_local(p2)
        p2._composition_active = False
        win._workspace_ime_composition_ended(2, p2.editor)
        conflict = getattr(win, "_last_ime_conflict", None)
        assert conflict is not None
        body = _artifact_text(conflict.get("artifact"))
        assert "IME_BASE_IME_COMMITTED" in body, body
        assert "REMOTE_ACCEPTED" in body, body
        assert "WORKSPACE_IME_VIEW_CONFLICT" in body, body
    finally:
        p2._composition_active = False
        win._workspace_set_mode("single")


def test_ime05_save_all_order_is_irrelevant(win):
    cat = _cats(win)[0]
    for idx, order in enumerate(((1, 2), (2, 1))):
        slot = 410 + idx
        win._workspace_set_mode("duo_h")
        try:
            p2 = _open(win, 2, cat, slot, "IME_BASE", f"t1487-silo-{slot}")
            p2._composition_active = True
            _remote(win, cat, slot)
            _commit_local(p2)
            p2._composition_active = False
            win._workspace_ime_composition_ended(2, p2.editor)
            for pane_no in order:
                if pane_no == 1:
                    win.commit_current_text()
                else:
                    win._workspace_flush_pane(2)
            assert win.data["temp_presets_all"][cat][slot] == "REMOTE_ACCEPTED"
        finally:
            p2._composition_active = False
            win._workspace_set_mode("single")


def test_ime06_three_views_keep_consistent_revisions(win):
    cat = _cats(win)[0]
    win._workspace_set_mode("quadro")
    try:
        p2 = _open(win, 2, cat, 420, "TRI_BASE", "t1487-silo-420")
        p3 = _open(win, 3, cat, 420, "TRI_BASE", "t1487-silo-420")
        p4 = _open(win, 4, cat, 420, "TRI_BASE", "t1487-silo-420")
        _APP.processEvents()
        p2._composition_active = True
        _remote(win, cat, 420)
        assert p2.editor.document().toPlainText() == "TRI_BASE"
        assert p3.editor.document().toPlainText() == "REMOTE_ACCEPTED"
        assert p4.editor.document().toPlainText() == "REMOTE_ACCEPTED"
        rev = _rev(win, cat, 420)
        assert rev == 1
        assert p3.editor.document()._fastprompter_view_revision == rev
        assert p4.editor.document()._fastprompter_view_revision == rev
        assert win.text_area.document()._fastprompter_view_revision == rev
    finally:
        p2._composition_active = False
        win._workspace_set_mode("single")


def test_ime07_same_content_no_op_keeps_revision_and_undo(win):
    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        _open(win, 2, cat, 430, "NO_OP", "t1487-silo-430")
        _APP.processEvents()
        doc2 = win.silo_workspace.pane(2).editor.document()
        cursor = win.silo_workspace.pane(2).editor.textCursor()
        cursor.insertText("X")
        win.silo_workspace.pane(2).editor.setTextCursor(cursor)
        _APP.processEvents()
        win.silo_workspace.pane(2).editor.undo()
        _APP.processEvents()
        undo_before = doc2.availableUndoSteps()
        rev_before = _rev(win, cat, 430)
        win.text_area.setPlainText("NO_OP")
        _APP.processEvents()
        win._workspace_sync_view_docs(1, win.text_area)
        assert _rev(win, cat, 430) == rev_before
        assert doc2.availableUndoSteps() == undo_before
    finally:
        win._workspace_set_mode("single")


def test_ime08_delayed_callback_cannot_touch_reassigned_view(win):
    """A stale IME callback must not reconcile into a different Silo."""
    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, cat, 450, "OLD_SILO", "t1487-silo-450")
        old_doc = p2.editor.document()
        p2._composition_active = True
        _remote(win, cat, 450)
        pending = dict(old_doc._fastprompter_pending_remote)
        old_doc._fastprompter_generation = 99
        pending["generation"] = 98
        old_doc._fastprompter_pending_remote = pending

        _open(win, 2, cat, 451, "NEW_SILO", "t1487-silo-451")
        new_doc = p2.editor.document()
        p2._composition_active = False
        win._workspace_ime_composition_ended(2, p2.editor)
        assert new_doc.toPlainText() == "NEW_SILO"
        assert getattr(new_doc, "_fastprompter_pending_remote", None) is None
    finally:
        p2._composition_active = False
        win._workspace_set_mode("single")


def test_ime09_profile_switch_cannot_apply_deferred_remote(win):
    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, cat, 440, "PROFILE_BASE", "t1487-silo-440")
        doc2 = p2.editor.document()
        p2._composition_active = True
        _remote(win, cat, 440)
        identity = doc2._fastprompter_pending_remote["identity"]
        original_profile = getattr(win.state, "profile_id", 1)
        win.state.profile_id = int(original_profile) + 100
        try:
            p2._composition_active = False
            win._workspace_ime_composition_ended(2, p2.editor)
            assert doc2.toPlainText() == "PROFILE_BASE"
        finally:
            win.state.profile_id = original_profile
        assert doc2._fastprompter_pending_remote["identity"] == identity
    finally:
        p2._composition_active = False
        win._workspace_set_mode("single")

def test_ime10_resolved_conflict_can_be_saved(win):
    """An ordinary post-conflict edit cannot self-authorize; only the
    explicit, evidenced resolution transaction can persist a chosen value."""
    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, cat, 455, "RESOLVE_BASE", "t1487-silo-455")
        p2._composition_active = True
        _remote(win, cat, 455)
        _commit_local(p2)
        p2._composition_active = False
        win._workspace_ime_composition_ended(2, p2.editor)
        doc2 = p2.editor.document()
        assert isinstance(getattr(doc2, "_fastprompter_ime_conflict", None), dict)

        # T-1498 P0-B: a fresh edit plus flush still leaves the lock intact.
        p2.editor.setPlainText("USER_MERGED")
        _APP.processEvents()
        win._workspace_flush_pane(2)
        assert win.data["temp_presets_all"][cat][455] == "REMOTE_ACCEPTED"
        assert isinstance(doc2._fastprompter_ime_conflict, dict)

        assert win._workspace_resolve_ime_conflict(
            2, "local", "USER_MERGED") is True
        win.save_data_to_db(force=True)
        assert win.data["temp_presets_all"][cat][455] == "USER_MERGED"
        assert getattr(doc2, "_fastprompter_ime_conflict", None) is None
    finally:
        p2._composition_active = False
        win._workspace_set_mode("single")


def test_ime11_native_qinputmethod_events_drive_lifecycle(win):
    """Real preedit must not end composition; a commit must reconcile once."""
    from PyQt6.QtCore import QEvent

    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, cat, 460, "NATIVE_BASE", "t1487-silo-460")
        doc2 = p2.editor.document()
        preedit = QInputMethodEvent("Правка", [])
        assert preedit.type() == QEvent.Type.InputMethod
        assert p2.eventFilter(p2.editor, preedit) is False
        _APP.processEvents()
        assert p2._composition_active is True
        assert p2._composition_pending_commit is False

        p2._composition_active = True
        _remote(win, cat, 460)
        cursor = p2.editor.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertText(" committed")
        p2.editor.setTextCursor(cursor)
        commit = QInputMethodEvent("", [])
        commit.setCommitString(" committed")
        assert commit.commitString() == " committed"
        assert p2.eventFilter(p2.editor, commit) is False
        _APP.processEvents()
        assert p2._composition_active is False
        assert getattr(win, "_last_ime_conflict", None) is not None
        assert " committed" in doc2.toPlainText()
    finally:
        p2._composition_active = False
        p2._composition_pending_commit = False
        if p2._composition_timer is not None:
            p2._composition_timer.stop()
        win._workspace_set_mode("single")


def test_ime12_cancel_and_focus_out_end_composition(win):
    """Cancel and focus loss must settle, not strand, a deferred composition."""
    from PyQt6.QtCore import QEvent
    from PyQt6.QtGui import QFocusEvent

    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, cat, 462, "CANCEL_BASE", "t1487-silo-462")
        p2._composition_active = True
        _remote(win, cat, 462)
        cancel = QInputMethodEvent("", [])
        assert p2.eventFilter(p2.editor, cancel) is False
        _APP.processEvents()
        assert p2._composition_active is False
        # No local change: remote text reconciles into the view.
        assert p2.editor.document().toPlainText() == "REMOTE_ACCEPTED"

        p2._composition_active = True
        _remote(win, cat, 462)
        focus_out = QFocusEvent(QEvent.Type.FocusOut)
        assert p2.eventFilter(p2.editor, focus_out) is False
        _APP.processEvents()
        assert p2._composition_active is False
    finally:
        p2._composition_active = False
        p2._composition_pending_commit = False
        if p2._composition_timer is not None:
            p2._composition_timer.stop()
        win._workspace_set_mode("single")


def test_ime13_conflict_artifact_dedup_includes_identity(win):
    """Two identical-text conflicts in different slots keep distinct artifacts."""
    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    artifacts = []
    try:
        for slot in (463, 464):
            p2 = _open(win, 2, cat, slot, "DE_DUP", f"t1487-silo-{slot}")
            p2._composition_active = True
            _remote(win, cat, slot)
            p2.editor.setPlainText("LOCAL_SAME")
            _APP.processEvents()
            p2._composition_active = False
            win._workspace_ime_composition_ended(2, p2.editor)
            conflict = getattr(win, "_last_ime_conflict", None)
            assert conflict is not None
            artifacts.append(conflict["artifact"])
        assert artifacts[0] != artifacts[1]
        assert os.path.isfile(artifacts[0]) and os.path.isfile(artifacts[1])
    finally:
        p2._composition_active = False
        win._workspace_set_mode("single")


def test_ime14_large_unicode_composition_is_preserved(win):
    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        local = "Привет 漢字 e\u0301\nдругая строка"
        p2 = _open(win, 2, cat, 461, "UNI_BASE", "t1487-silo-461")
        p2._composition_active = True
        _remote(win, cat, 461)
        p2.editor.setPlainText(local)
        _APP.processEvents()
        p2._composition_active = False
        win._workspace_ime_composition_ended(2, p2.editor)
        conflict = getattr(win, "_last_ime_conflict", None)
        assert conflict is not None
        assert local in p2.editor.document().toPlainText()
        body = _artifact_text(conflict["artifact"])
        assert "Привет 漢字 e" in body, body
        assert "другая строка" in body, body
    finally:
        p2._composition_active = False
        win._workspace_set_mode("single")



