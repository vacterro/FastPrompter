"""T-1503 -- reviewed-confirmation integrity and multi-view reconciliation.

CR01..CR14: the user confirms the versions the dialog actually displayed.
A registry or accepted-content change during the modal loop invalidates that
confirmation and must leave BOTH versions recoverable.

VIEW01..VIEW12: an explicit resolution is delivered to every live view of the
same stable Silo, while an independently dirty or composing receiver keeps
its own text.

Every case drives the real public entry point (``open_conflict_review_dialog``)
inside a live QDialog event loop; state is mutated from a QTimer, exactly the
reentrancy a modal dialog permits.
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication, QMessageBox

_APP = QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    import fastprompter.core.state as state_mod
    import fastprompter.utils.portable_backup as backup_mod
    from fastprompter.main import FastPrompter

    tmp = tmp_path_factory.mktemp("conflict_race")
    old_db, old_backup = state_mod.get_db_path, backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(tmp / f"cr_{profile_id}.db")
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


def _silo(win, slot, sid, text):
    """Create a disposable silo with a stable identity and accepted state."""
    cat = _cat(win)
    texts = win.data["temp_presets_all"].setdefault(cat, [])
    while len(texts) <= slot:
        texts.append("")
    texts[slot] = text
    # The active category's list is the SAME object in production; a detached
    # copy here would let the store and the live list diverge.
    win.data["temp_presets"] = texts
    win.state.silo_identities[(cat, False, slot)] = sid
    coords = (cat, False, slot)
    key = win._workspace_identity_key(coords)
    getattr(win, "_workspace_silo_revisions", {}).pop(key, None)
    getattr(win, "_workspace_accepted_content", {}).pop(key, None)
    win._workspace_accepted_state(coords)
    return cat, coords


def _record(win, coords, tmp_path, local_text, remote_text,
            base_revision=None, artifact_text="{}"):
    identity = win._workspace_identity_key(coords)
    key = win._workspace_pending_conflict_key(identity, coords)
    artifact = tmp_path / f"artifact-{abs(hash(key))}.json"
    artifact.write_text(artifact_text, encoding="utf-8")
    record = {
        "schema_version": 1,
        "coords": [coords[0], bool(coords[1]), int(coords[2])],
        "identity": list(identity),
        "profile_id": int(getattr(win.state, "profile_id", 1) or 1),
        "base_text": "BASE",
        "local_text": local_text,
        "remote_text": remote_text,
        "base_revision": (int(base_revision) if base_revision is not None
                          else int(win._workspace_view_revision(coords))),
        "artifact": str(artifact),
        "digest": "d" * 64,
    }
    registry = win.data.get("workspace_pending_conflicts")
    if not isinstance(registry, dict):
        registry = win.data["workspace_pending_conflicts"] = {}
    registry[key] = record
    return key, str(artifact)


def _open_silo(win, slot):
    win._switch_to_slot(slot, initial=True)
    _APP.processEvents()


def _open_panes(win, slot, count):
    mode = "single" if count < 2 else ("duo_h" if count == 2 else "quadro")
    win._workspace_set_mode(mode)
    _APP.processEvents()
    cat = _cat(win)
    for pane_no in range(2, count + 1):
        assert win._workspace_open_slot(
            pane_no, slot, is_archive=False, category=cat)
    _APP.processEvents()


def _pane_doc(win, pane_no):
    if pane_no == 1:
        return win.text_area.document()
    return win.silo_workspace.pane(pane_no).editor.document()


def _set_doc(win, pane_no, text):
    from PyQt6.QtCore import QSignalBlocker
    doc = _pane_doc(win, pane_no)
    blocker = QSignalBlocker(doc)
    try:
        doc.setPlainText(text)
    finally:
        del blocker
    _APP.processEvents()


def _run_review(win, monkeypatch, choice, mutate=None):
    """Open the real dialog, mutate state inside its nested loop, click once."""
    from fastprompter.ui.conflict_review_dialog import ConflictReviewDialog

    monkeypatch.setattr(
        QMessageBox, "question",
        staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    seen = {"dialog": False}

    def interact():
        dialog = QApplication.activeModalWidget()
        if not isinstance(dialog, ConflictReviewDialog):
            dialog = next((w for w in QApplication.topLevelWidgets()
                           if isinstance(w, ConflictReviewDialog)
                           and w.isVisible()), None)
        seen["dialog"] = isinstance(dialog, ConflictReviewDialog)
        if mutate is not None:
            mutate()
        if not isinstance(dialog, ConflictReviewDialog):
            return
        if choice == "local":
            dialog._use_local()
        elif choice == "remote":
            dialog._keep_remote()
        else:
            dialog.reject()

    QTimer.singleShot(0, interact)
    result = win.open_conflict_review_dialog()
    assert seen["dialog"], "conflict review dialog never entered its event loop"
    return result


def _cleanup(win, cat, slot, key):
    win.data.get("workspace_pending_conflicts", {}).pop(key, None)
    win._workspace_set_mode("single")
    _APP.processEvents()


def _accepted(win, coords):
    _identity, state = win._workspace_accepted_state(coords)
    return int(state.get("revision", 0)), str(state.get("text", ""))


def _db_text(win, cat, slot):
    with sqlite3.connect(str(win.state.db_path)) as conn:
        row = conn.execute(
            "SELECT content FROM temp_presets_v2 WHERE category=? AND slot=?",
            (cat, slot)).fetchone()
    return None if row is None else row[0]


class TestConfirmationRace:

    def test_cr01_unchanged_remote_resolution_succeeds(self, win, tmp_path,
                                                       monkeypatch):
        cat, coords = _silo(win, 0, "race-cr01", "REMOTE")
        _open_silo(win, 0)
        key, artifact = _record(win, coords, tmp_path, "LOCAL", "REMOTE")
        try:
            assert _run_review(win, monkeypatch, "remote") is True
            assert _accepted(win, coords)[1] == "REMOTE"
            assert key not in win.data["workspace_pending_conflicts"]
            assert win.data["temp_presets_all"][cat][0] == "REMOTE"
            assert os.path.isfile(artifact)
        finally:
            _cleanup(win, cat, 0, key)

    def test_cr02_unchanged_local_confirmation_succeeds(self, win, tmp_path,
                                                        monkeypatch):
        cat, coords = _silo(win, 1, "race-cr02", "REMOTE")
        _open_silo(win, 1)
        key, artifact = _record(win, coords, tmp_path, "LOCAL", "REMOTE")
        try:
            assert _run_review(win, monkeypatch, "local") is True
            assert _accepted(win, coords)[1] == "LOCAL"
            assert win.data["temp_presets_all"][cat][1] == "LOCAL"
            assert key not in win.data["workspace_pending_conflicts"]
            assert os.path.isfile(artifact), "recovery evidence must survive"
        finally:
            _cleanup(win, cat, 1, key)

    def test_cr03_remote_accepted_content_changes_during_dialog(
            self, win, tmp_path, monkeypatch):
        cat, coords = _silo(win, 2, "race-cr03", "REMOTE_OLD")
        _open_silo(win, 2)
        key, artifact = _record(
            win, coords, tmp_path, "LOCAL_OLD", "REMOTE_OLD")
        try:
            def mutate():
                win._workspace_accept_content(coords, "REMOTE_NEWER", None)
                win.data["temp_presets_all"][cat][2] = "REMOTE_NEWER"
            assert _run_review(win, monkeypatch, "local", mutate) is False
            assert _accepted(win, coords) == (1, "REMOTE_NEWER")
            assert win.data["temp_presets_all"][cat][2] == "REMOTE_NEWER"
            assert key in win.data["workspace_pending_conflicts"]
            assert os.path.isfile(artifact)
        finally:
            _cleanup(win, cat, 2, key)

    def test_cr04_conflict_record_replaced_during_dialog(self, win, tmp_path,
                                                         monkeypatch):
        cat, coords = _silo(win, 3, "race-cr04", "REMOTE_OLD")
        _open_silo(win, 3)
        key, artifact = _record(
            win, coords, tmp_path, "LOCAL_OLD", "REMOTE_OLD")
        newer_dir = tmp_path / "newer"
        newer_dir.mkdir()
        try:
            def mutate():
                win._workspace_accept_content(coords, "REMOTE_NEWER", None)
                win.data["temp_presets_all"][cat][3] = "REMOTE_NEWER"
                _new_key, _artifact = _record(
                    win, coords, newer_dir, "LOCAL_NEWER", "REMOTE_NEWER")
                assert _new_key == key
            assert _run_review(win, monkeypatch, "local", mutate) is False
            assert _accepted(win, coords) == (1, "REMOTE_NEWER")
            assert win.data["temp_presets_all"][cat][3] == "REMOTE_NEWER"
            record = win.data["workspace_pending_conflicts"][key]
            assert record["local_text"] == "LOCAL_NEWER"
            assert os.path.isfile(artifact)
            assert os.path.isfile(record["artifact"])
        finally:
            _cleanup(win, cat, 3, key)

    def test_cr05_local_recovery_text_changes_during_dialog(
            self, win, tmp_path, monkeypatch):
        cat, coords = _silo(win, 4, "race-cr05", "REMOTE")
        _open_silo(win, 4)
        key, artifact = _record(win, coords, tmp_path, "LOCAL_OLD", "REMOTE")
        try:
            def mutate():
                win.data["workspace_pending_conflicts"][key]["local_text"] = (
                    "LOCAL_NEW")
            assert _run_review(win, monkeypatch, "local", mutate) is False
            assert _accepted(win, coords) == (0, "REMOTE")
            assert win.data["temp_presets_all"][cat][4] == "REMOTE"
            record = win.data["workspace_pending_conflicts"][key]
            assert record["local_text"] == "LOCAL_NEW"
            assert os.path.isfile(artifact)
        finally:
            _cleanup(win, cat, 4, key)

    def test_cr06_conflict_disappears_during_dialog(self, win, tmp_path,
                                                    monkeypatch):
        cat, coords = _silo(win, 5, "race-cr06", "REMOTE")
        _open_silo(win, 5)
        key, artifact = _record(win, coords, tmp_path, "LOCAL", "REMOTE")
        try:
            def mutate():
                win.data["workspace_pending_conflicts"].pop(key, None)
            assert _run_review(win, monkeypatch, "remote", mutate) is False
            assert _accepted(win, coords) == (0, "REMOTE")
            assert key not in win.data["workspace_pending_conflicts"]
            assert os.path.isfile(artifact)
        finally:
            _cleanup(win, cat, 5, key)

    def test_cr07_stable_silo_identity_reassigned_during_dialog(
            self, win, tmp_path, monkeypatch):
        cat, coords = _silo(win, 6, "race-cr07", "REMOTE")
        _open_silo(win, 6)
        key, artifact = _record(win, coords, tmp_path, "LOCAL", "REMOTE")
        try:
            def mutate():
                win.state.silo_identities[(cat, False, 6)] = "race-cr07-other"
            assert _run_review(win, monkeypatch, "local", mutate) is False
            assert _accepted(win, coords) == (0, "REMOTE")
            assert win.data["temp_presets_all"][cat][6] == "REMOTE"
            assert key in win.data["workspace_pending_conflicts"]
            assert os.path.isfile(artifact)
        finally:
            win.state.silo_identities[(cat, False, 6)] = "race-cr07"
            _cleanup(win, cat, 6, key)

    def test_cr08_profile_change_refuses_cross_profile_resolution(
            self, win, tmp_path, monkeypatch):
        cat, coords = _silo(win, 7, "race-cr08", "REMOTE")
        _open_silo(win, 7)
        key, artifact = _record(win, coords, tmp_path, "LOCAL", "REMOTE")
        try:
            def mutate():
                monkeypatch.setattr(win.state, "profile_id", 2, raising=False)
            assert _run_review(win, monkeypatch, "local", mutate) is False
            assert win.data["temp_presets_all"][cat][7] == "REMOTE"
            assert key in win.data["workspace_pending_conflicts"]
            assert os.path.isfile(artifact)
        finally:
            monkeypatch.setattr(win.state, "profile_id", 1, raising=False)
            _cleanup(win, cat, 7, key)

    def test_cr09_remote_changes_and_changes_back_during_dialog(
            self, win, tmp_path, monkeypatch):
        cat, coords = _silo(win, 8, "race-cr09", "REMOTE_OLD")
        _open_silo(win, 8)
        key, artifact = _record(
            win, coords, tmp_path, "LOCAL_OLD", "REMOTE_OLD")
        try:
            def mutate():
                win._workspace_accept_content(coords, "REMOTE_NEWER", None)
                win.data["temp_presets_all"][cat][8] = "REMOTE_NEWER"
                win._workspace_accept_content(coords, "REMOTE_OLD", None)
                win.data["temp_presets_all"][cat][8] = "REMOTE_OLD"
            assert _run_review(win, monkeypatch, "local", mutate) is False
            assert _accepted(win, coords) == (2, "REMOTE_OLD")
            assert win.data["temp_presets_all"][cat][8] == "REMOTE_OLD"
            assert key in win.data["workspace_pending_conflicts"]
        finally:
            _cleanup(win, cat, 8, key)

    def test_cr10_recovery_artifact_changed_during_dialog(self, win, tmp_path,
                                                          monkeypatch):
        cat, coords = _silo(win, 9, "race-cr10", "REMOTE")
        _open_silo(win, 9)
        key, artifact = _record(win, coords, tmp_path, "LOCAL", "REMOTE")
        try:
            def mutate():
                with open(artifact, "w", encoding="utf-8") as fh:
                    fh.write('{"tampered": true}')
            assert _run_review(win, monkeypatch, "remote", mutate) is False
            assert _accepted(win, coords) == (0, "REMOTE")
            assert key in win.data["workspace_pending_conflicts"]
            assert os.path.isfile(artifact)
        finally:
            _cleanup(win, cat, 9, key)

    def test_cr10b_recovery_artifact_disappears_during_dialog(
            self, win, tmp_path, monkeypatch):
        cat, coords = _silo(win, 10, "race-cr10b", "REMOTE")
        _open_silo(win, 10)
        key, artifact = _record(win, coords, tmp_path, "LOCAL", "REMOTE")
        try:
            def mutate():
                os.remove(artifact)
            assert _run_review(win, monkeypatch, "remote", mutate) is False
            assert _accepted(win, coords) == (0, "REMOTE")
            assert key in win.data["workspace_pending_conflicts"]
        finally:
            _cleanup(win, cat, 10, key)

    def test_cr11_queued_second_confirmation_cannot_execute_twice(
            self, win, tmp_path, monkeypatch):
        cat, coords = _silo(win, 11, "race-cr11", "REMOTE")
        _open_silo(win, 11)
        key, artifact = _record(win, coords, tmp_path, "LOCAL", "REMOTE")
        try:
            assert _run_review(win, monkeypatch, "remote") is True
            rev_after_first = _accepted(win, coords)
            assert win._workspace_resolve_durable_conflict(
                key, "remote", confirmed=True) is False
            assert _accepted(win, coords) == rev_after_first
            assert key not in win.data["workspace_pending_conflicts"]
        finally:
            _cleanup(win, cat, 11, key)

    def test_cr12_reentrant_timer_replaces_record_before_remote_click(
            self, win, tmp_path, monkeypatch):
        cat, coords = _silo(win, 12, "race-cr12", "REMOTE_OLD")
        _open_silo(win, 12)
        key, artifact = _record(
            win, coords, tmp_path, "LOCAL_OLD", "REMOTE_OLD")
        newer_dir = tmp_path / "newer12"
        newer_dir.mkdir()
        try:
            def mutate():
                win._workspace_accept_content(coords, "REMOTE_NEWER", None)
                win.data["temp_presets_all"][cat][12] = "REMOTE_NEWER"
                _record(win, coords, newer_dir, "LOCAL_NEWER", "REMOTE_NEWER")
            assert _run_review(win, monkeypatch, "remote", mutate) is False
            assert _accepted(win, coords) == (1, "REMOTE_NEWER")
            assert win.data["temp_presets_all"][cat][12] == "REMOTE_NEWER"
            assert key in win.data["workspace_pending_conflicts"]
        finally:
            _cleanup(win, cat, 12, key)

    def test_cr14_refusal_leaves_every_authority_byte_unchanged(
            self, win, tmp_path, monkeypatch):
        cat, coords = _silo(win, 13, "race-cr14", "REMOTE")
        other_cat, other_coords = _silo(win, 14, "race-cr14-other", "OTHER")
        _open_silo(win, 13)
        key, artifact = _record(win, coords, tmp_path, "LOCAL_OLD", "REMOTE")
        win.save_data_to_db(force=True)
        before_db = _db_text(win, cat, 13)
        other_before = win.data["temp_presets_all"][other_cat][14]
        try:
            def mutate():
                win.data["workspace_pending_conflicts"][key]["local_text"] = (
                    "LOCAL_NEW")
            assert _run_review(win, monkeypatch, "local", mutate) is False
            assert _accepted(win, coords) == (0, "REMOTE")
            assert win.data["temp_presets_all"][cat][13] == "REMOTE"
            assert _db_text(win, cat, 13) == before_db
            assert key in win.data["workspace_pending_conflicts"]
            assert os.path.isfile(artifact)
            assert win.data["temp_presets_all"][other_cat][14] == other_before
            assert _accepted(win, other_coords) == (0, "OTHER")
        finally:
            _cleanup(win, cat, 13, key)


class TestMultiViewReconciliation:

    def test_view01_resolution_reaches_primary_and_secondary(
            self, win, tmp_path, monkeypatch):
        cat, coords = _silo(win, 15, "view01", "REMOTE_OLD")
        _open_silo(win, 15)
        _open_panes(win, 15, 2)
        key, artifact = _record(
            win, coords, tmp_path, "LOCAL_RESOLVED", "REMOTE_OLD")
        try:
            assert win.text_area.toPlainText() == "REMOTE_OLD"
            assert win.silo_workspace.pane(2).editor.toPlainText() == (
                "REMOTE_OLD")
            assert _run_review(win, monkeypatch, "local") is True
            assert win.text_area.toPlainText() == "LOCAL_RESOLVED"
            assert win.silo_workspace.pane(2).editor.toPlainText() == (
                "LOCAL_RESOLVED")
            assert _pane_doc(win, 1) is not _pane_doc(win, 2)
        finally:
            _cleanup(win, cat, 15, key)

    def test_view02_resolution_reaches_three_panes(self, win, tmp_path,
                                                   monkeypatch):
        cat, coords = _silo(win, 16, "view02", "REMOTE_OLD")
        _open_silo(win, 16)
        _open_panes(win, 16, 3)
        key, artifact = _record(
            win, coords, tmp_path, "LOCAL_RESOLVED", "REMOTE_OLD")
        try:
            assert _run_review(win, monkeypatch, "local") is True
            for pane_no in (1, 2, 3):
                assert _pane_doc(win, pane_no).toPlainText() == (
                    "LOCAL_RESOLVED")
        finally:
            _cleanup(win, cat, 16, key)

    def test_view03_resolution_with_no_live_view_persists(self, win, tmp_path,
                                                          monkeypatch):
        cat, coords = _silo(win, 17, "view03", "REMOTE_OLD")
        _open_silo(win, 17)
        key, artifact = _record(
            win, coords, tmp_path, "LOCAL_RESOLVED", "REMOTE_OLD")
        try:
            assert _run_review(win, monkeypatch, "local") is True
            assert win.data["temp_presets_all"][cat][17] == "LOCAL_RESOLVED"
            win._switch_to_slot(17, initial=True)
            _APP.processEvents()
            assert win.text_area.toPlainText() == "LOCAL_RESOLVED"
        finally:
            _cleanup(win, cat, 17, key)

    def test_view04_composing_receiver_is_deferred_not_overwritten(
            self, win, tmp_path, monkeypatch):
        cat, coords = _silo(win, 18, "view04", "REMOTE_OLD")
        _open_silo(win, 18)
        _open_panes(win, 18, 2)
        pane2 = win.silo_workspace.pane(2)
        doc2 = pane2.editor.document()
        key, artifact = _record(
            win, coords, tmp_path, "LOCAL_RESOLVED", "REMOTE_OLD")
        try:
            pane2._composition_active = True
            assert _run_review(win, monkeypatch, "local") is True
            assert doc2.toPlainText() == "REMOTE_OLD"
            pending = getattr(doc2, "_fastprompter_pending_remote", None)
            assert isinstance(pending, dict)
            assert pending["text"] == "LOCAL_RESOLVED"
            pane2._composition_active = False
            win._workspace_ime_composition_ended(2, pane2.editor)
            _APP.processEvents()
            assert doc2.toPlainText() == "LOCAL_RESOLVED"
        finally:
            pane2._composition_active = False
            _cleanup(win, cat, 18, key)

    def test_view05_independently_dirty_view_is_preserved(self, win, tmp_path,
                                                          monkeypatch):
        cat, coords = _silo(win, 19, "view05", "REMOTE_OLD")
        _open_silo(win, 19)
        _open_panes(win, 19, 2)
        key, artifact = _record(
            win, coords, tmp_path, "LOCAL_RESOLVED", "REMOTE_OLD")
        try:
            _set_doc(win, 2, "DIRTY_PANE2")
            assert _run_review(win, monkeypatch, "local") is True
            assert win.text_area.toPlainText() == "LOCAL_RESOLVED"
            assert win.silo_workspace.pane(2).editor.toPlainText() == (
                "DIRTY_PANE2")
            assert _accepted(win, coords)[1] == "LOCAL_RESOLVED"
        finally:
            _cleanup(win, cat, 19, key)

    def test_view06_reassigned_pane_is_not_touched(self, win, tmp_path,
                                                   monkeypatch):
        cat, coords = _silo(win, 20, "view06", "REMOTE_OLD")
        other_cat, other_coords = _silo(win, 21, "view06-other", "OTHER")
        _open_silo(win, 20)
        _open_panes(win, 20, 2)
        key, artifact = _record(
            win, coords, tmp_path, "LOCAL_RESOLVED", "REMOTE_OLD")
        try:
            assert win._workspace_open_slot(
                2, 21, is_archive=False, category=other_cat)
            _APP.processEvents()
            assert _run_review(win, monkeypatch, "local") is True
            assert win.silo_workspace.pane(2).editor.toPlainText() == "OTHER"
            assert win.data["temp_presets_all"][other_cat][21] == "OTHER"
        finally:
            _cleanup(win, cat, 20, key)
            win._workspace_set_mode("single")
            _APP.processEvents()

    def test_view07_navigation_after_resolution_shows_one_version(
            self, win, tmp_path, monkeypatch):
        cat, coords = _silo(win, 22, "view07", "REMOTE_OLD")
        other_cat, _other = _silo(win, 23, "view07-other", "OTHER")
        _open_silo(win, 22)
        key, artifact = _record(
            win, coords, tmp_path, "LOCAL_RESOLVED", "REMOTE_OLD")
        try:
            assert _run_review(win, monkeypatch, "local") is True
            win._switch_to_slot(23, initial=True)
            _APP.processEvents()
            assert win.text_area.toPlainText() == "OTHER"
            win._switch_to_slot(22, initial=True)
            _APP.processEvents()
            assert win.text_area.toPlainText() == "LOCAL_RESOLVED"
        finally:
            _cleanup(win, cat, 22, key)

    def test_view08_independent_wrap_widths_and_equal_text(
            self, win, tmp_path, monkeypatch):
        cat, coords = _silo(win, 24, "view08", "REMOTE_OLD")
        _open_silo(win, 24)
        _open_panes(win, 24, 2)
        key, artifact = _record(
            win, coords, tmp_path, "LOCAL_RESOLVED", "REMOTE_OLD")
        try:
            win.text_area.resize(260, 0)
            win.silo_workspace.pane(2).editor.resize(900, 0)
            _APP.processEvents()
            assert _run_review(win, monkeypatch, "local") is True
            doc1, doc2 = _pane_doc(win, 1), _pane_doc(win, 2)
            assert doc1 is not doc2
            assert doc1.toPlainText() == doc2.toPlainText() == (
                "LOCAL_RESOLVED")
        finally:
            _cleanup(win, cat, 24, key)

    def test_view09_stale_docs_cannot_rewrite_resolved_content(
            self, win, tmp_path, monkeypatch):
        cat, coords = _silo(win, 25, "view09", "REMOTE_OLD")
        _open_silo(win, 25)
        _open_panes(win, 25, 2)
        key, artifact = _record(
            win, coords, tmp_path, "LOCAL_RESOLVED", "REMOTE_OLD")
        try:
            assert _run_review(win, monkeypatch, "local") is True
            before = _accepted(win, coords)
            win._workspace_sync_view_docs(1, win.text_area)
            win._workspace_sync_view_docs(
                2, win.silo_workspace.pane(2).editor)
            _APP.processEvents()
            assert _accepted(win, coords) == before
            assert win.data["temp_presets_all"][cat][25] == "LOCAL_RESOLVED"
        finally:
            _cleanup(win, cat, 25, key)

    def test_view10_reopen_and_sqlite_show_one_authoritative_version(
            self, win, tmp_path, monkeypatch):
        cat, coords = _silo(win, 26, "view10", "REMOTE_OLD")
        _open_silo(win, 26)
        _open_panes(win, 26, 2)
        key, artifact = _record(
            win, coords, tmp_path, "LOCAL_RESOLVED", "REMOTE_OLD")
        try:
            assert _run_review(win, monkeypatch, "local") is True
            win._workspace_set_mode("single")
            _APP.processEvents()
            win._switch_to_slot(26, initial=True)
            _APP.processEvents()
            _open_panes(win, 26, 2)
            assert win.text_area.toPlainText() == "LOCAL_RESOLVED"
            assert win.silo_workspace.pane(2).editor.toPlainText() == (
                "LOCAL_RESOLVED")
            win.save_data_to_db(force=True)
            assert _db_text(win, cat, 26) == "LOCAL_RESOLVED"
        finally:
            _cleanup(win, cat, 26, key)

    def test_view11_unchanged_receiver_keeps_undo_history(
            self, win, tmp_path, monkeypatch):
        cat, coords = _silo(win, 27, "view11", "REMOTE_OLD")
        _open_silo(win, 27)
        _open_panes(win, 27, 2)
        pane2 = win.silo_workspace.pane(2)
        doc2 = pane2.editor.document()
        key, artifact = _record(
            win, coords, tmp_path, "LOCAL_UNUSED", "REMOTE_OLD")
        try:
            cursor = pane2.editor.textCursor()
            cursor.insertText("x")
            pane2.editor.setTextCursor(cursor)
            _APP.processEvents()
            pane2.editor.undo()
            _APP.processEvents()
            assert doc2.toPlainText() == "REMOTE_OLD"
            steps = doc2.availableUndoSteps()
            assert _run_review(win, monkeypatch, "remote") is True
            assert doc2.toPlainText() == "REMOTE_OLD"
            assert doc2.availableUndoSteps() == steps
        finally:
            _cleanup(win, cat, 27, key)

    def test_view12_resolution_does_not_trigger_sync_storm(
            self, win, tmp_path, monkeypatch):
        cat, coords = _silo(win, 28, "view12", "REMOTE_OLD")
        _open_silo(win, 28)
        _open_panes(win, 28, 2)
        key, artifact = _record(
            win, coords, tmp_path, "LOCAL_RESOLVED", "REMOTE_OLD")
        try:
            calls = {"sync": 0}
            original = win._workspace_sync_view_docs

            def counting(pane_no, editor):
                calls["sync"] += 1
                return original(pane_no, editor)

            monkeypatch.setattr(win, "_workspace_sync_view_docs", counting)
            assert _run_review(win, monkeypatch, "local") is True
            for _ in range(4):
                _APP.processEvents()
            assert calls["sync"] <= 2
            assert _accepted(win, coords)[1] == "LOCAL_RESOLVED"
        finally:
            _cleanup(win, cat, 28, key)


    def test_view13_presentation_sync_cannot_overwrite_dirty_stale_receiver(
            self, win, tmp_path, monkeypatch):
        """A debounced peer sync must not replace an unsynced local edit."""
        cat, coords = _silo(win, 32, "view13", "STALE_BASE")
        _open_silo(win, 32)
        _open_panes(win, 32, 2)
        key = win._workspace_identity_key(coords)
        pane2 = win.silo_workspace.pane(2)
        states = getattr(win, "_workspace_accepted_content", None)
        if states is None:
            states = win._workspace_accepted_content = {}
        states[key] = {"revision": 1, "text": "REMOTE_NEWER"}
        getattr(win, "_workspace_silo_revisions", {})[key] = 1
        win.data["temp_presets_all"][cat][32] = "REMOTE_NEWER"
        doc2 = pane2.editor.document()
        _set_doc(win, 2, "REMOTE_NEWER")
        doc2._fastprompter_view_revision = 1
        doc2._fastprompter_view_identity = key
        doc2._fastprompter_base_text = "REMOTE_NEWER"
        doc2._fastprompter_flushed_rev = doc2.revision()
        doc1 = win.text_area.document()
        _set_doc(win, 1, "STALE_BASEx")
        doc1._fastprompter_view_revision = 0
        doc1._fastprompter_view_identity = key
        doc1._fastprompter_base_text = "STALE_BASE"
        try:
            win._workspace_sync_view_docs(2, pane2.editor)
            _APP.processEvents()
            assert doc1.toPlainText() == "STALE_BASEx"
            assert _accepted(win, coords) == (1, "REMOTE_NEWER")
            assert win.data["temp_presets_all"][cat][32] == "REMOTE_NEWER"
        finally:
            _cleanup(win, cat, 32, key)


class TestDurabilityContract:

    def _stored_registry(self, win):
        with sqlite3.connect(str(win.state.db_path)) as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key=?",
                ("workspace_pending_conflicts",)).fetchone()
        return {} if row is None else json.loads(row[0])

    def test_dur01_committed_resolution_persists_text_and_registry(
            self, win, tmp_path, monkeypatch):
        cat, coords = _silo(win, 29, "dur01", "REMOTE")
        _open_silo(win, 29)
        key, artifact = _record(win, coords, tmp_path, "LOCAL", "REMOTE")
        try:
            assert _run_review(win, monkeypatch, "local") is True
            assert win._last_durable_conflict_resolution["persisted"] is False
            assert win.save_data_to_db(force=True) is True
            assert _db_text(win, cat, 29) == "LOCAL"
            assert key not in self._stored_registry(win)
        finally:
            _cleanup(win, cat, 29, key)

    def test_dur04_failed_commit_keeps_change_retryable(self, win, tmp_path,
                                                        monkeypatch):
        cat, coords = _silo(win, 30, "dur04", "REMOTE")
        _open_silo(win, 30)
        key, artifact = _record(win, coords, tmp_path, "LOCAL", "REMOTE")
        try:
            win.save_data_to_db(force=True)
            assert _db_text(win, cat, 30) == "REMOTE"
            assert _run_review(win, monkeypatch, "local") is True
            monkeypatch.setattr(
                win.state, "save_data_to_db",
                lambda *a, **k: False)
            assert win.save_data_to_db(force=True) is False
            assert _db_text(win, cat, 30) == "REMOTE"
            assert _accepted(win, coords)[1] == "LOCAL"
            # A failed commit cannot publish the resolution: SQLite still
            # holds the pre-resolution text and pending record. The in-memory
            # authority is resolved and every domain stays dirty for retry.
            assert key in self._stored_registry(win)
            monkeypatch.undo()
            assert win.save_data_to_db(force=True) is True
            assert _db_text(win, cat, 30) == "LOCAL"
            assert key not in self._stored_registry(win)
        finally:
            _cleanup(win, cat, 30, key)

    def test_dur05_evidence_publication_failure_refuses_resolution(
            self, win, tmp_path, monkeypatch):
        cat, coords = _silo(win, 31, "dur05", "REMOTE")
        _open_silo(win, 31)
        key, artifact = _record(win, coords, tmp_path, "LOCAL", "REMOTE")
        try:
            win.save_data_to_db(force=True)
            before_db = _db_text(win, cat, 31)
            monkeypatch.setattr(
                win, "_publish_owner_mismatch_artifact",
                lambda *a, **k: None)
            assert _run_review(win, monkeypatch, "local") is False
            assert _accepted(win, coords) == (0, "REMOTE")
            assert win.data["temp_presets_all"][cat][31] == "REMOTE"
            assert _db_text(win, cat, 31) == before_db
            assert key in win.data["workspace_pending_conflicts"]
            assert os.path.isfile(artifact)
        finally:
            _cleanup(win, cat, 31, key)


class TestFreshProcessConfirmation:

    def test_cr13_reloaded_record_grounds_the_confirmation(self, tmp_path):
        env = dict(os.environ)
        env["T1499_DB_DIR"] = str(tmp_path)
        oracle = os.path.join(os.path.dirname(__file__),
                              "_fresh_conflict_oracle.py")
        for phase in ("create", "dialog_load", "verify"):
            result = subprocess.run(
                [sys.executable, oracle, phase], env=env,
                capture_output=True, text=True, timeout=120)
            assert result.returncode == 0, (
                f"fresh-process phase {phase} failed: {result.stdout}\n"
                f"{result.stderr}")
            assert json.loads(result.stdout.strip().splitlines()[-1])
