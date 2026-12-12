"""T-1515: tools/validate.py resolves the SAIPEN engine without a hardcoded profile.

The shim used to name ``C:\\Users\\vac34\\...`` as both its default launcher
and its unreadable-launcher fallback. After the profile rename the gate exited
in 0.05 s with "canonical SAIPEN validator not found", so every release-engine
gate run was dead. The launcher shapes also grew: the per-user cmd now
delegates with ``call`` to the machine install, whose target carries a literal
``%~dp0`` that names its own bin directory.

These tests drive the shim as a subprocess against fake launcher trees and a
fake canonical validator, so the real engine is never touched.
"""

import os
import subprocess
import sys
from pathlib import Path

SHIM = Path(__file__).resolve().parents[1] / "tools" / "validate.py"


def _fake_home(root: Path, marker: str) -> Path:
    """A fake install home whose canonical validator prints ``marker``."""
    home = root / "fake_engine"
    (home / "tools").mkdir(parents=True)
    (home / "tools" / "validate.py").write_text(
        "import sys\n"
        f"print({marker!r})\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    return home


def _fake_home_with_output(root: Path, output: str, exit_code: int) -> Path:
    home = root / "fake_engine"
    (home / "tools").mkdir(parents=True)
    (home / "tools" / "validate.py").write_text(
        "import sys\n"
        f"print({output!r})\n"
        f"sys.exit({exit_code})\n",
        encoding="utf-8",
    )
    return home


def _run_shim(env_overrides: dict, cwd: Path) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in ("SAIPEN_LAUNCHER", "SAIPEN_VALIDATE_HOME")}
    env.update(env_overrides)
    return subprocess.run(
        [sys.executable, str(SHIM)],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )


def test_literal_launcher_target_resolves(tmp_path):
    home = _fake_home(tmp_path, "LITERAL-ENGINE")
    launcher = tmp_path / "bin" / "saipen.cmd"
    launcher.parent.mkdir()
    launcher.write_text(
        f'@echo off\n"python.exe" "{home / "tools" / "saipen.py"}" %*\n',
        encoding="utf-8",
    )
    result = _run_shim({"SAIPEN_LAUNCHER": str(launcher)}, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "LITERAL-ENGINE" in result.stdout


def test_launcher_follows_one_delegation_hop(tmp_path):
    home = _fake_home(tmp_path, "DELEGATED-ENGINE")
    machine = tmp_path / "machine" / "bin" / "saipen.cmd"
    machine.parent.mkdir(parents=True)
    machine.write_text(
        f'@echo off\n"python.exe" "{home / "tools" / "saipen.py"}" %*\n',
        encoding="utf-8",
    )
    user = tmp_path / "user" / "bin" / "saipen.cmd"
    user.parent.mkdir(parents=True)
    user.write_text(f'@echo off\ncall "{machine}" %*\n', encoding="utf-8")
    result = _run_shim({"SAIPEN_LAUNCHER": str(user)}, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "DELEGATED-ENGINE" in result.stdout


def test_dp0_target_resolves_relative_to_the_launcher(tmp_path):
    home = _fake_home(tmp_path, "DP0-ENGINE")
    # %~dp0 is <launcher dir>\ -- the fake launcher lives in <tmp>/bin, the
    # engine in <tmp>/runtime/x, exactly like the machine install's layout.
    runtime_tools = home / "tools"
    launcher = tmp_path / "bin" / "saipen.cmd"
    launcher.parent.mkdir()
    relative = os.path.relpath(runtime_tools / "saipen.py", launcher.parent)
    launcher.write_text(
        f'@echo off\n"python.exe" "%~dp0{relative}" %*\n', encoding="utf-8"
    )
    result = _run_shim({"SAIPEN_LAUNCHER": str(launcher)}, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "DP0-ENGINE" in result.stdout


def test_default_launcher_comes_from_localappdata(tmp_path):
    home = _fake_home(tmp_path, "LOCALAPPDATA-ENGINE")
    launcher = tmp_path / "appdata" / "saipen" / "scheduled-source" / "bin" / "saipen.cmd"
    launcher.parent.mkdir(parents=True)
    launcher.write_text(
        f'@echo off\n"python.exe" "{home / "tools" / "saipen.py"}" %*\n',
        encoding="utf-8",
    )
    result = _run_shim(
        {"LOCALAPPDATA": str(tmp_path / "appdata")},
        tmp_path,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "LOCALAPPDATA-ENGINE" in result.stdout


def test_unreadable_launcher_warns_instead_of_crashing(tmp_path):
    empty_home = tmp_path / "empty_home"
    empty_home.mkdir()
    result = _run_shim(
        {
            "SAIPEN_LAUNCHER": str(tmp_path / "missing" / "saipen.cmd"),
            "LOCALAPPDATA": str(empty_home),
            "ProgramData": str(tmp_path / "no_program_data"),
            "HOME": str(empty_home),
            "USERPROFILE": str(empty_home),
        },
        tmp_path,
    )
    combined = result.stdout + result.stderr
    assert "[launcher-unreadable]" in combined
    assert "canonical SAIPEN validator not found" in combined


def test_documented_legacy_line_is_downgraded(tmp_path):
    legacy = (
        "FAIL: mechanical provenance [saio] -- structural SAIOPS-owned events "
        "lack `[op: ...]`, so a manual structural edit cannot be distinguished "
        "from a mechanized one: .saipen/logs/LOG-004.md:190 E-964"
    )
    home = _fake_home_with_output(tmp_path, legacy, 1)
    launcher = tmp_path / "bin" / "saipen.cmd"
    launcher.parent.mkdir()
    launcher.write_text(
        f'@echo off\n"python.exe" "{home / "tools" / "saipen.py"}" %*\n',
        encoding="utf-8",
    )
    result = _run_shim({"SAIPEN_LAUNCHER": str(launcher)}, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "KNOWN-LEGACY: mechanical provenance [saio]" in result.stdout


def test_unlisted_failure_stays_blocking(tmp_path):
    unrelated = "FAIL: some-new-rule -- a defect this release introduced"
    home = _fake_home_with_output(tmp_path, unrelated, 1)
    launcher = tmp_path / "bin" / "saipen.cmd"
    launcher.parent.mkdir()
    launcher.write_text(
        f'@echo off\n"python.exe" "{home / "tools" / "saipen.py"}" %*\n',
        encoding="utf-8",
    )
    result = _run_shim({"SAIPEN_LAUNCHER": str(launcher)}, tmp_path)
    assert result.returncode == 1
    assert "FAIL: some-new-rule" in result.stdout
