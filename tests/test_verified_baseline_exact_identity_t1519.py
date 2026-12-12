"""T-1519 P1-A — exact parametrized test identity.

The handoff's reproduction: the old reconciliation stripped every `[...]`
suffix before comparing, so an inventory naming `test_variant[expected]` and a
JUnit XML naming `test_variant[wrong]` produced identical base counts and were
accepted as the same execution.

These controls are RED-first in the only sense that matters here: the first
group proves the old projection cannot see the substitution (the base counts
really are equal), and every later group proves the exact reconciliation
refuses it. The last group drives REAL pytest with nested brackets, Unicode,
custom ids, duplicate-looking ids and nested test classes, so the comparison
rule is proven against the installed pytest rather than assumed.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def baseline_mod():
    return _load("baseline_t1519_identity", "verified_baseline.py")


@pytest.fixture(scope="module")
def perf():
    return _load("perf_t1519_identity", "test_perf.py")


# --------------------------------------------------------------------------
# synthetic artifacts
# --------------------------------------------------------------------------

def _inventory(baseline_mod, root: Path, nodeids: list[str]) -> dict:
    files = sorted({nodeid.split("::", 1)[0] for nodeid in nodeids})
    return {
        "schema": baseline_mod.INVENTORY_SCHEMA,
        "kind": "complete-plane-execution-inventory",
        "identity_scheme": baseline_mod.JUNIT_IDENTITY_SCHEME,
        "root": str(root),
        "selected_node_count": len(nodeids),
        "selected_test_files": files,
        "selected_nodes": [
            {"nodeid": nodeid, "file": nodeid.split("::", 1)[0], "line": 1}
            for nodeid in nodeids
        ],
        "effective": {
            key: "" for key in baseline_mod.EFFECTIVE_SELECTION_KEYS
        },
    }


def _junit(path: Path, cases: list[tuple[str, str]]) -> Path:
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite", name="pytest")
    for classname, name in cases:
        ET.SubElement(suite, "testcase", classname=classname, name=name)
    path.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
    return path


def _pairs_for(baseline_mod, nodeids: list[str]) -> list[tuple[str, str]]:
    return [baseline_mod.identity_pairs(nodeid) for nodeid in nodeids]


def _plane(baseline_mod, tmp_path: Path, nodeids: list[str],
           cases: list[tuple[str, str]]):
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True, exist_ok=True)
    junit = _junit(tmp_path / "run.xml", cases)
    return root, _inventory(baseline_mod, root, nodeids), junit


# --------------------------------------------------------------------------
# the reproduction: base counts are blind
# --------------------------------------------------------------------------

def _base_projection(cases: list[tuple[str, str]]) -> dict[str, int]:
    """The OLD comparison: strip every `[...]` suffix and count base names."""
    import re

    counts: dict[str, int] = {}
    for classname, name in cases:
        base = re.sub(r"\[[^\[\]]*\]$", "", f"{classname}::{name}")
        counts[base] = counts.get(base, 0) + 1
    return counts


def test_base_function_multiplicity_is_blind_to_the_substitution(
        baseline_mod, tmp_path):
    expected_cases = [("tests.test_demo", "test_variant[expected]")]
    substituted_cases = [("tests.test_demo", "test_variant[wrong]")]
    expected_xml = _junit(tmp_path / "expected.xml", expected_cases)
    substituted_xml = _junit(tmp_path / "substituted.xml", substituted_cases)

    # The OLD projection: identical counts for two different executions.
    assert _base_projection(expected_cases) == _base_projection(substituted_cases)
    # The NEW projection: different exact case multisets.
    assert baseline_mod.junit_pairs(expected_xml) != \
        baseline_mod.junit_pairs(substituted_xml)


def test_parameter_case_substitution_is_rejected(baseline_mod, tmp_path):
    root, inventory, junit = _plane(
        baseline_mod, tmp_path,
        ["tests/test_demo.py::test_variant[expected]"],
        [("tests.test_demo", "test_variant[wrong]")])
    problem = baseline_mod.inventory_problem(root, inventory, junit)
    assert problem is not None
    assert "different tests" in problem


def test_matching_exact_identity_is_accepted(baseline_mod, tmp_path):
    root, inventory, junit = _plane(
        baseline_mod, tmp_path,
        ["tests/test_demo.py::test_variant[expected]"],
        [("tests.test_demo", "test_variant[expected]")])
    assert baseline_mod.inventory_problem(root, inventory, junit) is None


# --------------------------------------------------------------------------
# parametrization shapes that must not confuse the comparison
# --------------------------------------------------------------------------

@pytest.mark.parametrize("left,right", [
    ("tests/test_x.py::test_nested[x[y]z]", "tests/test_x.py::test_nested[nested[a[b]c]]"),
    ("tests/test_x.py::test_nested[x[y]z]", "tests/test_x.py::test_nested[x[y]y]"),
    ("tests/test_x.py::test_unicode[h\\xe9llo]", "tests/test_x.py::test_unicode[h\\xe9llp]"),
    ("tests/test_x.py::test_unicode[\\u65e5\\u672c\\u8a9e]",
     "tests/test_x.py::test_unicode[\\u65e5\\u672c\\u8a9f]"),
    ("tests/test_x.py::test_colons[a::b]", "tests/test_x.py::test_colons[a::c]"),
    ("tests/test_x.py::test_dup[dup0]", "tests/test_x.py::test_dup[dup1]"),
    ("tests/test_x.py::TestOuter::test_method[p=q[0]]",
     "tests/test_x.py::TestOuter::test_method[p=q[1]]"),
    ("tests/test_x.py::TestOuter::TestInner::test_deep",
     "tests/test_x.py::TestOuter::TestInner::test_shallow"),
])
def test_exact_identity_rejects_substitution(baseline_mod, tmp_path, left, right):
    root, inventory, junit = _plane(
        baseline_mod, tmp_path, [left], _pairs_for(baseline_mod, [right]))
    problem = baseline_mod.inventory_problem(root, inventory, junit)
    assert problem is not None, (left, right)
    assert "different tests" in problem


@pytest.mark.parametrize("nodeid", [
    "tests/test_x.py::test_nested[x[y]z]",
    "tests/test_x.py::test_colons[a::b]",
    "tests/test_x.py::test_dup[dup0]",
    "tests/test_x.py::TestOuter::test_method[p=q[0]]",
    "tests/test_x.py::TestOuter::TestInner::test_deep",
    "tests/test_x.py::test_plain",
])
def test_exact_identity_accepts_the_same_case(baseline_mod, tmp_path, nodeid):
    root, inventory, junit = _plane(baseline_mod, tmp_path, [nodeid], _pairs_for(baseline_mod, [nodeid]))
    assert baseline_mod.inventory_problem(root, inventory, junit) is None


def test_multiple_classes_and_parameters_compare_as_one_multiset(
        baseline_mod, tmp_path):
    nodeids = [
        "tests/test_x.py::TestA::test_one[1]",
        "tests/test_x.py::TestA::test_one[2]",
        "tests/test_x.py::TestB::test_one[2]",
        "tests/test_x.py::test_free[1]",
    ]
    root, inventory, junit = _plane(baseline_mod, tmp_path, nodeids, _pairs_for(baseline_mod, nodeids))
    assert baseline_mod.inventory_problem(root, inventory, junit) is None

    # Moving a case BETWEEN classes changes which test ran, even though every
    # parameter value and every test name is still present.
    moved = [
        ("tests.test_x", "TestA.test_one[1]"),
        ("tests.test_x", "TestA.test_one[2]"),
        ("tests.test_x", "TestB.test_one[1]"),
        ("tests.test_x", "test_free[1]"),
    ]
    junit = _junit(tmp_path / "moved.xml", moved)
    problem = baseline_mod.inventory_problem(root, inventory, junit)
    assert problem is not None
    assert "different tests" in problem


# --------------------------------------------------------------------------
# missing / duplicated / unexpected executions
# --------------------------------------------------------------------------

def test_missing_execution_is_rejected(baseline_mod, tmp_path):
    nodeids = ["tests/test_x.py::test_a[1]", "tests/test_x.py::test_a[2]"]
    root, inventory, junit = _plane(baseline_mod, tmp_path, nodeids, _pairs_for(baseline_mod, nodeids[:1]))
    problem = baseline_mod.inventory_problem(root, inventory, junit)
    assert problem is not None
    assert "unexecuted" in problem


def test_unexpected_execution_is_rejected(baseline_mod, tmp_path):
    nodeids = ["tests/test_x.py::test_a[1]"]
    extra = _pairs_for(baseline_mod, nodeids) + [("tests.test_x", "test_a[2]")]
    root, inventory, junit = _plane(baseline_mod, tmp_path, nodeids, extra)
    problem = baseline_mod.inventory_problem(root, inventory, junit)
    assert problem is not None
    assert "unexplained" in problem


def test_duplicated_execution_is_rejected(baseline_mod, tmp_path):
    nodeids = ["tests/test_x.py::test_a[1]", "tests/test_x.py::test_a[2]"]
    cases = _pairs_for(baseline_mod, nodeids)
    cases[1] = cases[0]
    root, inventory, junit = _plane(baseline_mod, tmp_path, nodeids, cases)
    problem = baseline_mod.inventory_problem(root, inventory, junit)
    assert problem is not None
    assert "case counts" in problem or "different tests" in problem


def test_duplicate_node_ids_in_the_inventory_are_rejected(baseline_mod, tmp_path):
    nodeids = ["tests/test_x.py::test_a[1]", "tests/test_x.py::test_a[1]"]
    root, inventory, junit = _plane(baseline_mod, tmp_path, nodeids, _pairs_for(baseline_mod, nodeids[:1]))
    problem = baseline_mod.inventory_problem(root, inventory, junit)
    assert problem is not None
    assert "duplicate" in problem


# --------------------------------------------------------------------------
# executed-node log: collection can never be execution
# --------------------------------------------------------------------------

def _write_executed(baseline_mod, inventory_path: Path, nodeids: list[str],
                    outcome_extra: dict | None = None) -> dict:
    executed = {
        "schema": baseline_mod.EXECUTED_SCHEMA,
        "kind": "complete-plane-executed-nodes",
        "identity_scheme": baseline_mod.JUNIT_IDENTITY_SCHEME,
        "executed_node_count": len(nodeids),
        "executed_nodes": [{"nodeid": nodeid, "file": nodeid.split("::", 1)[0]}
                           for nodeid in nodeids],
    }
    encoded = (json.dumps(executed, indent=2, sort_keys=True) + "\n").encode("utf-8")
    path = inventory_path.with_name(inventory_path.name + ".executed.json")
    path.write_bytes(encoded)
    path.with_name(path.name + ".sha256").write_text(
        baseline_mod._digest(encoded) + "\n", encoding="ascii")
    outcome = {
        "schema": baseline_mod.OUTCOME_SCHEMA,
        "kind": "complete-plane-execution-outcome",
        "exit_code": 0,
        "session_testsfailed": 0,
        "session_shouldfail": "",
        "inventory_sha256": baseline_mod._digest(inventory_path.read_bytes()),
        "executed_sha256": baseline_mod._digest(encoded),
        "executed_node_count": len(nodeids),
    }
    outcome.update(outcome_extra or {})
    return outcome


def test_collection_only_inventory_cannot_prove_execution(baseline_mod, tmp_path):
    nodeids = ["tests/test_x.py::test_a[1]", "tests/test_x.py::test_a[2]"]
    root, inventory, junit = _plane(baseline_mod, tmp_path, nodeids, _pairs_for(baseline_mod, nodeids))
    inventory_path = tmp_path / "run.xml.inventory.json"
    inventory_path.write_text(json.dumps(inventory), encoding="utf-8")
    # The XML and the inventory agree, but nothing executed.
    outcome = _write_executed(baseline_mod, inventory_path, [])
    problem = baseline_mod.inventory_problem(
        root, inventory, junit, inventory_path=inventory_path, outcome=outcome)
    assert problem is not None
    assert "executed-node log" in problem


def test_executed_log_substitution_is_rejected(baseline_mod, tmp_path):
    nodeids = ["tests/test_x.py::test_a[1]"]
    root, inventory, junit = _plane(baseline_mod, tmp_path, nodeids, _pairs_for(baseline_mod, nodeids))
    inventory_path = tmp_path / "run.xml.inventory.json"
    inventory_path.write_text(json.dumps(inventory), encoding="utf-8")
    outcome = _write_executed(
        baseline_mod, inventory_path, ["tests/test_x.py::test_a[2]"])
    problem = baseline_mod.inventory_problem(
        root, inventory, junit, inventory_path=inventory_path, outcome=outcome)
    assert problem is not None
    assert "different tests" in problem


def test_executed_log_must_be_authenticated_by_the_outcome(
        baseline_mod, tmp_path):
    nodeids = ["tests/test_x.py::test_a[1]"]
    root, inventory, junit = _plane(baseline_mod, tmp_path, nodeids, _pairs_for(baseline_mod, nodeids))
    inventory_path = tmp_path / "run.xml.inventory.json"
    inventory_path.write_text(json.dumps(inventory), encoding="utf-8")
    outcome = _write_executed(baseline_mod, inventory_path, nodeids)
    outcome["executed_sha256"] = "0" * 64
    problem = baseline_mod.inventory_problem(
        root, inventory, junit, inventory_path=inventory_path, outcome=outcome)
    assert problem is not None
    assert "authenticate" in problem


# --------------------------------------------------------------------------
# real pytest: the comparison rule is the installed renderer's rule
# --------------------------------------------------------------------------

TRICKY = '''\
import pytest


@pytest.mark.parametrize("v", [1, 2])
def test_plain(v):
    assert v


@pytest.mark.parametrize("v", [1, 2], ids=["x[y]z", "nested[a[b]c]"])
def test_nested(v):
    assert v


@pytest.mark.parametrize("v", [1, 2], ids=["h\\u00e9llo", "\\u65e5\\u672c\\u8a9e"])
def test_unicode(v):
    assert v


@pytest.mark.parametrize("v", [1, 2], ids=["a::b", "c d"])
def test_colons(v):
    assert v


@pytest.mark.parametrize("v", [1, 2], ids=["dup", "dup"])
def test_dup(v):
    assert v


class TestOuter:
    @pytest.mark.parametrize("v", [1], ids=["p=q[0]"])
    def test_method(self, v):
        assert v

    class TestInner:
        def test_deep(self):
            pass
'''


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=root, capture_output=True,
                          text=True, check=True)


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    _write(root, ".gitignore", "__pycache__/\n.pytest_cache/\n")
    _write(root, "tests_smoke/test_b.py", "def test_smoke():\n    assert True\n")
    _write(root, "tests/test_params.py", TRICKY)
    # A module-level skip produces NO selected node and exactly one synthetic
    # JUnit case; the published baseline must account for it by name.
    _write(root, "tests/test_module_skip.py",
           "import pytest\n\npytest.skip('numpy only', allow_module_level=True)\n")
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t1519@example.invalid")
    _git(root, "config", "user.name", "T-1519")
    _git(root, "config", "core.autocrlf", "false")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root


def test_real_pytest_renders_the_same_pairs_the_inventory_names(
        baseline_mod, perf, tmp_path):
    root = _repo(tmp_path)
    xml = root / ".saipen" / "evidence" / "run.xml"
    record = perf.execute_run(
        root, ["tests/", "tests_smoke/", "-q", "-p", "no:randomly"],
        xml, scope="full", tier=3, baseline=True, timeout=120)
    assert record["baseline"]["written"] is True, record["baseline"]
    inventory = json.loads(
        xml.with_name(xml.name + ".inventory.json").read_text(encoding="utf-8"))
    nodeids = [row["nodeid"] for row in inventory["selected_nodes"]]
    assert "tests/test_params.py::test_nested[x[y]z]" in nodeids
    assert "tests/test_params.py::test_colons[a::b]" in nodeids
    assert "tests/test_params.py::test_dup[dup0]" in nodeids
    assert "tests/test_params.py::TestOuter::test_method[p=q[0]]" in nodeids
    assert "tests/test_params.py::TestOuter::TestInner::test_deep" in nodeids
    payload = json.loads((root / baseline_mod.BASELINE_REL).read_text(
        encoding="utf-8"))
    assert payload["scope"]["skipped_modules"] == [
        {"file": "tests/test_module_skip.py", "reason": "collection skipped"}]
    assert payload["scope"]["counts"]["tests"] == len(nodeids) + 1
    assert baseline_mod.resolve(root).state == baseline_mod.STATE_VERIFIED


# --------------------------------------------------------------------------
# module-level collection skips: part of the plane, never a masking hole
# --------------------------------------------------------------------------

def _collection_skip_junit(path: Path, module: str, *, tag: str = "skipped",
                           message: str = "collection skipped") -> Path:
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite", name="pytest")
    case = ET.SubElement(suite, "testcase", classname="",
                         name=module.replace("/", ".")[:-3])
    child = ET.SubElement(case, tag, message=message)
    if tag != "skipped":
        child.text = "collecting module failed"
    path.parent.mkdir(parents=True, exist_ok=True)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
    return path


def test_module_level_collection_skip_is_accounted(baseline_mod, tmp_path):
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_skipme.py").write_text(
        "import pytest\npytest.skip('numpy only', allow_module_level=True)\n",
        encoding="utf-8")
    (root / "tests" / "test_real.py").write_text("def test_a():\n    pass\n",
                                                 encoding="utf-8")
    inventory = _inventory(baseline_mod, root, ["tests/test_real.py::test_a"])
    junit = _junit(tmp_path / "run.xml", [("tests.test_real", "test_a")])
    # append the synthetic collection-skip case to the same XML
    tree = ET.parse(junit)
    suite = next(tree.getroot().iter("testsuite"))
    case = ET.SubElement(suite, "testcase", classname="",
                         name="tests.test_skipme")
    ET.SubElement(case, "skipped", message="collection skipped")
    tree.write(junit, encoding="utf-8", xml_declaration=True)

    assert baseline_mod.inventory_problem(
        root, inventory, junit, {"tests": 2}) is None
    skips, problem = baseline_mod.junit_collection_skips(root, junit)
    assert problem is None
    assert skips == [{"file": "tests/test_skipme.py",
                      "reason": "collection skipped"}]


def test_collection_skip_cannot_mask_selected_nodes(baseline_mod, tmp_path):
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_skipme.py").write_text("def test_a():\n    pass\n",
                                                   encoding="utf-8")
    inventory = _inventory(baseline_mod, root, ["tests/test_skipme.py::test_a"])
    junit = _collection_skip_junit(tmp_path / "run.xml", "tests/test_skipme.py")
    problem = baseline_mod.inventory_problem(root, inventory, junit)
    assert problem is not None
    assert "collection skip" in problem


def test_classless_collection_error_is_refused(baseline_mod, tmp_path):
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_broken.py").write_text("import missing\n",
                                                   encoding="utf-8")
    inventory = _inventory(baseline_mod, root, ["tests/test_other.py::test_a"])
    junit = _collection_skip_junit(tmp_path / "run.xml", "tests/test_broken.py",
                                   tag="error")
    problem = baseline_mod.inventory_problem(root, inventory, junit)
    assert problem is not None
    assert "collection failure" in problem


def test_collection_skip_outside_the_roots_is_refused(baseline_mod, tmp_path):
    root = tmp_path / "repo"
    (root / "tests").mkdir(parents=True)
    (root / "tests" / "test_real.py").write_text("def test_a():\n    pass\n",
                                                 encoding="utf-8")
    inventory = _inventory(baseline_mod, root, ["tests/test_real.py::test_a"])
    junit = _collection_skip_junit(tmp_path / "run.xml", "other/test_far.py")
    problem = baseline_mod.inventory_problem(root, inventory, junit)
    assert problem is not None
    assert "declared test root" in problem
