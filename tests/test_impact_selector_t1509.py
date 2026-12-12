"""T-1509 (SRC-184) — negative controls for the change-impact planner.

The planner is only worth trusting if it fails the way this module proves it
fails: a defect on a changed module must be selected and must surface, an
unknown must escalate, and the release tier must stay exhaustive. These are
the IMPACT/PERF controls from the handoff, executed against the real tool.

The temp-repo cases are end-to-end: a real `git status`, the real planner CLI
module, and (for IMPACT09) a real pytest run over the selected files.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "test_impact.py"
OWNERS = ROOT / "tools" / "test_impact_owners.json"


def _load_tool():
    name = "test_impact_under_test"
    spec = importlib.util.spec_from_file_location(name, TOOL)
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolve their own annotations through sys.modules[cls.__module__];
    # a module that is only exec'd from a spec is invisible there.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def impact():
    return _load_tool()


@pytest.fixture(scope="module")
def real_plan(impact):
    """One plan against the real tree, shared: scanning is the expensive part."""
    return impact.build_plan(ROOT, changed=["src/fastprompter/core/state.py"])


# ==========================================================================
# temp git repositories
# ==========================================================================

def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True)


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


MINIMAL_OWNERS = {
    "version": 1,
    "hubs": [],
    "broad_impact": [],
    "full_impact": [],
    "regression_owners": {},
    "invariants": [],
}


def _make_repo(root: Path, owners: dict | None = None) -> Path:
    _write(root, "src/fastprompter/__init__.py", "")
    _write(root, "src/fastprompter/pkg/__init__.py", "")
    _write(root, "src/fastprompter/pkg/a.py", "def value():\n    return 1\n")
    _write(root, "tests/test_a.py",
           "from fastprompter.pkg.a import value\n\n\ndef test_value():\n    assert value() == 1\n")
    _write(root, "tools/test_impact_owners.json",
           json.dumps(owners or MINIMAL_OWNERS, indent=2))
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t1509@example.invalid")
    _git(root, "config", "user.name", "T-1509")
    _git(root, "config", "core.autocrlf", "false")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root


# ==========================================================================
# IMPACT01..05 — the real tree
# ==========================================================================

def test_impact_01_persistence_module_selects_persistence_tests(impact, real_plan):
    """Editing core/state.py must pull the persistence oracles."""
    assert "tests/test_state.py" in real_plan.owned
    assert "tests/test_state.py" in real_plan.selected
    assert "tests/test_persistent_undo_durability_t1307.py" in real_plan.owned
    assert "tests/test_state.py" in real_plan.direct


def test_impact_02_shared_view_selects_ime_and_ownership_tests(impact):
    plan = impact.build_plan(ROOT, changed=["src/fastprompter/ui/silo_workspace.py"])
    assert plan.tier >= 2, "a hub change must escalate above the changed-code lane"
    assert "tests/test_shared_view_stale_edit_conflicts.py" in plan.selected
    assert "tests/test_workspace_ime_revision_conflicts.py" in plan.selected
    assert "tests/test_workspace_qt_lifetime.py" in plan.selected


def test_impact_03_main_py_escalates_to_broad_integration(impact):
    plan = impact.build_plan(ROOT, changed=["src/fastprompter/main.py"])
    assert plan.tier == 2
    assert plan.broad, "main.py must select the app-constructing/smoke lane"
    assert "tests_smoke/test_app_smoke.py" in plan.selected
    assert len(plan.selected) > len(plan.direct | plan.dependency)


def test_impact_04_theme_selects_scaling_and_settings_tests(impact):
    plan = impact.build_plan(ROOT, changed=["src/fastprompter/theme/themes.py"])
    assert "tests/test_theme_catalog.py" in plan.selected
    assert "tests_smoke/test_settings_compact.py" in plan.selected
    assert "tests_smoke/test_settings_layout.py" in plan.selected


def test_impact_05_conftest_change_selects_lifecycle_sensitive_tests(impact):
    plan = impact.build_plan(ROOT, changed=["conftest.py"])
    assert plan.tier == 3, "a root conftest is loaded by every test in the tree"
    assert "tests_smoke/test_app_smoke.py" in plan.selected
    assert "tests/test_modal_dialog_retirement_tnext.py" in plan.selected
    assert "tests/test_editor_timer_isolation.py" in plan.selected


# ==========================================================================
# IMPACT06..09 — temp repositories
# ==========================================================================

def test_impact_06_new_test_file_is_never_overlooked(impact, tmp_path):
    repo = _make_repo(tmp_path)
    _write(repo, "tests/test_brand_new.py",
           "from fastprompter.pkg.a import value\n\n\ndef test_new():\n    assert value() == 1\n")
    plan = impact.build_plan(repo)
    assert "tests/test_brand_new.py" in plan.changed_tests
    assert "tests/test_brand_new.py" in plan.selected
    assert plan.inventory_invalidated is True


def test_impact_07_deleted_module_drops_stale_mappings(impact, tmp_path):
    owners = {
        **MINIMAL_OWNERS,
        "regression_owners": {
            "src/fastprompter/pkg/gone.py": ["tests/test_gone.py", "tests/test_a.py"],
        },
    }
    repo = _make_repo(tmp_path, owners)
    _write(repo, "src/fastprompter/pkg/gone.py", "VALUE = 1\n")
    _write(repo, "tests/test_gone.py",
           "from fastprompter.pkg.gone import VALUE\n\n\ndef test_value():\n    assert VALUE == 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "gone module")
    _git(repo, "rm", "-q", "src/fastprompter/pkg/gone.py", "tests/test_gone.py")

    plan = impact.build_plan(repo)
    assert "tests/test_gone.py" not in plan.selected
    assert "tests/test_a.py" in plan.selected
    assert any("deleted" in note for note in plan.notes)


def test_impact_08_dynamic_import_escalates_to_full_plane(impact, tmp_path):
    repo = _make_repo(tmp_path)
    _write(repo, "src/fastprompter/pkg/dynamic.py",
           "import importlib\n\n\ndef load(name):\n    return importlib.import_module(name)\n")
    _write(repo, "tests/test_dynamic.py",
           "from fastprompter.pkg.dynamic import load\n\n\ndef test_load():\n    assert load('os')\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "dynamic module")
    _write(repo, "src/fastprompter/pkg/dynamic.py",
           "import importlib\n\n\ndef load(name):\n    return importlib.import_module(name)  # edited\n")

    plan = impact.build_plan(repo)
    assert plan.tier == 3
    assert any("dynamic" in reason for reason in plan.escalation)
    assert "tests/test_dynamic.py" in plan.selected


def test_impact_09_injected_defect_cannot_be_hidden(impact, tmp_path):
    """The whole point: break a module, and the plan must run its oracle."""
    repo = _make_repo(tmp_path)
    _write(repo, "src/fastprompter/pkg/mathx.py", "def double(x):\n    return x * 2\n")
    _write(repo, "tests/test_mathx.py",
           "from fastprompter.pkg.mathx import double\n\n\ndef test_double():\n    assert double(3) == 6\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "math")
    _write(repo, "src/fastprompter/pkg/mathx.py", "def double(x):\n    return x * 3\n")

    plan = impact.build_plan(repo)
    assert "tests/test_mathx.py" in plan.selected, "the defect's oracle was not selected"

    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo / "src")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", *plan.selected, "-q", "-p", "no:randomly"],
        cwd=repo, capture_output=True, text=True, env=env, timeout=120,
    )
    assert result.returncode != 0, (
        "the selected subset passed while the injected defect was live\n"
        + result.stdout + result.stderr)


# ==========================================================================
# IMPACT10 / PERF11-12 — the release tier is exhaustive
# ==========================================================================

def test_impact_10_release_tier_is_exhaustive(impact):
    plan = impact.build_plan(ROOT, changed=["pyproject.toml"])
    assert plan.tier == 3
    graph, tests = impact.scan_tree(ROOT)
    assert plan.selected == sorted(tests)


def test_perf11_12_planner_inventory_matches_the_working_test_plane(impact):
    on_disk = {
        path.relative_to(ROOT).as_posix()
        for directory in ("tests", "tests_smoke")
        for path in (ROOT / directory).rglob("test_*.py")
    }
    _graph, tests = impact.scan_tree(ROOT)
    assert set(tests) == on_disk


def test_planner_never_selects_support_modules(impact):
    _graph, tests = impact.scan_tree(ROOT)
    assert "tests/_qt_retire.py" not in tests
    assert "tests_smoke/_smoke_support.py" not in tests


# ==========================================================================
# PERF01 / PERF04 / PERF14
# ==========================================================================

def test_perf01_every_owned_regression_test_is_always_selected(impact):
    owners = json.loads(OWNERS.read_text(encoding="utf-8"))
    for module, owned in owners["regression_owners"].items():
        plan = impact.build_plan(ROOT, changed=[module])
        missing = [rel for rel in owned if rel not in plan.selected]
        assert not missing, f"{module}: owned regression tests not selected: {missing}"


def test_perf04_missing_static_edge_escalates_to_full_plane(impact, tmp_path):
    repo = _make_repo(tmp_path)
    _write(repo, "src/fastprompter/pkg/orphan.py", "def nobody_imports():\n    return 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "orphan")
    _write(repo, "src/fastprompter/pkg/orphan.py", "def nobody_imports():\n    return 2\n")
    plan = impact.build_plan(repo)
    assert plan.tier == 3
    assert any("no static test edge" in reason for reason in plan.escalation)


def test_perf14_planner_is_deterministic(impact):
    first = impact.to_json(impact.build_plan(ROOT, changed=["src/fastprompter/core/duration.py"]))
    second = impact.to_json(impact.build_plan(ROOT, changed=["src/fastprompter/core/duration.py"]))
    assert first == second


# ==========================================================================
# T-1510 P1-C — source/test/tool classification (SUPPORT01..08)
# ==========================================================================

def test_support01_changed_test_helper_selects_its_consumers(impact, tmp_path):
    repo = _make_repo(tmp_path)
    _write(repo, "tests/helper.py", "CASES = [1]\n")
    _write(repo, "tests/test_uses_helper.py",
           "from helper import CASES\n\n\ndef test_uses():\n    assert CASES\n")
    _write(repo, "tests/test_unrelated.py",
           "def test_unrelated():\n    assert True\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "helper")
    _write(repo, "tests/helper.py", "CASES = [1, 2]\n")

    plan = impact.build_plan(repo)
    assert plan.tier == 1
    assert "tests/test_uses_helper.py" in plan.support_consumers
    assert "tests/test_uses_helper.py" in plan.selected
    assert "tests/test_unrelated.py" not in plan.selected


def test_support02_changed_qt_helper_selects_relevant_qt_tests(impact):
    plan = impact.build_plan(ROOT, changed=["tests/_qt_retire.py"])
    assert plan.tier >= 2, "a declared shared test helper is broad infrastructure"
    assert plan.support_consumers
    assert all(rel.startswith(("tests/", "tests_smoke/")) for rel in plan.support_consumers)


def test_support03_changed_build_script_selects_build_validation(impact, tmp_path):
    repo = _make_repo(tmp_path)
    _write(repo, "tools/build.py", "def build():\n    return 1\n")
    _write(repo, "tests/test_build_validation.py",
           "def test_build():\n    assert True\n")
    _write(repo, "tests/test_normal.py", "def test_normal():\n    assert True\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "build tool")
    _write(repo, "tools/build.py", "def build():\n    return 2\n")

    plan = impact.build_plan(repo)
    assert plan.tier == 3
    assert "tests/test_build_validation.py" in plan.selected


def test_support04_changed_impact_metadata_invalidates_selection(impact):
    plan = impact.build_plan(ROOT, changed=["tools/test_impact_owners.json"])
    assert plan.tier == 3
    assert plan.inventory_invalidated is True
    assert "tests/test_impact_selector_t1509.py" in plan.owned
    assert "tests/test_impact_selector_t1509.py" in plan.selected


def test_support05_changed_test_tier_tool_selects_its_own_tests(impact):
    plan = impact.build_plan(ROOT, changed=["tools/test_tier.py"])
    assert plan.tier == 3
    assert "tests/test_test_cost_t1509.py" in plan.owned
    assert "tests/test_test_cost_t1509.py" in plan.selected


def test_support06_changed_ledger_generator_selects_ledger_controls(impact):
    plan = impact.build_plan(ROOT, changed=["tools/audit_mechanism_ledger.py"])
    assert plan.tier == 3
    assert "tests/test_t1439_mechanism_ledger_red_controls.py" in plan.owned
    assert "tests/test_index_module_completeness_t1453.py" in plan.owned


def test_support07_unknown_executable_module_escalates(impact, tmp_path):
    repo = _make_repo(tmp_path)
    _write(repo, "mystery.py", "MYSTERY = 1\n")
    plan = impact.build_plan(repo)
    assert plan.tier == 3
    assert any("unknown executable mystery.py" in reason for reason in plan.escalation)


def test_support08_documentation_only_is_an_explicit_decision(impact, tmp_path):
    repo = _make_repo(tmp_path)
    _write(repo, "docs/policy.md", "documentation only\n")
    plan = impact.build_plan(repo, changed=["docs/policy.md"])
    assert plan.decision == impact.DECISION_NO_TESTS
    assert plan.docs_only is True
    assert plan.change_set_complete is True
    assert plan.selected == []
    assert plan.tier == 1


# ==========================================================================
# T-1510 P1-D — verified baseline (committed changes stay in scope)
# ==========================================================================

def _head(repo: Path) -> str:
    return _git(repo, "rev-parse", "HEAD").stdout.strip()


def test_baseline_committed_changes_remain_in_scope(impact, tmp_path):
    repo = _make_repo(tmp_path)
    base = _head(repo)
    _write(repo, "src/fastprompter/pkg/new.py", "def f():\n    return 1\n")
    _write(repo, "tests/test_new.py",
           "from fastprompter.pkg.new import f\n\n\ndef test_f():\n    assert f() == 1\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "new module")

    clean = impact.build_plan(repo)
    assert clean.decision == impact.DECISION_UNVERIFIED, (
        "a clean worktree alone is not verified source")
    plan = impact.build_plan(repo, base=base)
    assert "src/fastprompter/pkg/new.py" in plan.changed
    assert "tests/test_new.py" in plan.changed
    assert "tests/test_new.py" in plan.selected


def test_baseline_rename_is_expanded_with_its_original(impact, tmp_path):
    repo = _make_repo(tmp_path)
    base = _head(repo)
    _git(repo, "mv", "tests/test_a.py", "tests/test_renamed.py")
    _git(repo, "commit", "-q", "-m", "rename")
    entries = impact.changed_entries(repo, base)
    renamed = [entry for entry in entries if entry.path == "tests/test_renamed.py"]
    assert renamed and renamed[0].original == "tests/test_a.py"
    plan = impact.build_plan(repo, base=base)
    assert "tests/test_renamed.py" in plan.changed_tests
    assert "tests/test_renamed.py" in plan.selected


def test_baseline_missing_revision_escalates_instead_of_guessing(impact, tmp_path):
    repo = _make_repo(tmp_path)
    plan = impact.build_plan(repo, base="no-such-revision")
    assert plan.baseline_error
    assert plan.tier == 3
    assert any("baseline" in reason.lower() for reason in plan.escalation)


def test_baseline_with_no_changes_is_no_tests(impact, tmp_path):
    repo = _make_repo(tmp_path)
    plan = impact.build_plan(repo, base=_head(repo))
    assert plan.decision == impact.DECISION_NO_TESTS
    assert plan.selected == []


# ==========================================================================
# T-1510 P1-E — stale ownership is fail-closed
# ==========================================================================

def test_deleted_invariant_triggers_escalation(impact, tmp_path):
    owners = {**MINIMAL_OWNERS, "invariants": ["tests/gone_invariant.py"]}
    repo = _make_repo(tmp_path, owners)
    plan = impact.build_plan(repo, changed=["src/fastprompter/pkg/a.py"])
    assert plan.tier == 3
    assert any("required invariant" in reason for reason in plan.unresolved)


def test_renamed_test_retains_ownership_with_declared_proof(impact, tmp_path):
    owners = {
        **MINIMAL_OWNERS,
        "regression_owners": {
            "src/fastprompter/pkg/a.py": ["tests/gone.py", "tests/test_a.py"],
        },
        "replacements": {"tests/gone.py": "tests/test_a.py"},
    }
    repo = _make_repo(tmp_path, owners)
    plan = impact.build_plan(repo, changed=["src/fastprompter/pkg/a.py"])
    assert "tests/test_a.py" in plan.owned
    assert plan.ownership["tests/gone.py"] == "REPLACED_WITH_PROOF"
    assert plan.ownership["tests/test_a.py"] == "VALID"
    assert not any("tests/gone.py" in reason for reason in plan.unresolved)
    assert any("replaced by" in note for note in plan.notes)
    assert plan.tier == 1


def test_deleted_regression_without_replacement_cannot_silently_pass(impact, tmp_path):
    owners = {
        **MINIMAL_OWNERS,
        "regression_owners": {
            "src/fastprompter/pkg/a.py": ["tests/gone.py", "tests/test_a.py"],
        },
    }
    repo = _make_repo(tmp_path, owners)
    plan = impact.build_plan(repo, changed=["src/fastprompter/pkg/a.py"])
    assert plan.tier == 3
    assert "tests/gone.py" not in plan.owned
    assert plan.ownership["tests/gone.py"] == "STALE_UNRESOLVED"
    assert any("tests/gone.py" in reason for reason in plan.unresolved)


def test_missing_owner_mapping_is_visible_in_the_plan(impact, tmp_path):
    owners = {
        **MINIMAL_OWNERS,
        "regression_owners": {"src/fastprompter/pkg/a.py": ["tests/gone.py"]},
    }
    repo = _make_repo(tmp_path, owners)
    plan = impact.build_plan(repo, changed=["src/fastprompter/pkg/a.py"])
    payload = impact.to_json(plan)
    assert payload["unresolved_coverage"]
    assert any("tests/gone.py" in reason for reason in payload["unresolved_coverage"])


# ==========================================================================
# T-1510 P1-F — no zero-test fake pass, no accidental full run
# ==========================================================================

def test_empty_plan_cli_is_unverified_not_success(impact, tmp_path, capsys):
    repo = _make_repo(tmp_path)
    code = impact.main(["--root", str(repo)])
    captured = capsys.readouterr()
    assert code == 2
    assert "UNVERIFIED_CHANGE" in (captured.out + captured.err)


def test_docs_only_cli_reports_a_decision_not_a_pass(impact, tmp_path, capsys):
    repo = _make_repo(tmp_path)
    _write(repo, "docs/policy.md", "documentation only\n")
    code = impact.main([
        "--root", str(repo), "--changed", "docs/policy.md", "--json"])
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert payload["decision"] == impact.DECISION_NO_TESTS
    assert payload["selected_count"] == 0


def test_docs_only_run_never_starts_pytest(impact, tmp_path, monkeypatch):
    repo = _make_repo(tmp_path)
    _write(repo, "docs/policy.md", "documentation only\n")

    def _boom(*args, **kwargs):  # pragma: no cover - must stay unused
        raise AssertionError("a documentation-only decision must not run pytest")

    monkeypatch.setattr(impact.subprocess, "run", _boom)
    assert impact.main([
        "--root", str(repo), "--changed", "docs/policy.md", "--run"]) == 0


def test_empty_selection_never_becomes_a_bare_pytest(impact, tmp_path, capsys):
    root = tmp_path / "bare"
    _write(root, "tools/test_impact_owners.json", json.dumps(MINIMAL_OWNERS))
    _write(root, "tools/build.py", "def build():\n    return 1\n")
    code = impact.main([
        "--root", str(root), "--changed", "tools/build.py", "--run"])
    captured = capsys.readouterr()
    assert code == 2
    assert "bare pytest" in captured.err


def test_tier1_empty_plan_never_emits_a_bare_command(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "test_tier_under_test_impact", ROOT / "tools" / "test_tier.py")
    tiers = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = tiers
    spec.loader.exec_module(tiers)
    plan = type("Plan", (), {"selected": []})()
    assert tiers.pytest_command(tmp_path, 1, plan) == []
