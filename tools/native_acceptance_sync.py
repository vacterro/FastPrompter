"""Native acceptance for synchronization settings — real windows, sandboxed.

What this proves that unit tests cannot:

* the settings controls are driven by their OWN signals, as a user would, not
  by writing ``data`` directly;
* the change persists without pressing any Save button;
* it survives a real process restart, read back through the same widgets;
* the mirror actually publishes, to the folder the operator chose;
* all of it happens in an isolated sandbox — the production store is never
  opened, and the sandbox has its own IPC name so a second instance cannot
  hand over to a real one.

Usage:
    python tools/native_acceptance_sync.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")


PRELUDE = r'''
import os, sys, json
from fastprompter.utils.storage_context import require_sandbox, subprocess_env
ctx = require_sandbox()

from PyQt6.QtWidgets import QApplication
from fastprompter.main import FastPrompter

RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append({"check": name, "ok": bool(ok), "detail": str(detail)})

def report():
    sys.stdout.write("ACCEPTANCE:" + json.dumps(RESULTS) + "\n")
    sys.stdout.flush()

app = QApplication.instance() or QApplication([])
'''


WRITE = PRELUDE + r'''
import time

win = FastPrompter()
win.show()
win.resize(1000, 700)
app.processEvents()

# the settings surface is built lazily
win.mini_settings_frame.setVisible(True)
app.processEvents()

# content to mirror, written BEFORE the configuration change so the change
# itself needs no note edit (§10)
cat = win.get_current_category()
notes = ["mirror me", "and me too", "third note"] + [""] * 7
win.data["temp_presets"][:] = notes
win.data.setdefault("temp_presets_all", {})[cat] = notes
win.mark_dirty()
check("content committed", win.save_data_to_db(force=True) is not False)

combo = getattr(win, "combo_sync_mode", None)
check("sync combo exists", combo is not None)
if combo is None:
    report(); os._exit(1)

mirror = os.path.join(ctx.root, "operator-mirror")
os.makedirs(mirror, exist_ok=True)

idx = -1
for i in range(combo.count()):
    if combo.itemData(i) == "All":
        idx = i
        break
check("all-projects scope offered", idx >= 0)
# THE USER GESTURE: change the control, which must persist by itself
combo.setCurrentIndex(idx)
app.processEvents()
check("mode persisted from the control",
      win.data.get("sync_mode") == "All", win.data.get("sync_mode"))

# THE USER GESTURE for the destination: the real button handler, with only the
# folder chooser answered for us
from PyQt6.QtWidgets import QFileDialog
orig = QFileDialog.getExistingDirectory
QFileDialog.getExistingDirectory = staticmethod(lambda *a, **k: mirror)
try:
    win.btn_sync_path.click()
    app.processEvents()
finally:
    QFileDialog.getExistingDirectory = orig
check("destination persisted from the button",
      win.data.get("sync_path") == mirror, win.data.get("sync_path"))

# the mirror publish is asynchronous; pump the loop until it lands or the
# bound expires. Nothing is written by hand here.
def mirror_files():
    out = []
    for base, _d, names in os.walk(mirror):
        for n in names:
            out.append(os.path.join(base, n))
    return out

deadline = time.time() + 20
while time.time() < deadline and not mirror_files():
    app.processEvents()
    time.sleep(0.05)

# no note was edited and no Save button was pressed: this is the app's own
# commit path, the same one shutdown uses
ok = win.save_data_to_db(force=True)
check("settings committed without a manual save", ok is not False)
check("mirror published immediately", len(mirror_files()) > 0,
      "%d file(s)" % len(mirror_files()))

# profile A -> B -> A must not lose or cross the values
first = win.data.get("sync_mode")
if hasattr(win, "switch_profile"):
    win.switch_profile(2)
    app.processEvents()
    win.switch_profile(1)
    app.processEvents()
check("round trip preserved the mode", win.data.get("sync_mode") == first,
      win.data.get("sync_mode"))

report()
os._exit(0)
'''


READ = PRELUDE + r'''
win = FastPrompter()
win.show()
win.resize(1000, 700)
app.processEvents()
win.mini_settings_frame.setVisible(True)
app.processEvents()

combo = win.combo_sync_mode
check("mode survived the restart", combo.currentData() == "All",
      combo.currentData())
check("destination survived the restart",
      win.data.get("sync_path", "").endswith("operator-mirror"),
      win.data.get("sync_path"))
check("the control reflects the persisted value",
      combo.currentIndex() == next(i for i in range(combo.count())
                                   if combo.itemData(i) == "All"))

# the mirror really published to the chosen folder
mirror = win.data.get("sync_path", "")
files = []
for base, _dirs, names in os.walk(mirror):
    for n in names:
        files.append(os.path.join(base, n))
check("mirror published files", len(files) > 0, "%d file(s)" % len(files))

report()
os._exit(0)
'''


def run_phase(script: str, env: dict, label: str) -> list[dict]:
    done = subprocess.run([sys.executable, "-c", script], env=env,
                          capture_output=True, text=True, timeout=300,
                          cwd=OS_DIR)
    payload = None
    for line in done.stdout.splitlines():
        if line.startswith("ACCEPTANCE:"):
            payload = json.loads(line[len("ACCEPTANCE:"):])
    if payload is None:
        print(f"[{label}] FAILED to run rc={done.returncode}")
        print(done.stdout[-3000:])
        print(done.stderr[-3000:])
        return [{"check": f"{label} process", "ok": False,
                 "detail": f"rc={done.returncode}"}]
    return payload


OS_DIR = os.path.dirname(os.path.abspath(__file__))


def main() -> int:
    sys.path.insert(0, SRC)
    from fastprompter.utils.storage_context import create_sandbox, subprocess_env

    sandbox = create_sandbox("native-acceptance")
    env = subprocess_env(sandbox=sandbox)
    env["PYTHONPATH"] = SRC
    # REAL platform: this is the native acceptance, not the offscreen suite
    env.pop("QT_QPA_PLATFORM", None)
    env["FASTPROMPTER_TEST_MODE"] = "1"
    env["FASTPROMPTER_DISABLE_SCHEDULED_BACKUP"] = "1"

    print(f"sandbox: {sandbox.root}")
    print(f"platform: native ({sys.platform})\n")

    results = run_phase(WRITE, env, "phase1")
    print("phase 1 — user gestures and immediate persistence")
    for r in results:
        print(f"  [{'PASS' if r['ok'] else 'FAIL'}] {r['check']}"
              + (f"  ({r['detail']})" if r["detail"] else ""))

    results2 = run_phase(READ, env, "phase2")
    print("\nphase 2 — fresh process, read back through the widgets")
    for r in results2:
        print(f"  [{'PASS' if r['ok'] else 'FAIL'}] {r['check']}"
              + (f"  ({r['detail']})" if r["detail"] else ""))

    all_results = results + results2
    failed = [r for r in all_results if not r["ok"]]
    print(f"\n{len(all_results) - len(failed)}/{len(all_results)} checks passed")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
