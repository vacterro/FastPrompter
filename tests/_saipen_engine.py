"""T-1517 — the project's single answer to "which SAIPEN engine is live?".

The implementation lives in ``tools/saipen_engine_path.py`` so the release
tools (``tools/core_unit.py``) and the release tests resolve the SAME install
instead of each carrying a copy of the search. This module only makes that
module importable from ``tests/``; a machine without an install yields None, so
a release test can skip instead of failing at collection.
"""

import sys
from pathlib import Path

_TOOLS = Path(__file__).resolve().parents[1] / "tools"
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

from saipen_engine_path import (  # noqa: E402,F401
    ENGINE_MARKER,
    ROOT,
    engine_tools,
    launcher,
    launcher_candidates,
)
