"""T-1439/T-1539: freshness gates for the derived mechanism ledger.

These three controls verify that the COMMITTED ledger still matches the tree
and that `--verify` refuses drift. They were separated from
``test_t1439_mechanism_ledger_red_controls.py`` because they are self-tests of
the ledger, not product tests: a stale ledger made them fail inside the
product plane, and re-recording the ledger from that plane then made the
ledger depend on its own freshness check.

The product-behaviour controls (including the real
``project_numbox_reorder`` coverage) stay in the original file.
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
GENERATOR = ROOT / "tools" / "audit_mechanism_ledger.py"


def _load_generator_module():
    """Import the generator by path so the test runs what the gate runs."""
    sys.path.insert(0, str(GENERATOR.parent))
    try:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "audit_mechanism_ledger_under_test", GENERATOR
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.pop(0)


@pytest.fixture(scope="module")
def ledger_mod():
    return _load_generator_module()


@pytest.fixture(scope="module")
def derived(ledger_mod):
    """One derivation per module: the generator shells out to pytest."""
    return ledger_mod.derive(ROOT, None)


def test_the_collection_pass_has_an_explicit_generous_timeout(
        ledger_mod, monkeypatch):
    """T-1580: the collect-only child must not inherit the sandbox's 120 s.

    Under full-suite load a ~430-file collection exceeded the sandbox default
    and raised TimeoutExpired during the derive fixture, ERRORing the two
    freshness controls although this module passes standalone.
    """
    captured = {}

    class _Proc:
        returncode = 0
        stderr = ""
        stdout = "tests/test_x.py::test_a\n1 test collected in 0.01s\n"

    def fake_run(args, **kwargs):
        captured.update(kwargs)
        return _Proc()

    monkeypatch.setattr(ledger_mod.subprocess, "run", fake_run)
    counts = ledger_mod._collect_files(ROOT, ["tests/test_x.py"])
    assert captured.get("timeout") == 600.0
    assert counts == {"tests/test_x.py": 1}


def test_audit_01_verify_detects_a_doctored_count(ledger_mod, derived):
    """The gate has to fail on drift, otherwise `--verify` is decoration."""
    mod = ledger_mod
    committed = json.loads((ROOT / mod.LEDGER).read_text(encoding="utf-8"))
    fresh = derived
    assert mod.compare(committed, fresh) == [], "the committed ledger must match the tree"

    doctored = json.loads(json.dumps(committed))
    first = sorted(doctored["domains"])[0]
    doctored["domains"][first]["test_count"] += 1
    problems = mod.compare(doctored, fresh)
    assert any("test count" in p for p in problems), "a doctored count must be reported"


def test_audit_01_committed_inventory_matches_the_generator(ledger_mod, derived):
    """The Markdown inventory and the JSON ledger are one artifact; regenerate
    the Markdown and it must equal what is on disk."""
    mod = ledger_mod
    ledger = derived
    on_disk = (ROOT / mod.INVENTORY).read_text(encoding="utf-8")
    # The Commit line records the HEAD the document was generated at; a
    # committed artifact necessarily carries the parent commit hash, so it
    # moves on the very next commit. Everything else must match byte-for-byte.
    def _without_commit_stamp(text):
        return chr(10).join(
            line for line in text.splitlines()
            if not line.startswith("Commit: `"))
    assert (_without_commit_stamp(mod.render_inventory(ledger))
            == _without_commit_stamp(on_disk))


def test_audit_01_verify_exits_zero_on_this_tree():
    """End-to-end: the documented gate command must pass."""
    existing_path = __import__("os").environ.get("PYTHONPATH", "")
    pythonpath = "src" + (__import__("os").pathsep + existing_path
                          if existing_path else "")
    proc = subprocess.run(
        [sys.executable, str(GENERATOR), "--verify", "--root", str(ROOT)],
        capture_output=True,
        text=True,
        env={**__import__("os").environ, "PYTHONPATH": pythonpath,
             "QT_QPA_PLATFORM": "offscreen"},
        # A bulk, read-only audit (collect-only over the whole tree) needs its
        # own bound; 120 s is the child default for a normal test process and
        # is exceeded on a loaded machine by this legitimate full-tree scan.
        timeout=600,
    )
    assert proc.returncode == 0, proc.stderr
    assert "ledger matches the tree" in proc.stdout
