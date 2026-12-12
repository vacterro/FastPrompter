"""P0: real process-restart acceptance in an isolated sandbox.

The operator's two reported failures were both "it does not survive a restart".
A mock cannot prove a restart, so each phase here is a REAL second process that
opens the same sandbox with the application's own entry path.

Isolation: every phase carries FASTPROMPTER_SANDBOX_ROOT, so the run has its
own data root, its own backup destination, its own IPC name and its own mutex.
The operator's running instance is never touched — that is the whole point of
the storage context.
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from _sandbox import run_bounded  # noqa: E402

from fastprompter.utils.storage_context import (  # noqa: E402
    create_sandbox,
    is_within,
    subprocess_env,
)

SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "../src"))

PRELUDE = """
import os, sys, json
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from fastprompter.utils.storage_context import require_sandbox
_ctx = require_sandbox()
from PyQt6.QtWidgets import QApplication
from fastprompter.main import FastPrompter

# The contract is restart persistence, not IPC or global hotkeys. Those own
# process-wide resources other children of this suite can still hold under
# load, which is what stalled this phase; removing them keeps the restart
# assertion deterministic.
FastPrompter.setup_single_instance_server = lambda self: None
FastPrompter.register_all_hotkeys = lambda self: None
FastPrompter.unregister_all_hotkeys = lambda self: None

def report(payload):
    sys.stdout.write("RESULT:" + json.dumps(payload) + "\\n")
    sys.stdout.flush()

app = QApplication.instance() or QApplication([])
win = FastPrompter()
win.show()
app.processEvents()
"""

WRITE_PHASE = PRELUDE + """
from fastprompter.utils import backup_config

cat = win.get_current_category()
notes = ["restart-note-one", "restart-note-two", "", "", ""]
win.data["temp_presets"][:] = notes
win.data.setdefault("temp_presets_all", {})[cat] = notes

custom_backups = os.path.join(_ctx.root, "custom-backups")
mirror = os.path.join(_ctx.root, "mirror")
cfg = backup_config.load()
cfg.primary_dir = custom_backups
cfg.keep_daily_days = 12.0
cfg.interval_seconds = 600
backup_config.save(cfg)

win.data["sync_mode"] = "All"
win.data["sync_path"] = mirror
win.mark_dirty()
ok = win.save_data_to_db(force=True)
report({"saved": bool(ok), "category": cat, "root": _ctx.root,
        "sync_mode": win.data.get("sync_mode"),
        "sync_path": win.data.get("sync_path")})
os._exit(0 if ok else 1)
"""

READ_PHASE = PRELUDE + """
from fastprompter.utils import backup_config

cat = win.get_current_category()
notes = list(win.data.get("temp_presets") or [])
cfg = backup_config.load()
payload = {
    "category": cat,
    "notes": notes,
    "sync_mode": win.data.get("sync_mode"),
    "sync_path": win.data.get("sync_path"),
    "backup_primary": cfg.primary_dir,
    "backup_keep_daily": cfg.keep_daily_days,
    "backup_interval": cfg.interval_seconds,
    "portable_md_root": __import__(
        "fastprompter.utils.paths", fromlist=["x"]).get_portable_backup_dir(),
}
report(payload)
os._exit(0)
"""


def run_phase(script: str, sandbox) -> dict:
    env = subprocess_env(sandbox=sandbox)
    env["PYTHONPATH"] = SRC
    env["QT_QPA_PLATFORM"] = "offscreen"
    # The child builds a real window; under a full-plane run the machine is
    # loaded and the default 120 s child bound was measured to expire.
    done = run_bounded([sys.executable, "-c", script], env=env,
                       cwd=os.path.dirname(__file__), timeout=300.0)
    payload = None
    for line in done.stdout.splitlines():
        if line.startswith("RESULT:"):
            payload = json.loads(line[len("RESULT:"):])
    assert done.returncode == 0, (
        f"phase failed rc={done.returncode}\n{done.stdout[-4000:]}\n"
        f"{done.stderr[-4000:]}")
    assert payload is not None, f"no RESULT line\n{done.stdout}\n{done.stderr}"
    return payload


def test_settings_and_notes_survive_a_real_process_restart():
    """Two independent processes, one sandbox: the operator's exact report."""
    sandbox = create_sandbox("restart-acceptance")
    first = run_phase(WRITE_PHASE, sandbox)
    assert first["saved"] is True

    second = run_phase(READ_PHASE, sandbox)

    assert second["category"] == first["category"]
    assert second["notes"][:2] == ["restart-note-one", "restart-note-two"], (
        "notes written by the first process must be readable by the second")
    assert second["sync_mode"] == "All", (
        "the sync mode did not survive the restart")
    assert second["sync_path"] == first["sync_path"], (
        "the sync folder did not survive the restart")
    assert second["backup_primary"] == os.path.join(sandbox.root,
                                                    "custom-backups"), (
        "the backup destination did not survive the restart")
    assert second["backup_keep_daily"] == 12.0, (
        "an explicit retention value was silently reset")
    assert second["backup_interval"] == 600
    assert is_within(second["portable_md_root"], sandbox.root), (
        "the Markdown export root escaped the sandbox")


def test_every_phase_stays_inside_the_sandbox():
    sandbox = create_sandbox("restart-containment")
    first = run_phase(WRITE_PHASE, sandbox)
    assert is_within(first["root"], sandbox.root)
    second = run_phase(READ_PHASE, sandbox)
    assert is_within(second["portable_md_root"], sandbox.root)
    # nothing leaked into the environment's real data directories
    assert sandbox.root in first["root"]
