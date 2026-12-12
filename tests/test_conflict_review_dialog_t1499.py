"""T-1499 -- in-window durable conflict review and explicit resolution."""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication, QMessageBox

_APP = QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    import fastprompter.core.state as state_mod
    import fastprompter.utils.portable_backup as backup_mod
    from fastprompter.main import FastPrompter

    tmp = tmp_path_factory.mktemp("conflict_review")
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


def _conflict(win, slot, sid, local_text, remote_text):
    cat = next(n for n in win.data.get("categories", {})
               if n in (win.data.get("temp_presets_all") or {}))
    texts = win.data["temp_presets_all"].setdefault(cat, [])
    while len(texts) <= slot:
        texts.append("")
    texts[slot] = remote_text
    win.data["temp_presets"] = list(texts)
    win.state.silo_identities[(cat, False, slot)] = sid
    coords = (cat, False, slot)
    identity = win._workspace_identity_key(coords)
    key = win._workspace_pending_conflict_key(identity, coords)
    import tempfile
    artifact = os.path.join(tempfile.gettempdir(), f"t1499-{sid}.json")
    with open(artifact, "w", encoding="utf-8") as fh:
        fh.write("{}")
    registry = win.data.get("workspace_pending_conflicts")
    if not isinstance(registry, dict):
        registry = win.data["workspace_pending_conflicts"] = {}
    registry[key] = {
        "schema_version": 1,
        "coords": [cat, False, slot],
        "identity": list(identity),
        "profile_id": int(win.state.profile_id),
        "base_text": "BASE",
        "local_text": local_text,
        "remote_text": remote_text,
        "base_revision": win._workspace_view_revision(coords),
        "artifact": artifact,
        "digest": "d" * 64,
    }
    return cat, coords, identity, key, artifact


def _clean(win, *keys):
    registry = win.data.get("workspace_pending_conflicts", {})
    for key in keys:
        registry.pop(key, None)


def test_dialog_shows_both_versions(win):
    from fastprompter.ui.conflict_review_dialog import ConflictReviewDialog
    _cat, _coords, _identity, key, artifact = _conflict(
        win, 300, "t1499-dialog-300", "LOCAL_300", "REMOTE_300")
    try:
        record = win.data["workspace_pending_conflicts"][key]
        dialog = ConflictReviewDialog(win, [(key, record)])
        try:
            assert dialog.remote_view.toPlainText() == "REMOTE_300"
            assert dialog.local_view.toPlainText() == "LOCAL_300"
            assert "LOCAL_300" in dialog.diff_view.toPlainText()
            assert artifact in dialog.artifact_label.text()
        finally:
            dialog.deleteLater()
    finally:
        _clean(win, key)


def test_explicit_remote_resolution_without_view(win):
    cat, _coords, identity, key, artifact = _conflict(
        win, 301, "t1499-dialog-301", "LOCAL_301", "REMOTE_301")
    try:
        assert win._workspace_resolve_durable_conflict(
            key, "remote", confirmed=True) is True
        assert key not in win.data["workspace_pending_conflicts"]
        assert win.data["temp_presets_all"][cat][301] == "REMOTE_301"
        assert win._workspace_view_revision((cat, False, 301)) >= 0
    finally:
        _clean(win, key)


def test_local_resolution_requires_confirmation(win):
    cat, _coords, identity, key, artifact = _conflict(
        win, 302, "t1499-dialog-302", "LOCAL_302", "REMOTE_302")
    try:
        before = win.data["temp_presets_all"][cat][302]
        assert win._workspace_resolve_durable_conflict(
            key, "local", "LOCAL_302", confirmed=False) is False
        assert win.data["temp_presets_all"][cat][302] == before
        assert key in win.data["workspace_pending_conflicts"]
    finally:
        _clean(win, key)


def test_stale_confirmation_refused_after_new_acceptance(win, monkeypatch):
    cat, coords, identity, key, artifact = _conflict(
        win, 303, "t1499-dialog-303", "LOCAL_303", "REMOTE_303")
    try:
        win._workspace_accept_content(coords, "NEWER", None)
        assert win._workspace_resolve_durable_conflict(
            key, "local", "LOCAL_303", confirmed=True) is False
        assert win.data["temp_presets_all"][cat][303] == "REMOTE_303"
        assert key in win.data["workspace_pending_conflicts"]
    finally:
        _clean(win, key)


def test_missing_recovery_artifact_refuses_resolution(win):
    cat, _coords, identity, key, artifact = _conflict(
        win, 304, "t1499-dialog-304", "LOCAL_304", "REMOTE_304")
    try:
        os.remove(artifact)
        assert win._workspace_resolve_durable_conflict(
            key, "remote", confirmed=True) is False
        assert key in win.data["workspace_pending_conflicts"]
    finally:
        _clean(win, key)


def test_dialog_local_button_confirmation(win, monkeypatch):
    from fastprompter.ui.conflict_review_dialog import ConflictReviewDialog
    _cat, _coords, _identity, key, artifact = _conflict(
        win, 305, "t1499-dialog-305", "LOCAL_305", "REMOTE_305")
    try:
        record = win.data["workspace_pending_conflicts"][key]
        dialog = ConflictReviewDialog(win, [(key, record)])
        try:
            monkeypatch.setattr(
                QMessageBox, "question",
                staticmethod(lambda *a, **k: QMessageBox.StandardButton.No))
            dialog._use_local()
            assert dialog.choice is None
            monkeypatch.setattr(
                QMessageBox, "question",
                staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
            dialog._use_local()
            assert dialog.choice == "local"
            assert dialog.chosen_text == "LOCAL_305"
        finally:
            dialog.deleteLater()
    finally:
        _clean(win, key)
