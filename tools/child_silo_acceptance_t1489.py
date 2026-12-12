"""T-1489 Native Windows & Offscreen Child Silo Acceptance Harness.

Exercises Scenarios A..G from
SAIHANDOFF-FASTPROMPTER-CHILD-SILO-POST-CLOSURE-CORRECTION-REAL-2.md against a
real FastPrompter window on a disposable temporary SQLite profile, using real
Qt UI event delivery, real debounce timers (no manual cache_current_text calls
in live-debounce scenarios), and a fresh child Python process restart.

Writes task-specific evidence and screenshots into .saipen/evidence/t1489/.
"""

import hashlib
import json
import os
import pathlib
import platform
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

EVIDENCE_DIR = ROOT / ".saipen" / "evidence" / "t1489"
EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)

from PyQt6.QtCore import Qt, QTimer  # noqa: E402
from PyQt6.QtGui import QContextMenuEvent, QGuiApplication  # noqa: E402
from PyQt6.QtTest import QTest  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMenu  # noqa: E402

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod  # noqa: E402
import fastprompter.utils.portable_backup as backup_mod  # noqa: E402
from fastprompter.main import FastPrompter  # noqa: E402


def wait_until(predicate, timeout_ms=3500, step_ms=20):
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        _APP.processEvents()
        if predicate():
            return True
        QTest.qWait(step_ms)
    _APP.processEvents()
    return bool(predicate())


def file_sha256(path):
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def visible_slots(w):
    return [b.global_idx for b in w.silo_buttons if not b.isHidden()]


def button_for(w, slot):
    for b in w.silo_buttons:
        if getattr(b, "global_idx", -1) == slot and not b.isHidden():
            return b
    return None


def make_window(db_path):
    state_mod.get_db_path = lambda profile_id=1, p=str(db_path): p
    backup_mod.run_portable_backup = lambda data, profile_id=1, **kw: None
    for name in (
        "setup_single_instance_server",
        "register_all_hotkeys",
        "unregister_all_hotkeys",
    ):
        setattr(FastPrompter, name, lambda self, *a, **k: None)
    w = FastPrompter()
    w.data["new_silo_paste_clipboard"] = "False"
    w.show()
    for _ in range(8):
        _APP.processEvents()
    w._initializing_ui = False
    w._suspend_temp_sync = False
    for tname in ("auto_save_timer", "_sync_push_timer", "_typo_timer", "_code_run_debounce"):
        t = getattr(w, tname, None)
        if t is not None:
            t.stop()
    return w


def close_window(w, save=True):
    if save:
        w.save_data_to_db()
    for tname in (
        "auto_save_timer", "topmost_timer", "_cache_timer",
        "_typo_timer", "_sync_push_timer", "_code_run_debounce",
        "_silo_resize_debounce_timer",
    ):
        t = getattr(w, tname, None)
        if t is not None:
            t.stop()
    ws = getattr(w, "silo_workspace", None)
    if ws is not None:
        ws.shutdown()
    service = getattr(w, "limit_service", None)
    if service is not None:
        service.shutdown()
    w._in_physical_teardown = True
    try:
        w._push_shutdown()
    except Exception:
        pass
    if getattr(w, "state", None) is not None:
        try:
            if getattr(w.state, "conn", None) is not None:
                w.state.conn.close()
        except Exception:
            pass
        w.state.conn = None
    w.close()
    _APP.processEvents()
    from PyQt6.QtCore import QEvent
    w.deleteLater()
    QApplication.sendPostedEvents(w, QEvent.Type.DeferredDelete)
    _APP.processEvents()


def run_child_process_restart(db_path, cat, child_slot, expected_id, qt_platform):
    probe = f"""
import json, os, sys, time
os.environ["QT_QPA_PLATFORM"] = {qt_platform!r}
sys.path.insert(0, {str(ROOT / "src")!r})
from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtTest import QTest
from PyQt6.QtCore import Qt
app = QApplication([])
import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter
state_mod.get_db_path = lambda profile_id=1: {str(db_path)!r}
backup_mod.run_portable_backup = lambda data, profile_id=1, **kw: None
for n in ("setup_single_instance_server", "register_all_hotkeys", "unregister_all_hotkeys"):
    setattr(FastPrompter, n, lambda self, *a, **k: None)
w = FastPrompter()
w.show()
for _ in range(8):
    app.processEvents()
w._initializing_ui = False
for tname in ("auto_save_timer", "_sync_push_timer", "_typo_timer", "_code_run_debounce"):
    t = getattr(w, tname, None)
    if t is not None:
        t.stop()
w._switch_to_slot({child_slot})
app.processEvents()
btn = next((b for b in w.silo_buttons if getattr(b, "global_idx", -1) == {child_slot} and not b.isHidden()), None)
before_label = btn.full_name if btn else None
before_text = w.text_area.toPlainText()
silo_id = w.state.silo_id_for({cat!r}, False, {child_slot})
hierarchy = dict(w.data.get("silo_children") or {{}})

# Continue typing at end of document in the restarted process and wait for real debounce
w.text_area.setFocus()
cur = w.text_area.textCursor()
cur.movePosition(cur.MoveOperation.End)
w.text_area.setTextCursor(cur)
QTest.keyClick(w.text_area, Qt.Key.Key_Space)
QTest.keyClicks(w.text_area, "Restarted")
after_label = None
deadline = time.monotonic() + 3.5
while time.monotonic() < deadline:
    app.processEvents()
    b2 = next((b for b in w.silo_buttons if getattr(b, "global_idx", -1) == {child_slot} and not b.isHidden()), None)
    if b2 and "Restarted" in (b2.full_name or ""):
        after_label = b2.full_name
        break
    QTest.qWait(20)
w.save_data_to_db()
shot_path = {str(EVIDENCE_DIR / "t1489_scenario_f_restarted.png")!r}
shot_ok = bool(w.grab().save(shot_path))
for tname in ("auto_save_timer", "topmost_timer", "_cache_timer", "_typo_timer", "_sync_push_timer", "_code_run_debounce", "_silo_resize_debounce_timer"):
    t = getattr(w, tname, None)
    if t is not None:
        t.stop()
ws = getattr(w, "silo_workspace", None)
if ws is not None:
    ws.shutdown()
w._in_physical_teardown = True
try:
    w._push_shutdown()
except Exception:
    pass
if getattr(w, "limit_service", None):
    w.limit_service.shutdown()
if getattr(w, "state", None) and getattr(w.state, "conn", None):
    w.state.conn.close()
    w.state.conn = None
w.close()
app.processEvents()
from PyQt6.QtCore import QEvent
w.deleteLater()
QApplication.sendPostedEvents(w, QEvent.Type.DeferredDelete)
app.processEvents()
del w
print(json.dumps({{
    "platform": QGuiApplication.platformName(),
    "before_label": before_label,
    "before_text": before_text,
    "after_label": after_label,
    "silo_id": silo_id,
    "expected_id": {expected_id!r},
    "hierarchy": {{str(k): list(v) for k, v in hierarchy.items()}},
    "shot_ok": shot_ok,
}}), flush=True)
"""
    res = subprocess.run(
        [sys.executable, "-c", probe],
        capture_output=True,
        text=True,
        timeout=45,
    )
    if res.returncode != 0:
        return {"ok": False, "returncode": res.returncode, "stderr": res.stderr, "stdout": res.stdout}
    lines = [ln for ln in res.stdout.strip().splitlines() if ln.strip()]
    data = json.loads(lines[-1])
    data["ok"] = True
    return data


def main():
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="t1489_accept_"))
    db = tmp / "t1489_accept.db"
    qt_platform = QGuiApplication.platformName()
    record = {
        "ticket": "T-1489",
        "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "qt_platform": qt_platform,
        "native_gui": qt_platform == "windows",
        "main_py_sha256": file_sha256(ROOT / "src" / "fastprompter" / "main.py"),
        "steps": [],
        "failed": [],
        "screenshots": [],
    }

    def step(name, ok, detail=""):
        record["steps"].append({"step": name, "ok": bool(ok), "detail": str(detail)})
        print(f"{'PASS' if ok else 'FAIL'} {name}: {detail}", flush=True)
        if not ok:
            record["failed"].append(name)

    def shot(w, filename):
        path = EVIDENCE_DIR / filename
        if w.grab().save(str(path)):
            record["screenshots"].append({
                "file": filename,
                "bytes": path.stat().st_size,
                "sha256": file_sha256(path),
            })

    w = make_window(db)
    cat = w.get_current_category()
    try:
        # Seed clean disposable silos while preserving category dict aliases
        w.data["temp_presets"][:] = [f"Top Silo {i}" for i in range(10)]
        w.data["silo_children"].clear()
        w.data["pinned_silos"][:] = []
        w.data["silo_collapsed"][:] = []
        w.data["silo_links"].clear()
        w._hierarchy_cache = None
        w._hierarchy_cache_key = None
        w.refresh_temp_presets()
        w._switch_to_slot(0, initial=True)
        w.save_data_to_db()
        _APP.processEvents()

        # ---------------------------------------------------------------
        # Scenario A — Child live refresh via REAL context menu & debounce
        # ---------------------------------------------------------------
        parent_btn = button_for(w, 0)
        menu_state = {"clicked": False}

        def click_new_child():
            popup = QApplication.activePopupWidget()
            if isinstance(popup, QMenu):
                for act in popup.actions():
                    txt = act.text() or ""
                    if "New Child Silo" in txt or ("↳" in txt and "Children" not in txt):
                        rect = popup.actionGeometry(act)
                        menu_state["clicked"] = True
                        QTest.mouseClick(popup, Qt.MouseButton.LeftButton, pos=rect.center())
                        return
                popup.close()

        QTimer.singleShot(30, click_new_child)
        center = parent_btn.rect().center()
        QApplication.sendEvent(
            parent_btn,
            QContextMenuEvent(QContextMenuEvent.Reason.Mouse, center, parent_btn.mapToGlobal(center)),
        )
        _APP.processEvents()
        child_slot = w.active_temp_slot
        step(
            "scenario_a_real_context_menu_child",
            menu_state["clicked"] and child_slot in (w.data["silo_children"].get(0) or []),
            f"clicked={menu_state['clicked']} child_slot={child_slot}",
        )

        w.text_area.setFocus()
        QTest.keyClicks(w.text_area, "Live Child One")
        ok_a1 = wait_until(
            lambda: (button_for(w, child_slot) is not None
                     and button_for(w, child_slot).full_name == "↳ 1.1: Live Child One"),
            timeout_ms=3500,
        )
        step("scenario_a_first_debounce", ok_a1, getattr(button_for(w, child_slot), "full_name", None))

        QTest.keyClick(w.text_area, Qt.Key.Key_Space)
        QTest.keyClicks(w.text_area, "Two")
        ok_a2 = wait_until(
            lambda: (button_for(w, child_slot) is not None
                     and button_for(w, child_slot).full_name == "↳ 1.1: Live Child One Two"),
            timeout_ms=3500,
        )
        step("scenario_a_second_debounce", ok_a2, getattr(button_for(w, child_slot), "full_name", None))
        shot(w, "t1489_scenario_a_child_live.png")

        # ---------------------------------------------------------------
        # Scenario B — Normal top-level Silo never gets child arrow
        # ---------------------------------------------------------------
        top_slot = 3  # shifted normal top-level silo
        w._switch_to_slot(top_slot)
        _APP.processEvents()
        w.text_area.setFocus()
        w.text_area.selectAll()
        QTest.keyClicks(w.text_area, "Ordinary Top Edit")
        ok_b = wait_until(
            lambda: (button_for(w, top_slot) is not None
                     and "Ordinary Top Edit" in button_for(w, top_slot).full_name),
            timeout_ms=3500,
        )
        b_label = getattr(button_for(w, top_slot), "full_name", "")
        step(
            "scenario_b_normal_silo_no_child_arrow",
            ok_b and not b_label.startswith("↳") and b_label.endswith(": Ordinary Top Edit"),
            b_label,
        )
        shot(w, "t1489_scenario_b_top_level.png")

        # ---------------------------------------------------------------
        # Scenario C — Synced Silo keeps link indicator after typing
        # ---------------------------------------------------------------
        sync_file = tmp / "synced_note.md"
        sync_slot = 4
        sync_cur = w.data["temp_presets"][sync_slot]
        sync_file.write_text(sync_cur, encoding="utf-8")
        links = w.data.setdefault("silo_links", {})
        w.data.setdefault("silo_links_all", {})[cat] = links
        links[str(sync_slot)] = os.path.abspath(str(sync_file))
        w._sync_last_applied[w._sync_baseline_key(sync_slot, os.path.abspath(str(sync_file)))] = (
            w._sync_side_digest(sync_cur)
        )
        w.refresh_temp_presets()
        w._switch_to_slot(sync_slot)
        _APP.processEvents()
        w.text_area.setFocus()
        w.text_area.selectAll()
        QTest.keyClicks(w.text_area, "Synced Edited")
        ok_c = wait_until(
            lambda: (button_for(w, sync_slot) is not None
                     and "Synced Edited" in button_for(w, sync_slot).full_name),
            timeout_ms=3500,
        )
        c_label = getattr(button_for(w, sync_slot), "full_name", "")
        step(
            "scenario_c_synced_silo_keeps_link",
            ok_c and c_label.endswith(" 🔗") and not c_label.startswith("↳"),
            c_label,
        )
        shot(w, "t1489_scenario_c_synced.png")

        # ---------------------------------------------------------------
        # Scenario D — Hierarchy: pinned parent, collapsed parent, Ctrl+Alt+NEW
        # ---------------------------------------------------------------
        w.data["pinned_silos"][:] = [0]
        w.data["silo_collapsed"][:] = [0]
        w._hierarchy_cache = None
        w._hierarchy_cache_key = None
        w.refresh_temp_presets()
        collapsed_hidden = child_slot not in visible_slots(w)
        w._switch_to_slot(0)
        _APP.processEvents()
        mods = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
        QTest.mouseClick(w.btn_new, Qt.MouseButton.LeftButton, mods)
        _APP.processEvents()
        second_child = w.active_temp_slot
        step(
            "scenario_d_pinned_collapsed_ctrl_alt_new_reveals_child",
            collapsed_hidden
            and second_child in visible_slots(w)
            and 0 not in w.data["silo_collapsed"]
            and w.silo_page == 0,
            f"hidden_before={collapsed_hidden} second_child={second_child} page={w.silo_page}",
        )

        # Locate original child ("Live Child One Two") after insertion shift
        orig_child = next(
            (i for i, t in enumerate(w.data["temp_presets"]) if t == "Live Child One Two"),
            None,
        )
        step("scenario_d_original_child_survived_shift", orig_child is not None, f"slot={orig_child}")

        # ---------------------------------------------------------------
        # Scenario E — Duo/Quadro Workspace pane indicators + ownership
        # ---------------------------------------------------------------
        w.silo_workspace.set_enabled(True)
        w.silo_workspace.set_mode("duo_h")
        w.save_data_to_db()
        orig_child_id = w.state.silo_id_for(cat, False, orig_child)
        opened_p2 = w._workspace_open_slot(2, orig_child, False, category=cat)
        w._switch_to_slot(orig_child)
        w.refresh_temp_presets()
        _APP.processEvents()
        w.text_area.setFocus()
        QTest.keyClick(w.text_area, Qt.Key.Key_Space)
        QTest.keyClicks(w.text_area, "Duo")
        ok_e = wait_until(
            lambda: (button_for(w, orig_child) is not None
                     and "Duo" in button_for(w, orig_child).full_name),
            timeout_ms=3500,
        )
        e_label = getattr(button_for(w, orig_child), "full_name", "")
        # Also verify Quadro transition preserves pane chip and ownership
        w.silo_workspace.set_mode("quadro")
        opened_p3 = w._workspace_open_slot(3, orig_child, False, category=cat)
        w.refresh_temp_presets()
        q_label = getattr(button_for(w, orig_child), "full_name", "")
        step(
            "scenario_e_duo_quadro_pane_indicators_and_ownership",
            opened_p2 and opened_p3 and ok_e and "⧉1,2" in e_label and e_label.startswith("↳ ")
            and "⧉1,2,3" in q_label and q_label.startswith("↳ "),
            f"duo={e_label!r} quadro={q_label!r}",
        )
        shot(w, "t1489_scenario_e_duo_quadro.png")

        # Save and close original window cleanly
        close_window(w, save=True)
        w = None

        # ---------------------------------------------------------------
        # Scenario F — Fresh process restart & continued live typing
        # ---------------------------------------------------------------
        sub = run_child_process_restart(db, cat, orig_child, orig_child_id, qt_platform)
        if sub.get("shot_ok"):
            sp = EVIDENCE_DIR / "t1489_scenario_f_restarted.png"
            record["screenshots"].append({
                "file": sp.name,
                "bytes": sp.stat().st_size,
                "sha256": file_sha256(sp),
            })
        ok_f = (
            sub.get("ok")
            and sub.get("before_text") == "Live Child One Two Duo"
            and sub.get("silo_id") == orig_child_id
            and sub.get("after_label") is not None
            and "Restarted" in sub.get("after_label", "")
            and sub.get("after_label", "").startswith("↳ ")
        )
        step("scenario_f_fresh_process_restart_and_live_refresh", ok_f, json.dumps(sub, ensure_ascii=False))

        # ---------------------------------------------------------------
        # Scenario G — Independent raw SQLite data integrity oracle
        # ---------------------------------------------------------------
        conn = sqlite3.connect(str(db))
        try:
            row = conn.execute(
                "SELECT content FROM temp_presets_v2 WHERE category=? AND slot=?",
                (cat, orig_child),
            ).fetchone()
            id_row = conn.execute(
                "SELECT silo_id FROM silo_identity_v1 WHERE category=? AND is_archive=0 AND slot=?",
                (cat, orig_child),
            ).fetchone()
            parent_row = conn.execute(
                "SELECT content FROM temp_presets_v2 WHERE category=? AND slot=?",
                (cat, 0),
            ).fetchone()
            step(
                "scenario_g_sqlite_content_and_stable_identity",
                (row is not None and row[0] == "Live Child One Two Duo Restarted"
                 and id_row is not None and id_row[0] == orig_child_id
                 and parent_row is not None and parent_row[0] == "Top Silo 0"),
                f"child_content={row[0] if row else None!r} silo_id={id_row[0] if id_row else None!r} parent={parent_row[0] if parent_row else None!r}",
            )
        finally:
            conn.close()
    finally:
        if w is not None:
            close_window(w, save=False)
        record["verdict"] = "PASS" if not record["failed"] else "FAIL"
        out = EVIDENCE_DIR / "acceptance.json"
        out.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"evidence: {out} platform={qt_platform} verdict={record['verdict']}", flush=True)
        if record["failed"]:
            sys.exit(1)


if __name__ == "__main__":
    main()
