"""Run one test body in a fresh interpreter (T-1628).

A theme change or a scale change calls ``QApplication.setStyleSheet`` /
``setFont``, which re-polish EVERY widget the process still owns. Their cost
therefore tracks the suite's widget history, not the test (measured: 0.9 s
standalone vs >300 s at 80 % of the full suite). The knowledge card
``qt-suite-cost-is-process-history`` names the fix: isolate the test in a child
process that owns a fresh ``QApplication`` and temp root.

Usage inside a test::

    from _isolated_run import ISOLATED_CHILD, run_isolated

    def test_something(win):
        if os.environ.get(ISOLATED_CHILD) != "1":
            run_isolated("tests/test_x.py::test_something")
            return
        ... the body ...

The parent test still appears in collection and still fails when the child
fails; the child runs the SAME function, so no assertion is duplicated or
weakened — the env flag is the only branch.
"""

from __future__ import annotations

import os
import subprocess
import sys

ISOLATED_CHILD = "FP_ISOLATED_CHILD"


def run_isolated(nodeid: str, *, timeout: float = 300.0) -> None:
    """Run ``nodeid`` in a fresh pytest process and fail if it does not pass.

    The child inherits the environment with ``ISOLATED_CHILD`` set, so the test
    function runs its body instead of recursing. Collection is restricted to
    the one node, and its output is quoted on failure so the parent traceback
    still shows the real assertion.
    """
    env = dict(os.environ)
    env[ISOLATED_CHILD] = "1"
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", nodeid, "-q", "-p", "no:cacheprovider"],
        capture_output=True, text=True, env=env, timeout=timeout,
        cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    )
    if proc.returncode != 0:
        detail = ((proc.stdout or "") + (proc.stderr or ""))[-2000:]
        raise AssertionError(
            f"isolated child for {nodeid} exited {proc.returncode}:\n{detail}")

def isolate(request, *, timeout: float = 300.0) -> bool:
    """True when this call is the parent that already spawned the child.

    Usage inside a test that applies a global stylesheet/font::

        def test_x(win, request):
            if isolate(request):
                return
            ... body ...

    The child runs the SAME nodeid with ISOLATED_CHILD=1 and therefore the
    same body; the parent fails when the child fails.
    """
    if os.environ.get(ISOLATED_CHILD) != "1":
        run_isolated(request.node.nodeid, timeout=timeout)
        return True
    return False
