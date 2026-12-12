"""T-1499 -- durable pending-conflict recovery across a fresh start.

A persisted conflict is data. It must survive with no live editor, attach
lazily when its Silo is opened, and stay discoverable when the loaded document
holds the accepted remote revision instead of the unsaved local revision.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    import fastprompter.core.state as state_mod
    import fastprompter.utils.portable_backup as backup_mod
    from fastprompter.main import FastPrompter

    tmp = tmp_path_factory.mktemp("conflict_recovery")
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


def _coords(win, slot, sid, text="REMOTE_SAVED"):
    cat = next(n for n in win.data.get("categories", {})
               if n in (win.data.get("temp_presets_all") or {}))
    texts = win.data["temp_presets_all"].setdefault(cat, [])
    while len(texts) <= slot:
        texts.append("")
    texts[slot] = text
    win.data["temp_presets"] = list(texts)
    win.state.silo_identities[(cat, False, slot)] = sid
    return cat, (cat, False, slot)


def _record(win, coords, local_text="LOCAL_UNSAVED",
            remote_text="REMOTE_SAVED"):
    identity = win._workspace_identity_key(coords)
    key = win._workspace_pending_conflict_key(identity, coords)
    record = {
        "schema_version": 1,
        "coords": [coords[0], bool(coords[1]), int(coords[2])],
        "identity": list(identity),
        "profile_id": int(getattr(win.state, "profile_id", 1) or 1),
        "base_text": "BASE",
        "local_text": local_text,
        "remote_text": remote_text,
        "base_revision": 5,
        "artifact": "",
        "digest": "d" * 64,
    }
    registry = win.data.get("workspace_pending_conflicts")
    if not isinstance(registry, dict):
        registry = win.data["workspace_pending_conflicts"] = {}
    registry[key] = record
    return key, record, identity


def _clear(win, key):
    win.data.get("workspace_pending_conflicts", {}).pop(key, None)


class TestDurableRestore:

    def test_restore01_valid_conflict_survives_with_no_live_view(self, win):
        _cat, coords = _coords(win, 60, "t1499-sid-200")
        key, _record_data, _identity = _record(win, coords)
        try:
            win._workspace_restore_pending_conflicts()
            assert key in win.data["workspace_pending_conflicts"]
        finally:
            _clear(win, key)

    def test_restore02_no_view_raises_no_attribute_error(self, win):
        _cat, coords = _coords(win, 61, "t1499-sid-201")
        key, _record_data, _identity = _record(win, coords)
        try:
            win._workspace_restore_pending_conflicts()
        except AttributeError as exc:
            pytest.fail(f"restore must not treat a missing widget as bad data: {exc}")
        finally:
            _clear(win, key)

    def test_restore03_opening_silo_later_attaches_lock(self, win):
        cat, coords = _coords(win, 62, "t1499-sid-202")
        key, _record_data, _identity = _record(win, coords)
        try:
            win._workspace_restore_pending_conflicts()
            assert win._workspace_open_slot(2, 62, is_archive=False, category=cat)
            _APP.processEvents()
            doc = win.silo_workspace.pane(2).editor.document()
            conflict = getattr(doc, "_fastprompter_ime_conflict", None)
            assert isinstance(conflict, dict)
            assert conflict["local_text"] == "LOCAL_UNSAVED"
        finally:
            win._workspace_set_mode("single")
            _APP.processEvents()
            _clear(win, key)

    def test_restore04_unrelated_silo_does_not_attach_conflict(self, win):
        cat, coords = _coords(win, 63, "t1499-sid-203")
        key, _record_data, _identity = _record(win, coords)
        try:
            win._workspace_restore_pending_conflicts()
            _coords(win, 64, "t1499-sid-204", "OTHER")
            assert win._workspace_open_slot(2, 64, is_archive=False, category=cat)
            _APP.processEvents()
            doc = win.silo_workspace.pane(2).editor.document()
            assert getattr(doc, "_fastprompter_ime_conflict", None) is None
        finally:
            win._workspace_set_mode("single")
            _APP.processEvents()
            _clear(win, key)

    def test_restore11_remote_loaded_view_still_attaches_lock(self, win):
        cat, coords = _coords(win, 65, "t1499-sid-205")
        key, _record_data, _identity = _record(win, coords)
        try:
            win._switch_to_slot(65, initial=True)
            _APP.processEvents()
            doc = win.text_area.document()
            assert doc.toPlainText() == "REMOTE_SAVED"
            win._workspace_restore_pending_conflicts()
            conflict = getattr(doc, "_fastprompter_ime_conflict", None)
            assert isinstance(conflict, dict)
            assert conflict["local_text"] == "LOCAL_UNSAVED"
            assert conflict["pending"]["text"] == "REMOTE_SAVED"
        finally:
            _clear(win, key)

    def test_restore13_accepted_text_is_not_replaced(self, win):
        _cat, coords = _coords(win, 66, "t1499-sid-206")
        key, _record_data, _identity = _record(win, coords)
        try:
            win._switch_to_slot(66, initial=True)
            _APP.processEvents()
            doc = win.text_area.document()
            win._workspace_restore_pending_conflicts()
            assert doc.toPlainText() == "REMOTE_SAVED"
            assert win.data["temp_presets_all"][coords[0]][66] == "REMOTE_SAVED"
        finally:
            _clear(win, key)

    def test_restore08_corrupt_record_rejected_others_survive(self, win):
        _cat, coords = _coords(win, 67, "t1499-sid-207")
        key, _record_data, _identity = _record(win, coords)
        win.data["workspace_pending_conflicts"]["bad"] = {"coords": ["x"]}
        try:
            win._workspace_restore_pending_conflicts()
            assert "bad" not in win.data["workspace_pending_conflicts"]
            assert key in win.data["workspace_pending_conflicts"]
        finally:
            _clear(win, key)
            win.data["workspace_pending_conflicts"].pop("bad", None)

    def test_restore09_registry_survives_save_reload(self, win):
        import sqlite3
        cat, coords = _coords(win, 68, "t1499-sid-208")
        key, _record_data, _identity = _record(win, coords)
        try:
            win.save_data_to_db(force=True)
            with sqlite3.connect(str(win.state.db_path)) as conn:
                row = conn.execute(
                    "SELECT value FROM settings WHERE key=?",
                    ("workspace_pending_conflicts",)).fetchone()
            stored = json.loads(row[0])
            assert key in stored
            assert stored[key]["local_text"] == "LOCAL_UNSAVED"
        finally:
            _clear(win, key)

    def test_restore06_profile_switch_does_not_cross_expose(self, win):
        _cat, coords = _coords(win, 69, "t1499-sid-209")
        key, record, _identity = _record(win, coords)
        try:
            other = dict(record)
            other["profile_id"] = int(win.state.profile_id) + 99
            win.data["workspace_pending_conflicts"]["other-profile"] = other
            win._workspace_restore_pending_conflicts()
            assert "other-profile" in win.data["workspace_pending_conflicts"]
        finally:
            _clear(win, key)
            win.data["workspace_pending_conflicts"].pop("other-profile", None)


class TestFreshProcessRecovery:

    def test_fresh_process_lifecycle(self, tmp_path):
        env = dict(os.environ)
        env["T1499_DB_DIR"] = str(tmp_path)
        oracle = os.path.join(os.path.dirname(__file__),
                              "_fresh_conflict_oracle.py")
        for phase in ("create", "load", "verify"):
            result = subprocess.run(
                [sys.executable, oracle, phase], env=env,
                capture_output=True, text=True, timeout=120)
            assert result.returncode == 0, (
                f"fresh-process phase {phase} failed: {result.stdout}\n"
                f"{result.stderr}")
            assert json.loads(result.stdout.strip().splitlines()[-1])

    def test_fresh_process_crash_before_autosave_keeps_both_versions(
            self, tmp_path):
        """DUR03/DUR05/DUR10: a resolution is not durable until the save.

        The resolving process dies abruptly after publishing evidence and
        mutating its in-memory authority. The next process must still see the
        pending conflict (so no half-committed decision is applied), and the
        published evidence must contain the chosen text plus both versions.
        """
        env = dict(os.environ)
        env["T1499_DB_DIR"] = str(tmp_path)
        oracle = os.path.join(os.path.dirname(__file__),
                              "_fresh_conflict_oracle.py")
        for phase in ("create", "resolve_crash"):
            result = subprocess.run(
                [sys.executable, oracle, phase], env=env,
                capture_output=True, text=True, timeout=120)
            if phase == "resolve_crash":
                assert result.returncode == 17, (
                    "the crash phase must die without running teardown: "
                    f"{result.stdout}\n{result.stderr}")
                continue
            assert result.returncode == 0, (
                f"fresh-process phase {phase} failed: {result.stdout}\n"
                f"{result.stderr}")
        result = subprocess.run(
            [sys.executable, oracle, "verify_crash"], env=env,
            capture_output=True, text=True, timeout=120)
        assert result.returncode == 0, (
            f"fresh-process verify_crash failed: {result.stdout}\n"
            f"{result.stderr}")
        assert json.loads(result.stdout.strip().splitlines()[-1])[
            "unresolved"] is True
