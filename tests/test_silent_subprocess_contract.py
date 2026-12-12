import subprocess
import sys


def test_popen_is_silent_and_child_has_no_console():
    assert getattr(subprocess.Popen, "_fp_silent", False)
    code = (
        "import ctypes;"
        "print(int(ctypes.windll.kernel32.GetConsoleWindow() or 0))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True,
        timeout=60)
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
