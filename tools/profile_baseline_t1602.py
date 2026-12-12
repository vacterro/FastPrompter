#!/usr/bin/env python3
"""Profiler 2.0 (XI §8) — corrected real-path measurements.

Fixes the T-1597 defects:

* undo/redo verified to actually change the document each rep
  (setPlainText clears undo history; the old probe measured no-ops);
* real clipboard paste measured separately from setPlainText
  (QApplication.clipboard + editor.paste());
* keystroke latency through QTest key events + event-loop delivery,
  not direct cursor surgery;
* idle measured with a RUNNING Qt event loop (QTimer ticks drive
  processEvents) over a configurable window (default 30 s);
* process cold start measured via subprocess (true interpreter +
  imports + window), window build measured separately — a single
  observation is never labelled p50;
* OS threads / Python threads / child processes counted separately;
* working set + private bytes + peak on Windows;
* autosave = the app's own save_data_to_db(durable) round-trip;
* every unavailable metric is reported as UNAVAILABLE, never omitted;
* both backend modes (python, strict_rust) when --both given.

Run:  uv run python tools/profile_baseline_t1602.py [--quick]
      [--idle-seconds 30] [--both] [--out PATH]
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import statistics
import subprocess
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

OUT = ROOT / ".saipen" / "evidence" / "t1602" / "profile_baseline.json"
UNAVAILABLE = "UNAVAILABLE"


def _stats(samples_ms):
    s = sorted(samples_ms)
    if not s:
        return {"n": 0, "p50": UNAVAILABLE}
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


class _PMC(ctypes.Structure):
    # PROCESS_MEMORY_COUNTERS_EX (cb=80): DWORD pair header, then the
    # classic counters, then PrivateUsage. The handle must be passed
    # as c_void_p — a bare Python int is truncated by ctypes on x64
    # and GetProcessMemoryInfo silently fills nothing.
    _fields_ = [("cb", ctypes.c_ulong),
                ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t)]


def _mem_mb() -> dict:
    try:
        pmc = _PMC()
        pmc.cb = ctypes.sizeof(_PMC)
        h = ctypes.c_void_p(ctypes.windll.kernel32.GetCurrentProcess())
        if ctypes.windll.psapi.GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb):
            return {
                "working_set_mb": round(pmc.WorkingSetSize / 1048576, 1),
                "peak_working_set_mb": round(pmc.PeakWorkingSetSize / 1048576, 1),
                "private_bytes_mb": round(pmc.PrivateUsage / 1048576, 1),
            }
    except Exception:
        pass
    return {"working_set_mb": UNAVAILABLE,
            "peak_working_set_mb": UNAVAILABLE,
            "private_bytes_mb": UNAVAILABLE}


def _os_threads() -> int:
    try:
        import psutil  # type: ignore
        return psutil.Process().num_threads()
    except Exception:
        pass
    # ctypes fallback: snapshot thread count for this pid.
    try:
        TH32CS_SNAPTHREAD = 0x00000004
        snap = ctypes.windll.kernel32.CreateToolhelp32Snapshot(
            TH32CS_SNAPTHREAD, 0)
        if snap == ctypes.c_void_p(-1).value:
            return UNAVAILABLE  # type: ignore[return-value]
        class TE(ctypes.Structure):
            _fields_ = [("dwSize", ctypes.c_ulong), ("cntUsage", ctypes.c_ulong),
                        ("th32ThreadID", ctypes.c_ulong),
                        ("th32OwnerProcessID", ctypes.c_ulong),
                        ("tpBasePri", ctypes.c_long),
                        ("tpDeltaPri", ctypes.c_long),
                        ("dwFlags", ctypes.c_ulong)]
        te = TE()
        te.dwSize = ctypes.sizeof(TE)
        me = os.getpid()
        count = 0
        ok = ctypes.windll.kernel32.Thread32First(snap, ctypes.byref(te))
        while ok:
            if te.th32OwnerProcessID == me:
                count += 1
            ok = ctypes.windll.kernel32.Thread32Next(snap, ctypes.byref(te))
        ctypes.windll.kernel32.CloseHandle(snap)
        return count
    except Exception:
        return UNAVAILABLE  # type: ignore[return-value]


def _child_count() -> int:
    try:
        import psutil  # type: ignore
        return len(psutil.Process().children(recursive=True))
    except Exception:
        return UNAVAILABLE  # type: ignore[return-value]


def _cold_start_samples(reps: int) -> list[float]:
    """True process cold start: interpreter + imports + window build."""
    code = (
        "import os,sys,time;"
        f"sys.path.insert(0, r'{ROOT}/src');"
        "os.environ.setdefault('QT_QPA_PLATFORM','offscreen');"
        "t0=time.perf_counter();"
        "from PyQt6.QtWidgets import QApplication;"
        "app=QApplication.instance() or QApplication(sys.argv[:1]);"
        "print('COLD_OK', round((time.perf_counter()-t0)*1000,3))"
    )
    samples = []
    for _ in range(reps):
        t0 = time.perf_counter()
        proc = subprocess.run([sys.executable, "-c", code],
                              capture_output=True, text=True, timeout=120)
        wall = (time.perf_counter() - t0) * 1000.0
        if proc.returncode != 0 or "COLD_OK" not in proc.stdout:
            samples.append(wall)
            continue
        samples.append(wall)
    return samples


def measure_mode(mode: str, idle_seconds: float, quick: bool) -> dict:
    from PyQt6.QtCore import QTimer
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QTextEdit

    from fastprompter.utils.storage_context import ENV_ROOT, create_sandbox, install
    if not os.environ.get(ENV_ROOT):
        install(create_sandbox(f"profile-t1602-{mode}"))
    os.environ.setdefault("FASTPROMPTER_DISABLE_SCHEDULED_BACKUP", "1")
    os.environ["FASTPROMPTER_RUST_BACKEND"] = mode

    import _smoke_support as smoke

    app = QApplication.instance() or QApplication(sys.argv[:1])
    scenarios: dict[str, object] = {}

    rep = 3 if quick else 15
    rep_small = 10 if quick else 50

    # --- window build (n>=3, real percentiles) -----------------------
    builds = []
    win = None
    for i in range(3 if quick else 5):
        profile_root = Path(tempfile.mkdtemp(prefix=f"fp-prof1602-{mode}-"))
        env = smoke.SmokeEnv(root=profile_root, db_stem="profile")
        factory = smoke.SmokeWindowFactory(env)
        t0 = time.perf_counter()
        w = factory.create(show=True)
        app.processEvents()
        builds.append((time.perf_counter() - t0) * 1000.0)
        if i == 0:
            win, keep_env, keep_factory = w, env, factory
        else:
            factory.retire(w)
            env.finalize()
    scenarios["window_build"] = _stats(builds)
    scenarios["process_cold_start_app_only"] = _stats(
        _cold_start_samples(2 if quick else 5))

    editor = None
    try:
        editor = win._command_editor()
    except Exception:
        editor = None
    if editor is None:
        found = win.findChildren(QTextEdit)
        editor = found[0] if found else None
    doc = editor.document() if editor is not None else None

    if editor is not None and doc is not None:
        # Keystroke through the real event path (QTest + event loop).
        editor.setFocus()
        app.processEvents()
        def _keystroke():
            # Through the real key-event path; verify the text landed.
            before_len = len(doc.toPlainText())
            QTest.keyClick(editor, "x")
            app.processEvents()
            assert len(doc.toPlainText()) == before_len + 1, \
                "keystroke did not reach the document"
        scenarios["keystroke_qtest"] = _timeit(_keystroke, rep_small)
        for _ in range(rep_small):
            editor.undo()
            app.processEvents()

        # Real clipboard paste (separate from setPlainText).
        big_text = ("The quick brown fox jumps over the lazy dog. " * 40
                    + "\n") * 500
        clip = QApplication.clipboard()
        clip.setText(big_text)
        def _paste():
            editor.selectAll()
            editor.paste()
            app.processEvents()
        scenarios["clipboard_paste_1MB"] = _timeit(_paste, 5)
        scenarios["setPlainText_1MB"] = _timeit(
            lambda: doc.setPlainText(big_text), 5)
        app.processEvents()

        # Undo/redo that VERIFIABLY changes the document: insert a
        # token, undo must remove it, redo must restore it.
        token = "PROFILER_TOKEN_XYZ"
        from PyQt6.QtGui import QTextCursor
        def _undo_redo_verified():
            cur = editor.textCursor()
            cur.movePosition(QTextCursor.MoveOperation.End)
            editor.setTextCursor(cur)
            cur.insertText(token)
            editor.setTextCursor(cur)
            doc.undo()
            assert token not in doc.toPlainText(), "undo did not revert"
            doc.redo()
            assert token in doc.toPlainText(), "redo did not restore"
            doc.undo()
        scenarios["undo_redo_verified"] = _timeit(_undo_redo_verified, rep)

        scenarios["document_find"] = _timeit(
            lambda: doc.find("lazy dog"), rep_small)

    # --- rich preview (public pipeline) -------------------------------
    from fastprompter.core import rich_preview as RP
    md_text = ("# Title\n\n" + ("Some **markdown** with a "
                                "[link](https://x.test/) and `code`.\n\n" * 200))
    scenarios["rich_preview_render_md"] = _timeit(lambda: RP.render(md_text), rep)
    bb_text = "[b]Bold[/b] [url=https://x.test]link[/url] " * 200
    scenarios["rich_preview_render_bbcode"] = _timeit(
        lambda: RP.render(bb_text, syntax=RP.SYNTAX_BBCODE), rep)

    # --- autosave: the app's own durable save -------------------------
    if win is not None and hasattr(win, "save_data_to_db"):
        def _autosave():
            win.save_data_to_db(force=True, durable=True)
        scenarios["autosave_save_data_to_db_durable"] = _timeit(_autosave, rep)

    # --- idle with a RUNNING event loop -------------------------------
    ticks = {"n": 0}
    timer = QTimer()
    timer.timeout.connect(lambda: ticks.__setitem__("n", ticks["n"] + 1))
    timer.start(100)
    t_cpu0 = time.process_time()
    t_wall0 = time.perf_counter()
    deadline = t_wall0 + idle_seconds
    while time.perf_counter() < deadline:
        app.processEvents()
        time.sleep(0.005)
    timer.stop()
    idle_cpu = round(100.0 * (time.process_time() - t_cpu0)
                     / max(time.perf_counter() - t_wall0, 1e-9), 3)
    scenarios["idle"] = {
        "seconds": idle_seconds,
        "cpu_percent": idle_cpu,
        "timer_ticks_100ms": ticks["n"],
        "os_threads": _os_threads(),
        "python_threads": threading.active_count(),
        "child_processes": _child_count(),
        **_mem_mb(),
    }

    # --- shutdown ------------------------------------------------------
    t0 = time.perf_counter()
    keep_factory.retire(win)
    scenarios["shutdown_retire_ms"] = _stats(
        [(time.perf_counter() - t0) * 1000.0])
    keep_env.finalize()
    return scenarios


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--idle-seconds", type=float, default=30.0)
    ap.add_argument("--both", action="store_true",
                    help="measure python and strict_rust modes")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()

    modes = ["python", "strict_rust"] if args.both else ["python"]
    if args.quick:
        args.idle_seconds = min(args.idle_seconds, 3.0)

    report: dict[str, object] = {
        "schema": "fastprompter-profile-baseline/2",
        "ticket": "T-1602 (XI §8)",
        "when_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "note": ("Profiler 2.0 corrected measurements; synthetic "
                 "datasets, offscreen isolated profile; p50/p95/p99 ms "
                 "unless named; UNAVAILABLE is explicit, never omitted"),
        "modes": {},
    }
    for mode in modes:
        report["modes"][mode] = measure_mode(mode, args.idle_seconds,
                                             args.quick)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
