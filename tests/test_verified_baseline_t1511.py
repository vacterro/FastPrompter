"""T-1511 (SRC-186 P1-A) — the verified baseline: BASE01..BASE12.

The handoff's two independent reproductions, pinned as controls:

* a committed, unverified source change disappeared from the default plan as
  soon as ANOTHER file was dirty, because the planner only read `git status`;
* a committed source change hid behind a README edit, and the planner returned
  NO_TESTS_JUSTIFIED.

Every case here drives the REAL planner and the REAL run-record writer against
a temporary Git repository. A baseline is only ever produced by
`tools/test_perf.py:execute_run`, i.e. by actually running pytest and writing a
source-bound record, so the controls cannot be satisfied by a hand-written JSON
file.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"

MINIMAL_OWNERS = {
    "version": 1,
    "hubs": [],
    "broad_impact": [],
    "full_impact": [],
    "regression_owners": {},
    "invariants": [],
}


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def impact():
    return _load("impact_t1511", "test_impact.py")


@pytest.fixture(scope="module")
def perf():
    return _load("perf_t1511", "test_perf.py")


@pytest.fixture(scope="module")
def baseline_mod(impact):
    return impact.verified_baseline


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True)


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


def _head(repo: Path) -> str:
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def _repo(tmp_path: Path, owners: dict | None = None) -> Path:
    root = tmp_path / "repo"
    _write(root, "conftest.py",
           "import sys\nfrom pathlib import Path\n"
           "sys.path.insert(0, str(Path(__file__).parent / 'src'))\n")
    _write(root, "src/fastprompter/__init__.py", "")
    _write(root, "src/fastprompter/alpha.py", "def a():\n    return 1\n")
    _write(root, "src/fastprompter/beta.py", "def b():\n    return 1\n")
    _write(root, "src/fastprompter/core.py", "def c():\n    return 1\n")
    # Tracked but imported by nothing: deleting it before a verification must
    # still produce a VALID record (the dirty map carries an ABSENT marker).
    _write(root, "src/fastprompter/unused.py", "UNUSED = 1\n")
    _write(root, "tests/test_alpha.py",
           "from fastprompter.alpha import a\n\n\ndef test_a():\n    assert a() == 1\n")
    _write(root, "tests/test_beta.py",
           "from fastprompter.beta import b\n\n\ndef test_b():\n    assert b() == 1\n")
    _write(root, "tests/test_core.py",
           "from fastprompter.core import c\n\n\ndef test_c():\n    assert c() == 1\n")
    _write(root, "tools/test_impact_owners.json",
           json.dumps(owners or MINIMAL_OWNERS, indent=2))
    _write(root, "README.md", "base\n")
    # Real repository shape: bytecode and pytest state are ignored, so they
    # never enter a change set (the child run compiles into the tree).
    _write(root, ".gitignore", "__pycache__/\n.pytest_cache/\n")
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t1511@example.invalid")
    _git(root, "config", "user.name", "T-1511")
    _git(root, "config", "core.autocrlf", "false")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root


def _verify(
    perf, repo: Path, *,
    args: list[str] | None = None,
    scope: str = "full",
    tier: int = 3,
    baseline: bool = True,
    name: str = "run",
) -> dict:
    """One real pytest run through the provenance writer.

    Evidence lives under `.saipen/` exactly as in the real repository: protocol
    evidence is not source and must not appear in the planner's change set.
    """
    xml = repo / ".saipen" / "evidence" / f"{name}.xml"
    return perf.execute_run(
        repo,
        args if args is not None else ["tests/", "-q", "-p", "no:randomly"],
        xml, scope=scope, tier=tier, baseline=baseline)


def _established(perf, repo: Path) -> dict:
    record = _verify(perf, repo)
    assert record["baseline"]["written"] is True, record["baseline"]
    return record


# ==========================================================================
# BASE01 / BASE02 — the two reproductions from the handoff
# ==========================================================================

def test_base01_committed_unverified_source_plus_dirty_source_selects_both(
        impact, perf, tmp_path):
    repo = _repo(tmp_path)
    _established(perf, repo)
    _write(repo, "src/fastprompter/alpha.py", "def a():\n    return 2\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "alpha without verification")
    _write(repo, "src/fastprompter/beta.py", "def b():\n    return 2\n")

    plan = impact.build_plan(repo)
    assert plan.change_set_complete is True
    assert "src/fastprompter/alpha.py" in plan.changed
    assert "src/fastprompter/beta.py" in plan.changed
    assert "tests/test_alpha.py" in plan.selected
    assert "tests/test_beta.py" in plan.selected


def test_base02_committed_source_plus_readme_cannot_be_justified_no_tests(
        impact, perf, tmp_path):
    repo = _repo(tmp_path)
    _established(perf, repo)
    _write(repo, "src/fastprompter/core.py", "def c():\n    return 2\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "core without verification")
    _write(repo, "README.md", "documentation edit\n")

    plan = impact.build_plan(repo)
    assert plan.decision != impact.DECISION_NO_TESTS
    assert "src/fastprompter/core.py" in plan.changed
    assert "tests/test_core.py" in plan.selected


def test_base02b_docs_only_dirty_tree_without_any_baseline_is_unverified(
        impact, tmp_path):
    """Even a pure documentation edit cannot close while earlier unverified
    commits could be hiding behind it."""
    repo = _repo(tmp_path)
    _write(repo, "docs/policy.md", "documentation only\n")
    plan = impact.build_plan(repo)
    assert plan.baseline_state == impact.verified_baseline.STATE_UNKNOWN
    assert plan.change_set_complete is False
    assert plan.decision == impact.DECISION_UNVERIFIED
    assert plan.tier == 3


# ==========================================================================
# BASE03 / BASE04 / BASE12 — what may and may not be called verified
# ==========================================================================

def test_base03_clean_worktree_after_unverified_commit_is_not_verified(
        impact, perf, tmp_path):
    repo = _repo(tmp_path)
    _established(perf, repo)
    _write(repo, "src/fastprompter/alpha.py", "def a():\n    return 3\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "alpha")
    plan = impact.build_plan(repo)
    assert plan.decision != impact.DECISION_NO_TESTS
    assert "src/fastprompter/alpha.py" in plan.changed
    assert "tests/test_alpha.py" in plan.selected


def test_base04_a_valid_complete_record_establishes_the_baseline(
        impact, perf, baseline_mod, tmp_path):
    repo = _repo(tmp_path)
    record = _established(perf, repo)
    resolved = baseline_mod.resolve(repo)
    assert resolved.state == baseline_mod.STATE_VERIFIED
    assert resolved.revision == _head(repo)
    assert resolved.tree_digest == record["source_before"]["tree_digest"]
    assert resolved.scope["kind"] == "full"
    plan = impact.build_plan(repo)
    assert plan.baseline_state == baseline_mod.STATE_VERIFIED
    assert plan.decision == impact.DECISION_NO_TESTS
    assert plan.selected == []


def test_base12_newer_unverified_commit_is_not_mistaken_for_the_baseline(
        impact, perf, tmp_path):
    repo = _repo(tmp_path)
    baseline_head = _head(repo)
    _established(perf, repo)
    _write(repo, "src/fastprompter/beta.py", "def b():\n    return 5\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "newer than the verified tree")
    plan = impact.build_plan(repo)
    assert plan.baseline == baseline_head
    assert plan.baseline != _head(repo)
    assert "src/fastprompter/beta.py" in plan.changed


# ==========================================================================
# BASE05..BASE07 — a PASS alone is not a baseline
# ==========================================================================

def test_base05_a_failed_run_cannot_establish_a_baseline(
        impact, perf, baseline_mod, tmp_path):
    repo = _repo(tmp_path)
    _write(repo, "tests/test_red.py", "def test_red():\n    assert False\n")
    record = _verify(perf, repo)
    assert record["exit_code"] != 0
    assert record["baseline"]["written"] is False
    assert not (repo / baseline_mod.BASELINE_REL).exists()
    assert baseline_mod.resolve(repo).state == baseline_mod.STATE_UNKNOWN


def test_base06_an_incomplete_run_cannot_establish_a_complete_baseline(
        impact, perf, baseline_mod, tmp_path):
    repo = _repo(tmp_path)
    assert _verify(perf, repo, scope="focused")["baseline"]["written"] is False
    assert _verify(perf, repo, tier=1)["baseline"]["written"] is False
    assert _verify(
        perf, repo, args=["tests/", "-k", "test_a", "-q", "-p", "no:randomly"],
    )["baseline"]["written"] is False
    assert not (repo / baseline_mod.BASELINE_REL).exists()


def test_base07_source_changing_run_cannot_be_attributed_a_pass(
        impact, perf, baseline_mod, tmp_path):
    repo = _repo(tmp_path)
    _write(repo, "tests/test_mutates.py",
           "from pathlib import Path\n\n\n"
           "def test_mutates():\n"
           "    Path('src/fastprompter/alpha.py').write_text("
           "'def a():\\n    return 99\\n', encoding='utf-8')\n")
    record = _verify(perf, repo)
    assert record["source_stable"] is False
    assert record["baseline"]["written"] is False
    assert "changed during the run" in record["baseline"]["reason"]
    assert not (repo / baseline_mod.BASELINE_REL).exists()


# ==========================================================================
# BASE08 — a dirty verified tree is compared against, not ignored
# ==========================================================================

def test_base08_dirty_verified_tree_is_compared_against_subsequent_edits(
        impact, perf, tmp_path):
    repo = _repo(tmp_path)
    # Verify a tree that CARRIES an uncommitted edit: only the per-file digests
    # can describe what was verified. The edit is a comment, so the verified
    # run is still green.
    _write(repo, "src/fastprompter/alpha.py", "def a():\n    return 1  # dirty\n")
    record = _established(perf, repo)
    payload = json.loads((repo / impact.verified_baseline.BASELINE_REL).read_text(
        encoding="utf-8"))
    assert "src/fastprompter/alpha.py" in payload["dirty"]
    assert record["source_before"]["worktree_digest"]

    # A further edit on top is in scope.
    _write(repo, "src/fastprompter/alpha.py", "def a():\n    return 1  # dirty two\n")
    plan = impact.build_plan(repo)
    assert "src/fastprompter/alpha.py" in plan.changed
    assert "tests/test_alpha.py" in plan.selected

    # Reverting the dirty file to HEAD content is a CHANGE from the verified
    # bytes even though no tracked path is dirty.
    _git(repo, "checkout", "--", "src/fastprompter/alpha.py")
    status = _git(repo, "status", "--porcelain", "--untracked-files=no").stdout
    assert status.strip() == ""
    plan = impact.build_plan(repo)
    assert "src/fastprompter/alpha.py" in plan.changed
    assert "tests/test_alpha.py" in plan.selected


# ==========================================================================
# BASE09 — renames, deletions and additions stay detectable
# ==========================================================================

def test_base09_renames_deletions_and_additions_stay_detectable(
        impact, perf, tmp_path):
    repo = _repo(tmp_path)
    _established(perf, repo)
    _git(repo, "mv", "tests/test_alpha.py", "tests/test_alpha_renamed.py")
    _git(repo, "rm", "-q", "src/fastprompter/core.py")
    _write(repo, "src/fastprompter/gamma.py", "def g():\n    return 1\n")
    _write(repo, "tests/test_gamma.py",
           "from fastprompter.gamma import g\n\n\ndef test_g():\n    assert g() == 1\n")
    plan = impact.build_plan(repo)
    assert "tests/test_alpha_renamed.py" in plan.changed
    assert "src/fastprompter/core.py" in plan.changed
    assert "src/fastprompter/gamma.py" in plan.changed
    assert "tests/test_gamma.py" in plan.changed_tests
    assert "tests/test_gamma.py" in plan.selected


# ==========================================================================
# BASE10 / BASE11 — no false complete claim; explicit base still works
# ==========================================================================

def test_base10_tampered_provenance_cannot_support_a_complete_claim(
        impact, perf, baseline_mod, tmp_path):
    repo = _repo(tmp_path)
    _established(perf, repo)
    # Substituting the XML invalidates the record: hash no longer matches.
    xml = repo / ".saipen" / "evidence" / "run.xml"
    xml.write_bytes(xml.read_bytes() + b"\n")
    resolved = baseline_mod.resolve(repo)
    assert resolved.state == baseline_mod.STATE_INVALID
    assert "substituted" in (resolved.reason or "")
    _write(repo, "docs/policy.md", "documentation only\n")
    plan = impact.build_plan(repo)
    assert plan.change_set_complete is False
    assert plan.decision == impact.DECISION_UNVERIFIED


def test_base10b_missing_run_record_cannot_support_a_complete_claim(
        impact, perf, baseline_mod, tmp_path):
    repo = _repo(tmp_path)
    _established(perf, repo)
    (repo / ".saipen" / "evidence" / "run.xml.run.json").unlink()
    assert baseline_mod.resolve(repo).state == baseline_mod.STATE_INVALID


def test_base10c_malformed_record_is_invalid_not_a_planner_crash(
        impact, baseline_mod, tmp_path):
    repo = _repo(tmp_path)
    path = repo / baseline_mod.BASELINE_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "schema": 1,
        "kind": "verified-baseline",
        "scope": {"kind": "full", "verification_complete": True,
                  "executed_tier": {"not": "an int"}, "required_tier": 3,
                  "counts": {"tests": 1}},
        "source": {"head": "a" * 40, "tree_digest": "b" * 64},
        "exit_code": 0,
        "source_stable": True,
        "command": ["python", "-m", "pytest", "tests/"],
        "dirty": {},
        "untracked": {},
        "junit": {"path": "missing.xml", "sha256": "c" * 64},
        "run_record": {"path": "missing.json", "sha256": "d" * 64},
    }), encoding="utf-8")
    resolved = baseline_mod.resolve(repo)
    assert resolved.state == baseline_mod.STATE_INVALID
    plan = impact.build_plan(repo)
    assert plan.change_set_complete is False
    assert plan.baseline_state == baseline_mod.STATE_INVALID


def test_base10d_deleted_tracked_file_in_a_verified_dirty_map_is_valid(
        impact, perf, baseline_mod, tmp_path):
    repo = _repo(tmp_path)
    (repo / "src" / "fastprompter" / "unused.py").unlink()
    _established(perf, repo)
    payload = json.loads((repo / baseline_mod.BASELINE_REL).read_text(encoding="utf-8"))
    assert payload["dirty"]["src/fastprompter/unused.py"] == "MISSING"
    assert baseline_mod.resolve(repo).state == baseline_mod.STATE_VERIFIED
    assert impact.build_plan(repo).decision == impact.DECISION_NO_TESTS


def test_base11_explicit_base_continues_to_work(impact, perf, tmp_path):
    repo = _repo(tmp_path)
    base = _head(repo)
    _write(repo, "src/fastprompter/alpha.py", "def a():\n    return 4\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "alpha")
    _write(repo, "src/fastprompter/beta.py", "def b():\n    return 4\n")
    plan = impact.build_plan(repo, base=base)
    assert plan.baseline_state == impact.verified_baseline.STATE_EXPLICIT
    assert plan.change_set_complete is True
    assert "src/fastprompter/alpha.py" in plan.changed
    assert "src/fastprompter/beta.py" in plan.changed
    assert "tests/test_alpha.py" in plan.selected
    assert "tests/test_beta.py" in plan.selected
