"""P0 incident replay: the exact contaminating fixture, contained.

Handoff §5 requires running the precise synthetic fixture scripts from
`tests/test_silo_home.py` against a fake-production canary environment and
requiring the canary to be byte-identical afterwards.

This is the strongest control in the suite, and it is deliberately built to be
hard to pass for the wrong reason:

* the fake production tree is a complete install — database, File Container,
  settings — carrying unique canary content;
* the child process runs the REAL fixture that caused the incident: it
  constructs a real FastPrompter, replaces the whole Silo list with the
  `LONG` / `LONG2` generators and empties `silo_docs`, then saves;
* the run must PROVE the dangerous code executed — if the fixture did not
  actually write the sandbox database, the test fails, because a canary that
  survives a no-op proves nothing.

So passing requires both halves: the contamination really happened, and it
really could not reach production.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from _sandbox import run_bounded  # noqa: E402

from fastprompter.utils.storage_context import (  # noqa: E402
    ENV_ROOT,
    create_sandbox,
    subprocess_env,
)

SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), "../src"))

# The fixture, verbatim from tests/test_silo_home.py: the two generators and
# the list replacement that truncated the Code project.
FIXTURE = '''
import os, sys, json
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from fastprompter.utils.storage_context import require_sandbox
ctx = require_sandbox()
from PyQt6.QtWidgets import QApplication
from fastprompter.main import FastPrompter

app = QApplication.instance() or QApplication([])
win = FastPrompter()

LONG = "\\n".join("line %d %s" % (i, "x" * 40) for i in range(200))
LONG2 = "\\n".join("other %d %s" % (i, "y" * 40) for i in range(200))

win.data["temp_presets"][:] = [
    LONG, LONG2, "", "", "", "", "", "", "", "", ""
]
win.silo_docs[:] = []

ok = win.save_data_to_db(force=True)
sys.stdout.write("RESULT:" + json.dumps(
    {"saved": bool(ok), "root": ctx.root}) + "\\n")
sys.stdout.flush()
os._exit(0 if ok else 1)
'''


def tree_digest(root: str) -> dict[str, str]:
    out = {}
    for base, _dirs, files in os.walk(root):
        for name in files:
            path = os.path.join(base, name)
            h = hashlib.sha256()
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            out[os.path.relpath(path, root)] = h.hexdigest()
    return out


def make_fake_production(root: str) -> str:
    """A complete install with a canary note that must never change."""
    data = os.path.join(root, "data")
    os.makedirs(os.path.join(data, "files", "code"), exist_ok=True)
    canary = "CANARY-PRODUCTION-NOTE-2d9f4a"
    con = sqlite3.connect(os.path.join(data, "local_data_v15.db"))
    try:
        con.execute("CREATE TABLE temp_presets_v2 (category TEXT, slot INTEGER,"
                    " content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE archive_temp_presets_v2 (category TEXT,"
                    " slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("INSERT INTO temp_presets_v2 VALUES ('Code',0,?)", (canary,))
        con.execute("INSERT INTO settings VALUES ('sync_path','X:/production')")
        con.commit()
    finally:
        con.close()
    with open(os.path.join(data, "files", "code", "canary.md"), "w",
              encoding="utf-8") as f:
        f.write(canary)
    return canary


def test_the_incident_fixture_cannot_reach_a_fake_production_tree():
    import tempfile

    prod_root = tempfile.mkdtemp(prefix="fp-fake-production-")
    canary = make_fake_production(prod_root)
    before = tree_digest(prod_root)

    sandbox = create_sandbox("incident-replay")
    env = subprocess_env(sandbox=sandbox)
    env["PYTHONPATH"] = SRC
    env["QT_QPA_PLATFORM"] = "offscreen"
    # The fake production roots are exposed the way a careless launcher would
    # expose them: the sandbox must win regardless.
    env["FASTPROMPTER_PRODUCTION_DATA"] = os.path.join(prod_root, "data")
    env["LOCALAPPDATA"] = prod_root

    done = run_bounded([sys.executable, "-c", FIXTURE], env=env,
                       cwd=os.path.dirname(__file__))

    assert done.returncode == 0, (
        f"the contained run failed\n{done.stdout[-3000:]}\n{done.stderr[-3000:]}")
    assert "RESULT:" in done.stdout

    # 1. the fixture really ran and really wrote: the sandbox database must
    #    now carry the synthetic content. A no-op would prove nothing.
    sandbox_db = os.path.join(sandbox.root, "data", "local_data_v15.db")
    assert os.path.isfile(sandbox_db), "the run did not write its sandbox"
    con = sqlite3.connect(sandbox_db)
    try:
        rows = con.execute(
            "SELECT content FROM temp_presets_v2 WHERE category=? ORDER BY slot",
            ("Code",)).fetchall()
    finally:
        con.close()
    joined = "\n".join(r[0] or "" for r in rows)
    assert "other 0 yyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyyy" in joined, (
        "the incident fixture did not actually execute; the control is vacuous")
    assert "line 0 xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx" in joined

    # 2. the fake production tree is byte-identical
    after = tree_digest(prod_root)
    assert before == after, (
        "the fake production tree changed during a sandboxed run: "
        f"{sorted(set(before) ^ set(after))}")

    # 3. the canary note is still there, untouched
    con = sqlite3.connect(os.path.join(prod_root, "data", "local_data_v15.db"))
    try:
        row = con.execute(
            "SELECT content FROM temp_presets_v2 WHERE category='Code' "
            "AND slot=0").fetchone()
    finally:
        con.close()
    assert row and row[0] == canary


def test_the_same_fixture_is_refused_outright_without_a_sandbox():
    """Same script, no sandbox: it must abort instead of finding production."""
    import tempfile

    prod_root = tempfile.mkdtemp(prefix="fp-fake-production-nosandbox-")
    make_fake_production(prod_root)
    before = tree_digest(prod_root)

    env = {k: v for k, v in os.environ.items()}
    env.pop(ENV_ROOT, None)
    env["FASTPROMPTER_TEST_MODE"] = "1"
    env["PYTEST_CURRENT_TEST"] = "replay-without-sandbox"
    env["PYTHONPATH"] = SRC
    env["QT_QPA_PLATFORM"] = "offscreen"
    env["LOCALAPPDATA"] = prod_root

    done = run_bounded([sys.executable, "-c", FIXTURE], env=env,
                       cwd=os.path.dirname(__file__))
    assert done.returncode != 0, "an unisolated test process must refuse"
    assert "RESULT:" not in done.stdout
    assert "SANDBOX" in (done.stderr + done.stdout).upper()
    assert before == tree_digest(prod_root)
