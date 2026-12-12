"""Build/verify entry point for the venv pointer check (T-1513, R1/R2/R4/R8).

    python tools/venv_health.py check  --assert --json
    python tools/venv_health.py repair --json

``check`` exits 1 and names every problem when the venv is not self-consistent,
so a build/verify script can assert it after any restore or reinstall. ``repair``
repoints ``pyvenv.cfg`` and replaces a uv trampoline with the real base binary,
backing up every file it touches first -- it never reinstalls packages.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from fastprompter.core.venv_health import main as health_main  # noqa: E402

if __name__ == "__main__":
    sys.exit(health_main())
