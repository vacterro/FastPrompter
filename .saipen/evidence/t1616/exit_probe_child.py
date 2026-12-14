"""T-1616 exit probe (child side): build window, then close+quit.

Prints one line: EXIT_PROBE_READY then exits through app.quit().
Parent measures wall time to process death (not window.close()).
"""
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests_smoke"))
sys.path.insert(0, str(ROOT / "tests"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FASTPROMPTER_DISABLE_SCHEDULED_BACKUP", "1")

from fastprompter.utils.storage_context import ENV_ROOT, create_sandbox, install  # noqa: E402

if not os.environ.get(ENV_ROOT):
    install(create_sandbox("t1616-exitprobe"))

from PyQt6.QtWidgets import QApplication  # noqa: E402

import _smoke_support as smoke  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv[:1])
profile_root = Path(tempfile.mkdtemp(prefix="fp-exitprobe-"))
env = smoke.SmokeEnv(root=profile_root, db_stem="exitprobe")
factory = smoke.SmokeWindowFactory(env)
win = factory.create(show=True)
app.processEvents()
print("EXIT_PROBE_READY", flush=True)
mode = sys.argv[1] if len(sys.argv) > 1 else "close_quit"
t0 = time.perf_counter()
if mode == "close_quit":
    win.close()
    app.quit()
elif mode == "retire_only":
    factory.retire(win)
print(f"EXIT_PROBE_DONE mode={mode} internal_ms={(time.perf_counter()-t0)*1000:.1f}", flush=True)
if mode == "retire_only":
    # No quit: process must still be alive here (event loop not running,
    # but interpreter held by Qt objects). Parent kills after proving.
    print("EXIT_PROBE_ALIVE_AFTER_RETIRE", flush=True)
    time.sleep(3600)
