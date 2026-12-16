# nuitka-project: --standalone
# nuitka-project: --onefile
# nuitka-project: --enable-plugin=pyqt6
# nuitka-project: --include-package=fastprompter
# nuitka-project: --windows-console-mode=disable
# nuitka-project: --windows-icon-from-ico=_res/fastprompter.ico
# nuitka-project: --product-name=FastPrompter
# nuitka-project: --product-version=0.8.77
# nuitka-project: --file-description=FastPrompter portable snippet manager
# nuitka-project: --python-flag=no_docstrings
# nuitka-project: --python-flag=no_asserts
# nuitka-project: --output-dir=build
# nuitka-project: --assume-yes-for-downloads
# nuitka-project: --include-qt-plugins=platforms,styles,imageformats,multimedia
# T-1238: QtMultimedia is the CANONICAL audio backend (QSoundEffect gives
# real multi-channel mixing, per-channel volume, native looping and a real
# per-channel stop).  Excluding it shipped a NullTransport EXE where
# Overlay/Stack/Replace, voice phrases and ambience could not work at all.
# nuitka-project: --include-module=PyQt6.QtMultimedia
# nuitka-project: --include-data-dir=src/fastprompter/sound=sound
# v0.8.74: the operator explicitly authorized redistribution of the complete
# local sound library, including the _vault/ GoldSrc VOX/FVOX packs, in the
# public EXE. The four former --noinclude-data-files exclusions were removed
# so the whole sound tree rides along in the build.
# nuitka-project: --include-data-dir=src/fastprompter/presets=presets
# nuitka-project: --include-data-dir=_res=_res

import sys
import os
import traceback
import ctypes

# Launchers may export TZ=UTC even when Windows itself is on local time.
# datetime consults TZ on first use, so remove the override before app imports.
os.environ.pop("TZ", None)

# Add src to Python path so it can find fastprompter
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "src"))


_REQUIRED_STARTUP_MODULES = ("PyQt6", "markdown")


def _missing_startup_requirements():
    """Names of everything this interpreter cannot run the app with, or [].

    Two capabilities, not just imports: the modules AND the IANA timezone
    payload. Windows has no system tz database, so Python falls back to the
    ``tzdata`` package, and Claude's /usage answer names its zone by name
    (providers/_claude_cli.py resolves it through ZoneInfo()). An interpreter
    that imports PyQt6 and markdown but has no tzdata would start and then
    silently drop every named-zone reset time, so it is not certified.
    """
    import zoneinfo

    missing = []
    for mod in _REQUIRED_STARTUP_MODULES:
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    try:
        zoneinfo.ZoneInfo("UTC")
    except Exception:
        missing.append("tzdata")
    return missing


def _detach_inherited_console():
    """Detach from a console inherited from a launcher or parent process.

    Nuitka builds this as a GUI-subsystem binary (--windows-console-mode=disable),
    so a direct launch allocates no console. A shortcut or wrapper that starts
    the EXE from cmd/powershell can still hand it one; on Windows that shows as
    an empty black window sitting behind the real GUI. GUI mode never writes to
    stdout, so dropping the inherited handle is safe. The status-line bridge is
    excluded by its caller because it legitimately reads stdin and writes stdout.
    """
    if os.name != "nt":
        return
    try:
        ctypes.windll.kernel32.FreeConsole()
    except Exception:
        pass


def _ensure_venv_python():
    """Re-exec under the project venv interpreter when startup dependencies are missing.

    Windows opens .pyw files with whatever interpreter is associated with
    them (usually the system Python, which has no project dependencies).
    The real environment lives in the uv-managed .venv next to this file,
    so relaunch there instead of dying with ModuleNotFoundError.
    """
    venv_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".venv"))
    # Already running under the venv -> let the real error surface.
    if os.path.normcase(sys.executable).startswith(os.path.normcase(venv_dir) + os.sep):
        return

    missing = _missing_startup_requirements()

    if not missing:
        return

    exe = "pythonw.exe" if sys.stdout is None else "python.exe"
    venv_py = os.path.join(venv_dir, "Scripts", exe)
    if os.path.exists(venv_py):
        # T-1513: a complete package tree behind a broken interpreter pointer
        # (a profile restored under a new user name) is the classic Windows
        # failure. Diagnose BEFORE execv, because exec'ing into a corpse
        # discards this launcher's traceback and shows the user nothing.
        try:
            from fastprompter.core import venv_health as _venv_health
        except ImportError:
            _venv_health = None
        if _venv_health is not None:
            report = _venv_health.diagnose(venv_dir)
            if report.get("problems"):
                raise RuntimeError(_venv_health.refusal_text(report))
        os.execv(venv_py, [venv_py] + sys.argv)
    raise RuntimeError(
        f"Required startup module(s) {', '.join(missing)} not installed for current interpreter "
        f"({sys.executable}).\nExpected venv interpreter not found at:\n{venv_py}"
    )


if __name__ == "__main__":
    try:
        # Claude Code invokes this lightweight mode from its status-line hook.
        # It must run before PyQt/instance locking and must never open a window.
        if "--claude-statusline-bridge" in sys.argv:
            from fastprompter.core.usage_limits.claude_statusline import bridge_main
            sys.exit(bridge_main())
        _detach_inherited_console()
        _ensure_venv_python()
        # Import inside the guard so a broken bundle/env also produces
        from fastprompter.main import main_entry
        main_entry()
    except SystemExit as e:
        sys.exit(e.code)
    except BaseException as e:
        error_msg = traceback.format_exc()
        crash_log = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "crash.log")
        with open(crash_log, "w", encoding="utf-8") as f:
            f.write(error_msg)
        # MessageBoxW takes (HWND, Text, Caption, Type). 0x10 is MB_ICONERROR.
        # This guarantees crashes are loud and visible, directly satisfying Debater's Immediate Feedback Wrapper requirement.
        ctypes.windll.user32.MessageBoxW(0, f"FastPrompter crashed fatally:\n\n{error_msg}", "FastPrompter Fatal Error", 0x10)
        sys.exit(1)
