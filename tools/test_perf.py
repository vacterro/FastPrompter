"""T-1509/T-1510 — machine-readable test-performance report + run provenance.

WHY THIS EXISTS
The 44-minute release suite is a measurement, not a vibe. This tool turns a
JUnit XML into a stable JSON record: counts, wall time, the slowest modules and
tests, and a source identity that makes the number attributable to an exact
tree. Two reports can then be compared without guessing which tree each one
described.

TRUTH RULES
* wall time is the runner's own `testsuite[time]` attribute. It is NEVER the
  sum of testcase times, because that number would silently describe parallel
  worker time as elapsed time (PERF13).
* collection time and fixture setup/teardown are not present in JUnit XML.
  They are reported as null unless `--collect` runs a real collection pass in
  this invocation; a fabricated zero would be worse than an honest null.
* a report is evidence ABOUT a run, never a pass/fail verdict on a tree.

PROVENANCE (T-1510 P1-H)
A fingerprint taken while the report is generated describes the tree NOW, not
the tree that produced the XML. `execute_run()` therefore captures the source
identity before pytest starts, records the exact command/environment/exit code,
captures the identity again after pytest exits and refuses to call a run stable
when the tree moved under it. `build_report` attributes results ONLY through
that immutable run record; an XML without one is `provenance: UNKNOWN`, never
silently relabelled with the report-time tree.

The untracked half of the fingerprint content-hashes every file that can affect
collection/execution/build/runtime/policy. Protocol memory, build outputs,
caches, archives and logs are excluded by an explicit content-independent
policy (they are not source and one of them is the JUnit file itself).

USAGE
    uv run python tools/test_perf.py .saipen/evidence/t1505/full_suite_run4.xml
    uv run python tools/test_perf.py --out test_perf_summary.json run-a.xml run-b.xml
    uv run python tools/test_perf.py --collect run.xml
    uv run python tools/test_perf.py --execute-junit out.xml -- tests/ -q
    uv run python tools/test_perf.py --record out.xml.run.json out.xml

A complete-plane run can also establish the verified baseline that the impact
planner compares against (T-1511 P1-A); a focused or partial run cannot:

    uv run python tools/test_perf.py --execute-junit .saipen/evidence/release.xml \
        --scope full --tier 3 --baseline -- tests/ tests_smoke/ -q -p no:randomly

Two or more XML files also produce a flaky-failure list (failed in one run,
passed in another).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
SCHEMA_VERSION = 2
RUN_RECORD_SCHEMA = 1

#: Content-independent exclusion policy for the untracked half of the tree
#: identity. None of these can change what the test plane collects or runs,
#: and some (`.saipen/evidence`) are written BY the run itself.
UNTRACKED_EXCLUDE_DIRS = (
    ".saipen/", "build/", "dist/", ".venv/", "node_modules/", "__pycache__/",
    ".pytest_cache/", ".ruff_cache/", ".mypy_cache/", ".git/",
)
UNTRACKED_EXCLUDE_SUFFIXES = (
    ".pyc", ".pyo", ".log", ".jsonl", ".tar", ".gz", ".zip", ".7z", ".tmp",
)


class ProvenanceError(RuntimeError):
    """A run record and its result cannot be reconciled."""


# ==========================================================================
# source fingerprint
# ==========================================================================

def _git(root: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, check=False,
    )
    if proc.returncode != 0:
        return ""
    return proc.stdout.decode("utf-8", "replace")


def _digest(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8", "surrogateescape")
    return hashlib.sha256(data).hexdigest()


def _untracked_identity(rel: str, root: Path) -> tuple[bool, bool]:
    """(include_at_all, hash_contents) for an untracked path (T-1510 P1-H)."""
    normalized = rel.replace("\\", "/")
    if any(normalized.startswith(prefix) for prefix in UNTRACKED_EXCLUDE_DIRS):
        return False, False
    if any(normalized.endswith(suffix) for suffix in UNTRACKED_EXCLUDE_SUFFIXES):
        return False, False
    return True, True


def source_fingerprint(
    root: Path = ROOT, exclude_paths: set[str] | None = None,
) -> dict:
    """HEAD + index + worktree diff + untracked content, independently checkable.

    `tree_digest` is what a run record is keyed by: two runs with the same
    tree_digest describe the same bytes even if the commit has not moved.

    Every untracked file that may affect collection, execution, build,
    runtime or verification policy is content-hashed, wherever it lives: an
    untracked root `conftest.py` or `pytest.ini` used to be represented by its
    NAME only, so a substantial edit left `tree_digest` unchanged. Large
    non-source artifacts are excluded by an explicit, content-independent
    policy instead of a folder-prefix guess.

    `exclude_paths` lets a run record ignore the artifacts the run itself
    writes (its JUnit XML); otherwise the report would always look unstable.
    """
    excluded_relative = {path.replace("\\", "/") for path in (exclude_paths or set())}
    head = _git(root, "rev-parse", "HEAD").strip()
    # Protocol memory (`.saipen/`) is bookkeeping, not source: every SAIPEN
    # checkpoint rewrites STATE/BOARD/LOG, and a run identity that moved on
    # every checkpoint could never describe one source tree (T-1510 audit).
    index = _digest(_git(
        root, "ls-files", "-s", "--", ".", ":(exclude).saipen"))
    worktree = _digest(_git(
        root, "diff", "HEAD", "--binary", "--", ".", ":(exclude).saipen"))
    untracked_paths = [
        rel for rel in _git(root, "ls-files", "--others", "--exclude-standard", "-z").split("\0")
        if rel
    ]
    untracked_hasher = hashlib.sha256()
    hashed = excluded = 0
    for rel in sorted(untracked_paths):
        include, hash_contents = _untracked_identity(rel, root)
        if not include or rel.replace("\\", "/") in excluded_relative:
            excluded += 1
            continue
        untracked_hasher.update(rel.encode("utf-8", "surrogateescape"))
        untracked_hasher.update(b"\0")
        if hash_contents:
            hashed += 1
            try:
                untracked_hasher.update((root / rel).read_bytes())
            except OSError:
                untracked_hasher.update(b"MISSING")
        untracked_hasher.update(b"\n")
    untracked = untracked_hasher.hexdigest()
    return {
        "head": head,
        "index_digest": index,
        "worktree_digest": worktree,
        "untracked_digest": untracked,
        "untracked_files": len(untracked_paths),
        "untracked_hashed_files": hashed,
        "untracked_excluded_files": excluded,
        "tree_digest": _digest(f"{head}\n{index}\n{worktree}\n{untracked}"),
    }


def dirty_digests(
    root: Path = ROOT, exclude_paths: set[str] | None = None,
) -> dict[str, dict[str, str]]:
    """Per-file digests for everything that differs from HEAD (T-1511 P1-A).

    This is the part of a verified tree that a Git commit cannot describe: a
    run may legitimately verify a tree that still carries uncommitted edits.
    The baseline record stores these digests so a later planner can tell
    "unchanged since verification" from "edited on top of it" -- and can notice
    a dirty file that was reverted to HEAD content, which `git status` reports
    as clean.

    Untracked files use the same content-independent exclusion policy as the
    fingerprint, so the two never disagree about what is source.
    """
    excluded_relative = {path.replace("\\", "/") for path in (exclude_paths or set())}
    tracked: dict[str, str] = {}
    for rel in _git(root, "diff", "--name-only", "-z", "HEAD", "--").split("\0"):
        rel = rel.replace("\\", "/")
        if not rel or rel in excluded_relative:
            continue
        try:
            tracked[rel] = _digest((root / rel).read_bytes())
        except OSError:
            tracked[rel] = "MISSING"
    untracked: dict[str, str] = {}
    for rel in _git(
            root, "ls-files", "--others", "--exclude-standard", "-z").split("\0"):
        if not rel or rel.replace("\\", "/") in excluded_relative:
            continue
        include, hash_contents = _untracked_identity(rel, root)
        if not include:
            continue
        try:
            untracked[rel.replace("\\", "/")] = (
                _digest((root / rel).read_bytes()) if hash_contents else "EXCLUDED")
        except OSError:
            untracked[rel.replace("\\", "/")] = "MISSING"
    return {"tracked": tracked, "untracked": untracked}


# ==========================================================================
# environment
# ==========================================================================

def _version(distribution: str) -> str | None:
    try:
        from importlib import metadata
        return metadata.version(distribution)
    except Exception:  # noqa: BLE001 - a missing package is data, not a crash
        return None


def environment() -> dict:
    return {
        "platform": sys.platform,
        "platform_release": platform.release(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "python": platform.python_version(),
        "pytest": _version("pytest"),
        "pyqt6": _version("PyQt6"),
    }


# ==========================================================================
# JUnit parsing
# ==========================================================================

def _case_file(case: ET.Element) -> str:
    rel = (case.get("file") or "").replace("\\", "/")
    if rel:
        return rel
    # pytest omits `file` in some configurations; the classname then carries
    # the module path plus class names. Truncate at the first class component
    # so a nested TestCase does not become a fake module.
    parts = (case.get("classname") or "").split(".")
    if not parts or not parts[0]:
        return ""
    for index, part in enumerate(parts):
        if part[:1].isupper():
            parts = parts[:index]
            break
    return "/".join(parts) + ".py" if parts else ""


def parse_run(xml_path: Path) -> dict:
    tree = ET.parse(xml_path)
    root = tree.getroot()
    suites = [root] if root.tag == "testsuite" else list(root.iter("testsuite"))
    cases = list(root.iter("testcase"))
    wall = 0.0
    for suite in suites:
        try:
            wall += float(suite.get("time") or 0.0)
        except ValueError:
            pass
    counts = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0, "xfailed": 0}
    modules: dict[str, dict[str, float | int]] = {}
    slowest: list[dict] = []
    failed: set[str] = set()
    passed: set[str] = set()
    case_sum = 0.0
    for case in cases:
        counts["tests"] += 1
        duration = 0.0
        try:
            duration = float(case.get("time") or 0.0)
        except ValueError:
            pass
        case_sum += duration
        rel = _case_file(case)
        module = modules.setdefault(rel, {"tests": 0, "seconds": 0.0})
        module["tests"] = int(module["tests"]) + 1
        module["seconds"] = round(float(module["seconds"]) + duration, 3)
        nodeid = f"{rel}::{case.get('name', '')}"
        slowest.append({"nodeid": nodeid, "file": rel, "seconds": round(duration, 3)})
        outcome = "passed"
        for child in case:
            if child.tag == "failure":
                outcome = "failed"
                counts["failures"] += 1
            elif child.tag == "error":
                outcome = "error"
                counts["errors"] += 1
            elif child.tag == "skipped":
                if child.get("type") == "pytest.xfail":
                    outcome = "xfailed"
                    counts["xfailed"] += 1
                else:
                    outcome = "skipped"
                    counts["skipped"] += 1
        if outcome in ("failed", "error"):
            failed.add(nodeid)
        elif outcome == "passed":
            passed.add(nodeid)
    slowest.sort(key=lambda item: item["seconds"], reverse=True)
    slow_modules = sorted(
        ({"file": rel, **values} for rel, values in modules.items()),
        key=lambda item: float(item["seconds"]), reverse=True,
    )
    return {
        "file": str(xml_path),
        "counts": counts,
        "wall_seconds": round(wall, 2),
        "case_seconds_sum": round(case_sum, 2),
        "slowest_modules": slow_modules[:15],
        "slowest_tests": slowest[:20],
        "_failed": sorted(failed),
        "_passed": sorted(passed),
    }


def executed_files(xml_path: Path) -> list[str]:
    """The test modules that actually ran, from the JUnit XML itself.

    This is `actual executed tests`, not the requested selection: a deselected
    or failed-to-collect module never appears here.
    """
    try:
        root = ET.parse(xml_path).getroot()
    except (OSError, ET.ParseError):
        return []
    return sorted({
        rel for case in root.iter("testcase")
        if (rel := _case_file(case))
    })


def flaky_failures(runs: list[dict]) -> list[str]:
    """A test that failed in one run and passed in another."""
    failed_any: set[str] = set()
    passed_any: set[str] = set()
    for run in runs:
        failed_any |= set(run.pop("_failed", []))
        passed_any |= set(run.pop("_passed", []))
    return sorted(failed_any & passed_any)


def collection_probe(root: Path, timeout: int = 900) -> dict:
    started = time.time()
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/", "tests_smoke/",
         "--collect-only", "-q", "-p", "no:randomly"],
        cwd=root, capture_output=True, text=True, timeout=timeout,
    )
    elapsed = round(time.time() - started, 2)
    total = None
    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if stripped.endswith("tests collected") or " tests collected" in stripped:
            head = stripped.split(" tests collected", 1)[0].split()
            if head and head[-1].isdigit():
                total = int(head[-1])
    return {
        "seconds": elapsed,
        "exit_code": proc.returncode,
        "collected": total,
        "ok": proc.returncode == 0 and total is not None,
    }


# ==========================================================================
# run record — the only legal bridge from XML to source identity (T-1510)
# ==========================================================================

TRACKED_ENV_KEYS = ("PYTHONPATH", "QT_QPA_PLATFORM", "PYTEST_ADDOPTS", "PYTEST_PLUGINS")


def run_record_path(junit_path: Path) -> Path:
    return junit_path.with_suffix(junit_path.suffix + ".run.json")


def run_log_path(junit_path: Path) -> Path:
    return junit_path.with_suffix(junit_path.suffix + ".log")


def _utc_now() -> str:
    from datetime import UTC, datetime
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def execute_run(
    root: Path,
    pytest_args: list[str],
    junit_path: Path,
    timeout: int | None = None,
    *,
    scope: str = "focused",
    tier: int | None = None,
    baseline: bool = False,
) -> dict:
    """Run pytest with a provenance record on both sides of the execution.

    The record is immutable evidence: it names the exact source identity
    before and after, the command, the selected environment and the XML hash.
    A tree that changed during the run is recorded as unstable and can never
    be attributed a complete PASS.

    `baseline=True` asks for the verified-baseline record to be written when
    the run is a complete-plane PASS: stable source, exit 0, zero failures or
    errors, every existing test root executed, and the frozen node inventory
    reconciled with the JUnit result. Any other outcome is stored on the run
    record as a refusal reason; nothing is ever promoted to "verified" by
    convenience (T-1511 P1-A/P1-E).

    The complete-plane path never sanitizes the caller's environment: `-k`
    arriving through PYTEST_ADDOPTS or a plugin deselecting items is OBSERVED
    in the inventory and refused with a reason, because an emulated clean argv
    would hide the bypass instead of detecting it (T-1517 SCOUT).
    """
    root = root.resolve()
    junit_path = junit_path if junit_path.is_absolute() else root / junit_path
    junit_path.parent.mkdir(parents=True, exist_ok=True)
    from verified_baseline import (
        COMPLETE_PLANE_INVENTORY_ENV,
        COMPLETE_PLANE_MODULE,
        PublicationLockTimeout,
        command_roots,
        complete_plane_problem,
        inventory_problem,
        read_previous_baseline,
        selection_env_value,
    )

    full_plane = baseline and scope == "full" and tier is not None and int(tier) >= 3
    inventory_path: Path | None = (
        junit_path.with_name(junit_path.name + ".inventory.json") if full_plane else None)
    excluded: set[str] = set()
    artifacts = [junit_path, run_record_path(junit_path), run_log_path(junit_path)]
    if inventory_path is not None:
        artifacts += [
            inventory_path,
            inventory_path.with_name(inventory_path.name + ".sha256"),
            inventory_path.with_name(inventory_path.name + ".outcome.json"),
            inventory_path.with_name(inventory_path.name + ".executed.json"),
            inventory_path.with_name(inventory_path.name + ".executed.json.sha256"),
        ]
    artifacts += [root / ".saipen/evidence/verified_baseline.json",
                  root / ".saipen/evidence/verified_baseline.json.previous",
                  root / ".saipen/evidence/verified_baseline.json.lock",
                  root / ".saipen/evidence/verified_baseline.json.journal"]
    for artifact in artifacts:
        try:
            excluded.add(artifact.resolve().relative_to(root).as_posix())
        except ValueError:
            continue
    before = source_fingerprint(root, excluded)
    args = [str(token) for token in pytest_args]
    # A complete-plane run executes every declared root that exists; a caller
    # who named only one of them must not silently verify half the plane.
    if full_plane:
        present = {token.replace("\\", "/").rstrip("/") for token in args
                   if not token.startswith("-")}
        for name in command_roots(root):
            if name not in present:
                args.append(name)
    command = [sys.executable, "-m", "pytest", *args]
    env = dict(os.environ)
    if full_plane:
        command += [
            "-p", COMPLETE_PLANE_MODULE, "-p", "no:randomly", f"--rootdir={root}",
        ]
        tools = str(Path(__file__).resolve().parent)
        env["PYTHONPATH"] = os.pathsep.join(
            part for part in (tools, env.get("PYTHONPATH")) if part)
        env[COMPLETE_PLANE_INVENTORY_ENV] = str(inventory_path)
    command.append(f"--junitxml={junit_path}")
    started = time.time()
    proc = subprocess.run(
        command, cwd=root, capture_output=True, text=True, timeout=timeout, env=env)
    elapsed = round(time.time() - started, 2)
    after = source_fingerprint(root, excluded)
    # The per-file digests describe the tree that was VERIFIED. They are taken
    # before any artifact of this verification is published, so a record can
    # never claim bytes that appeared after the run (T-1517 SCOUT). A focused
    # run publishes no baseline, so it does not pay for the per-file walk.
    dirty = dirty_digests(root, excluded) if baseline else None
    xml_sha = _digest(junit_path.read_bytes()) if junit_path.is_file() else None
    log_path: Path | None = run_log_path(junit_path)
    try:
        log_path.write_text(
            proc.stdout + "\n--- STDERR ---\n" + proc.stderr, encoding="utf-8")
    except OSError:
        log_path = None
    counts: dict | None = None
    executed: list[str] = []
    executed_nodes = 0
    if junit_path.is_file():
        try:
            parsed = parse_run(junit_path)
            counts = dict(parsed["counts"])
        except (OSError, ET.ParseError):
            counts = None
        executed = executed_files(junit_path)
        executed_nodes = len(list(ET.parse(junit_path).getroot().iter("testcase")))
    record = {
        "schema_version": RUN_RECORD_SCHEMA,
        "generated_by": "tools/test_perf.py execute_run (T-1510)",
        "started_utc": _utc_now(),
        "cwd": str(root),
        "command": command,
        "pytest_args": list(pytest_args),
        "exit_code": proc.returncode,
        "seconds": elapsed,
        "scope": {"kind": scope, "tier": tier},
        "counts": counts,
        "executed_test_files": executed,
        "executed_node_count": executed_nodes,
        "environment": {
            key: env.get(key, "") for key in TRACKED_ENV_KEYS
        },
        "complete_plane": None,
        "runtime": environment(),
        "source_before": before,
        "source_after": after,
        "source_stable": before["tree_digest"] == after["tree_digest"],
        "junit_path": str(junit_path),
        "junit_sha256": xml_sha,
        "log_path": str(log_path) if log_path is not None else None,
        "stdout_tail": "\n".join(proc.stdout.splitlines()[-20:]),
        "stderr_tail": "\n".join(proc.stderr.splitlines()[-20:]),
        "baseline": None,
    }
    inventory_payload = None
    inventory_sha = None
    inventory_outcome = None
    inventory_refusal = None
    if inventory_path is not None:
        from verified_baseline import _sha256_file
        inventory_sha = _sha256_file(inventory_path)
        outcome_path = inventory_path.with_name(inventory_path.name + ".outcome.json")
        if inventory_path.is_file() and outcome_path.is_file():
            try:
                inventory_payload = json.loads(inventory_path.read_text(encoding="utf-8"))
                inventory_outcome = json.loads(outcome_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                inventory_refusal = f"the execution inventory is unreadable: {exc}"
        else:
            inventory_refusal = "the claimed invocation produced no complete execution inventory"
        record["complete_plane"] = {
            "path": (inventory_path.relative_to(root).as_posix()
                     if inventory_path.is_relative_to(root) else str(inventory_path)),
            "inventory_sha256": inventory_sha,
            "selected_node_count": (
                inventory_payload.get("selected_node_count")
                if isinstance(inventory_payload, dict) else None),
            "outcome": inventory_outcome,
            "problem": inventory_refusal,
        }
    record_path = run_record_path(junit_path)
    if not baseline:
        _write_json(record_path, record)
        return record

    record["source_dirty"] = {
        "tracked": dict(dirty["tracked"]), "untracked": dict(dirty["untracked"])}
    record["baseline"] = None
    # This read is informational: it is re-read under the publication lock, and
    # only the lock-time value may decide a rollback (T-1520 P0).
    observed_previous = read_previous_baseline(root)

    def refuse(reason: str) -> dict:
        """Write the refusal to the durable record BEFORE returning it.

        The old shape wrote `written: true` first and only mutated the
        in-memory copy when the final check failed, so the disk and the caller
        disagreed about the same transaction (T-1519 P1-B).
        """
        return _refuse_publication(record, record_path, reason, observed_previous)

    problem = None
    if scope != "full":
        problem = "only a complete-plane run can establish a baseline"
    elif tier is not None and int(tier) < 3:
        problem = "the run executed below the release tier"
    elif proc.returncode != 0:
        problem = f"the run exited {proc.returncode}"
    elif not record["source_stable"]:
        problem = "the tree changed during the run"
    elif not counts or int(counts.get("tests") or 0) <= 0:
        problem = "the run carries no executed tests"
    elif int(counts.get("failures") or 0) or int(counts.get("errors") or 0):
        problem = "the run carries failures or errors"
    else:
        problem = complete_plane_problem(root, command, strict=True)
        if problem is None and inventory_refusal is not None:
            problem = inventory_refusal
        if problem is None:
            problem = inventory_problem(
                root, inventory_payload, junit_path, counts,
                inventory_path=inventory_path, outcome=inventory_outcome)
        if problem is None and inventory_outcome.get("inventory_sha256") != inventory_sha:
            problem = "the execution outcome does not authenticate its inventory"
        if problem is None and (
                inventory_outcome.get("exit_code") != 0
                or inventory_outcome.get("session_testsfailed") != 0
                or inventory_outcome.get("session_shouldfail")):
            problem = "the execution outcome is not a complete pass"
        if problem is None and (
                selection_env_value(record["environment"].get("PYTEST_ADDOPTS"))
                or record["environment"].get("PYTEST_PLUGINS")):
            problem = "the run inherited selection options or plugins from the environment"
    if problem is not None:
        return refuse(problem)

    try:
        return _publish_baseline(
            root, record, record_path, junit_path, before, excluded, dirty,
            int(tier or 3), inventory_payload, inventory_path, inventory_sha,
            inventory_outcome)
    except PublicationLockTimeout as exc:
        return refuse(str(exc))


def _refuse_publication(
    record: dict, record_path: Path, reason: str, previous: dict,
) -> dict:
    """Persist a refusal so the durable record and the caller agree (T-1519 P1-B)."""
    from verified_baseline import BASELINE_REL

    record["baseline"] = {
        "state": "REFUSED",
        "written": False,
        "reason": reason,
        "path": BASELINE_REL,
        "previous_baseline_sha256": previous.get("sha256"),
        "previous_baseline_state": previous.get("state"),
    }
    _write_json(record_path, record)
    return record


def _withdraw_publication(
    root: Path, journal: Path, intended_digest: str, previous: dict,
) -> bool:
    """Undo a publication this transaction made, under compare-and-swap.

    The file is only touched while it still holds the bytes THIS transaction
    published. If anything else is published there, a successor owns it and
    the withdrawal reports False instead of destroying newer evidence
    (T-1520 P0).
    """
    from verified_baseline import baseline_path, delete_publication_journal

    path = baseline_path(root)
    current = _digest_or_none(path)
    if current is None:
        # The published bytes vanished. A present predecessor must be put back
        # before the rollback intent is dropped; otherwise the transaction
        # silently loses the baseline it promised to preserve (T-1521 C).
        if previous.get("state") == "present":
            if previous.get("payload") is None:
                return False
            _atomic_write(path, previous["payload"])
        delete_publication_journal(journal)
        return True
    if current != intended_digest:
        delete_publication_journal(journal)
        return False
    if previous.get("state") == "present" and previous.get("payload") is not None:
        _atomic_write(path, previous["payload"])
    else:
        _unlink_quietly(path)
    delete_publication_journal(journal)
    return True


def _publish_baseline(
    root: Path,
    record: dict,
    record_path: Path,
    junit_path: Path,
    before: dict,
    excluded: set[str],
    dirty: dict,
    tier: int,
    inventory_payload: dict | None,
    inventory_path: Path | None,
    inventory_sha: str | None,
    inventory_outcome: dict | None,
) -> dict:
    """One publication transaction: intent, payload, publish, finalize, cleanup.

    Every step runs under ONE publication lock. The lock is taken before the
    rollback intent exists and released only after the run record carries its
    final COMMITTED block and this transaction's journal is gone, so a second
    writer can never enter between publication and finalization and a late
    writer can never delete a successor's rollback state (T-1520 P0).

    The journal is per transaction and names the digest this transaction is
    about to publish, so reconciliation decides from the journal alone: the
    published payload that matches the intent is a commit, the previous payload
    is an untouched rollback, and anything else belongs to a successor.
    """
    import uuid

    from verified_baseline import (
        BASELINE_REL,
        baseline_path,
        build_record,
        delete_publication_journal,
        publication_lock,
        read_previous_baseline,
        reconcile_stale_journals,
        write_publication_journal,
        write_record,
    )

    transaction_id = uuid.uuid4().hex
    with publication_lock(root):
        reconciled = reconcile_stale_journals(root)
        previous = read_previous_baseline(root)
        if previous["state"] == "unreadable":
            return _refuse_publication(
                record, record_path,
                "the previous baseline exists but cannot be read, so a rollback "
                f"cannot be guaranteed: {previous['reason']}", previous)
        if source_fingerprint(root, excluded)["tree_digest"] != before["tree_digest"]:
            return _refuse_publication(
                record, record_path,
                "source changed between test completion and baseline publication",
                previous)

        # Durable intent. The payload cites this record's immutable facts, so
        # the record must exist with its final facts before the payload can be
        # built; only its publication block grows later. A reader that arrives
        # in the middle of the transaction sees PENDING and validates nothing.
        #
        # Every write in here can fail for reasons the caller must hear about
        # (disk full, a denied ACL, a died handle). The refusal path therefore
        # withdraws whatever this transaction published and reports what is
        # actually on disk, instead of letting a traceback escape with the
        # transaction half-open (T-1520).
        journal = None
        intended_digest = None
        try:
            record["baseline"] = {
                "state": "PENDING",
                "written": False,
                "path": BASELINE_REL,
                "transaction_id": transaction_id,
                "tree_digest": record["source_before"]["tree_digest"],
                "previous_baseline_sha256": previous.get("sha256"),
                "previous_baseline_state": previous.get("state"),
                "attempted_utc": _utc_now(),
                "reconciled": reconciled,
            }
            _write_json(record_path, record)

            payload = build_record(
                root, record, junit_path,
                executed_tier=tier,
                required_tier=tier,
                verification_complete=True,
                dirty=dirty["tracked"],
                untracked=dirty["untracked"],
                inventory=inventory_payload,
                inventory_path=inventory_path,
                inventory_sha256=inventory_sha,
                outcome=inventory_outcome,
            )
            intended_digest = _digest(
                (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"))
            journal = write_publication_journal(
                root, transaction_id,
                previous=previous,
                expected_baseline_sha256=intended_digest,
                tree_digest=payload["source"]["tree_digest"])

            write_record(root, payload)

            published = _digest_or_none(baseline_path(root))
            if published != intended_digest:
                withdrawn = _withdraw_publication(
                    root, journal, intended_digest, previous)
                detail = "" if withdrawn else (
                    "; the file was left in place because a successor owns it")
                return _refuse_publication(
                    record, record_path,
                    "the published baseline does not match the intended payload"
                    + detail, previous)

            if source_fingerprint(root, excluded)["tree_digest"] != before["tree_digest"]:
                withdrawn = _withdraw_publication(
                    root, journal, intended_digest, previous)
                detail = "" if withdrawn else (
                    "; the published bytes were kept because a successor owns them")
                # The rollback journal carries the lock-time previous bytes, so
                # a withdrawal never has to guess them.
                return _refuse_publication(
                    record, record_path,
                    "source changed immediately after baseline publication" + detail,
                    previous)

            record["baseline"] = {
                "state": "COMMITTED",
                "written": True,
                "path": BASELINE_REL,
                "transaction_id": transaction_id,
                "tree_digest": payload["source"]["tree_digest"],
                "baseline_sha256": intended_digest,
                "previous_baseline_sha256": previous.get("sha256"),
                "previous_baseline_state": previous.get("state"),
                "committed_utc": _utc_now(),
                "reconciled": reconciled,
            }
            _write_json(record_path, record)
        except OSError as exc:
            outcome = "nothing was published"
            if journal is not None and intended_digest is not None:
                outcome = (
                    "the published bytes were withdrawn"
                    if _withdraw_publication(
                        root, journal, intended_digest, previous)
                    else "the published bytes were kept because a successor owns them")
            return _refuse_publication(
                record, record_path,
                f"baseline publication failed: {exc}; {outcome}", previous)
        delete_publication_journal(journal)
    return record


def _digest_or_none(path: Path) -> str | None:
    try:
        return _digest(path.read_bytes())
    except OSError:
        return None


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def _atomic_write(path: Path, payload: bytes) -> None:
    """Publish exactly these bytes: `write_text` would translate newlines."""
    import uuid

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_bytes(payload)
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _write_json(path: Path, payload: dict) -> None:
    _atomic_write(
        path, (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"))


def _withdraw_to(
    root: Path, previous: dict, expected: str | None,
    *, authenticated: bool = True,
) -> str:
    """Compare-and-swap the baseline back to `previous`. Never clobbers a successor.

    Returns one outcome tag:
      ``untouched``     -- the file already holds the previous bytes;
      ``withdrawn``     -- our bytes were replaced by the previous bytes;
      ``successor``     -- something else owns the file; nothing was touched;
      ``unreadable``    -- the file exists but cannot be read; nothing was touched;
      ``unowned``       -- ownership was not proven, so nothing was touched;
      ``quarantined``   -- the previous bytes are known to be ours but were not
                           captured, so the invalid claim was moved aside;
      ``unknown``       -- the previous-state enum is not understood.
    """
    import uuid

    from verified_baseline import baseline_path

    path = baseline_path(root)
    try:
        current = path.read_bytes()
    except FileNotFoundError:
        current = None
    except OSError:
        return "unreadable"
    current_sha = _digest(current) if current is not None else None

    previous_state = previous.get("state")
    previous_sha = previous.get("sha256")
    previous_payload = previous.get("payload")
    authenticated_expected = expected if authenticated else None

    if previous_state not in ("present", "absent"):
        # The rollback state is unknown (a corrupt or absent journal). Touching
        # the file would be a guess, so it is left exactly as it is.
        return "unknown"

    if previous_state == "present":
        if current_sha is not None and current_sha == previous_sha:
            return "untouched"
        if authenticated_expected is None:
            return "unowned"
        if current_sha != authenticated_expected:
            return "successor"
        if previous_payload is None:
            # The previous bytes were never captured, so they cannot be put
            # back. Preserve them under a quarantine name rather than leave a
            # claim the run record already refuses.
            if current is not None:
                _atomic_write(
                    path.with_name(path.name + ".orphan-" + uuid.uuid4().hex),
                    current)
                _unlink_quietly(path)
                return "quarantined"
            return "untouched"
        _atomic_write(path, previous_payload)
        return "withdrawn"

    # previous_state == "absent": the transaction began with no baseline.
    if current is None:
        return "untouched"
    if authenticated_expected is None:
        return "unowned"
    if current_sha != authenticated_expected:
        return "successor"
    _unlink_quietly(path)
    return "withdrawn"


def recover_interrupted_publication(
    root: Path, record_path: Path, *, timeout: float | None = None,
) -> dict:
    """Resolve a publication transaction that died between its two phases.

    Every input the payload needs is either inside the run record or still on
    disk next to it, and `build_record` is deterministic, so the payload bytes
    the interrupted transaction would have published can be re-derived and
    compared with what is actually published. Equal bytes + an unchanged source
    tree = the commit happened; anything else = it did not, and the transaction's
    own journal supplies the previous bytes (T-1519 crash recovery).

    Recovery runs under the SAME publication lock as a live writer, so it can
    never interleave with one, and it resolves only the transaction named by
    this record: sibling journals are reconciled by their own next writer
    (T-1520 P0). A baseline that matches neither the intended payload nor the
    previous one belongs to a successor and is never overwritten.
    """
    from verified_baseline import (
        PUBLICATION_PENDING,
        PublicationLockTimeout,
        _is_transaction_id,
        baseline_path,
        build_record,
        journal_path,
        publication_lock,
        publication_state,
        read_publication_journal,
        reconcile_stale_journals,
    )

    root = root.resolve()
    # The record is READ here only to locate the transaction; the authoritative
    # snapshot is re-read under the publication lock below. A writer or another
    # recovery may finalize this transaction while we wait for that lock, so a
    # pre-lock PENDING state must never authorize a later mutation (T-1521 B).
    probe = load_run_record(record_path)
    probe_block = probe.get("baseline")
    if not isinstance(probe_block, dict) or probe_block.get("state") != "PENDING":
        return {
            "recovered": False,
            "state": publication_state(root, probe),
            "reason": "the run record is not a pending publication",
        }

    probe_transaction_id = probe_block.get("transaction_id")
    try:
        with publication_lock(root, timeout=timeout):
            record = load_run_record(record_path)
            block = record.get("baseline")
            if not isinstance(block, dict) or block.get("state") != "PENDING":
                return {
                    "recovered": False,
                    "state": publication_state(root, record),
                    "reason": "the publication is already terminal",
                }
            transaction_id = block.get("transaction_id")
            if transaction_id != probe_transaction_id:
                return {
                    "recovered": False,
                    "state": publication_state(root, record),
                    "reason": "the transaction identity changed before admission",
                }
            if transaction_id is not None and not _is_transaction_id(transaction_id):
                return {
                    "recovered": False,
                    "state": PUBLICATION_PENDING,
                    "reason": "the transaction identifier is malformed",
                }

            reconciled = reconcile_stale_journals(
                root, keep={transaction_id} if transaction_id else None)
            journal_record = (
                read_publication_journal(journal_path(root, transaction_id))
                if transaction_id else None)
            if journal_record is not None:
                if (transaction_id
                        and journal_record.get("transaction_id") != transaction_id):
                    return {
                        "recovered": False,
                        "state": PUBLICATION_PENDING,
                        "reason": "the journal belongs to another transaction",
                    }
                previous = {
                    "state": journal_record["state"],
                    "sha256": journal_record["sha256"],
                    "payload": journal_record["payload"],
                    "reason": journal_record.get("reason"),
                }
            else:
                # No journal (a pre-T-1520 record, or one already cleaned):
                # the state is known from the record but the bytes are not.
                previous = {
                    "state": block.get("previous_baseline_state"),
                    "sha256": block.get("previous_baseline_sha256"),
                    "payload": None,
                }

            def finish(reason: str, expected: str | None) -> dict:
                if expected is None:
                    # No intended digest was re-derived. Only positive evidence
                    # that the current bytes are the transaction's predecessor
                    # authorizes a recovery mutation; otherwise both the record
                    # and the journal stay unresolved for a later authority.
                    current_sha = _digest_or_none(baseline_path(root))
                    proved = (
                        (previous.get("state") == "present"
                         and current_sha == previous.get("sha256"))
                        or (previous.get("state") == "absent" and current_sha is None)
                    )
                    if not proved:
                        return {
                            "recovered": False,
                            "state": PUBLICATION_PENDING,
                            "reason": reason + "; ownership was not established",
                            "withdrawal": "none",
                            "reconciled": reconciled,
                        }
                outcome = _withdraw_to(root, previous, expected)
                if outcome not in ("unowned", "unknown", "unreadable"):
                    _unlink_quietly(journal_path(root, transaction_id)
                                    if transaction_id else journal_path(root))
                record["baseline"] = {
                    "state": "REFUSED",
                    "written": False,
                    "reason": reason,
                    "path": block.get("path"),
                    "previous_baseline_sha256": previous.get("sha256"),
                    "previous_baseline_state": previous.get("state"),
                    "withdrawal": outcome,
                    "recovered_utc": _utc_now(),
                }
                _write_json(record_path, record)
                return {
                    "recovered": True,
                    "state": "REFUSED",
                    "reason": reason,
                    "withdrawal": outcome,
                    "reconciled": reconciled,
                }

            try:
                junit_path = Path(record["junit_path"])
                inventory_path = root / record["complete_plane"]["path"]
                inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
                outcome = json.loads(inventory_path.with_name(
                    inventory_path.name + ".outcome.json").read_text(encoding="utf-8"))
                dirty = record["source_dirty"]
                tier = int((record.get("scope") or {}).get("tier") or 3)
                excluded = set(_artifact_relatives(root, junit_path, inventory_path))
                payload = build_record(
                    root, record, junit_path,
                    executed_tier=tier,
                    required_tier=tier,
                    verification_complete=True,
                    dirty=dict(dirty["tracked"]),
                    untracked=dict(dirty["untracked"]),
                    inventory=inventory,
                    inventory_path=inventory_path,
                    inventory_sha256=_digest(inventory_path.read_bytes()),
                    outcome=outcome,
                )
            except (OSError, ValueError, KeyError, TypeError) as exc:
                # Nothing can be withdrawn safely without the intended digest.
                return finish(
                    f"the pending publication cannot be re-derived: {exc}", None)

            expected = _digest(
                (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"))
            published = _digest_or_none(baseline_path(root))
            current_tree = source_fingerprint(root, excluded)["tree_digest"]
            if published != expected:
                return finish(
                    "the pending publication was interrupted before it committed",
                    expected)
            if current_tree != (record.get("source_before") or {}).get("tree_digest"):
                return finish(
                    "the source changed after the pending publication committed",
                    expected)
            record["baseline"] = {
                "state": "COMMITTED",
                "written": True,
                "path": block.get("path"),
                "transaction_id": transaction_id,
                "tree_digest": payload["source"]["tree_digest"],
                "baseline_sha256": published,
                "previous_baseline_sha256": previous.get("sha256"),
                "previous_baseline_state": previous.get("state"),
                "committed_utc": _utc_now(),
                "recovered": True,
                "reconciled": reconciled,
            }
            _write_json(record_path, record)
            _unlink_quietly(journal_path(root, transaction_id)
                            if transaction_id else journal_path(root))
            return {"recovered": True, "state": "COMMITTED",
                    "baseline_sha256": published, "reconciled": reconciled}
    except PublicationLockTimeout as exc:
        return {
            "recovered": False,
            "state": "PENDING",
            "reason": str(exc),
        }


def _artifact_relatives(root: Path, junit_path: Path, inventory_path: Path) -> list[str]:
    paths = [junit_path, run_record_path(junit_path), run_log_path(junit_path)]
    paths += [
        inventory_path,
        inventory_path.with_name(inventory_path.name + ".sha256"),
        inventory_path.with_name(inventory_path.name + ".outcome.json"),
        inventory_path.with_name(inventory_path.name + ".executed.json"),
        inventory_path.with_name(inventory_path.name + ".executed.json.sha256"),
    ]
    out = []
    for path in paths:
        try:
            out.append(path.resolve().relative_to(root).as_posix())
        except ValueError:
            continue
    return out


def load_run_record(path: Path) -> dict:
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ProvenanceError(f"run record {path} is unreadable: {exc}") from exc
    if not isinstance(record, dict) or record.get("schema_version") != RUN_RECORD_SCHEMA:
        raise ProvenanceError(f"run record {path} has an unsupported schema")
    return record


def validate_run_record(record: dict, xml_path: Path) -> dict:
    """Reconcile one record with one XML. Raises on substitution.

    Returns a provenance projection; `attributable` is False when the source
    changed during the run, when the XML hash does not match the record, or
    when the record itself is incomplete.
    """
    xml_sha = _digest(xml_path.read_bytes()) if xml_path.is_file() else None
    if xml_sha is None:
        raise ProvenanceError(
            f"{xml_path} does not exist; a missing result cannot be attributed")
    if record.get("junit_sha256") != xml_sha:
        raise ProvenanceError(
            f"{xml_path} does not match its run record "
            f"(record {record.get('junit_sha256')}, xml {xml_sha})")
    before = record.get("source_before") or {}
    source_identity = before.get("tree_digest")
    stable = bool(record.get("source_stable"))
    return {
        "record": record,
        "junit_sha256": xml_sha,
        "source_identity": source_identity,
        "source_stable": stable,
        "exit_code": record.get("exit_code"),
        "command": record.get("command"),
        "scope": record.get("scope"),
        "counts": record.get("counts"),
        "attributable": bool(source_identity) and stable,
        "state": (
            "BOUND" if source_identity and stable
            else "INVALID_SOURCE_CHANGED_DURING_RUN" if source_identity
            else "UNKNOWN"),
    }


# ==========================================================================
# report
# ==========================================================================

def build_report(
    xml_paths: list[Path],
    root: Path = ROOT,
    collect: bool = False,
    plan_json: Path | None = None,
    run_records: list[dict] | None = None,
    require_provenance: bool = False,
) -> dict:
    """Report counts/timings; attribute source ONLY through a run record.

    Without a record the report says `provenance: UNKNOWN` and the current
    tree (if any) is labelled `report_time_fingerprint`, never presented as
    the tree the XML came from. With a record whose XML hash does not match,
    the report refuses. A record whose source moved mid-run is readable but
    not attributable (PROV02/PROV07/PROV09/PROV10).
    """
    root = root.resolve()
    records = list(run_records or [])
    projections: list[dict] = []
    used: set[int] = set()
    for path in xml_paths:
        projection = None
        for index, record in enumerate(records):
            if index in used:
                continue
            try:
                candidate = validate_run_record(record, path)
            except ProvenanceError:
                continue
            used.add(index)
            projection = candidate
            break
        if projection is None:
            if require_provenance:
                raise ProvenanceError(
                    f"{path} has no matching run record; retrospective source "
                    "attribution is refused")
            projection = {
                "record": None,
                "junit_sha256": _digest(path.read_bytes()) if path.is_file() else None,
                "source_identity": None,
                "source_stable": None,
                "exit_code": None,
                "command": None,
                "attributable": False,
                "state": "UNKNOWN",
            }
        projections.append(projection)
    if require_provenance and len(used) != len(records):
        raise ProvenanceError("one or more supplied run records match no XML")

    states = {projection["state"] for projection in projections}
    if states == {"BOUND"}:
        provenance_state = "BOUND"
    elif "INVALID_SOURCE_CHANGED_DURING_RUN" in states:
        provenance_state = "INVALID_SOURCE_CHANGED_DURING_RUN"
    else:
        provenance_state = "UNKNOWN"
    # One identity only when every run agrees; otherwise the report names all.
    identities = sorted({
        projection["source_identity"] for projection in projections
        if projection["source_identity"]})
    artifact_exclusions: set[str] = set()
    for path in xml_paths:
        for artifact in (path, run_record_path(path), run_log_path(path)):
            try:
                artifact_exclusions.add(
                    artifact.resolve().relative_to(root).as_posix())
            except ValueError:
                continue
    current = source_fingerprint(root, artifact_exclusions)
    matches_current = bool(identities) and all(
        identity == current["tree_digest"] for identity in identities)

    runs = [parse_run(path) for path in xml_paths]
    flaky = flaky_failures(runs) if len(runs) > 1 else []
    for run in runs:
        run.pop("_failed", None)
        run.pop("_passed", None)
    plan = None
    if plan_json is not None:
        plan = json.loads(plan_json.read_text(encoding="utf-8"))
    report = {
        "schema_version": SCHEMA_VERSION,
        "generated_by": "tools/test_perf.py (T-1509/T-1510)",
        "provenance": {
            "state": provenance_state,
            "source_identities": identities or None,
            "source_matches_current_tree": matches_current,
            "runs": [
                {
                    "file": str(path),
                    "state": projection["state"],
                    "source_identity": projection["source_identity"],
                    "source_stable": projection["source_stable"],
                    "exit_code": projection["exit_code"],
                    "command": projection["command"],
                    "scope": projection.get("scope"),
                    "junit_sha256": projection["junit_sha256"],
                }
                for path, projection in zip(xml_paths, projections)
            ],
            "note": (
                "BOUND is the only state that attributes these results to an "
                "exact source identity. UNKNOWN means no run record exists; "
                "the report-time fingerprint describes the tree NOW, not the "
                "tree that produced the XML."),
        },
        "report_time_fingerprint": current,
        "environment": environment(),
        "counts": {
            key: sum(run["counts"][key] for run in runs)
            for key in ("tests", "failures", "errors", "skipped", "xfailed")
        },
        "wall_seconds": round(sum(run["wall_seconds"] for run in runs), 2),
        "longest_tests": sorted(
            (test for run in runs for test in run["slowest_tests"]),
            key=lambda item: item["seconds"], reverse=True)[:20],
        "slowest_modules": sorted(
            (module for run in runs for module in run["slowest_modules"]),
            key=lambda item: float(item["seconds"]), reverse=True)[:15],
        "process_count": 1,
        "peak_memory_mb": None,
        "aborted_subprocesses": None,
        "flaky_failures": flaky,
        "collection": collection_probe(root) if collect else None,
        "fixture_setup_seconds": None,
        "fixture_teardown_seconds": None,
        "note": (
            "case_seconds_sum is reported per run for reconciliation only; "
            "wall_seconds is the runner's own elapsed time."),
        "runs": runs,
        "plan": (
            {
                "tier": plan.get("tier"),
                "selected_count": plan.get("selected_count"),
                "estimated_seconds": plan.get("estimated_seconds"),
            } if plan else None),
    }
    return report


def render_summary(report: dict) -> str:
    counts = report["counts"]
    provenance = report["provenance"]
    if provenance["state"] == "BOUND":
        identity = provenance["source_identities"][0][:16]
        source = f"source {identity} (BOUND)"
    elif provenance["state"] == "INVALID_SOURCE_CHANGED_DURING_RUN":
        source = "source INVALID (tree changed during the run)"
    else:
        source = "source UNKNOWN (no run record)"
    lines = [
        f"{source}  python {report['environment']['python']}  "
        f"pytest {report['environment']['pytest']}",
        f"tests {counts['tests']}  failed {counts['failures']}  errors {counts['errors']}  "
        f"skipped {counts['skipped']}  xfailed {counts['xfailed']}",
        f"wall {report['wall_seconds']:.1f}s over {len(report['runs'])} run(s)",
    ]
    if provenance["state"] == "BOUND" and not provenance["source_matches_current_tree"]:
        lines.append(
            "historical result: the current tree differs from the run identity "
            "(not a current-tree PASS)")
    if report["flaky_failures"]:
        lines.append(f"flaky failures: {len(report['flaky_failures'])}")
    if report["collection"]:
        lines.append(
            f"collection {report['collection']['seconds']}s "
            f"collected={report['collection']['collected']}")
    lines.append("slowest modules:")
    for module in report["slowest_modules"][:8]:
        lines.append(f"  {float(module['seconds']):8.1f}s  {module['tests']:4d}  {module['file']}")
    return "\n".join(lines)


def split_pytest_args(argv: list[str]) -> tuple[list[str], list[str]]:
    """Split `-- <pytest args>` BEFORE argparse can consume them positionally.

    `xml` is `nargs="*"`, so argparse treated every token after `--` as a JUnit
    path: the recorded command ran pytest's configured `testpaths` and silently
    ignored `tests/ tests_smoke/ -q -p no:randomly` (T-1510 final-run audit).
    """
    if "--" not in argv:
        return list(argv), []
    index = argv.index("--")
    return list(argv[:index]), list(argv[index + 1:])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("xml", nargs="*", type=Path)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--collect", action="store_true",
                        help="run a real collection pass to measure collection time")
    parser.add_argument("--plan-json", type=Path, default=None,
                        help="test_impact.py --json output for the selected plan")
    parser.add_argument("--record", action="append", type=Path, default=[],
                        help="run record JSON produced by --execute-junit")
    parser.add_argument("--require-provenance", action="store_true",
                        help="fail when an XML has no matching run record")
    parser.add_argument("--execute-junit", type=Path, default=None,
                        help="run pytest (trailing args after --) and record provenance")
    parser.add_argument("--scope", choices=("focused", "full"), default="focused",
                        help="what the executed run claims to cover")
    parser.add_argument("--tier", type=int, default=None,
                        help="the verification tier the executed run satisfies")
    parser.add_argument("--baseline", action="store_true",
                        help="write the verified-baseline record when this run "
                             "is an attributable complete-plane PASS")
    parser.add_argument("--json", action="store_true")
    own_argv, pytest_args = split_pytest_args(
        list(sys.argv[1:] if argv is None else argv))
    args, unknown = parser.parse_known_args(own_argv)
    if unknown:
        parser.error(f"unexpected arguments: {unknown}; put pytest args after --")
    root = args.root.resolve()

    try:
        xml_paths = list(args.xml)
        records = [load_run_record(path) for path in args.record]
        if args.execute_junit is not None:
            record = execute_run(
                root, pytest_args, args.execute_junit,
                scope=args.scope, tier=args.tier, baseline=args.baseline)
            xml_paths = [Path(record["junit_path"])]
            records = [record]
            if record["exit_code"] != 0:
                print(
                    "RUN FAILED: the run record was written; the report describes "
                    f"exit {record['exit_code']}", file=sys.stderr)
            if args.baseline and record.get("baseline"):
                outcome = record["baseline"]
                print(
                    "BASELINE WRITTEN: " + outcome["path"]
                    if outcome.get("written") else
                    "BASELINE REFUSED: " + str(outcome.get("reason")),
                    file=sys.stderr)
        if not xml_paths:
            parser.error("give at least one JUnit XML or --execute-junit")
        report = build_report(
            xml_paths, root=root, collect=args.collect,
            plan_json=args.plan_json, run_records=records,
            require_provenance=args.require_provenance)
    except ProvenanceError as exc:
        print(f"PROVENANCE REFUSED: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2) if args.json else render_summary(report))
    if args.out is not None:
        args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {args.out}", file=sys.stderr)
    if args.execute_junit is not None:
        if report["provenance"]["state"] != "BOUND":
            return 1
        return int(records[0].get("exit_code") or 0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
