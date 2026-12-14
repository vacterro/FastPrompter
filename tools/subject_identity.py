"""One verification subject: which tree, which commit, which versions, which artifact.

A green test log proves nothing about a candidate unless the log names the SAME
tree the archive was built from.  Two FastPrompter worktrees coexist (``main`` at
0.8.73 and ``integrate/0.8.76`` at 0.8.76), so "the repository passes" is not a
statement about one subject.  This module records the subject and refuses an
export whose subject is not the recorded canonical one.

Subject fields (XVI section 9):

* ``worktree``        -- absolute path the receipts were produced in
* ``branch``/``head`` -- resolved git identity of that worktree
* ``dirty``           -- CLEAN / DIRTY_TRACKED / DIRTY_UNTRACKED / MIXED
* ``fingerprint``     -- sha256 over every exported member (rel + content digest)
* ``versions``        -- VERSION, pyproject, Cargo, package ``__init__``
* ``native``          -- native extension presence and hash, if any
* ``artifact``        -- newest packaged EXE receipt, if one exists in the tree
* ``probe``           -- newest packaged runtime probe receipt, if one exists
* ``saipen``          -- project memory identity (last_event + file hash)

Policy:
* A missing ``.saipen/CANONICAL.json`` is not an error by itself; the caller
  decides (interactive export) but a receipt says ``recorded: false``.
* A pointer that exists and disagrees with the tree fails closed.
* Version surfaces that disagree with each other fail closed: an artifact
  labelled 0.8.76 built from 0.8.73 sources is the defect this module exists for.

The link-worktree trap this also names: the project ``.venv`` carries an
editable-install finder that resolves ``fastprompter`` to the MAIN worktree no
matter which worktree runs pytest.  ``source_import_problems()`` reports that so
a run can refuse to attribute results to the wrong tree.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import subprocess
import time

POINTER_REL = ".saipen/CANONICAL.json"
_VERSION_RE = re.compile(r'^\s*version\s*=\s*"([^"]+)"', re.MULTILINE)


def _git(root: pathlib.Path, *args: str) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _sha256_file(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _first_version(text: str) -> str | None:
    match = _VERSION_RE.search(text or "")
    return match.group(1) if match else None


def version_metadata(root: pathlib.Path) -> dict:
    """Every build surface that states a product version, and their agreement.

    ``FastPrompter.pyw`` carries the Nuitka ``--product-version``, which is what
    Windows shows in the EXE properties; it drifted to 0.8.75 while VERSION,
    pyproject and Cargo said 0.8.76, so it is a required surface here.  The
    package ``__init__`` is optional: this project states its version in file
    surfaces, and an absent declaration must not read as a disagreement.
    """
    surfaces: dict[str, str | None] = {}
    version_file = root / "VERSION"
    surfaces["VERSION"] = (version_file.read_text(encoding="utf-8").strip()
                           if version_file.is_file() else None)
    pyproject = root / "pyproject.toml"
    if pyproject.is_file():
        try:
            import tomllib

            with pyproject.open("rb") as handle:
                surfaces["pyproject.toml"] = (
                    tomllib.load(handle).get("project", {}).get("version"))
        except (OSError, ValueError, ImportError):
            surfaces["pyproject.toml"] = _first_version(
                pyproject.read_text(encoding="utf-8", errors="replace"))
    else:
        surfaces["pyproject.toml"] = None
    cargo = root / "rust/Cargo.toml"
    surfaces["rust/Cargo.toml"] = (_first_version(
        cargo.read_text(encoding="utf-8", errors="replace"))
        if cargo.is_file() else None)
    launcher = root / "FastPrompter.pyw"
    product = None
    if launcher.is_file():
        match = re.search(r"--product-version=([^\s]+)",
                          launcher.read_text(encoding="utf-8", errors="replace"))
        product = match.group(1) if match else None
    surfaces["FastPrompter.pyw"] = product
    package = root / "src" / "fastprompter" / "__init__.py"
    if package.is_file():
        declared_in_package = _first_version(
            package.read_text(encoding="utf-8", errors="replace"))
        if declared_in_package:
            surfaces["src/fastprompter/__init__.py"] = declared_in_package
    required = ("VERSION", "pyproject.toml", "rust/Cargo.toml",
                "FastPrompter.pyw")
    declared = {value for value in surfaces.values() if value}
    return {
        "surfaces": surfaces,
        "declared": sorted(declared),
        "agrees": (len(declared) == 1
                   and all(surfaces.get(name) for name in required)),
    }


def dirty_state(root: pathlib.Path) -> dict:
    """Classify local changes without touching them."""
    status = _git(root, "status", "--porcelain")
    lines = [line for line in status.splitlines() if line.strip()]
    tracked = [line for line in lines if not line.startswith("??")]
    untracked = [line for line in lines if line.startswith("??")]
    if not lines:
        state = "CLEAN"
    elif tracked and untracked:
        state = "MIXED"
    elif tracked:
        state = "DIRTY_TRACKED"
    else:
        state = "DIRTY_UNTRACKED"
    return {
        "state": state,
        "tracked_changes": len(tracked),
        "untracked_entries": len(untracked),
        "has_uncommitted_changes": bool(tracked),
    }


def publication_state(root: pathlib.Path) -> dict:
    """Whether the candidate is on a remote, derived from git -- never assumed.

    A receipt that says "ready to publish" while nothing was pushed is the
    kind of claim this campaign exists to remove.
    """
    remotes = _git(root, "branch", "-r", "--contains", "HEAD")
    remote_branches = sorted(line.strip(" *") for line in remotes.splitlines()
                             if line.strip())
    tags = _git(root, "tag", "--points-at", "HEAD")
    tag_names = sorted(name for name in tags.splitlines() if name.strip())
    return {
        "state": "PUBLISHED" if remote_branches or tag_names else "UNPUBLISHED",
        "remote_branches_containing_head": remote_branches,
        "tags_pointing_at_head": tag_names,
    }


def native_identity(root: pathlib.Path) -> dict:
    """The native extension that would be loaded from this tree, if present."""
    candidates: list[pathlib.Path] = []
    for pattern in ("src/fastprompter/fastprompter_native*.*",
                    "src/fastprompter/*_native.*",
                    "fastprompter_native*.*"):
        candidates.extend(root.glob(pattern))
    files = sorted({path for path in candidates
                    if path.is_file() and path.suffix in (".pyd", ".so", ".dll")})
    installed: dict = {"found": False}
    try:
        import importlib.util

        spec = importlib.util.find_spec("fastprompter_native")
    except (ImportError, ValueError, AttributeError):
        spec = None
    origin = getattr(spec, "origin", None) if spec is not None else None
    if origin and pathlib.Path(origin).is_file():
        installed = {
            "found": True,
            "path": str(origin),
            "bytes": pathlib.Path(origin).stat().st_size,
            "sha256": _sha256_file(pathlib.Path(origin)),
        }
    return {
        "present": bool(files) or installed["found"],
        "files": [{"path": path.relative_to(root).as_posix(),
                   "bytes": path.stat().st_size,
                   "sha256": _sha256_file(path)} for path in files],
        "installed": installed,
    }


def _newest(root: pathlib.Path, pattern: str) -> pathlib.Path | None:
    found = [path for path in root.glob(pattern) if path.is_file()]
    if not found:
        return None
    return max(found, key=lambda path: path.stat().st_mtime)


def artifact_identity(root: pathlib.Path) -> dict:
    """Newest packaged build/probe receipt in this tree (never a copied hash)."""
    report_path = _newest(root, ".saipen/evidence/**/release/build_report.json")
    artifact: dict = {"present_in_tree": False, "receipt": None, "exe": None}
    if report_path is not None:
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            report = {}
        exe = report.get("exe") or {}
        artifact = {
            "present_in_tree": False,
            "receipt": report_path.relative_to(root).as_posix(),
            "recorded_at": report.get("recorded_at"),
            "native_backend": report.get("native_backend"),
            "exe": {"path": exe.get("path"), "size": exe.get("size"),
                    "sha256": exe.get("sha256")},
        }
        exe_path = root / "build" / "FastPrompter.exe"
        if exe_path.is_file():
            artifact["present_in_tree"] = True
            artifact["exe"]["size"] = exe_path.stat().st_size
            artifact["exe"]["sha256"] = _sha256_file(exe_path)
    return artifact


def probe_identity(root: pathlib.Path) -> dict:
    path = _newest(root, ".saipen/evidence/**/release/probe_release_result.json")
    if path is None:
        return {"present": False}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"present": False, "receipt": path.relative_to(root).as_posix()}
    checks = payload.get("checks") or []
    passed = sum(1 for check in checks if check.get("status") == "PASS")
    return {
        "present": True,
        "receipt": path.relative_to(root).as_posix(),
        "ok": payload.get("ok"),
        "native": payload.get("native"),
        "exe_sha256": payload.get("exe_sha256"),
        "checks_passed": passed,
        "checks_total": len(checks),
    }


def saipen_identity(root: pathlib.Path) -> dict:
    state_path = root / ".saipen" / "STATE.md"
    if not state_path.is_file():
        return {"present": False}
    text = state_path.read_text(encoding="utf-8", errors="replace")

    def field(name: str) -> str | None:
        match = re.search(rf"^{name}:\s*(.+)$", text, re.MULTILINE)
        return match.group(1).strip().strip('"') if match else None

    return {
        "present": True,
        "last_event": field("last_event"),
        "phase": field("phase"),
        "updated": field("updated"),
        "sha256": _sha256_file(state_path),
    }


def source_fingerprint(members) -> str:
    """Deterministic digest over (relative path, content digest) members."""
    digest = hashlib.sha256()
    for rel, sha in sorted(members):
        digest.update(rel.encode("utf-8") + b"\0" + sha.encode("ascii") + b"\n")
    return digest.hexdigest()


def read_pointer(root: pathlib.Path) -> dict | None:
    path = root / POINTER_REL
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"_unreadable": True}
    return payload if isinstance(payload, dict) else {"_unreadable": True}


def subject(root: pathlib.Path, *, fingerprint: str | None = None,
            members: int | None = None) -> dict:
    """The complete verification subject of ``root``."""
    root = root.resolve()
    versions = version_metadata(root)
    return {
        "schema": 1,
        "worktree": str(root),
        "git": {
            "branch": _git(root, "rev-parse", "--abbrev-ref", "HEAD"),
            "head": _git(root, "rev-parse", "HEAD"),
            "head_short": _git(root, "rev-parse", "--short", "HEAD"),
            "common_dir": _git(root, "rev-parse", "--path-format=absolute",
                               "--git-common-dir"),
        },
        "dirty": dirty_state(root),
        "publication": publication_state(root),
        "versions": versions,
        "fingerprint": {"sha256": fingerprint, "members": members,
                        "algorithm": "sha256(rel\\0content_sha256\\n, sorted)"},
        "native": native_identity(root),
        "artifact": artifact_identity(root),
        "probe": probe_identity(root),
        "saipen": saipen_identity(root),
        "recorded_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }


def identity_problems(current: dict, pointer: dict | None) -> list[str]:
    """Reasons ``current`` is not the recorded canonical subject (empty = ok)."""
    if pointer is None:
        return ["no canonical subject recorded (.saipen/CANONICAL.json absent)"]
    if pointer.get("_unreadable"):
        return [f"canonical subject is unreadable: {POINTER_REL}"]
    problems: list[str] = []
    recorded_root = pointer.get("worktree")
    if recorded_root and os.path.normcase(os.path.realpath(recorded_root)) != \
            os.path.normcase(os.path.realpath(current["worktree"])):
        problems.append(
            f"worktree mismatch: current {current['worktree']!r} "
            f"is not recorded {recorded_root!r}")
    recorded_head = pointer.get("head")
    current_head = current["git"]["head"]
    if recorded_head and current_head and recorded_head != current_head:
        # A descendant of the recorded candidate is a newer candidate: that is
        # the documented convergence target, not a different subject.  A head
        # outside that lineage is a different tree history and fails closed.
        descendant = bool(pointer.get("allow_descendants")) and _is_ancestor(
            pathlib.Path(current["worktree"]), recorded_head, current_head)
        if not descendant:
            problems.append(
                "head mismatch: current "
                f"{current_head[:12]} is not recorded {recorded_head[:12]}"
                " and is not its descendant")
    if not current["versions"]["agrees"]:
        problems.append(
            "version surfaces disagree: "
            + json.dumps(current["versions"]["surfaces"], sort_keys=True))
    recorded_version = pointer.get("version")
    declared = current["versions"]["declared"]
    if recorded_version and declared and recorded_version not in declared:
        problems.append(
            f"version mismatch: current {declared} "
            f"is not recorded {recorded_version}")
    return problems


def _is_ancestor(root: pathlib.Path, ancestor: str, descendant: str) -> bool:
    """True when ``ancestor`` is reachable from ``descendant`` in this tree."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "merge-base", "--is-ancestor",
             ancestor, descendant],
            capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def record(root: pathlib.Path, *, branch: str | None = None) -> dict:
    """Write the pointer for ``root``. Returns the written payload."""
    payload = subject(root)
    pointer = {
        "schema": 1,
        "kind": "fastprompter-canonical-subject",
        "worktree": payload["worktree"],
        "branch": branch or payload["git"]["branch"],
        "head": payload["git"]["head"],
        "allow_descendants": True,
        "version": (payload["versions"]["declared"] or [None])[0],
        "recorded_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    path = root / POINTER_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(pointer, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")
    return pointer


def source_import_problems(exempt_root: pathlib.Path) -> list[str]:
    """Does ``import fastprompter`` resolve inside ``exempt_root``?

    The project ``.venv`` installs an editable finder that pins the MAIN
    worktree.  A pytest run started in a linked worktree then executes main's
    source while its log claims the linked tree.  Any receipt that attributes
    results to a tree must call this first.
    """
    try:
        import fastprompter
    except Exception as exc:                            # noqa: BLE001
        return [f"fastprompter is not importable: {type(exc).__name__}: {exc}"]
    module_path = pathlib.Path(getattr(fastprompter, "__file__", "") or "").resolve()
    root = exempt_root.resolve()
    try:
        module_path.relative_to(root)
    except ValueError:
        return [f"fastprompter resolves to {module_path}, outside {root}"]
    return []


if __name__ == "__main__":                              # pragma: no cover
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=pathlib.Path, default=pathlib.Path("."))
    parser.add_argument("--record", action="store_true")
    parser.add_argument("--json", action="store_true")
    parsed = parser.parse_args()
    target = parsed.root.resolve()
    if parsed.record:
        written = record(target)
        print(json.dumps(written, indent=2, sort_keys=True))
    else:
        payload = subject(target)
        payload["canonical_pointer"] = read_pointer(target)
        payload["identity_problems"] = identity_problems(
            payload, payload["canonical_pointer"])
        print(json.dumps(payload, indent=2, sort_keys=True))
