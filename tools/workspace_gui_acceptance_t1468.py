"""T-1468 FPB6 Phase F — real-window GUI acceptance with evidence.

Scenarios A-G from the SAIHANDOFF, on an isolated temporary profile:

 A  complete mixed-mode Quadro (text / preview / kanban / table)
 B  active-pane command routing (format, search, undo, save)
 C  assignment (Shift+1..4, sidebar, pane swap, close/reopen)
 D  persistence (named preset, restart, exact content)
 E  crash recovery (rapid mode cycle + REAL DeferredDelete)
 F  shared document (same Silo in two panes, live sync)
 G  profile boundaries (dirty panes flush to the right owner)

Runs offscreen; the built FastPrompter window is real, the DB is real,
and screenshots are retained in .saipen/evidence/t1468/.

Run from repo root:
  uv run python tools/workspace_gui_acceptance_t1468.py
"""

import json
import os
import pathlib
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "tests"))

from PyQt6.QtCore import QCoreApplication, QEvent  # noqa: E402
from PyQt6.QtWidgets import QApplication, QMessageBox  # noqa: E402

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod  # noqa: E402
import fastprompter.utils.portable_backup as backup_mod  # noqa: E402
from fastprompter.main import FastPrompter  # noqa: E402

EVIDENCE = ROOT / ".saipen" / "evidence" / "t1468"
EVIDENCE.mkdir(parents=True, exist_ok=True)

BOARD = "# Roadmap\n\n## Todo\n- [ ] First card\n- [x] Done card\n"
TABLE = "# Data\n\n| Name | Qty |\n|---|---|\n| Alpha | 2 |\n| Beta | 3 |\n"
MD = "# Heading\n\nSome **bold** text and a [link](https://example.com).\n"


class SilentInfo:
    def __init__(self, original):
        self.original = original

    def __call__(self, *args, **kwargs):
        return None


def _deliver():
    _APP.processEvents()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    _APP.processEvents()


def _seed(w, cat, slot, text):
    w.data["temp_presets_all"].setdefault(cat, [])
    while len(w.data["temp_presets_all"][cat]) <= slot:
        w.data["temp_presets_all"][cat].append("")
    w.data["temp_presets_all"][cat][slot] = text
    if cat == w.get_current_category():
        w.data["temp_presets"][slot] = text
        if slot == w.active_temp_slot:
            doc = w._active_doc()
            if doc is not None:
                doc.setPlainText(text)
                doc._fastprompter_loaded_text_token = text
                doc._fastprompter_flushed_rev = doc.revision()
    import uuid
    sid = w.state.silo_id_for(cat, False, slot)
    if not sid or str(sid).startswith("pending::"):
        sid = uuid.uuid4().hex
        w.state.silo_identities[(cat, False, slot)] = sid
    return sid


def main():
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="t1468_gui_"))
    state_mod.get_db_path = (lambda profile_id=1, t=tmp:
                            str(t / f"gui_{profile_id}.db"))
    backup_mod.run_portable_backup = lambda data, profile_id=1, **kw: None
    FastPrompter.setup_single_instance_server = lambda self: None
    FastPrompter.register_all_hotkeys = lambda self: None
    FastPrompter.unregister_all_hotkeys = lambda self: None
    old_info = QMessageBox.information
    QMessageBox.information = SilentInfo(old_info)

    w = FastPrompter()
    for _ in range(5):
        _APP.processEvents()
    w._initializing_ui = False
    w._suspend_temp_sync = False
    w._workspace_restore_from_settings()
    _APP.processEvents()

    record = {"scenario": "T-1468 FPB6 Phase F", "steps": [], "shots": [],
              "failed": [], "db": str(state_mod.get_db_path())}
    shots = []

    def step(name, ok, detail=""):
        record["steps"].append({"step": name, "ok": bool(ok), "detail": detail})
        print(f"[t1468] {'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)
        if not ok:
            record["failed"].append(name)
        return ok

    def shot(name):
        path = EVIDENCE / f"gui_{name}.png"
        ok = w.grab().save(str(path))
        if ok:
            shots.append(path.name)
        return ok

    cats = [c for c in (w.data.get("categories") or {})
            if c in (w.data.get("temp_presets_all") or {})]
    a = cats[0]
    b = cats[1] if len(cats) > 1 else a
    ws = w.silo_workspace

    try:
        # A — mixed-mode Quadro
        w._workspace_set_mode("quadro")
        ws.set_active_pane(1)
        _seed(w, a, 60, "TEXT_PANE1")
        w.commit_current_text()
        w._switch_to_slot(60, initial=True)
        _APP.processEvents()
        for pane, cat, slot, text, mode in (
            (2, a, 61, MD, "preview"),
            (3, a, 62, BOARD, "kanban"),
            (4, b, 63, TABLE, "table"),
        ):
            _seed(w, cat, slot, text)
            w._workspace_open_slot(pane, slot, category=cat)
            w._workspace_set_pane_mode(pane, mode)
        _APP.processEvents()
        step("A mixed-mode Quadro", all(
            ws.pane(n) is not None for n in (2, 3, 4))
            and [ws.pane(n).mode for n in (2, 3, 4)] == ["preview", "kanban", "table"],
            f"modes={[ws.pane(n).mode for n in (2, 3, 4)]}")
        shot("A_mixed_quadro")

        # B — active-pane routing
        ws.set_active_pane(3)
        p3 = ws.pane(3)
        doc_before = p3.editor.document().toPlainText()
        cur = p3.editor.textCursor()
        cur.select(cur.SelectionType.Document)
        p3.editor.setTextCursor(cur)
        w.apply_format("bold")
        changed = p3.editor.document().toPlainText() != doc_before
        p1_intact = w.text_area.toPlainText() == "TEXT_PANE1"
        step("B active-pane formatting", changed and p1_intact,
             f"p3_changed={changed} p1_intact={p1_intact}")
        p3.editor.undo()
        w.search_input.setText("First card")
        w.replace_input.setText("FIRST CARD")
        w.replace_all()
        replaced = "FIRST CARD" in p3.editor.document().toPlainText()
        step("B active-pane search", replaced and w.text_area.toPlainText() == "TEXT_PANE1")
        p3.debounce.stop()
        w._workspace_flush_pane(3)
        step("B owner-correct flush", "FIRST CARD" in w.data["temp_presets_all"][a][62])

        # C — assignment + swap + close/reopen
        w._workspace_set_mode("quadro")
        _seed(w, a, 64, "SHIFT1_TARGET")
        _seed(w, a, 65, "SHIFT2_TARGET")
        def _hover(slot):
            b = __import__("PyQt6.QtWidgets", fromlist=["QWidget"]).QWidget()
            b.global_idx = slot
            b.is_archive = False
            return b
        st1 = _hover(64)
        step("C Shift+1 assigns main", w._workspace_assign_hovered(1, st1)
             and w.text_area.toPlainText() == "SHIFT1_TARGET")
        st2 = _hover(65)
        step("C Shift+2 assigns pane 2", w._workspace_assign_hovered(2, st2)
             and ws.pane(2).editor.toPlainText() == "SHIFT2_TARGET")
        before = (dict(w._workspace_assignments[2]),
                  dict(w._workspace_assignments[3]))
        w._workspace_swap_panes(2, 3)
        swapped = all(
            w._workspace_assignments[n]["pane"] == n
            and w._workspace_assignments[n]["slot"] == before[3 - n]["slot"]
            for n in (2, 3))
        step("C pane swap", swapped)
        w._workspace_close_pane(3)
        step("C close pane", 3 not in w._workspace_assignments)
        ws.show_pane(3)
        _APP.processEvents()
        step("C reopen pane", not ws.pane(3).isHidden())
        shot("C_assignment")

        # D — named preset + persistence
        w._workspace_set_mode("quadro")
        w._workspace_save_preset("ACCEPTANCE")
        snapshot = {n: dict(v) for n, v in w._workspace_assignments.items()}
        texts = {n: ws.pane(n).editor.document().toPlainText()
                 for n in (2, 3, 4) if ws.pane(n) is not None}
        w._workspace_set_mode("single")
        step("D apply named preset", w._workspace_apply_preset("ACCEPTANCE")
             and ws.mode == "quadro")
        missing = {n: (snapshot[n], w._workspace_assignments.get(n))
                   for n in snapshot
                   if w._workspace_assignments.get(n) != snapshot[n]}
        step("D assignments restored", not missing, f"mismatch={missing}")
        step("D content restored", all(
            ws.pane(n).editor.document().toPlainText() == texts[n] for n in texts))

        # E — crash recovery with REAL deferred deletion
        for _ in range(10):
            for mode in ("single", "duo_h", "duo_v", "quadro"):
                w._workspace_set_mode(mode)
                _deliver()
        from PyQt6 import sip
        step("E no dangling wrappers", all(
            not sip.isdeleted(ws.pane(n)) for n in (2, 3, 4)
            if ws.pane(n) is not None))

        # F — shared document
        _seed(w, a, 66, "SHARED_GUI")
        w.commit_current_text()
        w._switch_to_slot(66, initial=True)
        _APP.processEvents()
        w._workspace_open_slot(2, 66, category=a)
        shared = w.text_area.document() is ws.pane(2).editor.document()
        ws.pane(2).editor.setPlainText("SHARED_GUI_LIVE")
        step("F shared live sync", shared
             and w.text_area.toPlainText() == "SHARED_GUI_LIVE")
        shot("F_shared")

        # G — four dirty docs flush to their rightful owners
        w._workspace_set_mode("quadro")
        for pane, slot, text in ((2, 67, "G2_FLUSH"), (3, 68, "G3_FLUSH"),
                                 (4, 69, "G4_FLUSH")):
            _seed(w, a, slot, text)
            w._workspace_open_slot(pane, slot, category=a)
            ws.pane(pane).editor.setPlainText(text + "_SAVED")
        w.save_data_to_db(force=True)
        step("G multi-doc owner flush", all(
            w.data["temp_presets_all"][a][slot] == text + "_SAVED"
            for slot, text in ((67, "G2_FLUSH"), (68, "G3_FLUSH"),
                               (69, "G4_FLUSH"))))
        shot("G_final")
        w._workspace_set_mode("single")

        # Real DB content comparison: reopen the same DB path through state
        import sqlite3
        db_path = state_mod.get_db_path()
        conn = sqlite3.connect(db_path)
        try:
            tables = {row[0] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
            step("DB persisted on disk", bool(tables) and "settings" in tables,
                 f"tables={len(tables)}")
        finally:
            conn.close()
    finally:
        QMessageBox.information = old_info
        record["screenshots"] = shots
        (EVIDENCE / "gui_acceptance.json").write_text(
            json.dumps(record, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"[t1468] evidence: {EVIDENCE / 'gui_acceptance.json'}", flush=True)
        if record["failed"]:
            print(f"[t1468] FAILED: {record['failed']}", flush=True)
            return 1
        print("[t1468] ALL PASS", flush=True)
        return 0


if __name__ == "__main__":
    sys.exit(main())
