"""T-1614 startup breakdown probe (child): stage timings inside one process.

Stages: interpreter+qapplication import, app object, sandbox install,
window create (SmokeWindowFactory), first processEvents (first paint
opportunity), first keystroke delivery. Prints STAGE lines.
Usage: python startup_probe.py <repo_root>
"""
import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO / "tests_smoke"))
sys.path.insert(0, str(REPO / "tests"))

t_start = time.perf_counter()


def stage(name, t_prev):
    now = time.perf_counter()
    print(f"STAGE {name} {(now - t_prev) * 1000:.1f}", flush=True)
    return now


os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("FASTPROMPTER_DISABLE_SCHEDULED_BACKUP", "1")

t = stage("interp_start", t_start)

from PyQt6.QtWidgets import QApplication  # noqa: E402

t = stage("import_qtwidgets", t)

app = QApplication.instance() or QApplication(sys.argv[:1])
t = stage("app_construct", t)

from fastprompter.utils.storage_context import ENV_ROOT, create_sandbox, install  # noqa: E402

if not os.environ.get(ENV_ROOT):
    install(create_sandbox("t1614-startup-probe"))
t = stage("sandbox_install", t)

import _smoke_support as smoke  # noqa: E402

t = stage("import_smoke_support", t)

profile_root = Path(tempfile.mkdtemp(prefix="fp-startprobe-"))
env = smoke.SmokeEnv(root=profile_root, db_stem="startprobe")
factory = smoke.SmokeWindowFactory(env)
t = stage("env_factory", t)

win = factory.create(show=True)
t = stage("window_create", t)

app.processEvents()
t = stage("first_processevents", t)

try:
    editor = win._command_editor()
except Exception:
    from PyQt6.QtWidgets import QTextEdit

    found = win.findChildren(QTextEdit)
    editor = found[0] if found else None
if editor is not None:
    editor.setFocus()
    doc_before = editor.toPlainText()
    editor.insertPlainText("x")
    app.processEvents()
    landed = editor.toPlainText() != doc_before
    t = stage(f"first_keystroke_landed={landed}", t)
else:
    t = stage("first_keystroke_no_editor", t)

print(f"TOTAL {(time.perf_counter() - t_start) * 1000:.1f}", flush=True)
factory.retire(win)
env.finalize()
