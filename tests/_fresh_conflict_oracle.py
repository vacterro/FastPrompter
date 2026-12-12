"""Fresh-process T-1499 conflict-recovery oracle.

Invoked with a phase name from tests/test_workspace_conflict_restart_recovery.py.
Every phase constructs a NEW FastPrompter and a NEW QApplication in a NEW
Python process against the same disposable SQLite profile.
"""

from __future__ import annotations

import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FASTPROMPTER_PERSONAL_AUDIO", "0")

from PyQt6.QtCore import QEvent
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])
_DB_DIR = os.environ["T1499_DB_DIR"]
_SLOT = 50
_SID = "t1499-fresh-silo"
_LOCAL = "LOCAL_FRESH"
_REMOTE = "REMOTE_FRESH"


def _make_window():
    import fastprompter.core.state as state_mod
    import fastprompter.utils.portable_backup as backup_mod
    from fastprompter.main import FastPrompter

    state_mod.get_db_path = lambda profile_id=1: os.path.join(
        _DB_DIR, f"fp_{profile_id}.db")
    backup_mod.run_portable_backup = lambda *a, **k: None
    for name in ("setup_single_instance_server", "register_all_hotkeys",
                 "unregister_all_hotkeys"):
        setattr(FastPrompter, name, lambda self, *a, **k: None)
    w = FastPrompter()
    for _ in range(6):
        _APP.processEvents()
    w._initializing_ui = False
    w._suspend_temp_sync = False
    return w


def _retire(w):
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
    w.deleteLater()
    _APP.sendPostedEvents(w, QEvent.Type.DeferredDelete)
    _APP.processEvents()


def _coords(w):
    cat = next(n for n in w.data.get("categories", {})
               if n in (w.data.get("temp_presets_all") or {}))
    texts = w.data["temp_presets_all"].setdefault(cat, [])
    while len(texts) <= _SLOT:
        texts.append("")
    texts[_SLOT] = _REMOTE
    w.data["temp_presets"] = list(texts)
    w.state.silo_identities[(cat, False, _SLOT)] = _SID
    return cat, (cat, False, _SLOT)


def _key(w, coords):
    identity = w._workspace_identity_key(coords)
    return w._workspace_pending_conflict_key(identity, coords), identity


def _create():
    w = _make_window()
    cat, coords = _coords(w)
    key, identity = _key(w, coords)
    artifact = os.path.join(_DB_DIR, "recovery", f"fresh-{_SID}.json")
    os.makedirs(os.path.dirname(artifact), exist_ok=True)
    with open(artifact, "w", encoding="utf-8") as fh:
        json.dump({"reason": "T1499_FRESH_ARTIFACT"}, fh)
    registry = w.data.get("workspace_pending_conflicts")
    if not isinstance(registry, dict):
        registry = w.data["workspace_pending_conflicts"] = {}
    registry[key] = {
        "schema_version": 1,
        "coords": [cat, False, _SLOT],
        "identity": list(identity),
        "profile_id": int(w.state.profile_id),
        "base_text": "BASE",
        "local_text": _LOCAL,
        "remote_text": _REMOTE,
        "base_revision": w._workspace_view_revision(coords),
        "artifact": artifact,
        "digest": "f" * 64,
    }
    w.save_data_to_db(force=True)
    _retire(w)
    return {"key": key, "cat": cat, "slot": _SLOT, "artifact": artifact}


def _load():
    w = _make_window()
    w._workspace_restore_from_settings()
    _APP.processEvents()
    registry = w.data.get("workspace_pending_conflicts") or {}
    key = next(iter(registry), None)
    if key is None:
        raise AssertionError("fresh process lost the durable conflict registry")
    record = registry[key]
    coords = (str(record["coords"][0]), bool(record["coords"][1]),
              int(record["coords"][2]))
    cat = coords[0]
    # Leave the conflicted Silo unopened at first: registry must be intact.
    assert key in registry
    assert os.path.isfile(record["artifact"])
    w._switch_to_slot(_SLOT, initial=True)
    _APP.processEvents()
    doc = w.text_area.document()
    conflict = getattr(doc, "_fastprompter_ime_conflict", None)
    assert isinstance(conflict, dict), "fresh process did not attach the lock"
    assert conflict["local_text"] == _LOCAL
    assert conflict["pending"]["text"] == _REMOTE
    assert doc.toPlainText() == _REMOTE
    assert w._workspace_resolve_durable_conflict(
        key, "remote", confirmed=True) is True
    assert w.data["temp_presets_all"][cat][_SLOT] == _REMOTE
    w.save_data_to_db(force=True)
    _retire(w)
    return {"key": key}


def _dialog_load():
    """Resolve the reloaded conflict through the real review dialog."""
    from PyQt6.QtCore import QTimer
    from PyQt6.QtWidgets import QMessageBox

    from fastprompter.ui.conflict_review_dialog import ConflictReviewDialog

    w = _make_window()
    w._workspace_restore_from_settings()
    _APP.processEvents()
    registry = w.data.get("workspace_pending_conflicts") or {}
    key = next(iter(registry), None)
    if key is None:
        raise AssertionError("fresh process lost the durable conflict registry")
    Questions = QMessageBox.StandardButton

    class _Yes:
        @staticmethod
        def question(*a, **k):
            return Questions.Yes

    _old = QMessageBox.question
    QMessageBox.question = _Yes.question
    seen = {"dialog": False}

    def interact():
        dialog = QApplication.activeModalWidget()
        if not isinstance(dialog, ConflictReviewDialog):
            dialog = next((x for x in QApplication.topLevelWidgets()
                           if isinstance(x, ConflictReviewDialog)
                           and x.isVisible()), None)
        seen["dialog"] = isinstance(dialog, ConflictReviewDialog)
        if isinstance(dialog, ConflictReviewDialog):
            dialog._keep_remote()

    QTimer.singleShot(0, interact)
    try:
        resolved = w.open_conflict_review_dialog()
    finally:
        QMessageBox.question = _old
    if not seen["dialog"]:
        raise AssertionError("review dialog never entered its event loop")
    if resolved is not True:
        raise AssertionError("reloaded record could not be confirmed")
    if key in (w.data.get("workspace_pending_conflicts") or {}):
        raise AssertionError("resolution did not clear the durable record")
    w.save_data_to_db(force=True)
    _retire(w)
    return {"key": key}


def _resolution_artifacts():
    """Every published resolution payload in this disposable profile."""
    root = os.path.join(_DB_DIR, "recovery")
    found = []
    try:
        names = os.listdir(root)
    except OSError:
        return found
    for name in names:
        path = os.path.join(root, name)
        try:
            with open(path, encoding="utf-8") as fh:
                payload = json.load(fh)
        except (OSError, ValueError):
            continue
        if isinstance(payload, dict) and payload.get(
                "reason") == "WORKSPACE_DURABLE_CONFLICT_RESOLVED":
            found.append(payload)
    return found


def _resolve_crash():
    """Choose Local and die BEFORE the ordinary autosave commits anything.

    This is the durability boundary: ``True`` means the resolution is the
    in-memory authority and the evidence artifact exists. The SQLite registry
    still holds the pending record, so the next process must treat the
    conflict as unresolved rather than silently applying a half-committed
    decision.
    """
    w = _make_window()
    w._workspace_restore_from_settings()
    _APP.processEvents()
    registry = w.data.get("workspace_pending_conflicts") or {}
    key = next(iter(registry), None)
    if key is None:
        raise AssertionError("fresh process lost the durable conflict registry")
    w._switch_to_slot(_SLOT, initial=True)
    _APP.processEvents()
    resolved = w._workspace_resolve_durable_conflict(
        key, "local", chosen_text=_LOCAL, confirmed=True)
    if resolved is not True:
        raise AssertionError("reviewed local resolution did not apply")
    payloads = _resolution_artifacts()
    if not any(p.get("chosen_text") == _LOCAL for p in payloads):
        raise AssertionError("resolution evidence was not published before exit")
    # Abrupt process death: no teardown, no autosave, no save-on-close.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(17)


def _verify_crash():
    """The old process died before its autosave: the conflict must survive."""
    w = _make_window()
    w._workspace_restore_from_settings()
    _APP.processEvents()
    registry = w.data.get("workspace_pending_conflicts") or {}
    key = next(iter(registry), None)
    if key is None:
        raise AssertionError(
            "an uncommitted resolution was applied durably: pending record lost")
    record = registry[key]
    assert record["local_text"] == _LOCAL
    assert record["remote_text"] == _REMOTE
    payloads = [p for p in _resolution_artifacts()
                if p.get("conflict_key") == key]
    if not payloads:
        raise AssertionError("the chosen text is not recoverable after the crash")
    payload = payloads[-1]
    if payload.get("choice") != "local" or payload.get("chosen_text") != _LOCAL:
        raise AssertionError("resolution evidence does not name the chosen text")
    if payload.get("local_text") != _LOCAL:
        raise AssertionError("evidence lost the unsaved local version")
    if payload.get("remote_text") != _REMOTE:
        raise AssertionError("evidence lost the accepted remote version")
    w._switch_to_slot(_SLOT, initial=True)
    _APP.processEvents()
    conflict = getattr(w.text_area.document(), "_fastprompter_ime_conflict", None)
    if not isinstance(conflict, dict):
        raise AssertionError("recovered conflict did not re-attach to the view")
    if conflict["local_text"] != _LOCAL:
        raise AssertionError("recovered local version is not the crashed one")
    _retire(w)
    return {"key": key, "unresolved": True}


def _verify():
    w = _make_window()
    w._workspace_restore_from_settings()
    _APP.processEvents()
    registry = w.data.get("workspace_pending_conflicts") or {}
    assert not registry, f"resolved conflict came back: {list(registry)}"
    w._switch_to_slot(_SLOT, initial=True)
    _APP.processEvents()
    assert getattr(w.text_area.document(), "_fastprompter_ime_conflict",
                   None) is None
    _retire(w)
    return {"resolved": True}


if __name__ == "__main__":
    phase = sys.argv[1]
    result = {"create": _create, "load": _load, "dialog_load": _dialog_load,
              "resolve_crash": _resolve_crash, "verify_crash": _verify_crash,
              "verify": _verify}[phase]()
    print(json.dumps(result))
