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
import sys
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


# --- native identity -------------------------------------------------------
#
# XIX P1-B1: ``find_spec(...).origin`` is a file -- a 159-byte package wrapper
# included.  Treating it as proof of a native extension made a foreign
# ``fastprompter_native/__init__.py`` read as ``present=true`` with an
# ``installed`` record that named the wrapper.  The identity below separates
# the MODULE ORIGIN (where import would look) from the EXTENSION ARTIFACT
# (the loadable binary behind it), and promotes nothing to ``verified``
# without a runtime probe that actually executed native code under
# ``strict_rust``.  Absence may be stated only when the locator positively
# returned none; every failure keeps its own state.

NATIVE_STATES = ("absent", "present_unverified", "verified", "mismatch",
                 "locator_error")
_EXTENSION_SUFFIXES = (".pyd", ".so", ".dylib")
_PROBE_MARKER = "FP-NATIVE-PROBE "
_PROBE_TIMEOUT_SECONDS = 120
_PROBE_REASON_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")

_PROBE_SCRIPT = r"""
import json
import os
import pathlib
import sys


def emit(payload):
    print("FP-NATIVE-PROBE " + json.dumps(payload, sort_keys=True))
    raise SystemExit(0)


root = pathlib.Path(os.environ.get("FASTPROMPTER_SUBJECT_ROOT", ".")).resolve()
try:
    import fastprompter
except Exception as exc:                                   # noqa: BLE001
    emit({"state": "mismatch", "reason": "import_failure",
          "exception": type(exc).__name__})
try:
    pathlib.Path(fastprompter.__file__).resolve().relative_to(root)
except (OSError, ValueError):
    emit({"state": "mismatch", "reason": "foreign_source"})

try:
    from fastprompter.core import hashtags, native_backend
except Exception as exc:                                   # noqa: BLE001
    emit({"state": "mismatch", "reason": "import_failure",
          "exception": type(exc).__name__})

module = native_backend.load_native()
report = native_backend.status(provenance=True)
admission = report.get("admission") or {}
base = {
    "admission": admission,
    "load_state": report.get("load_state"),
    "load_error": (report.get("load_error") or {}).get("category"),
    "native_file": (report.get("provenance") or {}).get("native_file"),
    "sha256": (report.get("provenance") or {}).get("native_file_sha256"),
}
if module is None:
    base.update({"state": "mismatch",
                 "reason": base.get("load_error") or "admission_failed"})
    emit(base)
try:
    hashtags.extract_tags("#fp-native-probe #alpha")
except Exception as exc:                                   # noqa: BLE001
    base.update({"state": "mismatch", "reason": "strict_execution_failed",
                 "exception": type(exc).__name__})
    emit(base)
base.update({
    "state": "verified",
    "strict_execution":
        native_backend.native_execution_count("hashtags.extract_tags") >= 1,
    "native_calls": native_backend.native_execution_count(),
})
emit(base)
"""


def _locate_installed_native() -> tuple[str, str | None]:
    """Where ``import fastprompter_native`` would look, without importing it.

    Returns ``(status, origin)``: ``present`` (a module origin exists),
    ``absent`` (find_spec returned None), ``ambiguous`` (a spec without any
    file or directory), or ``error`` (the locator itself failed).  Only
    ``absent`` may be reported as absence.
    """
    try:
        import importlib.util

        spec = importlib.util.find_spec("fastprompter_native")
    except Exception:                                    # noqa: BLE001
        return "error", None
    if spec is None:
        return "absent", None
    origin = getattr(spec, "origin", None)
    if origin:
        return "present", str(origin)
    locations = list(getattr(spec, "submodule_search_locations", None) or [])
    if locations:
        return "present", str(locations[0])
    return "ambiguous", None


def _resolve_extension(origin: str | None) -> pathlib.Path | None:
    """The loadable binary behind a module origin, or None.

    A package wrapper resolves to its ``__init__.py``; the extension is the
    leaf module beside it.  The wrapper is never executed to find out.
    """
    if not origin:
        return None
    path = pathlib.Path(origin)
    if path.suffix in _EXTENSION_SUFFIXES and path.is_file():
        return path
    directories = []
    if path.is_dir():
        directories.append(path)
    elif path.is_file():
        directories.append(path.parent)
    leaf = "fastprompter_native"
    try:
        import importlib.machinery

        suffixes = tuple(importlib.machinery.EXTENSION_SUFFIXES)
    except Exception:                                    # noqa: BLE001
        suffixes = ()
    for directory in directories:
        for suffix in suffixes + _EXTENSION_SUFFIXES:
            candidate = directory / f"{leaf}{suffix}"
            if candidate.is_file():
                return candidate
        try:
            for candidate in sorted(directory.glob(f"{leaf}.*")):
                if candidate.suffix in _EXTENSION_SUFFIXES:
                    return candidate
        except OSError:
            continue
    return None


def _probe_reason(value) -> str:
    """A reason code from the probe, or a fixed refusal.

    The probe is a child process; its output is data, not an instruction, and
    a raw exception string must never reach a receipt.
    """
    text = value.strip() if isinstance(value, str) else ""
    return text if _PROBE_REASON_RE.match(text) else "probe_rejected"


def _bounded_text(value, limit: int = 120) -> str | None:
    if type(value) is not str:
        return None
    return value if 0 < len(value) <= limit and value.isprintable() else None


def _native_runtime_probe(root: pathlib.Path,
                          expected_sha: str | None = None) -> dict:
    """Run the canonical backend in an isolated interpreter, under strict mode.

    This is the only step that says ``verified``: the child imports the
    module through ``fastprompter.core.native_backend`` (the same admission
    contract the application enforces), dispatches a pure function under
    ``FASTPROMPTER_RUST_BACKEND=strict_rust``, and must report a native
    execution.  The digest of the file the loader used is compared with the
    one this process resolved before the child ran, so a swap between the two
    reads is a mismatch, not a pass.
    """
    env = {key: value for key, value in os.environ.items()
           if key != "FASTPROMPTER_RUST_BACKEND"}
    env["FASTPROMPTER_RUST_BACKEND"] = "strict_rust"
    env["FASTPROMPTER_SUBJECT_ROOT"] = str(pathlib.Path(root).resolve())
    source = str(pathlib.Path(root).resolve() / "src")
    env["PYTHONPATH"] = source + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    try:
        proc = subprocess.run(
            [sys.executable, "-c", _PROBE_SCRIPT],
            capture_output=True, text=True, encoding="utf-8",
            errors="replace", env=env, cwd=str(pathlib.Path(root).resolve()),
            timeout=_PROBE_TIMEOUT_SECONDS)
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError("native probe could not be executed") from None
    for line in (proc.stdout or "").splitlines():
        if line.startswith(_PROBE_MARKER):
            try:
                payload = json.loads(line[len(_PROBE_MARKER):])
            except ValueError:
                break
            if isinstance(payload, dict):
                if expected_sha and payload.get("sha256") != expected_sha:
                    payload["state"] = "mismatch"
                    payload["reason"] = "digest_disagreement"
                return payload
    return {"state": "mismatch", "reason": "probe_unreadable"}


def _native_probe_problems(payload) -> dict | None:
    """Validate the child's report; return a mismatch record or None."""
    if not isinstance(payload, dict):
        return {"reason": "probe_unreadable"}
    state = payload.get("state")
    if state != "verified":
        return {"reason": _probe_reason(payload.get("reason"))}
    if payload.get("strict_execution") is not True:
        return {"reason": "native_not_executed"}
    if _bounded_text(payload.get("sha256"), 64) is None:
        return {"reason": "probe_digest_missing"}
    return None


def _native_admission_binding(payload: dict) -> dict:
    """The closed subset of admission facts a receipt may carry."""
    admission = payload.get("admission")
    if not isinstance(admission, dict):
        return {}
    fields = ("packaged", "app_version", "native_version", "backend_api",
              "unicode_data_version", "native_abi", "target_arch",
              "target_os", "build_profile", "build_identity",
              "artifact_identity")
    binding = {}
    for field in fields:
        value = admission.get(field)
        if type(value) in (int, bool) or value is None:
            binding[field] = value
        elif type(value) is str and _bounded_text(value, 256) is not None:
            binding[field] = value
    return binding


def _inside_tree(root: pathlib.Path, path: pathlib.Path) -> bool:
    try:
        path.resolve().relative_to(pathlib.Path(root).resolve())
    except (OSError, ValueError):
        return False
    return True


def native_identity(root: pathlib.Path) -> dict:
    """What the native backend of THIS tree would actually execute.

    ``state`` is one of ``absent``, ``present_unverified``, ``verified``,
    ``mismatch`` or ``locator_error``.  Presence of a wrapper package or a
    tree-local ``.pyd`` is reported, never promoted: only a runtime probe that
    imported the extension through the canonical admission contract and
    executed it reports ``verified``.
    """
    root = pathlib.Path(root)
    files: list[dict] = []
    if root.is_dir():
        candidates: list[pathlib.Path] = []
        for pattern in ("src/fastprompter/fastprompter_native*.*",
                        "src/fastprompter/*_native.*",
                        "fastprompter_native*.*"):
            candidates.extend(root.glob(pattern))
        seen: set[pathlib.Path] = set()
        for path in sorted(candidates):
            if path in seen or not path.is_file():
                continue
            if path.suffix not in _EXTENSION_SUFFIXES:
                continue
            seen.add(path)
            files.append({"path": path.relative_to(root).as_posix(),
                          "bytes": path.stat().st_size,
                          "sha256": _sha256_file(path)})

    status, origin = _locate_installed_native()
    extension = _resolve_extension(origin)
    installed: dict = {"found": status in ("present", "ambiguous"),
                       "path": origin}
    payload: dict = {
        "state": "absent",
        "present": False,
        "files": files,
        "installed": installed,
        "extension": None,
        "runtime": None,
        "mismatch": None,
        "verified": False,
        "inside_tree": None,
    }
    if status == "error":
        payload.update({"state": "locator_error", "present": None,
                        "error": "locator_error"})
        return payload
    if status == "ambiguous":
        payload.update({"state": "present_unverified", "present": True,
                        "error": "locator_ambiguous"})
        return payload
    if status == "absent" and not files:
        return payload
    if status == "absent":
        # A tree-local binary exists but nothing installs it: present,
        # unverified -- the same class as a wrapper without leaves.
        payload.update({"state": "present_unverified", "present": True})
        return payload

    installed["extension_resolved"] = extension is not None
    if extension is not None:
        installed["sha256"] = _sha256_file(extension)
        inside = _inside_tree(root, extension)
        payload["inside_tree"] = inside
        payload["extension"] = {
            "path": str(extension),
            "filename": extension.name,
            "bytes": extension.stat().st_size,
            "sha256": installed["sha256"],
            "inside_tree": inside,
        }
    if extension is None:
        payload.update({"state": "present_unverified", "present": True})
        return payload

    try:
        probe = _native_runtime_probe(root, expected_sha=installed["sha256"])
    except Exception:                                    # noqa: BLE001
        probe = None
    if probe is None:
        payload.update({"state": "present_unverified", "present": True,
                        "error": "probe_failed"})
        return payload
    # The probe runs in another process between two reads of the artifact, so
    # the digest agreement is enforced HERE as well as inside the probe: a
    # report about a different file is not a report about this one.
    reported_sha = probe.get("sha256")
    if probe.get("state") == "verified" and reported_sha != installed["sha256"]:
        probe = dict(probe, state="mismatch", reason="digest_disagreement")
    payload["runtime"] = {
        "state": probe.get("state") if probe.get("state") in
        ("verified", "mismatch") else "mismatch",
        "strict_execution": probe.get("strict_execution") is True,
        "native_calls": (probe.get("native_calls")
                         if type(probe.get("native_calls")) is int
                         and 0 <= probe.get("native_calls") <= 10 ** 9
                         else None),
        "admission": _native_admission_binding(probe),
    }
    problem = _native_probe_problems(probe)
    if problem is None:
        # Development admission tolerates a patch/minor drift inside one
        # line; a RECEIPT may not.  In a source tree the extension must name
        # the tree's own version, or the subject would describe a native
        # artifact from another candidate (0.8.73 pyd in a 0.8.76 tree).
        tree_version = None
        version_file = root / "VERSION"
        if version_file.is_file():
            tree_version = version_file.read_text(
                encoding="utf-8", errors="replace").strip() or None
        admission = _native_admission_binding(probe)
        native_version = admission.get("native_version")
        if tree_version and native_version != tree_version:
            problem = {"reason": "stale_native_version",
                       "tree_version": tree_version,
                       "native_version": native_version}
    if problem is None and not payload["inside_tree"]:
        problem = {"reason": "foreign_installation"}
    if problem is not None:
        payload.update({"state": "mismatch", "present": True,
                        "mismatch": problem})
        return payload
    payload.update({"state": "verified", "present": True, "verified": True})
    return payload


def native_problems(current: dict) -> list[str]:
    """Native identity facts that must fail canonical admission.

    Absence is not a defect of a source tree and unverified presence is a
    legitimate ``RUST-001`` deployment choice; a *proven* mismatch (stale
    version, foreign installation, digest disagreement) or an unreadable
    locator is.  Silence here was how a foreign wrapper became ``present``.
    """
    native = current.get("native") or {}
    state = native.get("state")
    if state in (None, "absent", "present_unverified", "verified"):
        return []
    if state == "locator_error":
        return ["native locator failed; absence cannot be claimed"]
    reason = (native.get("mismatch") or {}).get("reason") or "unknown"
    return [f"native extension is not the tree's own build: {reason}"]


def _newest(root: pathlib.Path, pattern: str) -> pathlib.Path | None:
    found = [path for path in root.glob(pattern) if path.is_file()]
    if not found:
        return None
    return max(found, key=lambda path: path.stat().st_mtime)


def _newest_across(root: pathlib.Path, *patterns: str) -> pathlib.Path | None:
    """Newest matching receipt across the current and legacy evidence roots.

    T-1639 detachment: new build/probe evidence lands in ``build/`` (and
    ``build/evidence``), while historical receipts remain under the read-only
    ``.saipen/evidence`` archive. The live artifact must win over a stale
    archived receipt without deleting the archive.
    """
    found: list[pathlib.Path] = []
    for pattern in patterns:
        found.extend(path for path in root.glob(pattern) if path.is_file())
    if not found:
        return None
    return max(found, key=lambda path: path.stat().st_mtime)


def artifact_identity(root: pathlib.Path) -> dict:
    """Newest packaged build/probe receipt in this tree (never a copied hash)."""
    report_path = _newest_across(
        root,
        "build/build_report.json",
        "build/evidence/**/build_report.json",
        ".saipen/evidence/**/release/build_report.json",
    )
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
    path = _newest_across(
        root,
        "build/probe_release_result.json",
        "build/evidence/**/probe_release_result.json",
        ".saipen/evidence/**/release/probe_release_result.json",
    )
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


# ---------------------------------------------------------------------------
# Wave B (SAIHANDOFF XX): one canonical production/build-input identity.
#
# HEAD is a repository fact, not a build fact. Documentation-only and evidence
# commits move HEAD without changing a single byte the EXE is made of, so a
# report that binds only HEAD invalidates good evidence or accepts a stale
# one. The identity below names exactly the inputs that produce the artifact;
# verification inputs are tracked separately because a test change does not
# change the shipped bytes.
# ---------------------------------------------------------------------------

BUILD_INPUT_SCHEME = "build-input-v1"
VERIFICATION_INPUT_SCHEME = "verification-input-v1"

#: Root files whose bytes reach the artifact or its packaging settings.
_BUILD_ROOT_FILES = ("FastPrompter.pyw", "VERSION", "pyproject.toml", "uv.lock")

#: Build drivers: changing how the artifact is produced changes the artifact.
_BUILD_TOOL_FILES = ("tools/build.py", "tools/native_build.py")

#: Nuitka-included trees and the native crate tree. ``rust/target`` is build
#: output, not input, and is skipped by name below.
_BUILD_TREES = ("src/fastprompter", "rust/crates", "_res")

#: Rust workspace identity: the lockfile and toolchain pin decide the binary.
_BUILD_RUST_FILES = (
    "rust/Cargo.toml",
    "rust/Cargo.lock",
    "rust/rust-toolchain.toml",
)

#: Tests and their configuration decide verification, never the shipped bytes.
_VERIFICATION_TREES = ("tests", "tests_smoke")
_VERIFICATION_FILES = ("conftest.py", "pyproject.toml")

_SKIP_DIR_NAMES = frozenset({
    "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache",
    ".git", "target", ".venv", "build",
})


def _walk_tree(root: pathlib.Path, tree: str) -> list[str]:
    base = root / tree
    if not base.is_dir():
        return []
    found: list[str] = []
    for path in base.rglob("*"):
        if not path.is_file():
            continue
        if any(part in _SKIP_DIR_NAMES for part in path.relative_to(root).parts):
            continue
        found.append(path.relative_to(root).as_posix())
    return found


def _identity_file_set(root: pathlib.Path, files, trees) -> list[str]:
    present = [name for name in files if (root / name).is_file()]
    for tree in trees:
        present.extend(_walk_tree(root, tree))
    return sorted(set(present))


def _fingerprint(root: pathlib.Path, paths: list[str], scheme: str) -> dict:
    members = []
    for rel in paths:
        try:
            members.append((rel, _sha256_file(root / rel)))
        except OSError as exc:
            raise ValueError(f"input {rel} is unreadable: {exc}") from exc
    return {
        "scheme": scheme,
        "fingerprint": f"{scheme}:{source_fingerprint(members)}",
        "files": len(members),
        "algorithm": "sha256(rel\\0content_sha256\\n, sorted)",
    }


def build_input_file_set(root: pathlib.Path) -> list[str]:
    """Every tracked input that can change the produced artifact."""
    root = pathlib.Path(root)
    return _identity_file_set(
        root,
        _BUILD_ROOT_FILES + _BUILD_TOOL_FILES + _BUILD_RUST_FILES,
        _BUILD_TREES,
    )


def build_input_identity(root: pathlib.Path) -> dict:
    """Production-input identity (Wave B): distinct from full repository HEAD."""
    root = pathlib.Path(root)
    paths = build_input_file_set(root)
    payload = _fingerprint(root, paths, BUILD_INPUT_SCHEME)
    payload["root"] = str(root.resolve())
    payload["head"] = git_identity(root).get("head") or ""
    return payload


def verification_input_file_set(root: pathlib.Path) -> list[str]:
    """Every input that can change what the test gates measure."""
    root = pathlib.Path(root)
    return _identity_file_set(root, _VERIFICATION_FILES, _VERIFICATION_TREES)


def verification_input_identity(root: pathlib.Path) -> dict:
    root = pathlib.Path(root)
    paths = verification_input_file_set(root)
    payload = _fingerprint(root, paths, VERIFICATION_INPUT_SCHEME)
    payload["root"] = str(root.resolve())
    return payload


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
        "build_inputs": build_input_identity(root),
        "verification_inputs": verification_input_identity(root),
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
