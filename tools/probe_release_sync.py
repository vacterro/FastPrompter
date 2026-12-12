"""Packaged sync probe: real FastPrompter.exe, interruption, restart, conflict.

Drives the packaged EXE in an isolated storage sandbox (never production):

1. seed a sandbox profile with notes and a Silo sync destination through the
   app's own state codec;
2. launch the EXE, wait for its window, close it gracefully -> shutdown must
   flush the mirror to the chosen folder;
3. tamper with one mirrored file, relaunch + close -> the one-way publisher
   must overwrite the foreign edit (the mirror is never read back or merged);
4. kill the EXE while idle, verify the previous mirror is still complete and
   no temp orphan was left, then relaunch + close -> mirror is republished;
5. read the settings rows back: mode and destination persisted.

Checks are recorded as PASS/FAIL JSON. The EXE and the sandbox are disposable;
the operator's data and IPC/mutex namespaces are never used.

Usage:
    uv run python tools/probe_release_sync.py [path-to-FastPrompter.exe]
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

import probe_release as pr  # noqa: E402

RESULT_PATH = ROOT / ".saipen" / "evidence" / "t1543" / "packaged_sync_probe.json"
DEFAULT_EXE = ROOT / "build" / "FastPrompter.exe"
WM_CLOSE = 0x0010
NOTES = ["mirror me", "and me too", "third note"] + [""] * 7
MIRROR_NOTE = "mirror me"


def _seed(context, mirror: str):
    from fastprompter.utils import db_backup, portable_backup

    portable_backup.run_portable_backup = lambda *a, **k: None
    db_backup.maybe_publish_scheduled = lambda *a, **k: None
    from fastprompter.core.state import FastPrompterState

    state = FastPrompterState(profile_id=1)
    try:
        state.data["sync_mode"] = "Silo"
        state.data["sync_path"] = mirror
        state.data["temp_presets"] = list(NOTES)
        state.data.setdefault("temp_presets_all", {})["Code"] = list(NOTES)
        ok = state.save_data_to_db(NOTES[0], force=True)
        if ok is False:
            raise RuntimeError("seeding the sandbox state failed")
        return str(state.db_path)
    finally:
        state.conn.close()


def _wait_window(pid: int, timeout: float = 120.0) -> list[int]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        windows = pr._process_windows(pid)
        main = [h for h in windows
                if "FastPrompter" in pr._window_title(h)]
        if main:
            return main
        time.sleep(0.25)
    raise RuntimeError(f"the packaged app never showed a window (pid {pid})")


def _close_gracefully(proc: subprocess.Popen) -> bool:
    windows = pr._process_windows(proc.pid)
    if not windows:
        return proc.poll() is not None
    for hwnd in windows:
        ctypes.windll.user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    try:
        proc.wait(timeout=120)
        return True
    except subprocess.TimeoutExpired:
        pr._force_kill(proc.pid)
        proc.wait(timeout=30)
        return False


def _mirror_texts(mirror: str) -> dict[str, str]:
    out = {}
    for base, _dirs, names in os.walk(mirror):
        for name in names:
            path = os.path.join(base, name)
            try:
                with open(path, encoding="utf-8", errors="replace") as handle:
                    out[path] = handle.read()
            except OSError:
                out[path] = ""
    return out


def _has_note(texts: dict[str, str]) -> bool:
    return any(MIRROR_NOTE in text for text in texts.values())


def _temp_orphans(mirror: str) -> list[str]:
    out = []
    for base, _dirs, names in os.walk(mirror):
        for name in names:
            if name.endswith(".tmp") or name.startswith(".sync-"):
                out.append(os.path.join(base, name))
    return out


def _settings(db_path: str) -> dict[str, str]:
    con = sqlite3.connect(db_path)
    try:
        return {key: value for key, value in con.execute(
            "SELECT key, value FROM settings WHERE key IN "
            "('sync_mode', 'sync_path')")}
    finally:
        con.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("exe", nargs="?", default=str(DEFAULT_EXE))
    parser.add_argument("--keep", action="store_true",
                        help="keep the disposable sandbox for forensics")
    args = parser.parse_args(argv)
    exe = Path(args.exe).resolve()
    if not exe.is_file():
        raise SystemExit(f"missing packaged executable: {exe}")

    from fastprompter.utils.storage_context import (
        create_sandbox,
        install,
        subprocess_env,
    )

    work = Path(tempfile.mkdtemp(prefix="fp-sync-probe-"))
    app_dir = work / "app"
    app_dir.mkdir()
    exe_copy = app_dir / exe.name
    shutil.copy2(exe, exe_copy)
    context = create_sandbox("release-sync-probe",
                             parent_root=str(work / "sandboxes"))
    install(context)
    env = subprocess_env(sandbox=context)
    mirror = os.path.join(context.root, "operator-mirror")
    os.makedirs(mirror, exist_ok=True)

    checks: list[dict] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "status": "PASS" if ok else "FAIL",
                       "detail": str(detail)})

    proc = None
    try:
        db_path = _seed(context, mirror)
        first = subprocess.Popen([str(exe_copy)], env=env, cwd=str(app_dir),
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        proc = first
        _wait_window(first.pid)
        time.sleep(3.0)
        closed = _close_gracefully(first)
        check("first launch closed gracefully", closed)
        texts = _mirror_texts(mirror)
        check("shutdown published the mirror", _has_note(texts),
              f"{len(texts)} file(s)")

        # Foreign edit in the mirror must be overwritten, never read back.
        target = next((path for path, text in texts.items()
                       if MIRROR_NOTE in text), None)
        if target:
            with open(target, "w", encoding="utf-8") as handle:
                handle.write("EXTERNAL EDIT — MUST BE OVERWRITTEN\n")
        second = subprocess.Popen([str(exe_copy)], env=env, cwd=str(app_dir),
                                  stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL)
        proc = second
        _wait_window(second.pid)
        time.sleep(3.0)
        check("restart closed gracefully", _close_gracefully(second))
        after = _mirror_texts(mirror)
        check("foreign mirror edit was overwritten",
              "EXTERNAL EDIT" not in "".join(after.values()))
        check("mirror still carries the note", _has_note(after))

        # Forced kill while idle: the previous mirror stays complete, no temp
        # orphan is left, and a relaunch republishes.
        third = subprocess.Popen([str(exe_copy)], env=env, cwd=str(app_dir),
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        proc = third
        _wait_window(third.pid)
        time.sleep(2.0)
        pr._force_kill(third.pid)
        third.wait(timeout=60)
        check("forced-kill exit observed", third.poll() is not None)
        killed = _mirror_texts(mirror)
        check("previous mirror survived the kill", _has_note(killed))
        check("no sync temp orphan left", _temp_orphans(mirror) == [],
              str(_temp_orphans(mirror)))

        fourth = subprocess.Popen([str(exe_copy)], env=env, cwd=str(app_dir),
                                  stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL)
        proc = fourth
        _wait_window(fourth.pid)
        time.sleep(3.0)
        check("post-kill relaunch closed gracefully",
              _close_gracefully(fourth))
        final = _mirror_texts(mirror)
        check("mirror republished after the kill", _has_note(final))
        persisted = _settings(db_path)
        check("sync mode persisted", persisted.get("sync_mode") == "Silo",
              persisted)
        check("sync destination persisted",
              os.path.normcase(persisted.get("sync_path", "")) ==
              os.path.normcase(mirror), persisted)
    finally:
        if proc is not None and proc.poll() is None:
            pr._force_kill(proc.pid)
        payload = {
            "exe": str(exe),
            "exe_sha256": pr._sha256(exe),
            "sandbox": context.root,
            "mirror": mirror,
            "checks": checks,
            "all_pass": all(entry["status"] == "PASS" for entry in checks),
        }
        RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
        RESULT_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        if not args.keep:
            shutil.rmtree(work, ignore_errors=True)

    for entry in checks:
        print(f"[{entry['status']}] {entry['name']}"
              + (f" — {entry['detail']}" if entry["detail"] else ""))
    print(f"result: {RESULT_PATH}")
    return 0 if all(entry["status"] == "PASS" for entry in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
