"""T-1509/T-1510 — conservative change-aware test impact planner.

WHY THIS EXISTS
The release plane is ~8,400 tests / ~44 minutes. A one-module edit used to
mean either re-running everything or guessing a subset. This planner derives
the subset from the real import graph plus declared ownership, and escalates
whenever the answer is uncertain. The failure mode it is designed against is
"the defect was outside the selected subset", so every unknown selects MORE
tests, never fewer.

WHAT IS SELECTED
* changed and new test files          -- always, they are the oracle itself
* direct tests                        -- parsed import edge to a changed module
* dependency tests                    -- transitive dependents' tests
* test-support consumers              -- tests importing a changed helper
* owned regression tests              -- tools/test_impact_owners.json
* critical invariants                 -- declared, always included
* previously failing tests            -- --failures <junit.xml>
* tool/build policy controls          -- the changed tool's own test suite

ESCALATION
A hub module (main.py, shared Qt infrastructure, ...) in the dependent
closure upgrades the plan to BROAD INTEGRATION: every test that constructs
the app plus every smoke test. Changed pytest configuration, selector policy,
developer/build tooling, unknown executable code or a dynamic import
(importlib/__import__) upgrades to the FULL plane. Both are computed from the
tree, not from a remembered list.

CHANGE DISCOVERY (T-1510/T-1511)
Working-tree `git status` alone cannot see changes already committed after the
last verified revision. T-1510 added `--base <verified-revision>`; T-1511 makes
the verified baseline automatic: a complete-plane PASS writes an immutable
record (`.saipen/evidence/verified_baseline.json`) bound to HEAD + index +
worktree + untracked content, and the planner unions the diff since its HEAD
with staged, unstaged, untracked AND the per-file delta of a tree that was
verified while dirty. HEAD is never a baseline because it is recent, and a
focused PASS never becomes one. When no valid record exists the plan says
`BASELINE_UNKNOWN` and a lower-tier selection is a DIAGNOSTIC, not proof that
committed source was verified.

EMPTY PLANS (T-1510)
A zero-test plan is never a passing test result. An allowed documentation-only
change reports NO_TESTS_JUSTIFIED; anything whose selection cannot be justified
reports UNVERIFIED_CHANGE and fails closed (full plane, exit 2 without --run).
With an UNKNOWN baseline even a documentation-only dirty tree reports
UNVERIFIED_CHANGE: earlier unverified commits could be hiding behind it.

COLLECTION EVIDENCE IS NOT EXECUTION EVIDENCE
This tool only chooses what to run. It never marks a plan or an old JUnit
run as a pass, and a plan is invalidated by any later source/test edit.

USAGE
    uv run python tools/test_impact.py
    uv run python tools/test_impact.py --json
    uv run python tools/test_impact.py --base origin/main
    uv run python tools/test_impact.py --failures .saipen/evidence/suite/x.xml
    uv run python tools/test_impact.py --run -- -x
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OWNERS_FILE = Path(__file__).with_name("test_impact_owners.json")
#: `audit_mechanism_ledger` owns the single AST import extractor; this tool
#: reuses it instead of growing a second, differently-buggy copy.
sys.path.insert(0, str(Path(__file__).resolve().parent))
import verified_baseline  # noqa: E402

TEST_DIRS = ("tests", "tests_smoke")
SRC_PREFIX = "src/fastprompter/"
DYNAMIC_IMPORT = re.compile(r"importlib\.import_module|(?:^|[^\w.])__import__\s*\(", re.MULTILINE)

#: Changed paths that cannot affect the test plane at all. Documentation may
#: legitimately need no tests; protocol memory is not executable.
DOC_PREFIXES = ("docs/",)
NO_TEST_FILES = {
    ".gitignore", ".gitattributes", "LICENSE", "README.md", "README.ded.md",
    "CHANGELOG.md", "CHANGELOG_ARCHIVE.md", "AGENTS.md",
}
NO_TEST_SUFFIXES = (".md", ".rst")

#: A changed tool whose own selector/verification policy it implements must
#: run the controls that prove the policy. Everything else under `tools/` is
#: developer/build tooling: release-integrity tests plus the FULL lane.
TOOL_TESTS = {
    "tools/test_impact.py": ["tests/test_impact_selector_t1509.py"],
    "tools/test_impact_owners.json": ["tests/test_impact_selector_t1509.py"],
    "tools/test_tier.py": ["tests/test_test_cost_t1509.py"],
    "tools/test_perf.py": ["tests/test_test_cost_t1509.py"],
    "tools/audit_mechanism_ledger.py": [
        "tests/test_t1439_mechanism_ledger_red_controls.py",
        "tests/test_t1441_src138_integrity_red_controls.py",
        "tests/test_index_module_completeness_t1453.py",
    ],
}
BUILD_TEST_TOKENS = ("release", "build", "artifact", "ci_artifact", "compile")

#: `NO_TESTS_JUSTIFIED` is a decision, not a pass. `UNVERIFIED_CHANGE` means
#: the planner could not justify ANY selection and fails closed.
DECISION_TESTS_REQUIRED = "TESTS_REQUIRED"
DECISION_NO_TESTS = "NO_TESTS_JUSTIFIED"
DECISION_UNVERIFIED = "UNVERIFIED_CHANGE"


# ==========================================================================
# changed files
# ==========================================================================

@dataclass(frozen=True)
class Changed:
    status: str
    path: str
    original: str = ""

    @property
    def deleted(self) -> bool:
        return "D" in self.status

    @property
    def added(self) -> bool:
        return "A" in self.status or self.status == "??"


class BaselineError(RuntimeError):
    """A requested verified baseline cannot be resolved or read."""


def _git(root: Path, *args: str) -> bytes:
    proc = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            "git " + " ".join(args) + " failed: "
            + proc.stderr.decode("utf-8", "replace").strip())
    return proc.stdout


def _parse_status(root: Path, raw: bytes) -> list[Changed]:
    """`git status --porcelain -z`: XY, then path (rename: new, then old)."""
    records = raw.split(b"\0")
    out: list[Changed] = []
    i = 0
    while i < len(records):
        record = records[i]
        i += 1
        if not record:
            continue
        text = record.decode("utf-8", "replace")
        if len(text) < 4:
            continue
        status, path = text[:2], text[3:]
        original = ""
        if "R" in status or "C" in status:
            if i < len(records) and records[i]:
                original = records[i].decode("utf-8", "replace")
                i += 1
        out.append(Changed(status, path.replace("\\", "/"), original.replace("\\", "/")))
    return out


def _parse_name_status(raw: bytes) -> list[Changed]:
    """`git diff --name-status -z`: status, then path (rename: old, then new)."""
    fields = [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]
    out: list[Changed] = []
    i = 0
    while i < len(fields):
        status = fields[i]
        i += 1
        if status[:1] in ("R", "C"):
            if i + 1 >= len(fields):
                break
            original, path = fields[i], fields[i + 1]
            i += 2
            out.append(Changed(status, path.replace("\\", "/"), original.replace("\\", "/")))
        else:
            if i >= len(fields):
                break
            path = fields[i]
            i += 1
            out.append(Changed(status, path.replace("\\", "/")))
    return out


def changed_entries(root: Path, base: str | None = None) -> list[Changed]:
    """Every staged, unstaged and untracked path, renames expanded.

    With `base`, the union also carries every change committed since that
    revision. The current tree wins for path existence: a committed deletion
    that has been re-added is not reported as deleted. An invalid or ambiguous
    baseline raises instead of silently shrinking the plan (T-1510 P1-D).
    """
    entries = _parse_status(
        root, _git(root, "status", "--porcelain", "-z", "--untracked-files=all"))
    if base is None:
        return entries
    verify = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", base + "^{commit}"],
        cwd=root, capture_output=True, check=False,
    )
    if verify.returncode != 0 or not verify.stdout.strip():
        raise BaselineError(f"{base!r} is not a resolvable commit")
    try:
        diff = _parse_name_status(
            _git(root, "diff", "--name-status", "-z", "-M", "-C", base, "--"))
    except RuntimeError as exc:
        raise BaselineError(str(exc)) from exc
    merged: dict[str, Changed] = {}
    for entry in entries:
        merged[entry.path] = entry
    for entry in diff:
        existing = merged.get(entry.path)
        if existing is None:
            merged[entry.path] = entry
            continue
        original = existing.original or entry.original
        merged[entry.path] = Changed(existing.status + entry.status, entry.path, original)
    result = []
    for entry in merged.values():
        status = entry.status
        if (root / entry.path).is_file() and status.startswith("D"):
            status = "M" + status[1:]
        result.append(Changed(status, entry.path, entry.original))
    return result


def _merge_changes(entries: list[Changed], extra: list[tuple[str, str]]) -> list[Changed]:
    """Add `(path, status)` pairs without losing an existing status."""
    merged = {entry.path: entry for entry in entries}
    for path, status in extra:
        existing = merged.get(path)
        if existing is None:
            merged[path] = Changed(status, path)
        elif existing.status == status:
            continue
        else:
            merged[path] = Changed(existing.status + status, path, existing.original)
    return list(merged.values())


def current_fingerprint(root: Path) -> dict:
    """The exact source identity, from the same authority the run record uses."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from test_perf import source_fingerprint
    return source_fingerprint(root)


def resolve_change_scope(
    root: Path, base: str | None = None,
) -> tuple[list[Changed], verified_baseline.Baseline, str | None, bool]:
    """(entries, baseline, error, change_set_complete) — one discovery path.

    T-1511 P1-A. Priority: an explicit `--base` (operator input), then the
    last VALID complete-plane verification record, then fail closed. A
    verified record adds two things `git status` cannot express: the diff since
    its HEAD, and the per-file delta of a tree that was verified while dirty.
    When the current tree digest equals the verified one, nothing changed and
    the union is empty by proof, not by a clean `git status`.
    """
    baseline = verified_baseline.resolve(root, base)
    if baseline.state in (
            verified_baseline.STATE_UNKNOWN, verified_baseline.STATE_INVALID):
        return changed_entries(root), baseline, None, False
    try:
        entries = changed_entries(root, baseline.revision)
    except BaselineError as exc:
        return changed_entries(root), baseline, str(exc), False
    if baseline.state == verified_baseline.STATE_VERIFIED:
        current = current_fingerprint(root)
        if current.get("tree_digest") == baseline.tree_digest:
            return [], baseline, None, True
        entries = _merge_changes(
            entries, verified_baseline.changed_since(baseline, root))
        # A digest mismatch with an empty union would mean the difference lives
        # outside everything Git reports; that state cannot justify a plan.
        if not entries:
            return [], baseline, (
                "the tree digest differs from the verified record but no "
                "changed path can be named"), False
    return entries, baseline, None, True


# ==========================================================================
# import graph
# ==========================================================================

def _imports_of(path: Path, module: str | None = None) -> set[str]:
    """Reuse the ledger's one AST authority so the two never diverge.

    The ledger deliberately does not resolve relative imports (its domain
    membership is absolute-name based). This planner needs the package edges
    `from . import _engine` produces, so it adds only those on top.
    """
    from audit_mechanism_ledger import imported_modules
    names = imported_modules(path)
    if module is None:
        return names
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError):
        return names
    package = module.split(".")[:-1]
    for node in ast.walk(tree):
        if not isinstance(node, ast.ImportFrom) or not node.level:
            continue
        keep = len(package) - (node.level - 1)
        if keep < 0:
            continue
        base_parts = package[:keep] + ([node.module] if node.module else [])
        base = ".".join(base_parts)
        if base:
            names.add(base)
            names.update(f"{base}.{alias.name}" for alias in node.names)
    return names


def module_name(rel_path: str) -> str | None:
    """`src/fastprompter/core/state.py` -> `fastprompter.core.state`."""
    if not rel_path.startswith(SRC_PREFIX) or not rel_path.endswith(".py"):
        return None
    parts = rel_path[len(SRC_PREFIX):-3].split("/")
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    if not parts:
        return None
    return ".".join(["fastprompter", *parts])


def names_module(name: str, module: str) -> bool:
    """Does a parsed import name denote this module (or a submodule of it)?"""
    return name == module or name.startswith(module + ".")


@dataclass
class SourceGraph:
    files: dict[str, str] = field(default_factory=dict)        # module -> rel path
    imports: dict[str, set[str]] = field(default_factory=dict)  # module -> names
    dynamic: set[str] = field(default_factory=set)              # module -> dynamic import


def scan_source(root: Path) -> SourceGraph:
    graph = SourceGraph()
    for path in sorted((root / "src" / "fastprompter").rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        module = module_name(rel)
        if module is None:
            continue
        graph.files[module] = rel
        graph.imports[module] = _imports_of(path, module)
        text = path.read_text(encoding="utf-8", errors="replace")
        if DYNAMIC_IMPORT.search(text):
            graph.dynamic.add(module)
    return graph


def scan_tests(root: Path) -> dict[str, set[str]]:
    """Only files pytest actually collects (default `python_files`).

    Support modules such as `tests/_qt_retire.py` would otherwise enter the
    plan as "tests": pytest accepts them on the command line, collects zero
    cases and exits 5 when nothing else runs, which is a false red.
    """
    tests: dict[str, set[str]] = {}
    for directory in TEST_DIRS:
        base = root / directory
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("test_*.py")):
            tests[path.relative_to(root).as_posix()] = _imports_of(path)
    return tests


def support_module_names(rel: str) -> set[str]:
    """The import names a support file can be reached under.

    `tests/_qt_retire.py` is `_qt_retire` (pytest prepends `tests/`); a file in
    a package can also be reached by a dotted suffix. Every plausible name is
    returned, because a missed name means a missed consumer.
    """
    stem = rel[:-3] if rel.endswith(".py") else rel
    parts = stem.split("/")
    names = {parts[-1]}
    names.update(".".join(parts[index:]) for index in range(len(parts) - 1))
    return {name for name in names if name}


def scan_support(root: Path) -> dict[str, set[str]]:
    """Every importable non-test module under the test roots (T-1510 P1-C)."""
    support: dict[str, set[str]] = {}
    for directory in TEST_DIRS:
        base = root / directory
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            if path.name.startswith("test_"):
                continue
            support[path.relative_to(root).as_posix()] = _imports_of(path)
    return support


def support_closure(changed: set[str], support: dict[str, set[str]]) -> set[str]:
    """Changed support files plus every support file they can affect."""
    closure = set(changed)
    changed_names = set()
    for rel in closure:
        changed_names |= support_module_names(rel)
    grew = True
    while grew:
        grew = False
        for rel, names in support.items():
            if rel in closure:
                continue
            wanted = support_module_names(rel)
            if any(names_module(name, module) for name in names for module in changed_names):
                closure.add(rel)
                changed_names |= wanted
                grew = True
    return closure


def support_consumers(changed: set[str], support: dict[str, set[str]],
                      tests: dict[str, set[str]]) -> set[str]:
    """Test files that import any file in the changed support closure."""
    closure = support_closure(changed, support)
    names: set[str] = set()
    for rel in closure:
        names |= support_module_names(rel)
    return {
        rel for rel, imported in tests.items()
        if any(names_module(name, module) for name in imported for module in names)
    }


def tests_importing(module: str, tests: dict[str, set[str]]) -> set[str]:
    return {
        rel for rel, names in tests.items()
        if any(names_module(name, module) for name in names)
    }


def dependent_closure(
    seeds: set[str],
    graph: SourceGraph,
    hubs: set[str],
) -> tuple[set[str], set[str]]:
    """Transitive dependents, stopping AT hubs instead of walking through them.

    Stopping at a hub is what keeps the answer honest: a hub is declared
    broad-impact by the owners file, so the plan escalates to the broad lane
    when the closure reaches one, and there is no point expanding a broad
    lane into every possible importer of the app entry point.
    """
    seen = set(seeds)
    frontier = set(seeds)
    dependents: set[str] = set()
    hub_hits: set[str] = set()
    while frontier:
        following: set[str] = set()
        for module in sorted(frontier):
            for importer, names in graph.imports.items():
                if importer in seen:
                    continue
                if not any(names_module(name, module) for name in names):
                    continue
                seen.add(importer)
                if importer in hubs:
                    hub_hits.add(importer)
                    continue
                dependents.add(importer)
                following.add(importer)
        frontier = following
    return dependents, hub_hits


def broad_integration_tests(tests: dict[str, set[str]]) -> set[str]:
    """Every test that constructs the app plus every smoke test."""
    constructed = tests_importing("fastprompter.main", tests)
    smoke = {rel for rel in tests if rel.startswith("tests_smoke/")}
    return constructed | smoke


#: One AST walk per (tree, content fingerprint) per process. The red controls
#: plan a dozen different change sets against the same tree; without this each
#: call re-parsed ~750 files. The fingerprint includes size and mtime_ns of
#: every Python file the scan reads, so an edit or an added file rebuilds it.
_SCAN_CACHE: dict[tuple[str, str], tuple[SourceGraph, dict[str, set[str]]]] = {}


def _tree_fingerprint(root: Path) -> str:
    digest = hashlib.sha256()
    for directory in ("src/fastprompter", *TEST_DIRS):
        base = root / directory
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            stat = path.stat()
            digest.update(path.relative_to(root).as_posix().encode("utf-8"))
            digest.update(b"\0")
            digest.update(str(stat.st_size).encode("ascii"))
            digest.update(b"\0")
            digest.update(str(stat.st_mtime_ns).encode("ascii"))
            digest.update(b"\n")
    return digest.hexdigest()


def scan_tree(root: Path) -> tuple[SourceGraph, dict[str, set[str]]]:
    key = (str(root.resolve()), _tree_fingerprint(root))
    cached = _SCAN_CACHE.get(key)
    if cached is None:
        cached = (scan_source(root), scan_tests(root))
        _SCAN_CACHE[key] = cached
    return cached


# ==========================================================================
# ownership
# ==========================================================================

def load_owners(root: Path, path: Path | None = None) -> dict:
    source = path or (root / "tools" / "test_impact_owners.json")
    data = json.loads(source.read_text(encoding="utf-8"))
    data.setdefault("hubs", [])
    data.setdefault("broad_impact", [])
    data.setdefault("full_impact", [])
    data.setdefault("regression_owners", {})
    data.setdefault("invariants", [])
    return data


def _drop_stale(owners: dict, root: Path) -> tuple[dict, list[str], list[str], dict[str, str]]:
    """Resolve required files, fail-closed when a requirement disappears.

    An obsolete path is not an obsolete safety requirement (T-1510 P1-E). A
    missing owned test or invariant is removed from the live selection ONLY
    when `replacements` declares an existing replacement that is itself owned
    for the same changed module. Every required file gets an explicit category:
    VALID, REPLACED_WITH_PROOF or STALE_UNRESOLVED.
    """
    notes: list[str] = []
    unresolved: list[str] = []
    status: dict[str, str] = {}
    replacements = owners.get("replacements") or {}
    if not isinstance(replacements, dict):
        replacements = {}
    live_owners: dict[str, list[str]] = {}
    for changed_path, owned in owners["regression_owners"].items():
        live_files: list[str] = []
        for rel in owned:
            if (root / rel).is_file():
                status[rel] = "VALID"
                live_files.append(rel)
                continue
            replacement = replacements.get(rel)
            if (isinstance(replacement, str)
                    and replacement in owned
                    and (root / replacement).is_file()):
                status[rel] = "REPLACED_WITH_PROOF"
                notes.append(
                    f"required regression {rel} for {changed_path} replaced by "
                    f"{replacement} (declared proof)")
                live_files.append(replacement)
            else:
                status[rel] = "STALE_UNRESOLVED"
                unresolved.append(
                    f"required regression {rel} for {changed_path} is missing "
                    "and no replacement is declared")
        if live_files:
            live_owners[changed_path] = sorted(set(live_files))
    invariants: list[str] = []
    for rel in owners["invariants"]:
        if (root / rel).is_file():
            status[rel] = "VALID"
            invariants.append(rel)
            continue
        replacement = replacements.get(rel)
        if isinstance(replacement, str) and (root / replacement).is_file():
            status[rel] = "REPLACED_WITH_PROOF"
            notes.append(f"required invariant {rel} replaced by {replacement} (declared proof)")
            invariants.append(replacement)
        else:
            status[rel] = "STALE_UNRESOLVED"
            unresolved.append(
                f"required invariant {rel} is missing and no replacement is declared")
    return {
        **owners,
        "regression_owners": live_owners,
        "invariants": invariants,
    }, notes, unresolved, status


# ==========================================================================
# timings and previous failures
# ==========================================================================

def _case_file(case: ET.Element) -> str:
    """The test module a JUnit case belongs to, class names removed."""
    rel = (case.get("file") or "").replace("\\", "/")
    if rel:
        return rel
    parts = (case.get("classname") or "").split(".")
    if not parts or not parts[0]:
        return ""
    for index, part in enumerate(parts):
        if part[:1].isupper():
            parts = parts[:index]
            break
    return "/".join(parts) + ".py" if parts else ""


def per_file_durations(xml_path: Path) -> dict[str, float]:
    durations: dict[str, float] = {}
    try:
        root = ET.parse(xml_path).getroot()
    except (OSError, ET.ParseError):
        return durations
    for case in root.iter("testcase"):
        rel = _case_file(case)
        if not rel:
            continue
        try:
            durations[rel] = durations.get(rel, 0.0) + float(case.get("time") or 0.0)
        except ValueError:
            continue
    return durations


def failing_files(xml_path: Path) -> set[str]:
    failed: set[str] = set()
    try:
        root = ET.parse(xml_path).getroot()
    except (OSError, ET.ParseError):
        return failed
    for case in root.iter("testcase"):
        if not any(child.tag in ("failure", "error") for child in case):
            continue
        rel = _case_file(case)
        if rel:
            failed.add(rel)
    return failed


# ==========================================================================
# plan
# ==========================================================================

@dataclass
class Plan:
    tier: int
    changed: list[str] = field(default_factory=list)
    direct: set[str] = field(default_factory=set)
    dependency: set[str] = field(default_factory=set)
    owned: set[str] = field(default_factory=set)
    changed_tests: set[str] = field(default_factory=set)
    support_consumers: set[str] = field(default_factory=set)
    previous_failures: set[str] = field(default_factory=set)
    invariants: set[str] = field(default_factory=set)
    broad: set[str] = field(default_factory=set)
    full: set[str] = field(default_factory=set)
    unresolved: list[str] = field(default_factory=list)
    escalation: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    estimated_seconds: float = 0.0
    unknown_duration: int = 0
    inventory_invalidated: bool = False
    baseline: str | None = None
    baseline_error: str | None = None
    baseline_state: str = verified_baseline.STATE_UNKNOWN
    baseline_scope: str | None = None
    baseline_recorded_utc: str | None = None
    baseline_reason: str | None = None
    change_set_complete: bool = False
    decision: str = DECISION_TESTS_REQUIRED
    docs_only: bool = False
    ownership: dict[str, str] = field(default_factory=dict)

    @property
    def selected(self) -> list[str]:
        if self.decision == DECISION_NO_TESTS:
            return []
        if self.tier >= 3:
            return sorted(self.full)
        union = (
            self.direct | self.dependency | self.owned | self.changed_tests
            | self.support_consumers | self.previous_failures | self.invariants
            | self.broad
        )
        return sorted(union)


def classify_path(path: str, owners: dict) -> str:
    """The planner's one path taxonomy (T-1510 P1-C).

    Order matters: a `tests/data/case.md` is a test asset, not documentation,
    and `tools/test_impact_owners.json` is verification policy, not a data
    file. Unknown executable code is never allowed to become a zero-test plan.
    """
    if path.startswith(".saipen/"):
        return "protocol"
    if path in owners.get("full_impact", []):
        return "policy"
    if path.startswith(TEST_DIRS):
        name = path.rsplit("/", 1)[-1]
        if path.endswith(".py") and name.startswith("test_"):
            return "test"
        if path.endswith(".py"):
            return "support"
        return "test_asset"
    if path.startswith("src/"):
        return "source" if path.endswith(".py") else "src_asset"
    if path.startswith("tools/"):
        return "tool"
    if path in owners.get("broad_impact", []):
        return "infra"
    if path.startswith(".github/"):
        return "ci"
    if path.startswith(DOC_PREFIXES) or path in NO_TEST_FILES:
        return "doc"
    if path.endswith(NO_TEST_SUFFIXES):
        return "doc"
    if path.endswith((".py", ".pyw", ".sh", ".bat", ".cmd", ".ps1")):
        return "unknown_exec"
    return "unknown"


def build_plan(
    root: Path = ROOT,
    changed: list[str] | None = None,
    failures_xml: Path | None = None,
    timings_xml: Path | None = None,
    owners_path: Path | None = None,
    base: str | None = None,
) -> Plan:
    owners, owner_notes, owner_unresolved, owner_status = _drop_stale(
        load_owners(root, owners_path), root)
    graph, tests = scan_tree(root)
    support = scan_support(root)

    baseline_error: str | None = None
    baseline = verified_baseline.resolve(root, base)
    change_set_complete = True
    if changed is None:
        entries, baseline, baseline_error, change_set_complete = resolve_change_scope(
            root, base)
    else:
        entries = [Changed("M", path.replace("\\", "/")) for path in changed]

    plan = Plan(
        tier=1, notes=list(owner_notes),
        baseline=base if base is not None else (
            baseline.revision if baseline.known else None),
        baseline_error=baseline_error,
        baseline_state=baseline.state,
        baseline_scope=(baseline.scope or {}).get("kind") if baseline.known else None,
        baseline_recorded_utc=baseline.recorded_utc,
        baseline_reason=baseline.reason,
        change_set_complete=change_set_complete,
        ownership=dict(owner_status))
    plan.changed = sorted({e.path for e in entries})
    plan.full = set(tests)
    hubs = {m for m in (module_name(p) for p in owners["hubs"]) if m}
    full_impact = set(owners["full_impact"])
    broad_impact = set(owners["broad_impact"])

    if baseline_error is not None:
        plan.escalation.append(
            f"FULL: verification baseline cannot be resolved ({baseline_error})")
    if changed is None and not change_set_complete:
        plan.notes.append(
            "change set is DIRTY-TREE ONLY (baseline "
            f"{baseline.state}: {baseline.reason or 'no verified record'}); "
            "committed changes since the last verified tree are not in scope, "
            "so this plan cannot prove a complete verification")
    for item in owner_unresolved:
        plan.escalation.append(f"FULL: {item}")

    kinds: dict[str, str] = {}
    support_changes: list[str] = []
    source_changes: list[str] = []
    src_assets: list[str] = []
    test_assets: list[str] = []
    tool_changes: list[str] = []
    unknown_exec: list[str] = []
    unknown_assets: list[str] = []
    doc_paths: list[str] = []
    protocol_files: list[str] = []
    deleted_paths = {entry.path for entry in entries if entry.deleted}

    for entry in entries:
        path = entry.path
        kind = classify_path(path, owners)
        kinds[path] = kind
        if path in full_impact:
            plan.inventory_invalidated = True
            plan.escalation.append(
                f"FULL: {path} changes pytest collection or dependencies")
        elif path in broad_impact:
            plan.escalation.append(
                f"BROAD: {path} is shared test/CI infrastructure")
        if kind == "protocol":
            protocol_files.append(path)
            continue
        if kind == "doc":
            doc_paths.append(path)
            continue
        if entry.deleted:
            plan.notes.append(f"deleted: {path} (stale mappings resolve below)")
        if kind == "test":
            if entry.deleted:
                plan.inventory_invalidated = True
                plan.notes.append(
                    f"{path} deleted: not submitted to pytest (the file is gone)")
            else:
                plan.changed_tests.add(path)
                plan.inventory_invalidated = True
                if entry.added:
                    plan.notes.append(f"new test file: {path} (always selected)")
        elif kind == "support":
            support_changes.append(path)
        elif kind == "source":
            source_changes.append(path)
        elif kind == "src_asset":
            src_assets.append(path)
        elif kind == "test_asset":
            test_assets.append(path)
        elif kind == "tool":
            tool_changes.append(path)
        elif kind in ("policy", "infra", "ci"):
            pass  # already escalated above
        elif kind == "unknown_exec":
            unknown_exec.append(path)
        else:
            unknown_assets.append(path)

    if support_changes:
        consumers = support_consumers(set(support_changes), support, tests)
        plan.support_consumers |= consumers
        plan.notes.append(
            f"{len(support_changes)} changed test-support module(s) resolve to "
            f"{len(consumers)} consumer test(s)")
        for path in support_changes:
            if not any(
                names_module(name, module)
                for rel in consumers
                for name in tests[rel]
                for module in support_module_names(path)
            ):
                plan.escalation.append(
                    f"FULL: test-support module {path} has no importing test; "
                    "its consumers cannot be established")

    if protocol_files:
        plan.notes.append(
            f"{len(protocol_files)} protocol-memory file(s) under .saipen/ do not affect the test plane")
    if src_assets:
        plan.escalation.append(
            f"BROAD: {len(src_assets)} non-module file(s) under src/ changed (assets); "
            f"sample: {', '.join(sorted(src_assets)[:3])}")
    if test_assets:
        plan.escalation.append(
            f"BROAD: {len(test_assets)} test asset(s) changed; "
            f"sample: {', '.join(sorted(test_assets)[:3])}")
    if unknown_assets:
        plan.escalation.append(
            f"FULL: {len(unknown_assets)} changed file(s) have no declared execution "
            f"class: {', '.join(sorted(unknown_assets)[:5])}")
    for path in unknown_exec:
        plan.escalation.append(
            f"FULL: unknown executable {path} is not source, test, support or a "
            "declared tool; selection cannot be narrowed safely")

    for rel in source_changes:
        module = module_name(rel)
        if module is None:
            if rel.startswith("src/"):
                # `src/` root modules are import roots too (`from helper import X`).
                module = rel[len("src/"):-3].replace("/", ".")
            if not module:
                plan.escalation.append(f"BROAD: {rel} does not resolve to a module")
                continue
        if rel in owners["hubs"]:
            plan.escalation.append(f"BROAD: {rel} is a declared hub")
        direct = tests_importing(module, tests)
        plan.direct |= direct
        dependents, hub_hits = dependent_closure({module}, graph, hubs)
        dependency_tests: set[str] = set()
        for dependent in sorted(dependents):
            dependency_tests |= tests_importing(dependent, tests)
        plan.dependency |= dependency_tests
        if module in graph.dynamic or any(d in graph.dynamic for d in dependents):
            if rel in owners["hubs"]:
                plan.notes.append(
                    f"{rel}: dynamic import in a declared hub, covered by the broad lane")
            else:
                plan.escalation.append(
                    f"FULL: {rel} participates in a dynamic import (importlib/__import__)")
        if hub_hits:
            plan.escalation.append(
                f"BROAD: {rel} dependent closure reaches hub(s): "
                + ", ".join(sorted(hub_hits)))
        if not direct and not dependency_tests:
            if rel in deleted_paths:
                plan.notes.append(f"{rel} deleted: no remaining test imports it")
            else:
                plan.escalation.append(
                    f"FULL: {rel} has no static test edge and no dependent test")
        for owned in owners["regression_owners"].get(rel, []):
            plan.owned.add(owned)

    for rel in plan.changed:
        if rel not in TOOL_TESTS:
            continue
        plan.inventory_invalidated = True
        plan.escalation.append(
            f"FULL: {rel} changes the selector or verification policy")
        explicit = TOOL_TESTS[rel]
        live = [test for test in explicit if (root / test).is_file()]
        plan.owned |= set(live)
        for test in explicit:
            if test not in live:
                plan.escalation.append(
                    f"FULL: {rel} owner test {test} is missing")

    for rel in tool_changes:
        if rel in TOOL_TESTS:
            continue
        plan.inventory_invalidated = True
        plan.escalation.append(
            f"FULL: {rel} changes verification tooling or release policy")
        build_tests = sorted(
            test for test in tests
            if any(token in test.lower() for token in BUILD_TEST_TOKENS))
        plan.owned |= set(build_tests)
        if not build_tests:
            plan.notes.append(
                f"{rel}: no test names build/release/artifact coverage")

    if failures_xml is not None:
        plan.previous_failures = failing_files(failures_xml)
        live = {rel for rel in plan.previous_failures if (root / rel).is_file()}
        stale = sorted(plan.previous_failures - live)
        plan.previous_failures = live
        if stale:
            plan.notes.append("previous failures dropped (file gone): " + ", ".join(stale))

    plan.invariants = set(owners["invariants"])

    if any(reason.startswith("FULL:") for reason in plan.escalation):
        plan.tier = 3
    elif any(reason.startswith("BROAD:") for reason in plan.escalation):
        plan.tier = 2
        plan.broad = broad_integration_tests(tests)
    else:
        plan.tier = 1
    plan.unresolved = [
        reason for reason in plan.escalation if reason.startswith("FULL:")
    ]
    if (changed is None and not change_set_complete
            and plan.decision == DECISION_TESTS_REQUIRED):
        plan.unresolved.append(
            "BASELINE_UNKNOWN: committed changes since the last verified tree "
            "are outside this selection; a lower-tier run is a diagnostic, not "
            "a complete verification")

    no_test_kinds = {"doc", "protocol"}
    plan.docs_only = bool(entries) and all(kind in no_test_kinds for kind in kinds.values())
    if not entries:
        if baseline.state == verified_baseline.STATE_VERIFIED and change_set_complete:
            plan.decision = DECISION_NO_TESTS
            plan.notes.append(
                "current tree matches the verified baseline "
                f"{(baseline.tree_digest or '')[:16]} recorded "
                f"{baseline.recorded_utc or 'unknown'}: nothing changed since "
                "that complete-plane verification")
        elif base is not None and baseline_error is None:
            plan.decision = DECISION_NO_TESTS
            plan.notes.append(
                f"no changes since the supplied verified baseline {base}")
        else:
            plan.decision = DECISION_UNVERIFIED
            plan.notes.append(
                "clean worktree alone is not verified source; pass "
                "--base <verified-revision> or write a verified-baseline record "
                "so committed changes stay in scope")
            if base is not None and baseline_error is None:
                plan.escalation.append("FULL: no verified baseline was supplied")
                plan.unresolved.append("FULL: no verified baseline was supplied")
            plan.tier = 3
    elif plan.docs_only:
        if change_set_complete:
            plan.decision = DECISION_NO_TESTS
            plan.notes.append(
                "documentation/protocol-only change against a known baseline: "
                "NO_TESTS_JUSTIFIED policy (this is not a test PASS)")
        else:
            reason = (
                "FULL: documentation/protocol-only dirty tree cannot be "
                f"justified while the baseline is {baseline.state} "
                f"({baseline.reason or 'no verified record'}): earlier "
                "unverified committed source could be hiding behind it")
            plan.decision = DECISION_UNVERIFIED
            plan.escalation.append(reason)
            plan.unresolved.append(reason)
            plan.tier = 3
    elif plan.tier < 3 and not plan.selected:
        plan.decision = DECISION_UNVERIFIED
        reason = (
            "FULL: selection cannot be justified for: "
            + ", ".join(sorted(set(plan.changed))[:8]))
        plan.escalation.append(reason)
        plan.unresolved.append(reason)
        plan.tier = 3
    else:
        plan.decision = DECISION_TESTS_REQUIRED

    if timings_xml is not None:
        durations = per_file_durations(timings_xml)
        for rel in plan.selected:
            if rel in durations:
                plan.estimated_seconds += durations[rel]
            else:
                plan.unknown_duration += 1

    return plan


# ==========================================================================
# rendering
# ==========================================================================

def render(plan: Plan) -> str:
    lines: list[str] = []
    lines.append(f"TIER: {plan.tier}")
    if plan.tier == 3:
        lines.append("PLANE: FULL (exhaustive; tier 3 is the release plane)")
    elif plan.tier == 2:
        lines.append("PLANE: BROAD INTEGRATION (app-constructing tests + smoke)")
    else:
        lines.append("PLANE: CHANGED-CODE")
    lines.append(f"DECISION: {plan.decision}")
    if plan.baseline_state == verified_baseline.STATE_VERIFIED:
        lines.append(
            f"BASELINE: VERIFIED {(plan.baseline or '')[:16]} recorded "
            f"{plan.baseline_recorded_utc or 'unknown'} "
            f"(scope {plan.baseline_scope or 'full'}; committed changes since "
            "that tree and edits on top of it are in scope)")
    elif plan.baseline_state == verified_baseline.STATE_EXPLICIT:
        if plan.baseline_error is not None:
            lines.append(
                f"BASELINE: {plan.baseline} UNRESOLVED ({plan.baseline_error}); "
                "committed changes since it are NOT proven in scope")
        else:
            lines.append(
                f"BASELINE: {plan.baseline} (explicit; committed changes since "
                "this revision are in scope)")
    else:
        lines.append(
            f"BASELINE: {plan.baseline_state}"
            + (f" ({plan.baseline_reason})" if plan.baseline_reason else "")
            + " -- change set is dirty-tree only; a lower-tier run is a "
              "DIAGNOSTIC, not complete verification")
    lines.append("")
    lines.append("CHANGED:")
    if plan.changed:
        shown = plan.changed[:40]
        lines.extend(f"    {path}" for path in shown)
        if len(plan.changed) > len(shown):
            lines.append(f"    ... {len(plan.changed) - len(shown)} more")
    else:
        lines.append("    (none)")
    for label, values in (
        ("DIRECT TESTS", plan.direct),
        ("DEPENDENCY TESTS", plan.dependency),
        ("OWNED REGRESSION TESTS", plan.owned),
        ("CHANGED/NEW TESTS", plan.changed_tests),
        ("TEST-SUPPORT CONSUMERS", plan.support_consumers),
        ("PREVIOUSLY FAILING", plan.previous_failures),
        ("CRITICAL INVARIANTS", plan.invariants),
        ("BROAD INTEGRATION", plan.broad),
    ):
        if not values:
            continue
        lines.append("")
        lines.append(label + ":")
        lines.extend(f"    {rel}" for rel in sorted(values))
    if plan.tier >= 3:
        lines.append("")
        lines.append(f"FULL PLANE: {len(plan.full)} test files (tests/ + tests_smoke/)")
    lines.append("")
    lines.append("SELECTED TEST FILES:")
    selected = plan.selected
    if plan.tier >= 3:
        lines.append(
            f"    (full plane: {len(selected)} files under tests/ and tests_smoke/)")
    elif selected:
        lines.extend(f"    {rel}" for rel in selected)
    else:
        lines.append(f"    (none: {plan.decision})")
    lines.append("")
    lines.append(f"SELECTED COUNT: {len(selected)}")
    if plan.escalation:
        lines.append("")
        lines.append("ESCALATION:")
        lines.extend(f"    {reason}" for reason in plan.escalation)
    lines.append("")
    lines.append("UNRESOLVED COVERAGE:")
    if plan.unresolved:
        lines.extend(f"    {reason}" for reason in plan.unresolved)
    else:
        lines.append("    none")
    if plan.notes:
        lines.append("")
        lines.append("NOTES:")
        lines.extend(f"    {note}" for note in plan.notes)
    lines.append("")
    if plan.estimated_seconds or plan.unknown_duration:
        lines.append(
            "ESTIMATED DURATION: "
            f"{plan.estimated_seconds:.1f}s measured"
            + (f" + {plan.unknown_duration} file(s) with no timing" if plan.unknown_duration else ""))
    else:
        lines.append("ESTIMATED DURATION: unknown (pass --timings <junit.xml>)")
    lines.append(
        "INVENTORY EVIDENCE: "
        + ("INVALIDATED (test inventory changed; re-record the ledger)"
           if plan.inventory_invalidated else "unchanged by this plan"))
    return "\n".join(lines)


def to_json(plan: Plan) -> dict:
    return {
        "tier": plan.tier,
        "decision": plan.decision,
        "baseline": plan.baseline,
        "baseline_error": plan.baseline_error,
        "baseline_state": plan.baseline_state,
        "baseline_scope": plan.baseline_scope,
        "baseline_recorded_utc": plan.baseline_recorded_utc,
        "baseline_reason": plan.baseline_reason,
        "change_set_complete": plan.change_set_complete,
        "docs_only": plan.docs_only,
        "ownership": plan.ownership,
        "changed": plan.changed,
        "direct": sorted(plan.direct),
        "dependency": sorted(plan.dependency),
        "owned": sorted(plan.owned),
        "changed_tests": sorted(plan.changed_tests),
        "support_consumers": sorted(plan.support_consumers),
        "previous_failures": sorted(plan.previous_failures),
        "invariants": sorted(plan.invariants),
        "broad": sorted(plan.broad),
        "selected": plan.selected,
        "selected_count": len(plan.selected),
        "escalation": plan.escalation,
        "unresolved_coverage": plan.unresolved,
        "notes": plan.notes,
        "estimated_seconds": round(plan.estimated_seconds, 1),
        "unknown_duration_files": plan.unknown_duration,
        "inventory_invalidated": plan.inventory_invalidated,
    }


# ==========================================================================
# CLI
# ==========================================================================

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--changed", nargs="*", default=None,
                        help="explicit changed paths (default: git status)")
    parser.add_argument("--base", default=None,
                        help="verified revision; committed changes since it stay in scope")
    parser.add_argument("--failures", type=Path, default=None,
                        help="JUnit XML from the previous run")
    parser.add_argument("--timings", type=Path, default=None,
                        help="JUnit XML used for per-file duration estimates")
    parser.add_argument("--owners", type=Path, default=None)
    parser.add_argument("--run", action="store_true",
                        help="execute the selected files with pytest")
    args, pytest_args = parser.parse_known_args(argv)
    if pytest_args and pytest_args[0] == "--":
        pytest_args = pytest_args[1:]
    elif pytest_args:
        parser.error(f"unexpected arguments: {pytest_args}")

    plan = build_plan(
        root=args.root.resolve(),
        changed=args.changed,
        failures_xml=args.failures,
        timings_xml=args.timings,
        owners_path=args.owners,
        base=args.base,
    )
    print(json.dumps(to_json(plan), indent=2) if args.json else render(plan))

    if plan.decision == DECISION_NO_TESTS:
        print(
            f"DECISION {DECISION_NO_TESTS}: this change needs no test plane; "
            "this is a decision, not a test PASS", file=sys.stderr)
        return 0
    if plan.decision == DECISION_UNVERIFIED and not args.run:
        print(
            f"DECISION {DECISION_UNVERIFIED}: selection cannot be justified; "
            "refusing to report a zero-test success", file=sys.stderr)
        return 2
    if not args.run:
        return 0
    selected = plan.selected
    if plan.tier >= 3 and plan.full:
        selected = ["tests/", "tests_smoke/"]
    if not selected:
        print(
            f"DECISION {DECISION_UNVERIFIED}: no test path was selected; "
            "refusing to run a bare pytest command (it would execute the whole plane)",
            file=sys.stderr)
        return 2
    command = [sys.executable, "-m", "pytest", *selected, "-q", "-p", "no:randomly", *pytest_args]
    print("RUN:", " ".join(command), file=sys.stderr)
    return subprocess.run(command, cwd=args.root.resolve()).returncode


if __name__ == "__main__":
    raise SystemExit(main())
