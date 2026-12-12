"""T-1513: interpreter-pointer health for the restored-profile venv.

The audit (SRC-188) names two silent failures. This project owns the venv half:
a uv venv restored from another user's profile keeps ``pyvenv.cfg home`` and
sometimes a trampoline ``python.exe`` pointing at a directory that no longer
exists, and the app dies without a window. These controls cover R1 (prefix must
equal the venv), R2 (trampoline is a path dependency), R3 (the launcher refuses
visibly instead of exec'ing into a corpse), R4 (repoint, never reinstall) and
R8 (back up and hash-prove before writing).
"""

import os
import subprocess

import pytest

from fastprompter.core import venv_health as vh

REAL_BINARY = b"MZ\x90\x00real-base-interpreter"
TRAMPOLINE_BINARY = b"MZ\x90\x00uv trampoline wrapper \x00python.exe"


def _make_venv(tmp_path, home: str | None = None, *, trampoline=False,
               interpreter: bytes = REAL_BINARY):
    venv = tmp_path / "project" / ".venv"
    scripts = venv / "Scripts"
    scripts.mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text(
        f"home = {home if home is not None else ''}\n"
        "implementation = CPython\n"
        "version_info = 3.12.13\n",
        encoding="utf-8",
    )
    (scripts / "python.exe").write_bytes(
        TRAMPOLINE_BINARY if trampoline else interpreter)
    (scripts / "pythonw.exe").write_bytes(TRAMPOLINE_BINARY if trampoline else b"MZw")
    return venv


def _base_interpreter(tmp_path, name="cpython-3.12.13-windows-x86_64-none"):
    base = tmp_path / "uv-python" / name
    base.mkdir(parents=True)
    (base / "python.exe").write_bytes(REAL_BINARY)
    (base / "pythonw.exe").write_bytes(b"MZw-real")
    return base


def _stub_probe(monkeypatch, *, ok: bool, prefix: str = "", error: str = ""):
    def _probe(venv_dir, timeout=vh.PROBE_TIMEOUT_S):
        return {"ok": ok, "prefix": prefix or venv_dir, "error": error}

    monkeypatch.setattr(vh, "probe_prefix", _probe)


def _stub_probe_on_home(monkeypatch):
    """A stand-in for the real interpreter: prefix follows pyvenv.cfg home."""

    def _probe(venv_dir, timeout=vh.PROBE_TIMEOUT_S):
        home = vh.read_pyvenv_home(str(venv_dir))
        if home and os.path.isdir(home):
            return {"ok": True, "prefix": str(venv_dir), "error": ""}
        return {"ok": False, "prefix": "", "error": "home does not exist"}

    monkeypatch.setattr(vh, "probe_prefix", _probe)


# -- R1: sys.prefix must be the venv itself --------------------------------

def test_a_dead_home_is_reported_as_a_missing_base_interpreter(tmp_path, monkeypatch):
    dead = str(tmp_path / "gone" / "uv" / "cpython-3.12.13-windows-x86_64-none")
    venv = _make_venv(tmp_path, home=dead)
    _stub_probe(monkeypatch, ok=True)

    report = vh.diagnose(str(venv))

    assert report["home_exists"] is False
    assert any("no longer exists" in problem for problem in report["problems"]), report
    assert any(dead in problem for problem in report["problems"]), report


def test_a_healthy_venv_has_no_problems(tmp_path, monkeypatch):
    base = _base_interpreter(tmp_path)
    venv = _make_venv(tmp_path, home=str(base))
    _stub_probe(monkeypatch, ok=True, prefix=str(venv))

    report = vh.diagnose(str(venv))

    assert report["problems"] == [], report
    assert report["prefix_ok"] is True


def test_a_prefix_that_is_not_the_venv_is_a_problem(tmp_path, monkeypatch):
    base = _base_interpreter(tmp_path)
    venv = _make_venv(tmp_path, home=str(base))
    profile_root = str(tmp_path / "vacster")
    _stub_probe(monkeypatch, ok=False, prefix=profile_root,
                error=f"sys.prefix is {profile_root!r}, not the venv directory")

    report = vh.diagnose(str(venv))

    assert report["prefix"] == profile_root
    assert report["prefix_ok"] is False
    assert any("cannot prove itself" in problem for problem in report["problems"]), report


def test_the_real_probe_rejects_a_profile_root_prefix(tmp_path, monkeypatch):
    venv = _make_venv(tmp_path)
    profile_root = "C:\\Users\\vacster"

    def _run(*_args, **_kwargs):
        return subprocess.CompletedProcess(
            args=[], returncode=0, stdout=profile_root + "\n", stderr="")

    monkeypatch.setattr(vh.subprocess, "run", _run)

    probe = vh.probe_prefix(str(venv))

    assert probe["ok"] is False
    assert probe["prefix"] == profile_root
    assert "not the venv directory" in probe["error"]


def test_the_real_probe_names_python_itself_failing(tmp_path, monkeypatch):
    venv = _make_venv(tmp_path)

    def _run(*_args, **_kwargs):
        return subprocess.CompletedProcess(
            args=[], returncode=1, stdout="",
            stderr="Fatal Python error: init_fs_encoding: failed to get the "
                   "Python codec registry\nModuleNotFoundError: No module named "
                   "'encodings'")

    monkeypatch.setattr(vh.subprocess, "run", _run)

    probe = vh.probe_prefix(str(venv))

    assert probe["ok"] is False
    assert "Fatal Python error" in probe["error"]


# -- R2: a uv trampoline is a path dependency ------------------------------

def test_a_trampoline_is_detected_and_named(tmp_path, monkeypatch):
    base = _base_interpreter(tmp_path)
    venv = _make_venv(tmp_path, home=str(base), trampoline=True)
    _stub_probe(monkeypatch, ok=True)

    report = vh.diagnose(str(venv))

    assert report["trampoline"] is True
    assert any("uv trampoline" in problem for problem in report["problems"]), report


def test_a_real_binary_is_not_mistaken_for_a_trampoline(tmp_path):
    venv = _make_venv(tmp_path)
    assert vh.is_trampoline(str(venv / "Scripts" / "python.exe")) is False


# -- R4 + R8: repoint in place, back up, prove hashes ----------------------

def test_repair_rewrites_the_home_and_keeps_packages(tmp_path, monkeypatch):
    dead = str(tmp_path / "gone" / "python")
    base = _base_interpreter(tmp_path)
    venv = _make_venv(tmp_path, home=dead)
    site_packages = venv / "Lib" / "site-packages"
    site_packages.mkdir(parents=True)
    kept = site_packages / "kept_dist"
    kept.write_bytes(b"87 packages live here")
    old_cfg = (venv / "pyvenv.cfg").read_bytes()
    _stub_probe_on_home(monkeypatch)
    monkeypatch.setattr(vh, "uv_base_candidates", lambda values: [str(base)])

    result = vh.repair(str(venv), stamp="teststamp")

    assert result["ok"] is True, result
    assert result["code"] == "REPAIRED"
    assert vh.read_pyvenv_home(str(venv)) == str(base)
    assert kept.read_bytes() == b"87 packages live here"
    backup = venv.parent / ".saipen" / "evidence" / "venv-repair" / "teststamp"
    manifest = backup / "manifest.json"
    assert manifest.is_file()
    assert (backup / "pyvenv.cfg").read_bytes() == old_cfg
    import hashlib
    import json

    recorded = json.loads(manifest.read_text(encoding="utf-8"))
    # The manifest hashes the file as it was BEFORE the rewrite: that is what
    # makes the backup auditable rather than decorative (R8).
    assert recorded["files"]["pyvenv.cfg"]["sha256"] == hashlib.sha256(
        old_cfg).hexdigest()
    assert any("rewrote pyvenv.cfg" in action for action in result["actions"]), result


def test_repair_replaces_a_trampoline_with_the_base_binary(tmp_path, monkeypatch):
    base = _base_interpreter(tmp_path)
    venv = _make_venv(tmp_path, home=str(base), trampoline=True)
    _stub_probe_on_home(monkeypatch)
    monkeypatch.setattr(vh, "uv_base_candidates", lambda values: [str(base)])

    result = vh.repair(str(venv), stamp="trampoline")

    assert result["ok"] is True, result
    assert (venv / "Scripts" / "python.exe").read_bytes() == REAL_BINARY
    backup = venv.parent / ".saipen" / "evidence" / "venv-repair" / "trampoline"
    assert (backup / "Scripts__python.exe").read_bytes() == TRAMPOLINE_BINARY


def test_repair_refuses_without_an_existing_base_and_changes_nothing(tmp_path, monkeypatch):
    dead = str(tmp_path / "gone" / "python")
    venv = _make_venv(tmp_path, home=dead)
    original = (venv / "pyvenv.cfg").read_bytes()
    monkeypatch.setattr(vh, "uv_base_candidates", lambda values: [])

    result = vh.repair(str(venv), stamp="nothing")

    assert result["ok"] is False
    assert result["code"] == "NO_BASE_INTERPRETER"
    assert (venv / "pyvenv.cfg").read_bytes() == original
    assert not (venv.parent / ".saipen" / "evidence" / "venv-repair" / "nothing").exists()


def test_repair_is_a_no_op_on_a_healthy_venv(tmp_path, monkeypatch):
    base = _base_interpreter(tmp_path)
    venv = _make_venv(tmp_path, home=str(base))
    _stub_probe(monkeypatch, ok=True, prefix=str(venv))
    original = (venv / "pyvenv.cfg").read_bytes()

    result = vh.repair(str(venv), stamp="healthy")

    assert result["ok"] is False
    assert result["code"] == "HEALTHY"
    assert (venv / "pyvenv.cfg").read_bytes() == original


def test_the_refusal_names_the_repair_not_a_reinstall(tmp_path, monkeypatch):
    dead = str(tmp_path / "gone" / "python")
    venv = _make_venv(tmp_path, home=dead)
    _stub_probe(monkeypatch, ok=True)

    text = vh.refusal_text(vh.diagnose(str(venv)))

    assert "venv_health.py repair" in text
    assert "does NOT need reinstalling" in text
    assert "no longer exists" in text


# -- R3: the launcher must refuse visibly, not exec into a corpse ----------

def _load_pyw():
    import importlib.util

    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(
        "FastPrompter", os.path.join(root, "FastPrompter.pyw"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_launcher_refuses_an_unhealthy_venv_before_execv(tmp_path, monkeypatch):
    import builtins
    import sys

    real_import = builtins.__import__

    def _guarded(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "PyQt6":
            raise ImportError("PyQt6 missing")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", _guarded)
    monkeypatch.setattr(
        vh, "diagnose",
        lambda venv_dir: {
            "venv_dir": venv_dir, "present": True, "home": "C:\\Users\\vac34",
            "home_exists": False, "interpreter": "", "trampoline": False,
            "prefix": "", "prefix_ok": False,
            "problems": ["pyvenv.cfg home points at a base interpreter that no "
                         "longer exists: C:\\Users\\vac34"],
        })
    mod = _load_pyw()
    fake_root = str(tmp_path / "project")
    venv_py = os.path.join(fake_root, ".venv", "Scripts", "python.exe")
    monkeypatch.setattr(mod, "__file__",
                        os.path.join(fake_root, "FastPrompter.pyw"))
    monkeypatch.setattr(sys, "executable",
                        os.path.join(str(tmp_path), "system", "python.exe"))
    real_exists = os.path.exists
    monkeypatch.setattr(os.path, "exists",
                        lambda p: True if p == venv_py else real_exists(p))
    calls = []
    monkeypatch.setattr(os, "execv", lambda p, a: calls.append((p, a)))

    with pytest.raises(RuntimeError) as exc_info:
        mod._ensure_venv_python()

    message = str(exc_info.value)
    assert "no longer exists" in message
    assert "venv_health.py repair" in message
    assert calls == []


def test_the_cli_assert_fails_on_a_broken_venv(tmp_path, monkeypatch, capsys):
    _make_venv(tmp_path, home=str(tmp_path / "gone"))
    _stub_probe(monkeypatch, ok=False, error="interpreter could not start")

    code = vh.main(["check", "--assert", "--project-root",
                    str(tmp_path / "project"), "--json"])

    assert code == 1
    assert "no longer exists" in capsys.readouterr().out
