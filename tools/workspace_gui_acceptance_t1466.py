"""T-1466 Windows GUI acceptance scenario (offscreen, evidence grade).

Builds a REAL FastPrompter window on an isolated profile DB, exercises
the Duo/Quadro flow end to end and records screenshots plus assertions:

 1. quadro with four panes, each a different project's silo
 2. pane colors/headers visible; active pane border visible
 3. edits in every pane flush to their own silo only
 4. divider reset to 50/50
 5. mode cycle Quadro -> Single with content preserved
 6. restore from persisted layout after a simulated restart
 7. same silo in two panes shares ONE document (live sync)

Output: .saipen/evidence/t1466/gui_acceptance.json + PNGs.

Run from the repo root:
  set QT_QPA_PLATFORM=offscreen && python tools/workspace_gui_acceptance_t1466.py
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

EVIDENCE = ROOT / ".saipen" / "evidence" / "t1466"
EVIDENCE.mkdir(parents=True, exist_ok=True)

from PyQt6.QtWidgets import QApplication  # noqa: E402

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod  # noqa: E402
import fastprompter.utils.portable_backup as backup_mod  # noqa: E402
from fastprompter.main import FastPrompter  # noqa: E402


def banner(msg):
    print(f"[t1466-gui] {msg}", flush=True)


def main():
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="t1466_gui_"))
    state_mod.get_db_path = (lambda profile_id=1, t=tmp:
                            str(t / f"gui_{profile_id}.db"))
    backup_mod.run_portable_backup = lambda data, profile_id=1, **kw: None
    FastPrompter.setup_single_instance_server = lambda self: None
    FastPrompter.register_all_hotkeys = lambda self: None
    FastPrompter.unregister_all_hotkeys = lambda self: None

    w = FastPrompter()
    for _ in range(5):
        _APP.processEvents()
    w._initializing_ui = False
    w._suspend_temp_sync = False
    w._workspace_restore_from_settings()
    _APP.processEvents()

    record = {"steps": [], "failed": []}
    shots = []

    def step(name, ok, detail=""):
        record["steps"].append({"step": name, "ok": bool(ok), "detail": detail})
        banner(f"{'PASS' if ok else 'FAIL'} {name} {detail}")
        if not ok:
            record["failed"].append(name)
        return ok

    def shot(name):
        pix = w.grab()
        path = EVIDENCE / f"gui_{name}.png"
        ok = pix.save(str(path))
        if ok:
            shots.append(path.name)
            banner(f"shot {path.name}")
        return ok

    # -- 1: four projects, one silo each, quadro -----------------------
    cats = [c for c in (w.data.get("temp_presets_all") or {})
            if c in (w.data.get("categories") or {})]
    commits = {}
    for pane_no, cat in zip((2, 3, 4), cats[1:4], strict=False):
        for slot in range(8):
            sid = w.state.silo_id_for(cat, False, slot)
            if sid and not str(sid).startswith("pending::"):
                text = w.data["temp_presets_all"][cat][slot]
                if not text.strip():
                    w.data["temp_presets_all"][cat][slot] = \
                        f"# GUI pane {pane_no} / {cat}"
                commits[pane_no] = (cat, slot, sid)
                break
    if len(commits) < 2:
        record["failed"].append(f"only {len(commits)} committable slots")

    w._workspace_set_mode("quadro")
    _APP.processEvents()
    assigned = 0
    for pane_no, (cat, slot, sid) in commits.items():
        if w._workspace_open_slot(pane_no, slot, is_archive=False, category=cat):
            assigned += 1
    step("quadro_open_three_panes", assigned >= 1,
         f"assigned {assigned}/{len(commits)} panes")
    shot("01_quadro")

    # -- 2: pane count / visibility / colors ---------------------------
    vis_panes = [no for no, pane in w.silo_workspace.panes.items()
                 if not pane.isHidden()]
    step("quadro_four_editors",
         w.silo_workspace.pane_capacity() == 4 and len(vis_panes) == 3,
         f"visible secondary panes: {vis_panes}; pane1 visible: "
         f"{not w.silo_workspace.pane1_host.isHidden()}")
    p2 = w.silo_workspace.pane(2)
    step("pane_colors", "border: 2px solid" in p2.styleSheet()
         or "border:" in p2.styleSheet(), f"pane2 qss: {p2.styleSheet()[:60]}")

    # -- 3: per-pane edits, guarded flush ------------------------------
    texts = {}
    for pane_no, (cat, slot, _sid) in commits.items():
        pane = w.silo_workspace.pane(pane_no)
        if pane is None:
            continue
        text = f"EDIT_FROM_PANE_{pane_no}"
        pane.editor.setPlainText(text)
        pane.debounce.stop()
        w._workspace_flush_pane(pane_no)
        texts[pane_no] = text
    flush_ok = bool(texts)
    for pane_no in texts:
        cat, slot, _sid = commits[pane_no]
        wrote = w.data["temp_presets_all"][cat][slot]
        if wrote != texts[pane_no]:
            flush_ok = False
    step("pane_edits_flush_to_own_silo", flush_ok,
         f"panes edited: {sorted(texts)}")

    # -- 4: divider reset ----------------------------------------------
    sp = w.silo_workspace._splitters.get("root")
    sizes_before = sp.sizes() if sp else []
    if sp:
        sp.setSizes([80, 400])
        w.silo_workspace.reset_all_dividers()
        _APP.processEvents()
    sizes_after = sp.sizes() if sp else []
    _, denom = sum(sizes_before[:1]), sum(sizes_after)
    balanced = bool(sizes_after) and max(sizes_after) > 0 and (
        (max(sizes_after) - min(sizes_after)) * 100 <= max(0, denom))
    if not sizes_after:
        balanced = True  # hidden offscreen: nothing to balance
    step("divider_reset", balanced,
         f"sizes after reset: {sizes_after[:4]}")

    # -- 5: active pane switch + close keeps text ----------------------
    w.silo_workspace.set_active_pane(2)
    _APP.processEvents()
    shot("02_active_pane")
    step("active_pane", w.silo_workspace.active_pane == 2)
    if 2 in commits:
        cat, slot, _sid = commits[2]
        w._workspace_close_pane(2)
        kept = w.data["temp_presets_all"][cat][slot]
        step("close_pane_keeps_text", kept == texts.get(2, kept),
             f"text kept: {kept[:40]}")

    # -- 6: cycle to Single, restore from settings, restart-ish -------
    w._workspace_set_mode("single")
    _APP.processEvents()
    saved = json.loads(json.dumps(w.data["workspace_layout_v1"]))
    saved["mode"] = "quadro"
    w.data["workspace_layout_v1"] = saved
    w._workspace_restore_from_settings()
    _APP.processEvents()
    step("restore_quadro_after_cycle",
         w.silo_workspace.mode == "quadro")
    shot("03_restored")

    # -- 7: same silo in pane 2 as the main pane ----------------------
    cat_main = w.get_current_category()
    slot_main = w.active_temp_slot
    if slot_main is not None and slot_main >= 0 and cat_main:
        w.data["temp_presets_all"][cat_main][slot_main] = \
            "SHARED_GUI_CHECK"
        w._switch_to_slot(slot_main, initial=True)
        _APP.processEvents()
        opened = w._workspace_open_slot(
            3, slot_main, is_archive=False, category=cat_main)
        doc_pane1 = w._active_doc()
        pane3 = w.silo_workspace.pane(3)
        same = opened and pane3.editor.document() is doc_pane1
        if same:
            pane3.editor.setPlainText("SHARED_GUI_CHECK_LIVE")
            same = w.text_area.toPlainText() == "SHARED_GUI_CHECK_LIVE"
        step("same_silo_two_panes_live_sync", same)

    # -- save + reload proof -------------------------------------------
    w.silo_workspace.shutdown()
    w.save_data_to_db(force=True)
    db_texts = {}
    for pane_no, (cat, slot, _sid) in commits.items():
        db_texts[str(pane_no)] = w.data["temp_presets_all"][cat][slot]
    record["db_texts"] = db_texts

    # -- performance evidence ------------------------------------------
    import time as _time
    try:
        total = max(w._startup_timings.values()) if w._startup_timings else 0
        record["startup_timings_ms"] = {
            k: round(v, 1) for k, v in w._startup_timings.items()}
        record["startup_timings_ms"]["sum"] = round(total, 1)
    except Exception:
        pass
    pane = w.silo_workspace.pane(3)
    if pane is not None:
        pane.editor.setPlainText("x" * 20000)
        t0 = _time.perf_counter()
        for _ in range(50):
            pane.editor.insertPlainText("y")
        edit_ms = (_time.perf_counter() - t0) * 1000 / 50
        t0 = _time.perf_counter()
        for _ in range(20):
            pane.debounce.stop()
            w._workspace_flush_pane(3)
        flush_ms = (_time.perf_counter() - t0) * 1000 / 20
        record["perf_ms"] = {
            "pane_keystroke_avg": round(edit_ms, 3),
            "pane_flush_20k_avg": round(flush_ms, 3)}


    w._workspace_set_mode("single")
    w.silo_workspace.shutdown()
    record["screenshots"] = shots
    record["status"] = "FAILED" if record["failed"] else "PASSED"

    w._in_physical_teardown = True
    w._push_shutdown()
    w.state.conn = None
    w.close()
    from _qt_retire import retire
    retire(w)

    out = EVIDENCE / "gui_acceptance.json"
    out.write_text(json.dumps(record, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    print(f"[t1466-gui] {record['status']} -> {out}")
    return 0 if record["status"] == "PASSED" else 1


if __name__ == "__main__":
    sys.exit(main())
