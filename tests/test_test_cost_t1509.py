"""T-1509 (SRC-184) — controls for the cost-optimization tooling itself.

Three authorities are under test here:

* the ledger's collection cache: a cached answer must be keyed by everything
  that can change collection (contents, conftest, config, versions, plugins,
  environment), a failed or partial collection must never be cached, and a
  doctored entry must be rejected on read (PERF02/03, fail-closed);
* the performance report: wall time is the runner's own elapsed time, never a
  sum of testcase times, and a source fingerprint is reproducible and changes
  with the source (PERF13/15);
* the tier policy: tiers 1/2 exclude stress-marked cases, tier 3 keeps the
  complete plane, and no tier silently parallelizes Qt tests (PERF06/12).
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def ledger():
    return _load("ledger_under_test_t1509", "audit_mechanism_ledger.py")


@pytest.fixture(scope="module")
def perf():
    return _load("perf_under_test_t1509", "test_perf.py")


@pytest.fixture(scope="module")
def tiers():
    return _load("tiers_under_test_t1509", "test_tier.py")


def _temp_tree(tmp_path: Path) -> Path:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text(
        "def test_a():\n    assert True\n", encoding="utf-8")
    return tmp_path


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True)


def _temp_repo(tmp_path: Path) -> Path:
    (tmp_path / "tests").mkdir(parents=True, exist_ok=True)
    (tmp_path / "tests" / "test_a.py").write_text(
        "def test_a():\n    assert True\n", encoding="utf-8")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t1509@example.invalid")
    _git(tmp_path, "config", "user.name", "T-1509")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    return tmp_path


# ==========================================================================
# collection cache validity
# ==========================================================================

def test_perf02_test_content_changes_invalidate_the_collection_key(ledger, tmp_path):
    root = _temp_tree(tmp_path)
    files = ["tests/test_a.py"]
    before = ledger.collection_fingerprint(files, root)
    (root / "tests" / "test_a.py").write_text(
        "def test_a():\n    assert True\n\n\ndef test_b():\n    assert True\n",
        encoding="utf-8")
    after = ledger.collection_fingerprint(files, root)
    assert after != before


def test_perf02_adding_a_test_file_invalidates_the_collection_key(ledger, tmp_path):
    root = _temp_tree(tmp_path)
    before = ledger.collection_fingerprint(["tests/test_a.py"], root)
    (root / "tests" / "test_new.py").write_text(
        "def test_new():\n    assert True\n", encoding="utf-8")
    after = ledger.collection_fingerprint(
        ["tests/test_a.py", "tests/test_new.py"], root)
    assert after != before


def test_perf03_conftest_changes_invalidate_the_collection_key(ledger, tmp_path):
    root = _temp_tree(tmp_path)
    conftest = root / "tests" / "conftest.py"
    conftest.write_text("", encoding="utf-8")
    before = ledger.collection_fingerprint(["tests/test_a.py"], root)
    conftest.write_text("COLLECT = 1\n", encoding="utf-8")
    after = ledger.collection_fingerprint(["tests/test_a.py"], root)
    assert after != before


def test_collection_key_includes_environment(ledger, tmp_path, monkeypatch):
    root = _temp_tree(tmp_path)
    before = ledger.collection_fingerprint(["tests/test_a.py"], root)
    monkeypatch.setenv("PYTEST_ADDOPTS", "-x")
    assert ledger.collection_fingerprint(["tests/test_a.py"], root) != before


def test_a_doctored_cache_entry_is_rejected(ledger, tmp_path):
    cache = tmp_path / "bad.json"
    cache.write_text(json.dumps(
        {"collected_total": 99, "files": {"tests/test_a.py": 1}}), encoding="utf-8")
    assert ledger._read_cached_collection(cache) is None
    cache.write_text(json.dumps(
        {"collected_total": 2, "files": {"tests/test_a.py": 2}}), encoding="utf-8")
    assert ledger._read_cached_collection(cache) == {"tests/test_a.py": 2}


def test_a_failed_collection_is_never_cached(ledger):
    missing = "tests/does_not_exist_t1509.py"
    fingerprint = ledger.collection_fingerprint([missing], ROOT)
    with pytest.raises(ledger.CollectionError):
        ledger.collected_counts([missing], ROOT)
    assert fingerprint not in ledger._COLLECTED_COUNTS_CACHE
    inventory, _tree, _conftest = ledger._load_inventory(
        ROOT, ledger.collection_context(ROOT))
    assert missing not in inventory


def test_per_file_inventory_matches_one_full_collection(ledger, tmp_path):
    """A split collection is only legal if it answers what one pass answers."""
    root = _temp_tree(tmp_path)
    second = root / "tests" / "test_b.py"
    second.write_text(
        "import pytest\n\n\n@pytest.mark.parametrize('x', [1, 2, 3])\n"
        "def test_b(x):\n    assert x\n", encoding="utf-8")
    files = ["tests/test_a.py", "tests/test_b.py"]
    combined = ledger.collected_counts(files, root)
    assert combined == {"tests/test_a.py": 1, "tests/test_b.py": 3}

    ledger._COLLECTED_COUNTS_CACHE.clear()
    (root / ledger._CACHE_DIR / "inventory.json").unlink()
    split = {}
    for rel in files:
        split.update(ledger.collected_counts([rel], root))
    assert split == combined


def test_the_disk_cache_answers_without_a_second_subprocess(ledger, tmp_path, monkeypatch):
    root = _temp_tree(tmp_path)
    files = ["tests/test_a.py"]
    first = ledger.collected_counts(files, root)
    assert first == {"tests/test_a.py": 1}

    ledger._COLLECTED_COUNTS_CACHE.clear()

    class _NoSubprocess:
        def run(self, *args, **kwargs):  # pragma: no cover - must stay unused
            raise AssertionError("the disk cache should have answered")

    monkeypatch.setattr(ledger, "subprocess", _NoSubprocess())
    assert ledger.collected_counts(files, root) == first


# ==========================================================================
# performance report
# ==========================================================================

def _write_xml(path: Path, cases: list[dict], total: str = "100.0") -> Path:
    body = []
    for case in cases:
        failure = "<failure message=\"boom\"/>" if case.get("failed") else ""
        body.append(
            f'<testcase classname="{case["classname"]}" name="{case["name"]}" '
            f'file="{case["file"]}" time="{case["time"]}">{failure}</testcase>')
    path.write_text(
        f'<testsuites><testsuite name="pytest" tests="{len(cases)}" '
        f'time="{total}">{"".join(body)}</testsuite></testsuites>',
        encoding="utf-8")
    return path


def test_perf13_wall_time_is_runner_time_not_a_sum(perf, tmp_path):
    xml = _write_xml(tmp_path / "run.xml", [
        {"classname": "tests.test_a", "name": "test_one", "file": "tests/test_a.py", "time": "1.0"},
        {"classname": "tests.test_b", "name": "test_two", "file": "tests/test_b.py", "time": "2.0"},
    ], total="100.0")
    run = perf.parse_run(xml)
    assert run["wall_seconds"] == 100.0
    assert run["case_seconds_sum"] == 3.0


def test_two_runs_report_flaky_failures(perf, tmp_path):
    first = _write_xml(tmp_path / "a.xml", [
        {"classname": "tests.test_a", "name": "test_one", "file": "tests/test_a.py",
         "time": "1.0", "failed": True},
        {"classname": "tests.test_a", "name": "test_two", "file": "tests/test_a.py",
         "time": "1.0"},
    ])
    second = _write_xml(tmp_path / "b.xml", [
        {"classname": "tests.test_a", "name": "test_one", "file": "tests/test_a.py",
         "time": "1.0"},
        {"classname": "tests.test_a", "name": "test_two", "file": "tests/test_a.py",
         "time": "1.0"},
    ])
    report = perf.build_report([first, second], root=_temp_repo(tmp_path / "repo"))
    assert any("test_one" in entry for entry in report["flaky_failures"])
    assert "_failed" not in report["runs"][0]


def test_perf15_source_fingerprint_is_reproducible_and_source_sensitive(perf, tmp_path):
    repo = _temp_repo(tmp_path)
    first = perf.source_fingerprint(repo)
    assert first == perf.source_fingerprint(repo)
    (repo / "tests" / "test_a.py").write_text(
        "def test_a():\n    assert 1\n", encoding="utf-8")
    second = perf.source_fingerprint(repo)
    assert second["tree_digest"] != first["tree_digest"]
    assert second["head"] == first["head"]


# ==========================================================================
# tier policy
# ==========================================================================

def test_tier_3_is_the_complete_plane(tiers, tmp_path):
    command = tiers.pytest_command(tmp_path, 3)
    assert "tests/" in command and "tests_smoke/" in command
    assert "-m" not in command[2:], "the release tier must not filter by marker"


def test_tiers_1_and_2_exclude_stress_but_tier_4_runs_it(tiers, tmp_path):
    plan = type("Plan", (), {"selected": ["tests/test_a.py"]})()
    for tier in (1, 2):
        command = tiers.pytest_command(tmp_path, tier, plan)
        assert command[-2:] == ["-m", "not stress"]
        assert "-n" not in command
    stress_command = tiers.pytest_command(tmp_path, 4)
    assert "-m" in stress_command and "stress" in stress_command


def test_stress_marker_is_registered_and_marks_the_expected_cases():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    markers = config["tool"]["pytest"]["ini_options"]["markers"]
    assert any(marker.startswith("stress:") for marker in markers)

    modal = (ROOT / "tests" / "test_modal_dialog_retirement_tnext.py").read_text(
        encoding="utf-8")
    assert modal.count("@pytest.mark.stress") == 5
    timer = (ROOT / "tests" / "test_timer_dialog_wave.py").read_text(encoding="utf-8")
    assert "@pytest.mark.stress" in timer


def test_perf06_real_lifecycle_cases_survive_outside_the_stress_lane(tiers, tmp_path):
    command = tiers.pytest_command(
        ROOT, 1, type("Plan", (), {"selected":
            ["tests/test_modal_dialog_retirement_tnext.py"]})())
    assert "tests/test_modal_dialog_retirement_tnext.py" in command
    assert command[-2:] == ["-m", "not stress"]

    ordinary = subprocess.run(
        [sys.executable, "-m", "pytest",
         "tests/test_modal_dialog_retirement_tnext.py",
         "--collect-only", "-q", "-p", "no:randomly", "-p", "no:cacheprovider",
         "-m", "not stress"],
        cwd=ROOT, capture_output=True, text=True, timeout=180,
    )
    stress = subprocess.run(
        [sys.executable, "-m", "pytest",
         "tests/test_modal_dialog_retirement_tnext.py",
         "--collect-only", "-q", "-p", "no:randomly", "-p", "no:cacheprovider",
         "-m", "stress"],
        cwd=ROOT, capture_output=True, text=True, timeout=180,
    )
    assert ordinary.returncode == 0, ordinary.stderr
    assert stress.returncode == 0, stress.stderr
    ordinary_count = sum(1 for line in ordinary.stdout.splitlines() if "::" in line)
    stress_count = sum(1 for line in stress.stdout.splitlines() if "::" in line)
    assert ordinary_count >= 60, ordinary.stdout[-2000:]
    assert stress_count == 5, stress.stdout[-2000:]


def test_no_tier_parallelizes_qt_tests(tiers, tmp_path):
    """Shared QApplication state makes blind xdist unsafe; the decision is
    enforced, not just documented."""
    for tier in (0, 1, 2, 3, 4):
        if tier == 0:
            continue
        plan = type("Plan", (), {"selected": ["tests/test_a.py"]})()
        command = tiers.pytest_command(tmp_path, tier, plan)
        assert "-n" not in command
        assert "xdist" not in " ".join(command)


def test_tier0_fails_on_a_syntax_error(tiers, tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text("def broken(:\n", encoding="utf-8")
    code, problems = tiers.tier0(tmp_path, ["bad.py"])
    assert code == 1
    assert any("bad.py" in problem for problem in problems)


# ==========================================================================
# T-1510 P1-A — collection cache dependency closure (CACHE01..11)
# ==========================================================================

def _parametrized_tree(tmp_path: Path, helper_rel: str = "src/helper.py") -> Path:
    root = _temp_tree(tmp_path)
    helper = root / helper_rel
    helper.parent.mkdir(parents=True, exist_ok=True)
    helper.write_text("CASES = [1]\n", encoding="utf-8")
    (root / "tests" / "test_a.py").write_text(
        "import pytest\nfrom helper import CASES\n\n"
        "@pytest.mark.parametrize('x', CASES)\ndef test_a(x):\n    assert x > 0\n",
        encoding="utf-8")
    return root


def test_cache01_source_driven_parameterization_invalidates_counts(ledger, tmp_path):
    root = _parametrized_tree(tmp_path)
    files = ["tests/test_a.py"]
    assert ledger.collected_counts(files, root) == {"tests/test_a.py": 1}
    (root / "src" / "helper.py").write_text("CASES = [1, 2, 3]\n", encoding="utf-8")
    assert ledger.collected_counts(files, root) == {"tests/test_a.py": 3}


def test_cache02_helper_driven_parameterization_invalidates_counts(ledger, tmp_path):
    root = _parametrized_tree(tmp_path, helper_rel="tests/helper.py")
    files = ["tests/test_a.py"]
    assert ledger.collected_counts(files, root) == {"tests/test_a.py": 1}
    (root / "tests" / "helper.py").write_text("CASES = [1, 2, 3]\n", encoding="utf-8")
    assert ledger.collected_counts(files, root) == {"tests/test_a.py": 3}


def test_cache03_conftest_change_invalidates_counts(ledger, tmp_path):
    root = _temp_tree(tmp_path)
    (root / "tests" / "test_b.py").write_text(
        "def test_b(x):\n    assert x\n", encoding="utf-8")
    (root / "tests" / "conftest.py").write_text(
        "def pytest_generate_tests(metafunc):\n    pass\n", encoding="utf-8")
    files = ["tests/test_a.py", "tests/test_b.py"]
    assert ledger.collected_counts(files, root) == {
        "tests/test_a.py": 1, "tests/test_b.py": 1}
    (root / "tests" / "conftest.py").write_text(
        "def pytest_generate_tests(metafunc):\n"
        "    if 'x' in metafunc.fixturenames:\n"
        "        metafunc.parametrize('x', [1, 2])\n", encoding="utf-8")
    assert ledger.collected_counts(files, root) == {
        "tests/test_a.py": 1, "tests/test_b.py": 2}


def test_cache04_pytest_configuration_change_invalidates_counts(ledger, tmp_path):
    root = _temp_tree(tmp_path)
    (root / "tests" / "test_b.py").write_text(
        "def test_b():\n    assert True\n", encoding="utf-8")
    (root / "pytest.ini").write_text("[pytest]\naddopts = \n", encoding="utf-8")
    files = ["tests/test_a.py", "tests/test_b.py"]
    assert ledger.collected_counts(files, root) == {
        "tests/test_a.py": 1, "tests/test_b.py": 1}
    (root / "pytest.ini").write_text(
        "[pytest]\naddopts = -k test_a\n", encoding="utf-8")
    assert ledger.collected_counts(files, root) == {"tests/test_a.py": 1}


def test_cache05_local_plugin_change_invalidates_counts(ledger, tmp_path):
    root = _temp_tree(tmp_path)
    (root / "tests" / "test_b.py").write_text(
        "def test_b(y):\n    assert y\n", encoding="utf-8")
    (root / "collection_plugin.py").write_text(
        "def pytest_generate_tests(metafunc):\n    pass\n", encoding="utf-8")
    (root / "conftest.py").write_text(
        'pytest_plugins = ["collection_plugin"]\n', encoding="utf-8")
    files = ["tests/test_a.py", "tests/test_b.py"]
    assert ledger.collected_counts(files, root) == {
        "tests/test_a.py": 1, "tests/test_b.py": 1}
    (root / "collection_plugin.py").write_text(
        "def pytest_generate_tests(metafunc):\n"
        "    if 'y' in metafunc.fixturenames:\n"
        "        metafunc.parametrize('y', [1, 2, 3])\n", encoding="utf-8")
    assert ledger.collected_counts(files, root) == {
        "tests/test_a.py": 1, "tests/test_b.py": 3}


def test_cache06_unrelated_source_reuses_counts_when_independence_is_proven(
        ledger, tmp_path, monkeypatch):
    root = _parametrized_tree(tmp_path)
    files = ["tests/test_a.py"]
    first = ledger.collected_counts(files, root)
    assert first == {"tests/test_a.py": 1}
    ledger._COLLECTED_COUNTS_CACHE.clear()
    (root / "src" / "unrelated.py").write_text("UNRELATED = 1\n", encoding="utf-8")

    class _NoSubprocess:
        def run(self, *args, **kwargs):  # pragma: no cover - must stay unused
            raise AssertionError("an unrelated source file must not re-collect")

    monkeypatch.setattr(ledger, "subprocess", _NoSubprocess())
    assert ledger.collected_counts(files, root) == first


def test_cache07_new_parameterized_case_appears_in_the_inventory(ledger, tmp_path):
    root = _parametrized_tree(tmp_path)
    files = ["tests/test_a.py"]
    assert ledger.collected_counts(files, root) == {"tests/test_a.py": 1}
    (root / "src" / "helper.py").write_text("CASES = [1, 2, 3, 4]\n", encoding="utf-8")
    assert ledger.collected_counts(files, root) == {"tests/test_a.py": 4}
    inventory, _tree, _conftest = ledger._load_inventory(
        root, ledger.collection_context(root))
    assert inventory["tests/test_a.py"]["count"] == 4


def test_cache08_removed_parameterized_case_updates_the_inventory(ledger, tmp_path):
    root = _parametrized_tree(tmp_path)
    (root / "src" / "helper.py").write_text("CASES = [1, 2, 3]\n", encoding="utf-8")
    files = ["tests/test_a.py"]
    assert ledger.collected_counts(files, root) == {"tests/test_a.py": 3}
    (root / "src" / "helper.py").write_text("CASES = [1]\n", encoding="utf-8")
    assert ledger.collected_counts(files, root) == {"tests/test_a.py": 1}
    inventory, _tree, _conftest = ledger._load_inventory(
        root, ledger.collection_context(root))
    assert inventory["tests/test_a.py"]["count"] == 1


def test_cache09_a_failed_collection_cannot_populate_the_inventory(ledger, tmp_path):
    root = _temp_tree(tmp_path)
    missing = "tests/does_not_exist_t1510.py"
    with pytest.raises(ledger.CollectionError):
        ledger.collected_counts([missing], root)
    inventory, _tree, _conftest = ledger._load_inventory(
        root, ledger.collection_context(root))
    assert missing not in inventory


def test_cache10_a_corrupted_inventory_record_is_never_evidence(ledger, tmp_path):
    root = _temp_tree(tmp_path)
    context = ledger.collection_context(root)
    path = root / ledger._CACHE_DIR / "inventory.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "identity": ledger._INVENTORY_IDENTITY,
        "context": context,
        "files": {
            "tests/test_a.py": {"digest": "abc", "dependency": "def", "count": 1},
            "tests/test_b.py": {"digest": "a" * 64, "count": 1},
            "tests/test_c.py": {"digest": "a" * 64, "dependency": "b" * 64, "count": -1},
            "tests/test_d.py": {"digest": "a" * 64, "dependency": "b" * 64, "count": 1},
            "tests/test_e.py": {"digest": "a" * 64, "dependency": "b" * 64, "count": True},
        },
    }), encoding="utf-8")
    clean, _tree, _conftest = ledger._load_inventory(root, context)
    assert set(clean) == {"tests/test_d.py"}


def test_cache11_cold_and_warm_collection_agree(ledger, tmp_path):
    root = _parametrized_tree(tmp_path)
    files = ["tests/test_a.py"]
    cold = ledger._collect_files(root, files)
    ledger._COLLECTED_COUNTS_CACHE.clear()
    assert ledger.collected_counts(files, root) == cold == {"tests/test_a.py": 1}
    ledger._COLLECTED_COUNTS_CACHE.clear()
    assert ledger.collected_counts(files, root) == cold


def test_cache12_ledger_doctored_count_negative_control_is_present():
    """CACHE12 depends on the existing ledger red control staying executable.

    T-1539 moved the three freshness checks (including the doctored-count
    control) into their own file so they can be rerun separately from the
    sixteen product controls; the control still exists, just not in the
    original file.
    """
    text = (ROOT / "tests" /
            "test_t1439_mechanism_ledger_freshness_controls.py").read_text(
        encoding="utf-8")
    assert "def test_audit_01_verify_detects_a_doctored_count" in text


# ==========================================================================
# T-1511 (SRC-186) P1-B — collection identity is CONTENT, not metadata
# CACHE13..24. Metadata equality (size + mtime_ns) is not byte equality:
# archive extraction, synchronization and checkout can preserve both while the
# bytes change, and Python's pyc validation has the same blind spot.
# ==========================================================================

def _pad_to(text: str, length: int) -> str:
    """Same-size Python source: trailing spaces before the final newline."""
    if len(text) >= length:
        raise AssertionError(f"cannot pad {text!r} to {length}")
    if not text.endswith("\n"):
        text += "\n"
    body = text[:-1]
    return body + " " * (length - len(text)) + "\n"


def _write_exact(path: Path, text: str) -> None:
    """Write EXACT bytes: `write_text` turns \\n into \\r\\n on Windows, which
    would silently change the size the same-size controls depend on."""
    path.write_bytes(text.encode("utf-8"))


def _preserve_stat(path: Path, text: str) -> None:
    """Replace the bytes and restore size+mtime, proving the trap is live."""
    before = path.stat()
    _write_exact(path, text)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = path.stat()
    assert after.st_size == before.st_size
    assert after.st_mtime_ns == before.st_mtime_ns


def _parametrized_pair(tmp_path: Path, helper_rel: str = "src/helper.py") -> tuple[Path, Path]:
    """A test parametrized from an imported list, plus its padded same-size edits."""
    root = _temp_tree(tmp_path)
    helper = root / helper_rel
    helper.parent.mkdir(parents=True, exist_ok=True)
    new = "CASES = [1, 2, 3]\n"
    old = _pad_to("CASES = [1]\n", len(new))
    assert len(old) == len(new)
    _write_exact(helper, old)
    _write_exact(root / "tests" / "test_a.py",
                 "import pytest\nfrom helper import CASES\n\n"
                 "@pytest.mark.parametrize('x', CASES)\ndef test_a(x):\n    assert x > 0\n")
    return root, helper


def test_cache13_same_size_same_mtime_helper_edit_invalidates_collection(ledger, tmp_path):
    root, helper = _parametrized_pair(tmp_path)
    files = ["tests/test_a.py"]
    assert ledger.collected_counts(files, root) == {"tests/test_a.py": 1}
    _preserve_stat(helper, "CASES = [1, 2, 3]\n")
    ledger._COLLECTED_COUNTS_CACHE.clear()
    assert ledger.collected_counts(files, root) == {"tests/test_a.py": 3}


def test_cache14_same_size_same_mtime_test_file_edit_invalidates_collection(
        ledger, tmp_path):
    root = _temp_tree(tmp_path)
    test_file = root / "tests" / "test_a.py"
    files = ["tests/test_a.py"]
    target = "def test_a():\n    assert True\n    assert True\n"
    old = _pad_to("def test_a():\n    assert True\n", len(target))
    _write_exact(test_file, old)
    assert ledger.collected_counts(files, root) == {"tests/test_a.py": 1}
    _preserve_stat(test_file, target)
    # The count is unchanged here on purpose; the CONTENT is different, so the
    # stored entry must be discarded and measured again. A metadata key would
    # have returned the cached entry without touching the file.
    ledger._COLLECTED_COUNTS_CACHE.clear()
    assert ledger.collected_counts(files, root) == {"tests/test_a.py": 1}
    inventory, _tree, _conftest = ledger._load_inventory(
        root, ledger.collection_context(root))
    assert inventory["tests/test_a.py"]["digest"] == ledger._file_digest(test_file)


def test_cache15_same_size_same_mtime_conftest_edit_invalidates_collection(
        ledger, tmp_path):
    root = _temp_tree(tmp_path)
    conftest = root / "tests" / "conftest.py"
    template = (
        "def pytest_generate_tests(metafunc):\n"
        "    if 'x' in metafunc.fixturenames:\n"
        "        metafunc.parametrize('x', [1])\n"
    )
    new = template.replace("[1])", "[1, 2])")
    old = _pad_to(template, len(new))
    _write_exact(conftest, old)
    (root / "tests" / "test_b.py").write_text(
        "def test_b(x):\n    assert x\n", encoding="utf-8")
    files = ["tests/test_a.py", "tests/test_b.py"]
    assert ledger.collected_counts(files, root) == {
        "tests/test_a.py": 1, "tests/test_b.py": 1}
    _preserve_stat(conftest, new)
    ledger._COLLECTED_COUNTS_CACHE.clear()
    assert ledger.collected_counts(files, root) == {
        "tests/test_a.py": 1, "tests/test_b.py": 2}


def test_cache16_preserved_timestamp_replacement_changes_dependency_identity(
        ledger, tmp_path):
    root, helper = _parametrized_pair(tmp_path)
    before = ledger._collection_graph(root).dependency("tests/test_a.py")
    _preserve_stat(helper, _pad_to("CASES = [4, 5, 6]", helper.stat().st_size))
    after = ledger._collection_graph(root).dependency("tests/test_a.py")
    assert before != after, "a replaced dependency kept its identity"


def test_cache17_bytecode_cache_does_not_conceal_collection_changes(ledger, tmp_path):
    """A stale in-tree .pyc validates against the preserved stat; the
    collection subprocess must not read it (fresh PYTHONPYCACHEPREFIX)."""
    root, helper = _parametrized_pair(tmp_path)
    files = ["tests/test_a.py"]
    assert ledger.collected_counts(files, root) == {"tests/test_a.py": 1}
    # Materialize a stale in-tree pyc on purpose, exactly as a pre-upgrade run
    # would have left it.
    subprocess.run(
        [sys.executable, "-m", "pytest", *files, "--collect-only", "-q",
         "-p", "no:randomly"],
        cwd=root, capture_output=True, text=True, check=False,
        env={**os.environ, "PYTHONPATH": str(root / "src")},
    )
    assert list((root / "src").rglob("*.pyc")), "the trap needs a real pyc"
    _preserve_stat(helper, _pad_to("CASES = [1, 2, 3]", helper.stat().st_size))
    assert ledger._collect_files(root, files) == {"tests/test_a.py": 3}


def test_cache18_cached_and_cold_counts_agree_for_identical_bytes(ledger, tmp_path):
    root, helper = _parametrized_pair(tmp_path)
    files = ["tests/test_a.py"]
    _preserve_stat(helper, _pad_to("CASES = [1, 2, 3]", helper.stat().st_size))
    ledger._COLLECTED_COUNTS_CACHE.clear()
    warm = ledger.collected_counts(files, root)
    assert warm == {"tests/test_a.py": 3}
    cold = ledger._collect_files(root, files)
    assert warm == cold


def test_cache19_uncertain_dependency_falls_back_to_safe_recollection(
        ledger, tmp_path, monkeypatch):
    root = _temp_tree(tmp_path)
    (root / "src").mkdir()
    (root / "src" / "helper.py").write_text("CASES = [1]\n", encoding="utf-8")
    (root / "tests" / "test_a.py").write_text(
        "import importlib\n\n"
        "CASES = importlib.import_module('helper').CASES\n\n"
        "def test_cases():\n    assert len(CASES) == 1\n",
        encoding="utf-8")
    files = ["tests/test_a.py"]
    assert ledger.collected_counts(files, root) == {"tests/test_a.py": 1}
    assert ledger._collection_graph(root).dependency("tests/test_a.py") == "UNCERTAIN"

    calls = []
    real_run = subprocess.run

    def counting_run(*args, **kwargs):
        calls.append(args)
        return real_run(*args, **kwargs)

    monkeypatch.setattr(ledger.subprocess, "run", counting_run)
    ledger._COLLECTED_COUNTS_CACHE.clear()
    assert ledger.collected_counts(files, root) == {"tests/test_a.py": 1}
    assert calls, "an UNCERTAIN dependency must be collected, never reused"


def test_cache20_a_legacy_or_doctored_inventory_is_never_evidence(ledger, tmp_path):
    root = _temp_tree(tmp_path)
    context = ledger.collection_context(root)
    path = root / ledger._CACHE_DIR / "inventory.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    valid_entry = {"digest": ledger._file_digest(root / "tests" / "test_a.py"),
                   "dependency": "b" * 64, "count": 1}
    # Pre-T-1511 identity (size+mtime tree digest) must not be reinterpreted.
    path.write_text(json.dumps({
        "context": context, "tree": "0" * 64,
        "files": {"tests/test_a.py": valid_entry},
    }), encoding="utf-8")
    assert ledger._load_inventory(root, context)[0] == {}
    # Same entries under the current identity are legitimate.
    path.write_text(json.dumps({
        "identity": ledger._INVENTORY_IDENTITY, "context": context,
        "tree": "0" * 64, "files": {"tests/test_a.py": valid_entry},
    }), encoding="utf-8")
    assert set(ledger._load_inventory(root, context)[0]) == {"tests/test_a.py"}


def test_cache21_a_failed_collection_cannot_populate_the_inventory(ledger, tmp_path):
    root = _parametrized_pair(tmp_path)[0]
    files = ["tests/test_a.py", "tests/test_broken.py"]
    (root / "tests" / "test_broken.py").write_text(
        "def test_broken(:\n", encoding="utf-8")
    with pytest.raises(ledger.CollectionError):
        ledger.collected_counts(files, root)
    inventory, _tree, _conftest = ledger._load_inventory(
        root, ledger.collection_context(root))
    assert "tests/test_a.py" not in inventory
    assert "tests/test_broken.py" not in inventory


def test_cache22_new_parameterized_case_cannot_disappear(ledger, tmp_path):
    root = _temp_tree(tmp_path)
    test_file = root / "tests" / "test_a.py"
    target = (
        "import pytest\n\n\n@pytest.mark.parametrize('x', [1, 2, 3, 4])\n"
        "def test_a(x):\n    assert x\n"
    )
    old = _pad_to(
        "import pytest\n\n\n@pytest.mark.parametrize('x', [1, 2])\ndef test_a(x):\n    assert x\n",
        len(target))
    _write_exact(test_file, old)
    files = ["tests/test_a.py"]
    assert ledger.collected_counts(files, root) == {"tests/test_a.py": 2}
    _preserve_stat(test_file, target)
    ledger._COLLECTED_COUNTS_CACHE.clear()
    assert ledger.collected_counts(files, root) == {"tests/test_a.py": 4}


def test_cache23_warm_inventory_reuse_is_bounded(ledger, tmp_path):
    """The content key must keep the warm path cheap; it is measured, not assumed."""
    root = tmp_path
    (root / "tests").mkdir()
    for index in range(30):
        (root / "tests" / f"test_{index:02d}.py").write_text(
            f"def test_{index}():\n    assert True\n", encoding="utf-8")
    files = sorted(f"tests/test_{index:02d}.py" for index in range(30))
    ledger._COLLECTED_COUNTS_CACHE.clear()
    started = time.perf_counter()
    cold = ledger.collected_counts(files, root)
    cold_seconds = time.perf_counter() - started
    ledger._COLLECTED_COUNTS_CACHE.clear()
    started = time.perf_counter()
    warm = ledger.collected_counts(files, root)
    warm_seconds = time.perf_counter() - started
    assert warm == cold
    assert warm_seconds < cold_seconds
    assert warm_seconds < 1.0, f"warm inventory reuse took {warm_seconds:.2f}s"


def test_cache24_ledger_negative_controls_still_detect_manipulated_counts(ledger):
    committed = {"domains": {
        "DOMAIN_01": {"test_files": ["a.py"], "test_count": 99,
                      "modules": [], "status": "VERIFIED", "defects": []},
    }, "summary": {"total_test_count": 99, "unmapped_failures": {}}}
    fresh = {"domains": {
        "DOMAIN_01": {"test_files": ["a.py"], "test_count": 1,
                      "modules": [], "status": "VERIFIED", "defects": []},
    }, "summary": {"total_test_count": 1, "unmapped_failures": {}}}
    problems = ledger.compare(committed, fresh)
    assert any("test count" in problem for problem in problems)
    assert any("total_test_count" in problem for problem in problems)


# ==========================================================================
# T-1510 P1-B — tier escalation is binding (TIER01..10)
# ==========================================================================

def _temp_git_repo(tmp_path: Path) -> Path:
    (tmp_path / "tests").mkdir(parents=True, exist_ok=True)
    (tmp_path / "tests_smoke").mkdir(parents=True, exist_ok=True)
    (tmp_path / "tools").mkdir(parents=True, exist_ok=True)
    (tmp_path / "tools" / "test_impact_owners.json").write_text(json.dumps({
        "version": 1, "hubs": [], "broad_impact": [], "full_impact": [],
        "regression_owners": {}, "invariants": [],
    }), encoding="utf-8")
    (tmp_path / "tests" / "test_a.py").write_text(
        "def test_a():\n    assert True\n", encoding="utf-8")
    (tmp_path / "tests_smoke" / "test_smoke.py").write_text(
        "def test_smoke():\n    assert True\n", encoding="utf-8")
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "t1510@example.invalid")
    _git(tmp_path, "config", "user.name", "T-1510")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")
    return tmp_path


def test_tier01_pyproject_change_requires_full_unfiltered_execution(tiers):
    plan = tiers.build_plan(ROOT, changed=["pyproject.toml"])
    assert plan.tier == 3
    effective, escalated = tiers.effective_tier(1, plan.tier)
    assert effective == 3 and escalated is True
    command = tiers.pytest_command(ROOT, 1, plan, effective=effective)
    assert "tests/" in command and "tests_smoke/" in command
    assert "-m" not in command[2:], "the FULL plane must not filter by marker"


def test_tier02_root_conftest_change_requires_full_unfiltered_execution(tiers):
    plan = tiers.build_plan(ROOT, changed=["conftest.py"])
    assert plan.tier == 3
    effective, escalated = tiers.effective_tier(2, plan.tier)
    assert effective == 3 and escalated is True
    command = tiers.pytest_command(ROOT, 2, plan, effective=effective)
    assert "-m" not in command[2:]


def test_tier03_dynamic_import_critical_code_escalates(tiers, tmp_path):
    repo = _temp_git_repo(tmp_path)
    (repo / "src" / "fastprompter").mkdir(parents=True)
    (repo / "src" / "fastprompter" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "src" / "fastprompter" / "dyn.py").write_text(
        "import importlib\n\n\ndef load(name):\n    return importlib.import_module(name)\n",
        encoding="utf-8")
    (repo / "tests" / "test_dyn.py").write_text(
        "from fastprompter.dyn import load\n\n\ndef test_load():\n    assert load('os')\n",
        encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "dynamic")
    plan = tiers.build_plan(repo, changed=["src/fastprompter/dyn.py"])
    assert plan.tier == 3
    assert any("dynamic" in reason for reason in plan.escalation)


def test_tier04_broad_impact_executes_the_broad_lane(tiers):
    plan = tiers.build_plan(ROOT, changed=["src/fastprompter/main.py"])
    assert plan.tier == 2 and plan.broad
    effective, escalated = tiers.effective_tier(1, plan.tier)
    assert effective == 2 and escalated is True
    command = tiers.pytest_command(ROOT, 1, plan, effective=effective)
    assert command[-2:] == ["-m", "not stress"]
    assert any(rel in command for rel in ("tests_smoke/test_app_smoke.py", "tests_smoke/"))


def test_tier05_tier1_never_silently_downgrades_a_full_plan(tiers):
    plan = tiers.build_plan(ROOT, changed=["pyproject.toml"])
    effective, _escalated = tiers.effective_tier(1, plan.tier)
    command = tiers.pytest_command(ROOT, 1, plan, effective=effective)
    assert "-m" not in command[2:]
    assert "tests/" in command and "tests_smoke/" in command


def test_tier06_full_plane_includes_stress_marked_cases(tiers):
    plan = tiers.build_plan(ROOT, changed=["pyproject.toml"])
    assert "tests/test_modal_dialog_retirement_tnext.py" in plan.selected
    command = tiers.pytest_command(ROOT, 3)
    assert "-m" not in command[2:]


def test_tier07_explicit_lower_lane_reports_incomplete(tiers, capsys):
    assert tiers.verification_complete(4, 3) is False
    code = tiers.main(["4", "--dry-run"])
    captured = capsys.readouterr()
    assert code == 0
    assert "verification incomplete" in (captured.out + captured.err)


def test_tier08_commands_match_displayed_plan_metadata(tiers, capsys, tmp_path):
    repo = _temp_repo(tmp_path)
    (repo / "tools").mkdir()
    (repo / "tools" / "test_impact_owners.json").write_text(
        json.dumps({
            "version": 1, "hubs": [], "broad_impact": [], "full_impact": [],
            "regression_owners": {}, "invariants": [],
        }),
        encoding="utf-8")
    # A full-impact dirty file forces the complete plane without depending on
    # whether the checkout happens to carry a local verified-baseline record.
    (repo / "pyproject.toml").write_text(
        "[tool.pytest.ini_options]" + chr(10), encoding="utf-8")
    code = tiers.main([
        "1", "--dry-run", "--json", "--root", str(repo), "--base", "HEAD",
    ])
    captured = capsys.readouterr()
    assert code == 0
    report = json.loads(captured.out)
    assert report["required_tier"] == report["effective_tier"] == report["plan"]["tier"]
    command = report["command"]
    assert "tests/" in command and "tests_smoke/" in command
    assert "-m" not in command[2:]
    assert report["verification_complete"] is True


def test_tier09_ci_uses_the_full_plane():
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    test_step = [
        line for line in workflow.splitlines()
        if line.strip().startswith("run:") and "pytest" in line
    ]
    assert test_step, "CI has no pytest step"
    assert any("tests/" in line and "tests_smoke/" in line for line in test_step)
    assert not any("not stress" in line for line in test_step)


def test_tier10_failing_stress_case_stays_detectable_under_full_escalation(
        tiers, tmp_path):
    repo = _temp_git_repo(tmp_path)
    (repo / "pyproject.toml").write_text(
        "[tool.pytest.ini_options]\nmarkers = ['stress: lane']\n", encoding="utf-8")
    (repo / "tests" / "test_stress.py").write_text(
        "import pytest\n\n\n@pytest.mark.stress\ndef test_fail():\n    assert False\n",
        encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "stress")
    plan = tiers.build_plan(repo, changed=["pyproject.toml"])
    assert plan.tier == 3 and "tests/test_stress.py" in plan.selected
    effective, _escalated = tiers.effective_tier(1, plan.tier)
    command = tiers.pytest_command(repo, 1, plan, effective=effective)
    result = subprocess.run(command, cwd=repo, capture_output=True, text=True, timeout=120)
    assert result.returncode != 0, result.stdout + result.stderr
    assert "test_fail" in (result.stdout + result.stderr)


# ==========================================================================
# T-1510 P1-G — an unavailable mandatory checker cannot PASS
# ==========================================================================

def test_tier0_unavailable_ruff_is_a_failure(tiers, tmp_path, monkeypatch):
    root = _temp_tree(tmp_path)
    monkeypatch.setattr(tiers, "ruff_executable", lambda: None)
    code, problems = tiers.tier0(root, ["tests/test_a.py"])
    assert code == 1
    assert any("mandatory Tier 0 checker is unavailable" in problem for problem in problems)


def test_tier0_records_the_checks_that_actually_ran(tiers, tmp_path):
    root = _temp_tree(tmp_path)
    code, problems, checks = tiers.tier0_checked(root, ["tests/test_a.py"])
    assert code == 0, problems
    assert any(check.startswith("syntax:") for check in checks)
    assert any(check.startswith("ruff:") for check in checks)


# ==========================================================================
# T-1510 P1-H — run-bound provenance (PROV01..10)
# ==========================================================================

def _prov_repo(tmp_path: Path, test_body: str = "def test_a():\n    assert True\n") -> Path:
    root = _temp_repo(tmp_path)
    (root / "tests" / "test_a.py").write_text(test_body, encoding="utf-8")
    (root / "samples.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "prov base")
    return root


def _execute(perf, root: Path, tmp_path: Path) -> tuple[Path, dict]:
    xml = tmp_path / "run.xml"
    record = perf.execute_run(root, ["tests/", "-q", "-p", "no:randomly"], xml, timeout=120)
    return xml, record


def test_prov01_same_source_and_execution_produce_a_stable_identity(perf, tmp_path):
    root = _prov_repo(tmp_path)
    assert perf.source_fingerprint(root) == perf.source_fingerprint(root)
    _xml, record = _execute(perf, root, tmp_path)
    assert record["source_stable"] is True
    assert record["source_before"]["tree_digest"] == record["source_after"]["tree_digest"]
    assert record["junit_sha256"]


def test_prov02_source_edit_during_run_invalidates_pass_attribution(perf, tmp_path):
    root = _prov_repo(
        tmp_path,
        "def test_a():\n    open('samples.py', 'w').write('VALUE = 2\\n')\n    assert True\n")
    xml, record = _execute(perf, root, tmp_path)
    assert record["source_stable"] is False
    report = perf.build_report([xml], root=root, run_records=[record])
    assert report["provenance"]["state"] == "INVALID_SOURCE_CHANGED_DURING_RUN"


def test_prov03_untracked_root_conftest_changes_identity(perf, tmp_path):
    root = _prov_repo(tmp_path)
    (root / "conftest.py").write_text("X = 1\n", encoding="utf-8")
    before = perf.source_fingerprint(root)
    (root / "conftest.py").write_text("X = 1\nY = 'substantial edit'\n", encoding="utf-8")
    assert perf.source_fingerprint(root)["tree_digest"] != before["tree_digest"]


def test_prov04_untracked_pytest_configuration_changes_identity(perf, tmp_path):
    root = _prov_repo(tmp_path)
    (root / "pytest.ini").write_text("[pytest]\naddopts = -x\n", encoding="utf-8")
    before = perf.source_fingerprint(root)
    (root / "pytest.ini").write_text("[pytest]\naddopts = -x -q\n", encoding="utf-8")
    assert perf.source_fingerprint(root)["tree_digest"] != before["tree_digest"]


def test_prov05_test_helper_edits_change_identity(perf, tmp_path):
    root = _prov_repo(tmp_path)
    helper = root / "tests" / "helper.py"
    helper.write_text("VALUE = 1\n", encoding="utf-8")
    before = perf.source_fingerprint(root)
    helper.write_text("VALUE = 2\n", encoding="utf-8")
    assert perf.source_fingerprint(root)["tree_digest"] != before["tree_digest"]


def test_prov06_new_and_removed_source_files_change_identity(perf, tmp_path):
    root = _prov_repo(tmp_path)
    before = perf.source_fingerprint(root)
    added = root / "src" / "new_module.py"
    added.parent.mkdir(exist_ok=True)
    added.write_text("NEW = 1\n", encoding="utf-8")
    with_added = perf.source_fingerprint(root)
    assert with_added["tree_digest"] != before["tree_digest"]
    added.unlink()
    assert perf.source_fingerprint(root)["tree_digest"] == before["tree_digest"]


def test_prov07_junit_substitution_is_detectable(perf, tmp_path):
    root = _prov_repo(tmp_path)
    xml, record = _execute(perf, root, tmp_path)
    other = tmp_path / "other.xml"
    other.write_text(xml.read_text(encoding="utf-8").replace("test_a", "test_b"),
                     encoding="utf-8")
    with pytest.raises(perf.ProvenanceError):
        perf.validate_run_record(record, other)


def test_prov08_an_old_xml_cannot_be_relabelled_as_current_source(perf, tmp_path):
    root = _prov_repo(tmp_path)
    xml, record = _execute(perf, root, tmp_path)
    (root / "samples.py").write_text("VALUE = 2\n", encoding="utf-8")
    report = perf.build_report([xml], root=root, run_records=[record])
    assert report["provenance"]["state"] == "BOUND"
    assert report["provenance"]["source_matches_current_tree"] is False
    assert "historical result" in perf.render_summary(report)


def test_prov09_missing_provenance_is_unknown_not_verified(perf, tmp_path):
    root = _prov_repo(tmp_path)
    xml, _record = _execute(perf, root, tmp_path)
    report = perf.build_report([xml], root=root)
    assert report["provenance"]["state"] == "UNKNOWN"
    assert report["provenance"]["source_identities"] is None
    assert "source UNKNOWN" in perf.render_summary(report)


def test_prov10_historical_results_stay_readable_without_inventing_identity(perf, tmp_path):
    root = _prov_repo(tmp_path)
    xml = _write_xml(tmp_path / "historical.xml", [
        {"classname": "tests.test_a", "name": "test_a", "file": "tests/test_a.py",
         "time": "1.0"},
    ], total="100.0")
    report = perf.build_report([xml], root=root)
    assert report["counts"]["tests"] == 1
    assert report["wall_seconds"] == 100.0
    assert report["provenance"]["state"] == "UNKNOWN"
    assert report["report_time_fingerprint"]["tree_digest"]


def test_split_pytest_args_keeps_the_tail_out_of_argparse(perf):
    own, tail = perf.split_pytest_args(
        ["--out", "x.json", "--", "tests/", "-q", "-p", "no:randomly"])
    assert own == ["--out", "x.json"]
    assert tail == ["tests/", "-q", "-p", "no:randomly"]
    assert perf.split_pytest_args(["a.xml"]) == (["a.xml"], [])


def test_execute_junit_records_the_requested_pytest_args(perf, tmp_path):
    root = _prov_repo(tmp_path)
    xml = tmp_path / "run2.xml"
    code = perf.main([
        "--root", str(root), "--execute-junit", str(xml),
        "--", "tests/", "-q", "-p", "no:randomly",
    ])
    assert code == 0
    record = json.loads(
        perf.run_record_path(xml).read_text(encoding="utf-8"))
    command = record["command"]
    assert "tests/" in command
    assert "-q" in command and "no:randomly" in command
    assert any(part.startswith("--junitxml=") for part in command)


def test_protocol_memory_does_not_change_source_identity(perf, tmp_path):
    root = _prov_repo(tmp_path)
    (root / ".saipen").mkdir()
    state = root / ".saipen" / "STATE.md"
    state.write_text("phase: DONE\n", encoding="utf-8")
    _git(root, "add", ".saipen/STATE.md")
    _git(root, "commit", "-q", "-m", "protocol memory")
    before = perf.source_fingerprint(root)
    state.write_text("phase: BUILD\n", encoding="utf-8")
    after = perf.source_fingerprint(root)
    assert after["tree_digest"] == before["tree_digest"], (
        "SAIPEN bookkeeping must not move the source identity")
    (root / "samples.py").write_text("VALUE = 3\n", encoding="utf-8")
    assert perf.source_fingerprint(root)["tree_digest"] != before["tree_digest"]
