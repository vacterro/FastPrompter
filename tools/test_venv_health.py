"""T-1513 (tools plane) — venv interpreter-pointer health.

This is the tools/: carrier the SAIPEN focused-unit evidence gate can
authenticate (``core_unit.py focused T-1513 --pattern test_venv_health.py``).
The full pytest control set lives in ``tests/test_venv_health_t1513.py``; this
file repeats the load-bearing checks so the repair behaviour is provable from
the tools plane too, without Qt and without spawning a real interpreter.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from fastprompter.core import venv_health as vh  # noqa: E402

REAL_BINARY = b"MZ\x90\x00real-base-interpreter"
TRAMPOLINE_BINARY = b"MZ\x90\x00uv trampoline wrapper \x00python.exe"


class VenvHealthT1513(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._saved = {}

    def tearDown(self):
        for name, value in self._saved.items():
            setattr(vh, name, value)
        self._tmp.cleanup()

    # -- helpers ---------------------------------------------------------
    def _patch(self, name, value):
        self._saved.setdefault(name, getattr(vh, name))
        setattr(vh, name, value)

    def _venv(self, home="", trampoline=False):
        venv = self.root / "project" / ".venv"
        scripts = venv / "Scripts"
        scripts.mkdir(parents=True)
        (venv / "pyvenv.cfg").write_text(
            f"home = {home}\nversion_info = 3.12.13\n", encoding="utf-8")
        (scripts / "python.exe").write_bytes(
            TRAMPOLINE_BINARY if trampoline else REAL_BINARY)
        (scripts / "pythonw.exe").write_bytes(b"MZw")
        return venv

    def _base(self):
        base = self.root / "uv" / "cpython-3.12.13-windows-x86_64-none"
        base.mkdir(parents=True)
        (base / "python.exe").write_bytes(REAL_BINARY)
        (base / "pythonw.exe").write_bytes(b"MZw-real")
        return base

    def _probe(self, ok, prefix="", error="", on_home=False):
        def _probe(venv_dir, timeout=vh.PROBE_TIMEOUT_S):
            if on_home:
                home = vh.read_pyvenv_home(str(venv_dir))
                if home and os.path.isdir(home):
                    return {"ok": True, "prefix": str(venv_dir), "error": ""}
                return {"ok": False, "prefix": "", "error": "home missing"}
            return {"ok": ok, "prefix": prefix or venv_dir, "error": error}

        self._patch("probe_prefix", _probe)

    # -- R1: prefix must equal the venv ----------------------------------
    def test_a_dead_home_is_named_as_a_missing_base_interpreter(self):
        dead = str(self.root / "gone" / "python")
        venv = self._venv(home=dead)
        self._probe(True)

        report = vh.diagnose(str(venv))

        self.assertFalse(report["home_exists"])
        self.assertTrue(any("no longer exists" in p for p in report["problems"]),
                        report["problems"])

    def test_a_healthy_venv_has_no_problems(self):
        base = self._base()
        venv = self._venv(home=str(base))
        self._probe(True, prefix=str(venv))

        report = vh.diagnose(str(venv))

        self.assertEqual([], report["problems"])
        self.assertTrue(report["prefix_ok"])

    def test_the_real_probe_rejects_a_profile_root_prefix(self):
        venv = self._venv()
        saved = subprocess.run

        def _run(*_args, **_kwargs):
            return subprocess.CompletedProcess(
                args=[], returncode=0, stdout="C:\\Users\\vacster\n", stderr="")

        vh.subprocess.run = _run
        try:
            probe = vh.probe_prefix(str(venv))
        finally:
            vh.subprocess.run = saved

        self.assertFalse(probe["ok"])
        self.assertEqual("C:\\Users\\vacster", probe["prefix"])

    def test_the_real_probe_names_python_failing_to_initialise(self):
        venv = self._venv()
        saved = subprocess.run

        def _run(*_args, **_kwargs):
            return subprocess.CompletedProcess(
                args=[], returncode=1, stdout="",
                stderr="Fatal Python error: init_fs_encoding\n"
                       "ModuleNotFoundError: No module named 'encodings'")

        vh.subprocess.run = _run
        try:
            probe = vh.probe_prefix(str(venv))
        finally:
            vh.subprocess.run = saved

        self.assertFalse(probe["ok"])
        self.assertIn("Fatal Python error", probe["error"])

    # -- R2: trampoline is a path dependency -----------------------------
    def test_a_uv_trampoline_is_detected(self):
        base = self._base()
        venv = self._venv(home=str(base), trampoline=True)
        self._probe(True)

        report = vh.diagnose(str(venv))

        self.assertTrue(report["trampoline"])
        self.assertTrue(any("uv trampoline" in p for p in report["problems"]))

    # -- R4 + R8: repoint, back up, keep packages ------------------------
    def test_repair_rewrites_home_and_backs_up_with_hashes(self):
        base = self._base()
        venv = self._venv(home=str(self.root / "gone"))
        packages = venv / "Lib" / "site-packages"
        packages.mkdir(parents=True)
        kept = packages / "kept_dist"
        kept.write_bytes(b"packages must survive a pointer repair")
        old_cfg = (venv / "pyvenv.cfg").read_bytes()
        self._probe(True, on_home=True)
        self._patch("uv_base_candidates", lambda values: [str(base)])

        result = vh.repair(str(venv), stamp="tools-plane")

        self.assertTrue(result["ok"], result)
        self.assertEqual("REPAIRED", result["code"])
        self.assertEqual(str(base), vh.read_pyvenv_home(str(venv)))
        self.assertEqual(b"packages must survive a pointer repair",
                         kept.read_bytes())
        backup = (self.root / "project" / ".saipen" / "evidence" /
                  "venv-repair" / "tools-plane")
        self.assertEqual(old_cfg, (backup / "pyvenv.cfg").read_bytes())
        self.assertTrue((backup / "manifest.json").is_file())

    def test_repair_replaces_a_trampoline_with_the_real_binary(self):
        base = self._base()
        venv = self._venv(home=str(base), trampoline=True)
        self._probe(True, on_home=True)
        self._patch("uv_base_candidates", lambda values: [str(base)])

        result = vh.repair(str(venv), stamp="trampoline")

        self.assertTrue(result["ok"], result)
        self.assertEqual(REAL_BINARY,
                         (venv / "Scripts" / "python.exe").read_bytes())

    def test_repair_refuses_without_a_base_and_writes_nothing(self):
        venv = self._venv(home=str(self.root / "gone"))
        original = (venv / "pyvenv.cfg").read_bytes()
        self._patch("uv_base_candidates", lambda values: [])

        result = vh.repair(str(venv), stamp="nothing")

        self.assertFalse(result["ok"])
        self.assertEqual("NO_BASE_INTERPRETER", result["code"])
        self.assertEqual(original, (venv / "pyvenv.cfg").read_bytes())

    def test_repair_is_read_only_on_a_healthy_venv(self):
        base = self._base()
        venv = self._venv(home=str(base))
        self._probe(True, prefix=str(venv))
        original = (venv / "pyvenv.cfg").read_bytes()

        result = vh.repair(str(venv), stamp="healthy")

        self.assertEqual("HEALTHY", result["code"])
        self.assertEqual(original, (venv / "pyvenv.cfg").read_bytes())

    def test_the_refusal_names_the_in_place_repair(self):
        venv = self._venv(home=str(self.root / "gone"))
        self._probe(True)

        text = vh.refusal_text(vh.diagnose(str(venv)))

        self.assertIn("venv_health.py repair", text)
        self.assertIn("does NOT need reinstalling", text)


if __name__ == "__main__":
    unittest.main()
