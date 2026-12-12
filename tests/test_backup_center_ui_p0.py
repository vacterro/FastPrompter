"""P0: Backup & Recovery Center UI controls.

Verifies the operator-facing surface against the handoff's requirements:
five separate concepts that must never be confused, success-only persistence,
a "Backup now" that publishes a verified generation, and a per-note recovery
that is additive rather than a rollback.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QTimer  # noqa: E402
from PyQt6.QtWidgets import (  # noqa: E402
    QApplication,
    QGroupBox,
    QMessageBox,
)

import fastprompter.core.state as state_mod  # noqa: E402
from fastprompter.main import FastPrompter  # noqa: E402
from fastprompter.ui.backup_dialog import BackupDialog  # noqa: E402
from fastprompter.utils import backup_config, db_backup  # noqa: E402
from fastprompter.utils.storage_context import is_within  # noqa: E402

_app = QApplication.instance() or QApplication([])
_tmpdir = tempfile.mkdtemp(prefix="fastprompter_backupcenter_")


@pytest.fixture(scope="module")
def window():
    import fastprompter.utils.portable_backup as backup_mod

    saved = [
        (state_mod, "get_db_path",
         lambda profile_id=1: os.path.join(_tmpdir, f"center_{profile_id}.db")),
        (backup_mod, "run_portable_backup",
         lambda data, profile_id=1, **_kw: None),
        (FastPrompter, "setup_single_instance_server", lambda self: None),
        (FastPrompter, "register_all_hotkeys", lambda self: None),
        (FastPrompter, "unregister_all_hotkeys", lambda self: None),
    ]
    _MISSING = object()
    originals = [(owner, name, getattr(owner, name, _MISSING))
                 for owner, name, _ in saved]
    for owner, name, replacement in saved:
        setattr(owner, name, replacement)

    w = FastPrompter()
    w.resize(1024, 640)
    w.show()
    _app.processEvents()

    yield w

    for timer in w.findChildren(QTimer):
        try:
            timer.stop()
        except RuntimeError:
            pass
    for owner, name, original in originals:
        if original is _MISSING:
            continue
        setattr(owner, name, original)


@pytest.fixture
def quiet_boxes(monkeypatch):
    """No modal dialogs in a headless run; record what would have been shown."""
    shown = {"information": [], "critical": [], "warning": [], "question": []}

    monkeypatch.setattr(QMessageBox, "information",
                        lambda *a, **k: shown["information"].append(a))
    monkeypatch.setattr(QMessageBox, "critical",
                        lambda *a, **k: shown["critical"].append(a))
    monkeypatch.setattr(QMessageBox, "warning",
                        lambda *a, **k: shown["warning"].append(a))
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)
    return shown


def test_center_separates_the_five_concepts(window):
    dlg = BackupDialog(window)
    try:
        titles = [g.title() for g in dlg.findChildren(QGroupBox)]
        joined = " | ".join(titles)
        for letter, concept in (("A", "Authoritative"),
                                ("B", "Versioned"),
                                ("C", "Markdown"),
                                ("D", "sync"),
                                ("E", "Silo package")):
            assert letter in joined, f"missing concept {letter}: {joined}"
            assert concept.lower() in joined.lower(), (concept, joined)
    finally:
        dlg.close()


def test_configuration_persists_only_after_a_real_save(window):
    dlg = BackupDialog(window)
    try:
        dlg.cb_auto.setChecked(False)
        assert backup_config.load().enabled is False
        dlg.cb_auto.setChecked(True)
        assert backup_config.load().enabled is True

        dlg.spin_daily.setValue(45)
        assert backup_config.load().keep_daily_days == 45.0

        dlg.spin_interval.setValue(7)
        assert backup_config.load().interval_seconds == 7 * 60
    finally:
        dlg.close()


def test_backup_now_publishes_a_verified_generation(window, quiet_boxes):
    dlg = BackupDialog(window)
    try:
        root = dlg.generation_root()
        assert is_within(root, os.environ["FASTPROMPTER_SANDBOX_ROOT"])
        before = len(db_backup.list_generations(root))
        assert dlg.main_win.save_data_to_db(force=True) is not False

        dlg.backup_now()
        gens = db_backup.list_generations(root)
        assert len(gens) > before, "Backup now must publish a generation"

        # a manual backup is an incident-grade snapshot, so at least one
        # generation must be protected — an automatic one published by the
        # commit hook in the same second is legitimately not
        protected = [g for g in gens if g["protected"]]
        assert protected, "a manual backup is an incident-grade snapshot"
        newest_protected = protected[0]
        ok, detail = db_backup.verify(newest_protected["path"])
        assert ok, detail
        assert not quiet_boxes["critical"], quiet_boxes["critical"]
    finally:
        dlg.close()


def test_backup_now_does_not_report_success_for_an_unsaveable_state(
        window, quiet_boxes, monkeypatch):
    dlg = BackupDialog(window)
    try:
        root = dlg.generation_root()
        before = len(db_backup.list_generations(root))
        monkeypatch.setattr(dlg.main_win, "save_data_to_db",
                            lambda *a, **k: False)
        dlg.backup_now()
        after = len(db_backup.list_generations(root))
        assert after == before, "no generation may be published from unsaved state"
        assert quiet_boxes["critical"], "the failure must be visible"
    finally:
        dlg.close()


def test_per_note_recovery_is_additive(window, quiet_boxes):
    """One note comes back as a new Silo; nothing else is rolled back."""
    dlg = BackupDialog(window)
    try:
        window.data["temp_presets"][:] = ["keep me", "and me", "", ""]
        before_filled = sum(1 for t in window.data["temp_presets"] if t.strip())
        before_other = list(window.data["temp_presets"])

        dlg.restore_single_note("Code", "RECOVERED-P0-NOTE", archive=False)

        after = window.data["temp_presets"]
        assert "RECOVERED-P0-NOTE" in after
        assert sum(1 for t in after if t.strip()) == before_filled + 1
        for text in ("keep me", "and me"):
            assert text in after, "existing notes must be untouched"
        assert before_other[0] == after[0]
        assert not quiet_boxes["critical"], quiet_boxes["critical"]
    finally:
        dlg.close()


def test_restore_refuses_when_a_pre_restore_copy_cannot_be_published(
        window, quiet_boxes, monkeypatch):
    """A destructive restore must be refused, not attempted, without safety."""
    dlg = BackupDialog(window)
    try:
        root = dlg.generation_root()
        dlg.backup_now()                       # have a generation to restore
        gens = db_backup.list_generations(root)
        assert gens
        target = gens[0]

        import fastprompter.utils.db_backup as mod

        def boom(*a, **k):
            raise OSError("disk full")

        monkeypatch.setattr(mod, "publish", boom)
        monkeypatch.setattr(db_backup, "verify", lambda p: (True, "ok"))
        dlg.restore_full(target)
        assert quiet_boxes["critical"], "the refusal must be visible"
    finally:
        dlg.close()


def test_backup_db_survives_a_dialog_that_destroyed_itself(window, monkeypatch):
    """The operator's traceback.

    RuntimeError: wrapped C/C++ object of type BackupDialog has been deleted
      main.py:20750 in backup_db -> dlg.deleteLater()

    The dialog's own accept handler deletes it and Qt flushes that deletion
    while exec() is unwinding, so the finally block deleted it a second time.
    """
    from PyQt6 import sip

    import fastprompter.ui.backup_dialog as bd

    class SelfDeletingDialog(bd.BackupDialog):
        def exec(self):
            sip.delete(self)          # C++ object gone, wrapper still exists
            return 0

    monkeypatch.setattr(bd, "BackupDialog", SelfDeletingDialog)
    # Before the fix this raised RuntimeError out of the finally block.
    window.backup_db()


def test_note_picker_returns_the_chosen_note_and_filters(window):
    from fastprompter.ui.backup_note_picker import BackupNotePicker

    active = [("Code", 0, "alpha note body"), ("Code", 1, "beta note body")]
    archived = [("SAIPEN", 0, "archived gamma")]
    picker = BackupNotePicker(window, active, archived, "EN")
    try:
        assert picker.list.count() == 3
        # filter narrows the visible rows without dropping the mapping
        picker.filter_box.setText("beta")
        visible = [picker.list.item(i).text() for i in range(picker.list.count())
                   if not picker.list.item(i).isHidden()]
        assert len(visible) == 1 and "beta" in visible[0]

        picker.filter_box.setText("")
        idx = next(i for i in range(picker.list.count())
                   if "archived gamma" in picker.list.item(i).text())
        picker.list.setCurrentRow(idx)
        picker._accept()
        assert picker.chosen["text"] == "archived gamma"
        assert picker.chosen["archive"] is True
        assert picker.chosen["category"] == "SAIPEN"
    finally:
        picker.close()


# --- P0-K / P1-L: one restore transaction, truthful manual backup ---------


def test_restore_uses_the_authoritative_transaction_not_a_live_copy(
        window, quiet_boxes, monkeypatch):
    """P0-K: no ordinary restore may copy a file over an open database."""
    import fastprompter.core.state as state_mod
    import fastprompter.ui.backup_dialog as bd

    dlg = BackupDialog(window)
    db_path = window.state.db_path
    orig_flags = (getattr(window, "_restore_stale_memory", False),
                  getattr(window, "_logical_finalized", False))
    orig_copy2 = shutil.copy2
    try:
        root = dlg.generation_root()
        info = db_backup.publish(db_path, root=root)
        calls = {}

        def fake_copy2(src, dst, *a, **k):
            if os.path.abspath(str(dst)) == os.path.abspath(str(db_path)):
                raise AssertionError(
                    "a historical file must never be copied over the live DB")
            return orig_copy2(src, dst, *a, **k)

        def fake_restore(source, destination):
            calls["restore"] = (source, destination)

        monkeypatch.setattr(bd.shutil, "copy2", fake_copy2)
        monkeypatch.setattr(state_mod, "restore_database", fake_restore)
        monkeypatch.setattr(window, "quit_app", lambda: calls.setdefault(
            "quit", True))

        dlg.restore_full({"path": info["path"]})
        assert calls.get("restore") == (info["path"], db_path), (
            "the Backup Center must route through state.restore_database")
        assert calls.get("quit") is True
        assert quiet_boxes["information"], quiet_boxes["critical"]
        assert not quiet_boxes["critical"]
    finally:
        # The shared fixture's connection was quiesced; reconnect without
        # reloading so later tests keep a live database.
        from fastprompter.core.state import connect_app_db
        if getattr(window.state, "conn", None) is None:
            conn = connect_app_db(window.state.db_path)
            window.state.conn = conn
            window.conn = conn
        window._restore_stale_memory, window._logical_finalized = orig_flags
        dlg.close()


def test_backup_now_reports_a_partial_set_without_recording_success(
        window, quiet_boxes, monkeypatch):
    """P1-L: only a VERIFIED set may advance complete-backup success."""
    dlg = BackupDialog(window)
    try:
        before = backup_config.load().last_success_utc

        def partial(*a, **k):
            return {"state": "PARTIAL",
                    "failures": [{"profile_id": 1, "error": "bytes vanished"}],
                    "generations": [], "mirror": {},
                    "coverage": {"mandatory_missing": []}}

        monkeypatch.setattr(db_backup, "publish_set", partial)
        dlg.backup_now()
        after = backup_config.load()
        assert after.last_success_utc == before, (
            "a partial set must not authorize a success timestamp")
        assert after.last_error
        assert quiet_boxes["critical"], "the partial outcome must be visible"
    finally:
        dlg.close()


def test_the_deep_verification_worker_is_cancellable(tmp_path):
    import threading

    from fastprompter.ui.backup_dialog import _VerifyWorker
    from fastprompter.utils import backup_config, db_backup

    data = tmp_path / "data"
    data.mkdir()
    import sqlite3
    con = sqlite3.connect(str(data / "local_data_v15.db"))
    try:
        con.execute("CREATE TABLE temp_presets_v2 (category TEXT, slot INTEGER,"
                    " content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE archive_temp_presets_v2 (category TEXT,"
                    " slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("INSERT INTO settings VALUES ('profile_id','1')")
        con.commit()
    finally:
        con.close()
    root = tmp_path / "gen"
    db_backup.publish_set(str(data / "local_data_v15.db"),
                          cfg=backup_config.BackupConfig(
                              include_attachments=True),
                          root=str(root))

    cancel = threading.Event()
    cancel.set()
    worker = _VerifyWorker(str(root), "", None, cancel=cancel)
    worker.run()
    assert worker.result.get("cancelled") is True


def test_an_uncancelled_deep_verification_worker_reports_health(tmp_path):
    from fastprompter.ui.backup_dialog import _VerifyWorker
    from fastprompter.utils import backup_config, db_backup

    data = tmp_path / "data"
    data.mkdir()
    import sqlite3
    con = sqlite3.connect(str(data / "local_data_v15.db"))
    try:
        con.execute("CREATE TABLE temp_presets_v2 (category TEXT, slot INTEGER,"
                    " content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE archive_temp_presets_v2 (category TEXT,"
                    " slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("INSERT INTO settings VALUES ('profile_id','1')")
        con.commit()
    finally:
        con.close()
    root = tmp_path / "gen"
    db_backup.publish_set(str(data / "local_data_v15.db"),
                          cfg=backup_config.BackupConfig(
                              include_attachments=True),
                          root=str(root))
    worker = _VerifyWorker(str(root), "", None)
    worker.run()
    assert worker.result["primary"]["healthy"] is True
