"""T-1518 — the project's core-unit entry point resolves a spawnable harness.

The family itself is the engine's; what this project owns is the two host seams
that made every `core_unit` run die before executing a test:

* the engine must be the install the launcher runs, not the different
  generation the host advertises through ``SAIPEN_HOME``;
* a zero-byte PowerShell candidate is only unlaunchable when a bounded probe
  says so: the Windows Store alias is a zero-byte reparse point that starts
  normally, and stripping it would silently change the verification identity
  every focused record binds.

This module is a tools-plane carrier: it runs inside the declared ``unit``
family (``unittest discover -s tools``), needs no Qt, and touches no network.
"""

from __future__ import annotations

import importlib.util
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class CoreUnitEntryT1518(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.entry = _load("core_unit_entry_t1518", "core_unit.py")
        cls.paths = _load("saipen_engine_path_t1518", "saipen_engine_path.py")

    def test_an_unlaunchable_zero_byte_alias_is_dropped_from_path(self):
        """Only a probe that says the candidate cannot start may strip it."""
        with tempfile.TemporaryDirectory() as tmp:
            alias_dir = Path(tmp)
            alias = alias_dir / "pwsh.EXE"
            alias.write_bytes(b"")
            original_path = os.environ.get("PATH", "")
            original_which = self.entry.shutil.which
            original_launches = self.entry._launches
            self.entry.shutil.which = lambda name: str(alias) if name == "pwsh" else None
            self.entry._launches = lambda path: False
            try:
                self.assertIsNone(self.entry.normalise_power_shell_path())
                entries = [os.path.normcase(os.path.normpath(p))
                           for p in os.environ.get("PATH", "").split(os.pathsep) if p]
                self.assertNotIn(os.path.normcase(os.path.normpath(str(alias_dir))), entries)
            finally:
                self.entry.shutil.which = original_which
                self.entry._launches = original_launches
                os.environ["PATH"] = original_path

    def test_a_launchable_zero_byte_alias_stays_on_path(self):
        """A zero-byte AppX reparse point can start; its directory must stay."""
        with tempfile.TemporaryDirectory() as tmp:
            alias_dir = Path(tmp)
            alias = alias_dir / "pwsh.EXE"
            alias.write_bytes(b"")
            original_path = os.environ.get("PATH", "")
            original_which = self.entry.shutil.which
            original_launches = self.entry._launches
            self.entry.shutil.which = lambda name: str(alias) if name == "pwsh" else None
            self.entry._launches = lambda path: True
            try:
                self.assertEqual(self.entry.normalise_power_shell_path(), alias)
                self.assertEqual(os.environ.get("PATH", ""), original_path)
            finally:
                self.entry.shutil.which = original_which
                self.entry._launches = original_launches
                os.environ["PATH"] = original_path

    def test_the_probe_rejects_a_zero_byte_file_that_cannot_start(self):
        """The probe verdict is the gate, not the size: an empty file fails."""
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "pwsh.EXE"
            fake.write_bytes(b"")
            self.assertFalse(self.entry._launches(fake))

    def test_a_real_pwsh_is_left_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / "pwsh.exe"
            real.write_bytes(b"MZ-not-empty")
            original_path = os.environ.get("PATH", "")
            original_which = self.entry.shutil.which
            self.entry.shutil.which = lambda name: str(real) if name == "pwsh" else None
            try:
                self.assertEqual(self.entry.normalise_power_shell_path(), real)
                self.assertEqual(os.environ.get("PATH", ""), original_path)
            finally:
                self.entry.shutil.which = original_which
                os.environ["PATH"] = original_path

    def test_missing_engine_is_refused_not_silently_skipped(self):
        original = self.entry.engine_tools
        self.entry.engine_tools = lambda: None
        try:
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = self.entry.main()
            self.assertEqual(code, 1)
            self.assertIn("FAIL: no live SAIPEN engine", err.getvalue())
        finally:
            self.entry.engine_tools = original

    def test_the_resolver_finds_a_real_engine(self):
        tools = self.paths.engine_tools()
        if tools is None:
            self.skipTest("no SAIPEN engine installation on this host")
        self.assertTrue((tools / "saipen_engine" / "closure.py").is_file())
        self.assertTrue((tools / "saipen_engine" / "core_unit.py").is_file())

    def test_the_resolver_never_returns_a_missing_directory(self):
        tools = self.paths.engine_tools()
        if tools is None:
            self.skipTest("no SAIPEN engine installation on this host")
        self.assertTrue(Path(tools).is_dir())

    def test_the_project_adopts_the_focused_policy(self):
        import json

        policy = json.loads((TOOLS / "verification_policy.json").read_text(
            encoding="utf-8"))
        self.assertEqual(
            policy, {"schema": 1, "ticket": "focused", "publication": "full"})


if __name__ == "__main__":
    unittest.main()
