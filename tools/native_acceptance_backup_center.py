"""Native acceptance for the Backup & Recovery Center lifecycle.

The operator's crash was

    RuntimeError: wrapped C/C++ object of type BackupDialog has been deleted
      main.py -> backup_db -> dlg.deleteLater()

so a single successful open proves nothing. This drives the REAL entry point
(``win.backup_db()``) through repeated visible open/close cycles and checks
after every cycle that:

* no exception escaped — the traceback above is the failure being ruled out;
* no ``BackupDialog`` was left alive (a leak that would accumulate);
* the main window still accepts the next open.

It also exercises the exact failure shape deliberately: a dialog that deletes
itself inside ``exec()`` must not crash the caller.

Runs in an isolated sandbox with real windows, so the production store is never
opened and the sandbox IPC name prevents handing over to a live instance.

Usage:
    python tools/native_acceptance_backup_center.py [--cycles 10]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
OS_DIR = os.path.dirname(os.path.abspath(__file__))


PRELUDE = r'''
import os, sys, json
from fastprompter.utils.storage_context import require_sandbox
ctx = require_sandbox()

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication
from fastprompter.main import FastPrompter
from fastprompter.ui.backup_dialog import BackupDialog

RESULTS = []
def check(name, ok, detail=""):
    RESULTS.append({"check": name, "ok": bool(ok), "detail": str(detail)})

def report():
    sys.stdout.write("ACCEPTANCE:" + json.dumps(RESULTS) + "\n")
    sys.stdout.flush()

app = QApplication.instance() or QApplication([])
'''

BODY = PRELUDE + r'''
CYCLE = int(os.environ.get("FP_ACCEPT_CYCLES", "10"))

win = FastPrompter()
win.show()
win.resize(1000, 700)
app.processEvents()

def alive_dialogs():
    out = []
    for child in win.findChildren(BackupDialog):
        try:
            if not child.isHidden() or child.isVisible():
                out.append(child)
        except RuntimeError:
            pass
    return out

def close_soon(attempts=0):
    """Close whatever BackupDialog is currently open, from inside exec()."""
    for child in win.findChildren(BackupDialog):
        try:
            child.close()
            return
        except RuntimeError:
            return
    if attempts < 40:
        QTimer.singleShot(50, lambda: close_soon(attempts + 1))

# --- repeated real open/close -------------------------------------------
escaped = []
for i in range(CYCLE):
    QTimer.singleShot(120, close_soon)
    try:
        win.backup_db()
    except Exception as exc:                    # the crash being ruled out
        escaped.append("%s: %s" % (type(exc).__name__, exc))
    for _ in range(3):
        app.processEvents()
    left = len(list(win.findChildren(BackupDialog)))
    if left:
        check("cycle %d left no dialog" % (i + 1), False, "%d alive" % left)
        break
else:
    check("repeated open/close left no dialog", True, "%d cycles" % CYCLE)

check("no exception escaped any cycle", not escaped,
      "; ".join(escaped[:2]))

# the window must still work afterwards
alive = True
try:
    win.show()
    app.processEvents()
    alive = win.isVisible()
except Exception as exc:
    alive = "error: %s" % exc
check("main window still usable afterwards", alive is True, alive)

# --- the exact failure shape, deliberately ------------------------------
from PyQt6 import sip

class SelfDeleting(BackupDialog):
    def exec(self):
        sip.delete(self)          # the dialog destroys itself mid-exec
        return 0

real_cls = sys.modules["fastprompter.ui.backup_dialog"].BackupDialog
sys.modules["fastprompter.ui.backup_dialog"].BackupDialog = SelfDeleting
try:
    failed = None
    try:
        win.backup_db()
    except Exception as exc:
        failed = "%s: %s" % (type(exc).__name__, exc)
    check("self-deleting dialog does not crash the caller", failed is None,
          failed or "")
finally:
    sys.modules["fastprompter.ui.backup_dialog"].BackupDialog = real_cls

report()
os._exit(0)
'''


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cycles", type=int, default=10)
    args = ap.parse_args()

    sys.path.insert(0, SRC)
    from fastprompter.utils.storage_context import create_sandbox, subprocess_env

    sandbox = create_sandbox("native-backup-center")
    env = subprocess_env(sandbox=sandbox)
    env["PYTHONPATH"] = SRC
    env.pop("QT_QPA_PLATFORM", None)          # real windows: this is acceptance
    env["FASTPROMPTER_TEST_MODE"] = "1"
    env["FASTPROMPTER_DISABLE_SCHEDULED_BACKUP"] = "1"
    env["FP_ACCEPT_CYCLES"] = str(args.cycles)

    print(f"sandbox: {sandbox.root}")
    print(f"cycles:  {args.cycles}\n")

    done = subprocess.run([sys.executable, "-c", BODY], env=env,
                          capture_output=True, text=True, timeout=300,
                          cwd=OS_DIR)
    results = None
    for line in done.stdout.splitlines():
        if line.startswith("ACCEPTANCE:"):
            results = json.loads(line[len("ACCEPTANCE:"):])
    if results is None:
        print(f"FAILED to run rc={done.returncode}")
        print(done.stdout[-3000:])
        print(done.stderr[-3000:])
        return 1

    for r in results:
        print(f"  [{'PASS' if r['ok'] else 'FAIL'}] {r['check']}"
              + (f"  ({r['detail']})" if r["detail"] else ""))
    failed = [r for r in results if not r["ok"]]
    print(f"\n{len(results) - len(failed)}/{len(results)} checks passed")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
