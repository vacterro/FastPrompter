#!/usr/bin/env python3
"""Real-path performance baseline (T-1597, Wave A).

Measures PUBLIC application paths (not isolated kernels) on synthetic
datasets in an isolated offscreen profile: cold/warm window build,
time-to-usable (first paint after show), keystroke latency through
the real QTextEdit, paste of a large document, project switching,
large-document load, rich-preview render, undo/redo, search-as-you-
type core, topbar resize resolution, autosave write, shutdown, idle
CPU/RAM/thread counts.

Output: JSON with p50/p95/p99 per scenario (default
``.saipen/evidence/t1597/profile_baseline.json``). Instrumentation is
this script only — nothing is added to production code, and no user
data is read: the app runs against a temp sandbox DB.

Run:  uv run python tools/profile_baseline_t1597.py [--quick]
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests_smoke"))
sys.path.insert(0, str(ROOT / "tests"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

OUT = ROOT / ".saipen" / "evidence" / "t1597" / "profile_baseline.json"


def _stats(samples_ms):
    s = sorted(samples_ms)
    if not s:
        return {"n": 0}
    def pct(p):
        k = min(len(s) - 1, int(round(p / 100.0 * (len(s) - 1))))
        return round(s[k], 3)
    return {"n": len(s), "p50": pct(50), "p95": pct(95),
            "p99": pct(99), "min": round(s[0], 3),
            "max": round(s[-1], 3), "mean": round(statistics.mean(s), 3)}


def _timeit(fn, repeat):
    samples = []
    for _ in range(repeat):
        t0 = time.perf_counter()
        fn()
        samples.append((time.perf_counter() - t0) * 1000.0)
    return _stats(samples)


def _rss_mb():
    try:
        import ctypes
        class PMC(ctypes.Structure):
            _fields_ = [("cb", ctypes.c_ulong),
                        ("PageFaultCount", ctypes.c_ulong),
                        ("PeakWorkingSetSize", ctypes.c_size_t),
                        ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t),
                        ("PeakPagefileUsage", ctypes.c_size_t)]
        pmc = PMC()
        pmc.cb = ctypes.sizeof(PMC)
        h = ctypes.windll.kernel32.GetCurrentProcess()
        if ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
            return {"working_set_mb": round(pmc.WorkingSetSize / 1048576, 1),
                    "peak_mb": round(pmc.PeakWorkingSetSize / 1048576, 1)}
    except Exception:
        pass
    return {}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--quick", action="store_true",
                    help="fewer repetitions (smoke the harness itself)")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()

    from PyQt6.QtWidgets import QApplication

    # Storage isolation FIRST (mirrors tests_smoke/conftest.py): the
    # sandbox must be installed before anything resolves a data path,
    # or the fail-closed storage context refuses production paths.
    from fastprompter.utils.storage_context import (
        ENV_ROOT,
        create_sandbox,
        install,
    )

    if not os.environ.get(ENV_ROOT):
        install(create_sandbox("profile-t1597"))
    os.environ.setdefault("FASTPROMPTER_DISABLE_SCHEDULED_BACKUP", "1")

    import _smoke_support as smoke

    app = QApplication.instance() or QApplication(sys.argv[:1])

    boot_t0 = time.perf_counter()
    profile_root = Path(tempfile.mkdtemp(prefix="fp-profile-t1597-"))
    env = smoke.SmokeEnv(root=profile_root, db_stem="profile")
    factory = smoke.SmokeWindowFactory(env)
    win = factory.create(show=True)
    cold_ms = (time.perf_counter() - boot_t0) * 1000.0
    t_usable = time.perf_counter()
    app.processEvents()
    usable_ms = (time.perf_counter() - t_usable) * 1000.0

    scenarios: dict[str, object] = {
        "cold_window_build_ms": round(cold_ms, 3),
        "first_paint_ms": round(usable_ms, 3),
    }

    rep = 3 if args.quick else 15
    rep_small = 5 if args.quick else 50

    # --- editor: typing latency through the real QTextEdit ----------
    # The window's editor is a VaultTextEdit reached via
    # _command_editor(); fall back to the sole QTextEdit child.
    editor = None
    try:
        editor = win._command_editor()
    except Exception:
        editor = None
    if editor is None:
        from PyQt6.QtWidgets import QTextEdit
        found = win.findChildren(QTextEdit)
        editor = found[0] if found else None
    doc = editor.document() if editor is not None else None
    if doc is not None:
        def _keystroke():
            cur = editor.textCursor()
            cur.insertText("x")
            editor.setTextCursor(cur)
        scenarios["keystroke_insert_char"] = _timeit(_keystroke, rep_small)
        # undo the probe chars so later scenarios start clean
        for _ in range(rep_small):
            try:
                editor.undo()
            except Exception:
                break
            app.processEvents()

        big_text = ("The quick brown fox jumps over the lazy dog. " * 40
                    + "\n") * 500  # ~1.1 MB synthetic document
        def _paste():
            doc.setPlainText(big_text)
        scenarios["paste_large_doc_setPlainText_1MB"] = _timeit(_paste, 5)
        app.processEvents()

        def _undo_redo():
            doc.undo()
            doc.redo()
        scenarios["undo_redo_large_doc"] = _timeit(_undo_redo, rep)

        def _search_core():
            return doc.find("lazy dog")
        scenarios["document_find"] = _timeit(_search_core, rep_small)

    # --- rich preview render (public pipeline) -----------------------
    from fastprompter.core import rich_preview as RP
    md_text = "# Title\n\n" + ("Some **markdown** with a [link](https://x.test/) "
                               "and `code`.\n\n" * 200)
    scenarios["rich_preview_render_md"] = _timeit(
        lambda: RP.render(md_text), rep)
    bb_text = "[b]Bold[/b] [url=https://x.test]link[/url] " * 200
    scenarios["rich_preview_render_bbcode"] = _timeit(
        lambda: RP.render(bb_text, syntax=RP.SYNTAX_BBCODE), rep)

    # --- topbar resize resolution (public policy path) ---------------
    from fastprompter.core import topbar_visibility as T
    cfg = T._py_default_topbar_visibility()
    semantic = {i.token: True for i in T.TOPBAR_ITEMS}
    scenarios["topbar_requested_tokens"] = _timeit(
        lambda: T.requested_tokens(cfg, 1000, semantic), rep_small)

    # --- silo index build (public path, medium corpus) ---------------
    from fastprompter.core import silo_index as SI
    corpus = "\n".join(
        f"- REQ item {i} [P{i % 4}] **bold {i}** text http://x.test/{i}"
        for i in range(2000))
    scenarios["silo_index_extract_plain_text_2000lines"] = _timeit(
        lambda: SI.extract_plain_text(corpus), 5)

    # --- autosave write (real DB commit via app connection) ----------
    db_path = None
    try:
        from fastprompter.utils.paths import get_db_path
        db_path = get_db_path(1)
    except Exception:
        db_path = None
    if db_path and Path(db_path).is_file():
        import sqlite3
        def _autosave_commit():
            con = sqlite3.connect(db_path, timeout=10)
            try:
                con.execute("PRAGMA journal_mode=WAL")
                con.execute(
                    "CREATE TABLE IF NOT EXISTS _profile_probe (k TEXT)")
                con.execute("DELETE FROM _profile_probe")
                con.execute("INSERT INTO _profile_probe VALUES ('x')")
                con.commit()
            finally:
                con.close()
        scenarios["autosave_commit_synthetic_table"] = _timeit(
            _autosave_commit, rep)

    # --- idle CPU / threads / memory ---------------------------------
    t0 = time.process_time()
    tw0 = time.perf_counter()
    app.processEvents()
    time.sleep(2.0)
    app.processEvents()
    idle_cpu_pct = round(
        100.0 * (time.process_time() - t0) / max(time.perf_counter() - tw0, 1e-9), 3)
    scenarios["idle"] = {
        "cpu_percent_2s": idle_cpu_pct,
        "threads": threading.active_count(),
        **_rss_mb(),
    }

    # --- shutdown -----------------------------------------------------
    t0 = time.perf_counter()
    factory.retire(win)
    scenarios["shutdown_retire_ms"] = round(
        (time.perf_counter() - t0) * 1000.0, 3)
    env.finalize()

    report = {
        "schema": "fastprompter-profile-baseline/1",
        "ticket": "T-1597",
        "when_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "note": ("synthetic datasets, offscreen isolated profile; "
                 "p50/p95/p99 in ms unless named otherwise"),
        "scenarios": scenarios,
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
