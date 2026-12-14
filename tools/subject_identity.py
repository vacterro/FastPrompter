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
POINTER_KIND = "fastprompter-canonical-subject"
_VERSION_RE = re.compile(r'^\s*version\s*=\s*"([^"]+)"', re.MULTILINE)
_HEAD_RE = re.compile(r"^[0-9a-f]{40,64}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _git_result(root: pathlib.Path, *args: str) -> dict:
    """Run git and keep the failure: an empty string must never read as CLEAN."""
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"ok": False, "stdout": "", "stderr": "",
                "returncode": None, "error": f"{type(exc).__name__}: {exc}"}
    return {"ok": proc.returncode == 0, "stdout": proc.stdout.strip(),
            "stderr": (proc.stderr or "").strip(),
            "returncode": proc.returncode, "error": None}


def _git(root: pathlib.Path, *args: str) -> str:
    result = _git_result(root, *args)
    return result["stdout"] if result["ok"] else ""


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
    """Classify local changes without touching them.

    A failed ``git status`` is UNKNOWN, never CLEAN: an empty stdout from a
    non-repository or a missing git binary proves nothing about the tree.
    """
    result = _git_result(root, "status", "--porcelain")
    if not result["ok"]:
        return {
            "state": "UNKNOWN",
            "tracked_changes": 0,
            "untracked_entries": 0,
            "has_uncommitted_changes": False,
            "git_error": {"returncode": result["returncode"],
                          "stderr": result["stderr"],
                          "error": result["error"]},
        }
    lines = [line for line in result["stdout"].splitlines() if line.strip()]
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
            "product_version": report.get("product_version")
            or report.get("exe_product_version"),
            "source_head": report.get("source_head")
            or report.get("git_head") or report.get("head"),
            "recorded": {"path": exe.get("path"), "size": exe.get("size"),
                         "sha256": exe.get("sha256")},
            "observed": None,
            "exe": {"path": exe.get("path"), "size": exe.get("size"),
                    "sha256": exe.get("sha256")},
        }
        exe_path = root / "build" / "FastPrompter.exe"
        if exe_path.is_file():
            observed_size = exe_path.stat().st_size
            observed_sha = _sha256_file(exe_path)
            artifact["present_in_tree"] = True
            artifact["observed"] = {"path": "build/FastPrompter.exe",
                                    "size": observed_size,
                                    "sha256": observed_sha}
            # ``exe`` stays the RECORDED claim; ``observed`` is what is on
            # disk now. Overwriting the claim kept historical receipt
            # metadata beside a current hash -- the P0-B3 mismatch shape.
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


def git_identity(root: pathlib.Path) -> dict:
    """Git identity with failure preserved (no empty-string-as-success)."""
    head = _git_result(root, "rev-parse", "HEAD")
    branch = _git_result(root, "rev-parse", "--abbrev-ref", "HEAD")
    short = _git_result(root, "rev-parse", "--short", "HEAD")
    common = _git_result(root, "rev-parse", "--path-format=absolute",
                         "--git-common-dir")
    failures = {name: {"returncode": res["returncode"],
                       "stderr": res["stderr"], "error": res["error"]}
                for name, res in (("head", head), ("branch", branch),
                                  ("head_short", short),
                                  ("common_dir", common)) if not res["ok"]}
    return {
        "branch": branch["stdout"] if branch["ok"] else "",
        "head": head["stdout"] if head["ok"] else "",
        "head_short": short["stdout"] if short["ok"] else "",
        "common_dir": common["stdout"] if common["ok"] else "",
        "available": head["ok"],
        "failures": failures,
    }


def subject(root: pathlib.Path, *, fingerprint: str | None = None,
            members: int | None = None) -> dict:
    """The complete verification subject of ``root``."""
    root = root.resolve()
    versions = version_metadata(root)
    return {
        "schema": 1,
        "worktree": str(root),
        "git": git_identity(root),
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


def pointer_problems(pointer: dict | None) -> list[str]:
    """Strict schema for the canonical pointer (XVIII P0-B1).

    An empty or partial dict is not a pointer: without a worktree, a valid
    HEAD and a version there is nothing to bind a subject to, and silently
    accepting ``{}`` admitted any tree.  ``lineage_policy`` makes the
    descendant rule explicit instead of a bare boolean guess.
    """
    if pointer is None:
        return [f"no canonical subject recorded ({POINTER_REL} absent)"]
    if pointer.get("_unreadable"):
        return [f"canonical subject is unreadable: {POINTER_REL}"]
    problems: list[str] = []
    if pointer.get("schema") != 1:
        problems.append(
            f"canonical pointer schema must be 1, got {pointer.get('schema')!r}")
    if pointer.get("kind") != POINTER_KIND:
        problems.append(
            f"canonical pointer kind must be {POINTER_KIND!r}, "
            f"got {pointer.get('kind')!r}")
    worktree = pointer.get("worktree")
    if not isinstance(worktree, str) or not worktree.strip():
        problems.append("canonical pointer worktree is missing or empty")
    elif not pathlib.Path(worktree).is_absolute():
        problems.append(
            f"canonical pointer worktree is not absolute: {worktree!r}")
    head = pointer.get("head")
    if not isinstance(head, str) or not _HEAD_RE.match(head or ""):
        problems.append(
            f"canonical pointer head is missing or not a commit id: {head!r}")
    version = pointer.get("version")
    if not isinstance(version, str) or not version.strip():
        problems.append("canonical pointer version is missing or empty")
    policy = pointer.get("lineage_policy")
    if policy is None and "allow_descendants" in pointer:
        policy = "descendants" if pointer.get("allow_descendants") else "exact"
    if policy not in ("exact", "descendants"):
        problems.append(
            "canonical pointer lineage_policy must be 'exact' or "
            f"'descendants', got {pointer.get('lineage_policy')!r}")
    return problems


def artifact_probe_problems(current: dict) -> list[str]:
    """Bind recorded artifact, observed EXE and probe to ONE identity (P0-B3)."""
    problems: list[str] = []
    artifact = current.get("artifact") or {}
    observed = artifact.get("observed")
    recorded = artifact.get("recorded") or artifact.get("exe") or {}
    recorded_sha = recorded.get("sha256")
    if artifact.get("receipt") is not None:
        if not isinstance(recorded_sha, str) or not _SHA256_RE.match(recorded_sha):
            problems.append(
                "artifact receipt exe sha256 is missing or malformed: "
                f"{recorded_sha!r}")
        if observed is not None:
            if observed.get("sha256") != recorded_sha:
                problems.append(
                    "observed EXE sha256 does not match the recorded "
                    "artifact receipt (claimed "
                    f"{str(recorded_sha)[:12]}, observed "
                    f"{str(observed.get('sha256'))[:12]})")
            if (isinstance(observed.get("size"), int)
                    and isinstance(recorded.get("size"), int)
                    and observed["size"] != recorded["size"]):
                problems.append(
                    "observed EXE size does not match the recorded "
                    "artifact receipt")
    probe = current.get("probe") or {}
    if probe.get("present") and probe.get("receipt") is not None:
        probe_sha = probe.get("exe_sha256")
        if not isinstance(probe_sha, str) or not _SHA256_RE.match(probe_sha):
            problems.append(
                f"probe exe_sha256 is missing or malformed: {probe_sha!r}")
        else:
            bound = None
            if observed is not None:
                bound = observed.get("sha256")
            elif isinstance(recorded_sha, str) and _SHA256_RE.match(recorded_sha):
                bound = recorded_sha
            if bound is not None and probe_sha != bound:
                problems.append(
                    "probe exe_sha256 does not match the artifact EXE "
                    f"(probe {probe_sha[:12]}, artifact {str(bound)[:12]})")
        if probe.get("ok") is not True:
            problems.append("probe receipt does not report ok=true")
    return problems


def identity_problems(current: dict, pointer: dict | None) -> list[str]:
    """Reasons ``current`` is not the recorded canonical subject (empty = ok)."""
    problems = pointer_problems(pointer)
    if problems:
        return problems
    assert pointer is not None  # for type checkers; schema already validated
    recorded_root = pointer["worktree"]
    if os.path.normcase(os.path.realpath(recorded_root)) != \
            os.path.normcase(os.path.realpath(current["worktree"])):
        problems.append(
            f"worktree mismatch: current {current['worktree']!r} "
            f"is not recorded {recorded_root!r}")
    # P0-B2: missing Git identity fails closed.  ``head`` empty because git
    # failed (or the tree is not a repository) admits nothing canonical.
    if not current["git"].get("available", bool(current["git"].get("head"))):
        detail = json.dumps(current["git"].get("failures") or {},
                            sort_keys=True)
        problems.append(
            "git identity unavailable (HEAD cannot be resolved); "
            f"{detail}")
    if current.get("dirty", {}).get("state") == "UNKNOWN":
        problems.append(
            "dirty state is UNKNOWN (git status failed); "
            + json.dumps(current["dirty"].get("git_error") or {},
                         sort_keys=True))
    recorded_head = pointer["head"]
    current_head = current["git"].get("head") or ""
    if not current_head:
        problems.append("current HEAD is empty; cannot admit as canonical")
    elif recorded_head != current_head:
        # A descendant of the recorded candidate is a newer candidate only
        # when the pointer's lineage policy says so.  Any other head --
        # including one outside the lineage -- fails closed.
        policy = pointer.get("lineage_policy") or (
            "descendants" if pointer.get("allow_descendants") else "exact")
        descendant = policy == "descendants" and _is_ancestor(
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
    recorded_version = pointer["version"]
    declared = current["versions"]["declared"]
    if recorded_version not in declared:
        problems.append(
            f"version mismatch: current {declared} "
            f"is not recorded {recorded_version}")
    problems.extend(artifact_probe_problems(current))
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
    """Write the pointer for ``root`` atomically. Returns the written payload.

    Refuses to record a tree with no resolvable HEAD or disagreeing version
    surfaces: the pointer it writes must itself pass the strict schema.
    """
    payload = subject(root)
    if not payload["git"].get("available") or not payload["git"].get("head"):
        raise ValueError(
            "cannot record a canonical pointer without a resolvable HEAD: "
            + json.dumps(payload["git"].get("failures") or {}, sort_keys=True))
    if not payload["versions"]["agrees"]:
        raise ValueError(
            "cannot record a canonical pointer while version surfaces "
            "disagree: "
            + json.dumps(payload["versions"]["surfaces"], sort_keys=True))
    pointer = {
        "schema": 1,
        "kind": POINTER_KIND,
        "worktree": payload["worktree"],
        "branch": branch or payload["git"]["branch"],
        "head": payload["git"]["head"],
        "lineage_policy": "descendants",
        "allow_descendants": True,
        "version": (payload["versions"]["declared"] or [None])[0],
        "recorded_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    problems = pointer_problems(pointer)
    if problems:
        raise ValueError(
            "refusing to write an invalid canonical pointer: "
            + "; ".join(problems))
    path = root / POINTER_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".partial")
    temporary.write_text(json.dumps(pointer, indent=2, sort_keys=True) + "\n",
                         encoding="utf-8")
    os.replace(temporary, path)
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
