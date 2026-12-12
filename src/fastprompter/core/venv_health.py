"""Interpreter-pointer health for this project's uv-managed ``.venv`` (T-1513).

A Windows reinstall that restores a profile under a NEW user name leaves a
uv-built venv holding absolute paths to the OLD one: the ``home`` line in
``pyvenv.cfg`` and, when uv installed a trampoline, the ``Scripts\\python.exe``
image itself. The package tree is complete in both cases, so the only symptom
is the app dying without a window -- a ``.pyw`` launcher discards its own
traceback, which is why this diagnosis has to exist as CODE and not as a note.

Everything here is stdlib-only and Qt-free: the launcher imports it BEFORE it
can know whether the venv is usable. Repairs repoint, they never reinstall --
a complete ``site-packages`` beside a broken pointer is not a reason to
re-download a runtime.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time

VENV_DIRNAME = ".venv"
PYVENV_CFG = "pyvenv.cfg"
SCRIPTS_DIRNAME = "Scripts"
# uv stamps this into the executable wrapper it generates; the file is a
# launcher that spawns the base interpreter, not a self-contained binary.
TRAMPOLINE_MARKER = b"uv trampoline"
INTERPRETER_NAMES = ("python.exe", "pythonw.exe")
PROBE_SCRIPT = "import sys;print(sys.prefix)"
PROBE_TIMEOUT_S = 20.0
# CREATE_NO_WINDOW: a health probe must not flash a console during startup.
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

REPAIR_EXIT_OK = 0
REPAIR_EXIT_REFUSED = 1


def project_venv_dir(project_dir: str) -> str:
    """The conventional venv location next to a project launcher."""
    return os.path.join(os.path.abspath(project_dir), VENV_DIRNAME)


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def read_pyvenv_home(venv_dir: str) -> str:
    """The ``home = ...`` value, or ``""`` when it cannot be read."""
    path = os.path.join(venv_dir, PYVENV_CFG)
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                key, sep, value = line.partition("=")
                if sep and key.strip().lower() == "home":
                    return value.strip()
    except OSError:
        return ""
    return ""


def read_pyvenv_values(venv_dir: str) -> dict:
    """Every ``key = value`` in ``pyvenv.cfg`` (case-folded keys)."""
    values: dict[str, str] = {}
    path = os.path.join(venv_dir, PYVENV_CFG)
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                key, sep, value = line.partition("=")
                if sep:
                    values[key.strip().lower()] = value.strip()
    except OSError:
        pass
    return values


def is_trampoline(path: str) -> bool:
    """True when ``path`` is a uv launcher hard-wired to a base interpreter."""
    try:
        with open(path, "rb") as handle:
            head = handle.read(4096)
    except OSError:
        return False
    return TRAMPOLINE_MARKER in head


def interpreter_path(venv_dir: str, gui: bool = False) -> str:
    name = "pythonw.exe" if gui else "python.exe"
    return os.path.join(venv_dir, SCRIPTS_DIRNAME, name)


def probe_prefix(venv_dir: str, timeout: float = PROBE_TIMEOUT_S) -> dict:
    """Run the venv interpreter and prove ``sys.prefix`` is the venv itself.

    A venv whose interpreter starts but reports the profile root is broken even
    though ``python.exe`` ran (the restored ``home`` resolved somewhere else).
    Returns ``{"ok", "prefix", "error"}``; never raises.
    """
    exe = interpreter_path(venv_dir)
    if not os.path.isfile(exe):
        return {"ok": False, "prefix": "", "error": "interpreter is missing"}
    try:
        proc = subprocess.run(
            [exe, "-c", PROBE_SCRIPT],
            capture_output=True, text=True, timeout=timeout,
            creationflags=_NO_WINDOW, stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "prefix": "",
                "error": f"interpreter did not answer within {int(timeout)}s"}
    except OSError as exc:
        return {"ok": False, "prefix": "",
                "error": f"interpreter could not start: {exc}"}
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip().splitlines()
        return {"ok": False, "prefix": "",
                "error": (detail[0][:200] if detail
                          else f"interpreter exited {proc.returncode}")}
    lines = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
    prefix = lines[-1] if lines else ""
    if not prefix:
        return {"ok": False, "prefix": "", "error": "interpreter printed no sys.prefix"}
    if _norm(prefix) != _norm(venv_dir):
        return {"ok": False, "prefix": prefix,
                "error": f"sys.prefix is {prefix!r}, not the venv directory"}
    return {"ok": True, "prefix": prefix, "error": ""}


def diagnose(venv_dir: str) -> dict:
    """Everything wrong with this venv, in the order a human should fix it."""
    venv_dir = os.path.abspath(venv_dir)
    home = read_pyvenv_home(venv_dir)
    exe = interpreter_path(venv_dir)
    report = {
        "venv_dir": venv_dir,
        "present": os.path.isdir(venv_dir),
        "home": home,
        "home_exists": bool(home) and os.path.isdir(home),
        "interpreter": exe,
        "trampoline": is_trampoline(exe),
        "prefix": "",
        "prefix_ok": False,
        "problems": [],
    }
    problems = report["problems"]
    if not report["present"]:
        problems.append(f"the project venv does not exist at {venv_dir}")
        return report
    if not os.path.isfile(exe):
        problems.append(f"the venv has no interpreter at {exe}")
    if report["trampoline"]:
        problems.append(
            "Scripts\\python.exe is a uv trampoline: a launcher hard-wired to "
            "the base interpreter path it was built with, not a real binary")
    if not home:
        problems.append(
            f"{PYVENV_CFG} does not name a base interpreter (no 'home =' line)")
    elif not report["home_exists"]:
        problems.append(
            f"{PYVENV_CFG} home points at a base interpreter that no longer "
            f"exists: {home}")
    if os.path.isfile(exe) and not report["trampoline"]:
        probe = probe_prefix(venv_dir)
        report["prefix"] = probe["prefix"]
        report["prefix_ok"] = probe["ok"]
        if not probe["ok"]:
            problems.append(f"the venv interpreter cannot prove itself: {probe['error']}")
    return report


def refusal_text(report: dict, repair_command: str | None = None) -> str:
    """The message the launcher shows instead of dying silently."""
    venv_dir = report.get("venv_dir") or VENV_DIRNAME
    lines = [
        "The project virtual environment is unhealthy, so FastPrompter cannot "
        "start under it.",
        f"Venv: {venv_dir}",
        "",
    ]
    lines.extend(f"- {problem}" for problem in report.get("problems") or ())
    command = repair_command or (
        f"python tools/venv_health.py repair --project-root "
        f"{os.path.dirname(venv_dir)}")
    lines.extend([
        "",
        "A complete site-packages does NOT need reinstalling; the pointer can "
        "be repaired in place:",
        f"  {command}",
    ])
    return "\n".join(lines)


# -- repair ---------------------------------------------------------------
# R4: repoint, never reinstall. R8: back up first, and record real file
# hashes so the keep-set is proven rather than assumed.

def _sha256(path: str) -> str:
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
    except OSError:
        return ""
    return digest.hexdigest()


def uv_base_candidates(values: dict) -> list[str]:
    """Existing uv-managed base interpreters, best match first.

    ``pyvenv.cfg`` records the version it was built against, so an exact patch
    match is preferred over the same major.minor, and anything else is a last
    resort. Only directories that actually contain an interpreter are offered:
    a path that does not exist is the fault being repaired, never a candidate.
    """
    roots = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        roots.append(os.path.join(appdata, "uv", "python"))
    roots.append(os.path.expanduser(os.path.join("~", "AppData", "Roaming",
                                                 "uv", "python")))
    wanted = str(values.get("version_info") or "").strip()
    short = ".".join(wanted.split(".")[:2]) if wanted else ""
    found: list[tuple[int, str]] = []
    seen: set[str] = set()
    for root in roots:
        try:
            entries = sorted(os.listdir(root))
        except OSError:
            continue
        for name in entries:
            candidate = os.path.join(root, name)
            key = _norm(candidate)
            if key in seen or not os.path.isdir(candidate):
                continue
            seen.add(key)
            if not os.path.isfile(os.path.join(candidate, "python.exe")):
                continue
            rank = 2
            if wanted and wanted in name:
                rank = 0
            elif short and short in name:
                rank = 1
            found.append((rank, candidate))
    found.sort(key=lambda item: (item[0], item[1]))
    return [candidate for _rank, candidate in found]


def _backup(venv_dir: str, stamp: str) -> str:
    """Copy every file this repair may overwrite, with a hash manifest.

    Nothing is deleted, so the backup is a convenience for the caller, not a
    licence to touch files the repair did not plan for.
    """
    project = os.path.dirname(venv_dir)
    backup = os.path.join(project, ".saipen", "evidence", "venv-repair", stamp)
    os.makedirs(backup, exist_ok=True)
    manifest = {"stamp": stamp, "venv_dir": venv_dir, "files": {}}
    names = [PYVENV_CFG] + [os.path.join(SCRIPTS_DIRNAME, name)
                            for name in INTERPRETER_NAMES]
    for rel in names:
        source = os.path.join(venv_dir, rel)
        if not os.path.isfile(source):
            continue
        target = os.path.join(backup, rel.replace(os.sep, "__"))
        shutil.copy2(source, target)
        manifest["files"][rel] = {
            "backup": os.path.basename(target),
            "sha256": _sha256(source),
            "size_bytes": os.path.getsize(source),
        }
    with open(os.path.join(backup, "manifest.json"), "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=2, sort_keys=True)
    return backup


def _rewrite_home(venv_dir: str, new_home: str) -> None:
    """Replace the ``home`` line in place, keeping every other line verbatim."""
    path = os.path.join(venv_dir, PYVENV_CFG)
    with open(path, encoding="utf-8", errors="replace") as handle:
        lines = handle.read().splitlines()
    replaced = False
    for index, line in enumerate(lines):
        key, sep, _value = line.partition("=")
        if sep and key.strip().lower() == "home":
            lines[index] = f"home = {new_home}"
            replaced = True
            break
    if not replaced:
        lines.insert(0, f"home = {new_home}")
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("\n".join(lines) + "\n")
    os.replace(temp, path)


def repair(venv_dir: str, stamp: str | None = None) -> dict:
    """Repoint a broken venv. Never installs, downloads or deletes packages."""
    venv_dir = os.path.abspath(venv_dir)
    report = diagnose(venv_dir)
    result = {
        "ok": False,
        "code": "",
        "venv_dir": venv_dir,
        "backup": "",
        "actions": [],
        "before": report,
        "after": None,
    }
    if not report["present"]:
        result["code"] = "VENV_MISSING"
        return result
    if not report["problems"]:
        result["code"] = "HEALTHY"
        return result

    values = read_pyvenv_values(venv_dir)
    needs_home = not report["home_exists"]
    needs_binary = report["trampoline"]
    if not needs_home and not needs_binary:
        # A prefix mismatch with an existing base is not a pointer the repair
        # may rewrite: the cause is elsewhere (env var, moved base), and a
        # guessed rewrite would hide it.
        result["code"] = "UNREPAIRABLE_POINTER"
        return result

    base = ""
    if needs_home or needs_binary:
        wanted = report["home"] if report["home_exists"] else ""
        candidates = uv_base_candidates(values)
        if wanted and _norm(wanted) in {_norm(c) for c in candidates}:
            base = wanted
        elif candidates:
            base = candidates[0]
        else:
            result["code"] = "NO_BASE_INTERPRETER"
            return result
        if needs_binary and not os.path.isfile(os.path.join(base, "python.exe")):
            result["code"] = "NO_BASE_INTERPRETER"
            return result

    stamp = stamp or time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    result["backup"] = _backup(venv_dir, stamp)
    if needs_home:
        _rewrite_home(venv_dir, base)
        result["actions"].append(f"rewrote {PYVENV_CFG} home to {base}")
    if needs_binary:
        for name in INTERPRETER_NAMES:
            target = os.path.join(venv_dir, SCRIPTS_DIRNAME, name)
            if not is_trampoline(target):
                continue
            source = os.path.join(base, name)
            if not os.path.isfile(source):
                continue
            shutil.copy2(source, target)
            result["actions"].append(
                f"replaced trampoline {SCRIPTS_DIRNAME}\\{name} with the real "
                "base binary")

    after = diagnose(venv_dir)
    result["after"] = after
    result["ok"] = not after["problems"]
    result["code"] = "REPAIRED" if result["ok"] else "STILL_BROKEN"
    return result


def main(argv: list[str] | None = None) -> int:
    """CLI: ``check`` proves health, ``repair`` repoints in place."""
    argv = list(sys.argv[1:] if argv is None else argv)
    command = argv[0] if argv else "check"
    project = os.getcwd()
    as_json = "--json" in argv
    require = "--assert" in argv
    if "--project-root" in argv:
        project = argv[argv.index("--project-root") + 1]
    venv_dir = project_venv_dir(project)
    if command == "repair":
        outcome = repair(venv_dir)
        payload = outcome
        code = REPAIR_EXIT_OK if outcome["ok"] else REPAIR_EXIT_REFUSED
    elif command == "check":
        report = diagnose(venv_dir)
        payload = {"ok": not report["problems"], **report}
        code = REPAIR_EXIT_OK if payload["ok"] else REPAIR_EXIT_REFUSED
        if require and not payload["ok"]:
            payload["refusal"] = refusal_text(report)
    else:
        print(f"unknown command {command!r}; use check or repair")
        return 2
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    elif payload["ok"]:
        print(f"venv healthy: {payload['venv_dir'] if 'venv_dir' in payload else venv_dir}")
        for action in payload.get("actions") or ():
            print(f"- {action}")
    else:
        problems = (payload.get("after") or payload).get("problems") or []
        for problem in problems:
            print(f"- {problem}")
        if payload.get("code") == "NO_BASE_INTERPRETER":
            print("no existing base interpreter found: reinstall is required")
    return code


if __name__ == "__main__":
    sys.exit(main())
