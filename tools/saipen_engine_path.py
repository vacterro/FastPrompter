"""T-1517/T-1518 — resolve the live SAIPEN engine and launcher.

WHY THIS EXISTS
Three release tests hard-coded ``C:/Users/vac34/.agents/skills/saipen``. When
the profile became ``vacster`` the import raised ModuleNotFoundError at
COLLECTION time, so ``pytest tests/ tests_smoke/`` could not collect at all and
a complete-plane verified baseline was unreachable. ``tools/core_unit.py``
needs the same answer for a different reason: the canonical core-unit family
lives in ``saipen_engine``, which ships with the install and never with the
project.

Resolution follows the same authorities the project's conformance gate uses
(T-1515): an explicit override, the launcher the machine actually starts, the
``saipen_home`` bound in ``.saipen/STATE.md``, then the documented skill home.
A candidate is accepted only when it really contains
``tools/saipen_engine/closure.py``, so a stale profile path can never be
returned as if it worked.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENGINE_MARKER = Path("saipen_engine") / "closure.py"
_LAUNCHER_HOPS = 3


def _tools_of(home) -> Path | None:
    """``home/tools`` when that directory holds the real engine, else None."""
    if not home:
        return None
    try:
        tools = Path(home) / "tools"
    except (TypeError, ValueError):
        return None
    return tools if (tools / ENGINE_MARKER).is_file() else None


def _state_home() -> Path | None:
    """The ``saipen_home:`` pointer the protocol itself maintains."""
    try:
        text = (ROOT / ".saipen" / "STATE.md").read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = re.search(r'(?m)^saipen_home:\s*"?([^"\r\n]+)"?\s*$', text)
    return Path(match.group(1).strip()) if match else None


def _expand_dp0(token: str, launcher: Path) -> str:
    return re.sub(
        r"%~dp0",
        lambda _match: str(launcher.parent) + os.sep,
        token,
        flags=re.IGNORECASE,
    )


def _home_from_launcher(launcher: Path, depth: int = 0) -> Path | None:
    """The install ``launcher`` executes, following ``call`` hops."""
    if depth > _LAUNCHER_HOPS:
        return None
    try:
        text = launcher.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = re.search(r'"([^"]*[\\/]tools[\\/]saipen\.py)"', text)
    if not match:
        delegated = re.search(r'(?im)^\s*call\s+"([^"]+\.cmd)"', text)
        if not delegated:
            return None
        target = Path(_expand_dp0(delegated.group(1), launcher))
        if not target.is_absolute():
            target = launcher.parent / target
        return _home_from_launcher(target, depth + 1)
    return Path(_expand_dp0(match.group(1), launcher)).resolve().parent.parent


def launcher_candidates() -> list[Path]:
    """Per-user launcher first, machine-wide install second."""
    out: list[Path] = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        out.append(Path(local) / "saipen" / "scheduled-source" / "bin" / "saipen.cmd")
    data = os.environ.get("ProgramData")
    if data:
        out.append(Path(data) / "SAI" / "SAIPEN" / "bin" / "saipen.cmd")
    out.append(Path.home() / "saipen" / "scheduled-source" / "bin" / "saipen.cmd")
    return out


def launcher() -> Path | None:
    """The first launcher that exists on this machine."""
    for candidate in launcher_candidates():
        if candidate.is_file():
            return candidate
    return None


def engine_tools() -> Path | None:
    """``<live install>/tools``, or None when this machine has no engine.

    Order is authority order (T-1373): ``SAIPEN_VALIDATE_HOME`` is the one
    deliberate override, then the launcher (the program that actually runs the
    project), then the STATE pointer -- which can lag an engine upgrade -- and
    the skill home. ``SAIPEN_HOME`` is deliberately NOT an override: the host
    sets it to the scheduled-source tree, which on this machine is a different
    engine generation from the runtime the launcher executes, and answering
    from it would produce a receipt the journal does not recognise.
    """
    override = os.environ.get("SAIPEN_VALIDATE_HOME")
    candidates = [override and Path(override)]
    for candidate in launcher_candidates():
        home = _home_from_launcher(candidate)
        if home is not None:
            candidates.append(home)
    candidates.append(_state_home())
    candidates.append(Path.home() / ".agents" / "skills" / "saipen")
    for candidate in candidates:
        tools = _tools_of(candidate)
        if tools is not None:
            return tools
    return None
