"""Project entry point for the canonical SAIPEN core-unit family (T-1518).

    python tools/core_unit.py focused T-### --pattern test_x.py
    python tools/core_unit.py evidence T-###          # run the family, cite it
    python tools/core_unit.py baseline                # record the family's red set

The family itself lives in ``saipen_engine.core_unit``, which ships with the
SAIPEN install and never with the project, so this entry point resolves the
live engine through the project's own resolver (``tools/saipen_engine_path.py``)
before delegating. Without an install it refuses with a named reason instead of
pretending the family ran.

Two host seams are normalised here rather than in the engine, because both are
project-environment facts:

* ``SAIPEN_HOME`` on this host names the scheduled-source tree, a different
  engine generation from the runtime the launcher executes (see the resolver).
* ``PATH`` may expose PowerShell through a Windows Store AppX execution alias:
  a zero-byte reparse point whose size says nothing about whether it can be
  spawned. The engine reads the candidate's bytes for its identity and records
  an alias as unreadable, but a launchable alias is part of the host's
  verification identity. Only a bounded probe that proves the candidate cannot
  start may drop its directory, so ``which`` falls through to Windows
  PowerShell instead of silently changing the identity every record binds.

The opt-in that lets this project record FOCUSED ticket evidence is
``tools/verification_policy.json``; publication still requires the full family.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from saipen_engine_path import engine_tools  # noqa: E402

_PROBE_CACHE: dict[str, bool] = {}


def _zero_byte_alias(path: Path) -> bool:
    """A zero-length candidate, such as a Store AppX execution alias."""
    try:
        return path.stat().st_size == 0
    except OSError:
        return True


def _launches(path: Path) -> bool:
    """Whether CreateProcess can start this zero-length candidate.

    A reparse-point alias has no bytes of its own, so ``st_size`` cannot
    decide; this bounded probe is the only evidence, and it is cached because
    one engine invocation asks at most once.
    """
    key = os.path.normcase(os.path.normpath(str(path)))
    if key in _PROBE_CACHE:
        return _PROBE_CACHE[key]
    try:
        completed = subprocess.run(
            [str(path), "-NoProfile", "-Command", "exit 0"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        verdict = completed.returncode == 0
    except (OSError, subprocess.SubprocessError):
        verdict = False
    _PROBE_CACHE[key] = verdict
    return verdict


def _without_directory(directory: Path) -> str:
    """PATH with one directory removed (Windows path comparison rules)."""
    target = os.path.normcase(os.path.normpath(str(directory)))
    kept = [
        entry for entry in os.environ.get("PATH", "").split(os.pathsep)
        if entry and os.path.normcase(os.path.normpath(entry)) != target
    ]
    return os.pathsep.join(kept)


def normalise_power_shell_path() -> Path | None:
    """Make PATH expose a PowerShell the engine can actually spawn.

    Returns the real pwsh when one is found, otherwise None after dropping a
    candidate that a bounded probe proved unlaunchable, so the engine's own
    fallback (``powershell``) applies.
    """
    found = shutil.which("pwsh")
    if not found:
        return None
    executable = Path(found)
    if not _zero_byte_alias(executable) or _launches(executable):
        return executable
    os.environ["PATH"] = _without_directory(executable.parent)
    return None


def main() -> int:
    tools = engine_tools()
    if tools is None:
        print(
            "FAIL: no live SAIPEN engine installation found; searched the "
            "SAIPEN_VALIDATE_HOME override, the launcher chain, STATE "
            "saipen_home and the skill home",
            file=sys.stderr,
        )
        return 1
    normalise_power_shell_path()
    sys.path.insert(0, str(tools))
    from saipen_engine.core_unit import main as family_main

    return family_main()


if __name__ == "__main__":
    raise SystemExit(main())
