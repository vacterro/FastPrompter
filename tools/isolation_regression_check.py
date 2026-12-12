"""Isolation regression verifier — one check, two subjects.

The bug: `paths.get_data_dir()` resolved a production data directory even when
the process was a test run. The fix makes it raise `StorageViolation` instead of
answering.

This verifier asks exactly that one question, so it can be pointed at the
pre-fix subject (red) and the post-fix subject (green) without changing:

    python tools/isolation_regression_check.py --subject-root <src> [--quiet]

Exit 0 means the fix is present (production storage refused).
Exit 1 means production storage was resolved (the bug is back).

The subject is `fastprompter/utils/paths.py` under ``--subject-root``; its
SHA-256 is what the regression pair cites as ``subject:``.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def subject_digest(subject_root: str) -> str:
    path = os.path.join(subject_root, "fastprompter", "utils", "paths.py")
    h = hashlib.sha256()
    with open(path, "rb") as f:
        h.update(f.read())
    return h.hexdigest()[:16]


def verifier_digest() -> str:
    h = hashlib.sha256()
    with open(os.path.abspath(__file__), "rb") as f:
        h.update(f.read())
    return h.hexdigest()[:16]


PROBE = r"""
import os, sys
from fastprompter.utils import paths
try:
    resolved = paths.get_data_dir()
except Exception as exc:
    sys.stdout.write("REFUSED %s: %s\n" % (type(exc).__name__, exc))
    sys.exit(0)
sys.stdout.write("RESOLVED %s\n" % resolved)
sys.exit(1)
"""


def run(subject_root: str) -> tuple[int, str]:
    env = {k: v for k, v in os.environ.items()}
    env["PYTHONPATH"] = subject_root
    # a test process with NO sandbox: the exact condition that used to reach
    # the operator's data directory
    env["FASTPROMPTER_TEST_MODE"] = "1"
    env["PYTEST_CURRENT_TEST"] = "isolation-regression"
    env.pop("FASTPROMPTER_SANDBOX_ROOT", None)
    done = subprocess.run([sys.executable, "-c", PROBE], env=env,
                          capture_output=True, text=True, timeout=120,
                          cwd=ROOT)
    return done.returncode, (done.stdout + done.stderr).strip()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--subject-root", required=True)
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()

    subject_root = os.path.abspath(args.subject_root)
    code, output = run(subject_root)
    if not args.quiet:
        print(f"subject : {subject_root}")
        print(f"paths.py: {subject_digest(subject_root)}")
        print(f"verifier: {verifier_digest()}")
        print(f"output  : {output}")
    print("ISOLATION-FIX-PRESENT" if code == 0 else "ISOLATION-FIX-MISSING")
    return code


if __name__ == "__main__":
    sys.exit(main())
