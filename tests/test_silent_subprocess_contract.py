"""The silent-subprocess contract, tested where the implementation lives.

The inherited control asserted ``subprocess.Popen._fp_silent`` -- a global
monkeypatch that no source file in this repository ever installed. Production
deliberately does NOT patch every Popen: a library that changes subprocess
semantics process-wide is a hazard for its host. The shipped mechanism is
scoped flags at the probe call sites (``silent_creationflags`` /
``silent_startupinfo``), so this control pins that mechanism and the child
behavior it promises.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from fastprompter.core.usage_limits.cli_tools import (
    silent_creationflags,
    silent_startupinfo,
)

CREATE_NO_WINDOW = 0x08000000


def test_no_global_popen_patch_is_installed():
    """Silence is scoped to children the app starts, not to every caller."""
    assert getattr(subprocess.Popen, "_fp_silent", False) is False


def test_silent_flags_request_a_hidden_child():
    if os.name != "nt":
        pytest.skip("Windows console flags")
    flags = silent_creationflags()
    assert flags & CREATE_NO_WINDOW
    info = silent_startupinfo()
    assert info is not None
    assert info.dwFlags & subprocess.STARTF_USESHOWWINDOW
    assert info.wShowWindow == 0


def test_child_started_with_silent_flags_has_no_console_window():
    if os.name != "nt":
        pytest.skip("Windows console probe")
    code = (
        "import ctypes;"
        "print(int(ctypes.windll.kernel32.GetConsoleWindow() or 0))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, timeout=60,
        creationflags=silent_creationflags(),
        startupinfo=silent_startupinfo(),
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "0", (
        "the child inherited or created a console window")


def test_run_and_check_output_still_work():
    result = subprocess.run(
        [sys.executable, "-c", "print('ok')"], capture_output=True,
        text=True, timeout=60)
    assert result.stdout.strip() == "ok"
    out = subprocess.check_output(
        [sys.executable, "-c", "print('co')"], text=True, timeout=60)
    assert out.strip() == "co"
