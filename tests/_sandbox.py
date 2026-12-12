"""Give a subprocess its own FastPrompter storage sandbox.

A child process must never inherit the parent's storage root and must never
fall back to a production root. Headless Qt mode and a different working
directory are not isolation, so each child gets a freshly created, uniquely
named sandbox and the environment that points at it.
"""

from __future__ import annotations

import os
import subprocess
import sys

from fastprompter.utils.storage_context import create_sandbox, subprocess_env


def _kill_tree(proc: subprocess.Popen) -> None:
    """Kill a child AND anything it spawned.

    Python's ``subprocess.run(timeout=)`` kills only the direct child. If that
    child started a grandchild, the grandchild inherits the stdout pipe, the
    reader thread never returns, and one hung test becomes an aborted full-suite
    run with no summary — measured repeatedly on this machine. Killing the tree
    lets the reader finish and turns the hang into an ordinary test failure.
    """
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=30)
        else:
            os.killpg(os.getpgid(proc.pid), 9)
    except Exception:                                       # noqa: BLE001
        pass
    try:
        proc.kill()
    except Exception:                                       # noqa: BLE001
        pass


def _child_bound() -> float:
    """The one bound for a child process.

    Derived from pytest's own ``--timeout`` (75 % of it) so a child is always
    killed BEFORE pytest would kill the whole run. A hard-coded value silently
    overrode the derived one and cut slow-but-legitimate children off on a
    loaded machine.
    """
    py_timeout = _pytest_timeout_seconds()
    return max(30.0, py_timeout * 0.75) if py_timeout else 120.0


def run_bounded(argv, timeout: float | None = None, **kwargs):
    """``subprocess.run`` that cannot leak a pipe on timeout.

    Returns a CompletedProcess. Raises ``subprocess.TimeoutExpired`` with the
    output captured so far, AFTER the whole process tree is dead, so the caller
    sees a bounded, reportable failure instead of a wedged reader.
    """
    if timeout is None:
        timeout = _child_bound()
    kwargs.setdefault("stdout", subprocess.PIPE)
    kwargs.setdefault("stderr", subprocess.PIPE)
    kwargs.setdefault("text", True)
    if sys.platform != "win32":
        kwargs.setdefault("start_new_session", True)
    proc = subprocess.Popen(argv, **kwargs)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            out, err = proc.communicate(timeout=20)
        except subprocess.TimeoutExpired:                   # pragma: no cover
            out = err = ""
        raise subprocess.TimeoutExpired(argv, timeout, output=out,
                                        stderr=err) from None
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def _pytest_timeout_seconds() -> float | None:
    """The ``--timeout`` this pytest run was given, if any."""
    argv = sys.argv
    for i, arg in enumerate(argv):
        if arg.startswith("--timeout="):
            try:
                return float(arg.split("=", 1)[1])
            except ValueError:
                return None
        if arg == "--timeout" and i + 1 < len(argv):
            try:
                return float(argv[i + 1])
            except ValueError:
                return None
    return None


def install_bounded_subprocess(default_timeout: float | None = None) -> None:
    """Make every child this session starts tree-killable on timeout.

    The bound is derived from pytest's own ``--timeout`` (75 % of it) so a
    child is always killed BEFORE pytest would kill the whole run — a fixed
    bound would either cut off a legitimate slow child or lose the race with
    pytest. A caller that passes its own ``timeout=`` keeps it.

    Python's own ``subprocess.run(timeout=)`` kills only the direct child. A
    child that spawned a grandchild leaves the stdout pipe open, the reader
    thread never returns, and the whole pytest run aborts with a thread dump
    and no summary — measured repeatedly on this machine. Patching it once here
    covers every caller in the suite instead of editing ~100 call sites.

    Semantics are preserved: same return type, same ``check`` and ``input``
    handling, same ``TimeoutExpired`` (raised only after the tree is dead).
    """
    import subprocess

    if getattr(subprocess.run, "_fp_bounded", False):
        return

    if default_timeout is None:
        py_timeout = _pytest_timeout_seconds()
        default_timeout = (max(30.0, py_timeout * 0.75) if py_timeout
                           else 120.0)

    real_run = subprocess.run

    def bounded_run(*args, **kwargs):
        timeout = kwargs.pop("timeout", None)
        if timeout is None:
            timeout = default_timeout
        check = kwargs.pop("check", False)
        if not kwargs.get("stdout") and kwargs.get("capture_output"):
            kwargs["stdout"] = subprocess.PIPE
            kwargs["stderr"] = subprocess.PIPE
        kwargs.pop("capture_output", None)

        popen_kwargs = dict(kwargs)
        input_data = popen_kwargs.pop("input", None)
        if input_data is not None:
            popen_kwargs["stdin"] = subprocess.PIPE
        if sys.platform != "win32":
            popen_kwargs.setdefault("start_new_session", True)
        proc = subprocess.Popen(*args, **popen_kwargs)
        try:
            out, err = proc.communicate(input=input_data, timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_tree(proc)
            try:
                out, err = proc.communicate(timeout=20)
            except subprocess.TimeoutExpired:               # pragma: no cover
                out = err = ""
            raise subprocess.TimeoutExpired(args[0], timeout, output=out,
                                            stderr=err) from None
        completed = subprocess.CompletedProcess(args[0], proc.returncode,
                                                out, err)
        if check:
            completed.check_returncode()
        return completed

    bounded_run._fp_bounded = True
    bounded_run._fp_real = real_run
    subprocess.run = bounded_run


def child_env(label: str = "child", parent_root: str | None = None,
              **overrides) -> tuple[dict, object]:
    """Return ``(env, sandbox)`` for a child process.

    ``parent_root`` places the new sandbox under a directory the test controls
    (so it can be inspected and asserted on afterwards); by default it goes to
    the system temp dir.
    """
    sandbox = create_sandbox(label, parent_root=parent_root)
    env = subprocess_env(sandbox=sandbox)
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    for key, value in overrides.items():
        if value is not None:
            env[key] = str(value)
    return env, sandbox


def sandbox_guard_source() -> str:
    """Python source that makes a child script refuse to run unisolated.

    Prepended to subprocess scripts so a misconfigured launcher fails loudly
    instead of writing to the operator's real data.
    """
    return (
        "import os as _os, sys as _sys\n"
        "if not _os.environ.get('FASTPROMPTER_SANDBOX_ROOT'):\n"
        "    _sys.stderr.write('refusing to run without a test sandbox\\n')\n"
        "    _sys.exit(97)\n"
        "from fastprompter.utils.storage_context import require_sandbox\n"
        "require_sandbox()\n"
    )
