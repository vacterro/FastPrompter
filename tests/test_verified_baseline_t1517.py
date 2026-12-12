"""T-1517 adversarial controls for the complete-plane verified baseline."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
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
def baseline_mod():
    return _load("baseline_t1517", "verified_baseline.py")


@pytest.fixture(scope="module")
def perf():
    return _load("perf_t1517", "test_perf.py")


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
    _write(root, "tests/test_a.py", "def test_green():\n    assert True\n")
    _write(root, "tests_smoke/test_b.py", "def test_smoke():\n    assert True\n")
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t1517@example.invalid")
    _git(root, "config", "user.name", "T-1517")
    _git(root, "config", "core.autocrlf", "false")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root


def _run(perf, root: Path, *, env=None, name="run", mutate=None):
    previous = {key: os.environ.get(key) for key in (
        "PYTEST_ADDOPTS", "PYTEST_PLUGINS", "FASTPROMPTER_TEST_REAL_DESKTOP")}
    for key, value in (env or {}).items():
        os.environ[key] = value
    original = perf.dirty_digests
    if mutate is not None:
        def dirty_then_mutate(*args, **kwargs):
            result = original(*args, **kwargs)
            mutate(root)
            return result

        perf.dirty_digests = dirty_then_mutate
    try:
        return perf.execute_run(
            root, ["tests/", "tests_smoke/", "-q"],
            root / ".saipen" / "evidence" / f"{name}.xml",
            scope="full", tier=3, baseline=True, timeout=60)
    finally:
        perf.dirty_digests = original
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_malformed_scope_list_is_controlled(baseline_mod, tmp_path):
    ok, reason = baseline_mod.validate(tmp_path, {
        "schema": 2, "kind": "verified-baseline", "scope": ["x"]})
    assert not ok
    assert "scope" in reason


@pytest.mark.parametrize("value", [None, 1, "x", [], {"scope": None}, {"source": []}])
def test_malformed_root_and_nested_values_fail_closed(baseline_mod, tmp_path, value):
    ok, reason = baseline_mod.validate(tmp_path, value)
    assert not ok
    assert reason


def test_compact_keyword_bypass_is_refused(perf, baseline_mod, tmp_path, monkeypatch):
    root = _repo(tmp_path)
    monkeypatch.setenv("PYTEST_ADDOPTS", "-kgreen")
    record = _run(perf, root)
    assert record["exit_code"] == 0
    assert record["baseline"]["written"] is False
    assert "selection" in record["baseline"]["reason"] or "inventory" in record["baseline"]["reason"]
    assert baseline_mod.resolve(root).state == baseline_mod.STATE_UNKNOWN


def test_plugin_deselection_is_refused(perf, baseline_mod, tmp_path, monkeypatch):
    root = _repo(tmp_path)
    _write(root, "drop_plugin.py",
           "def pytest_collection_modifyitems(config, items):\n"
           "    items[:] = [item for item in items if 'smoke' not in item.nodeid]\n")
    monkeypatch.setenv("PYTEST_PLUGINS", "drop_plugin")
    record = _run(perf, root)
    assert record["baseline"]["written"] is False
    assert "inventory" in record["baseline"]["reason"]
    assert not (root / baseline_mod.BASELINE_REL).exists()


def test_normal_full_execution_establishes_bound_baseline(perf, baseline_mod, tmp_path):
    root = _repo(tmp_path)
    record = _run(perf, root)
    assert record["baseline"]["written"] is True, record["baseline"]
    assert record["counts"] == {
        "tests": 2, "failures": 0, "errors": 0, "skipped": 0, "xfailed": 0}
    resolved = baseline_mod.resolve(root)
    assert resolved.state == baseline_mod.STATE_VERIFIED
    assert resolved.tree_digest == record["source_before"]["tree_digest"]


def test_legitimate_skip_xfail_and_parameters_are_executed(perf, baseline_mod, tmp_path):
    root = _repo(tmp_path)
    _write(root, "tests/test_cases.py",
           "import pytest\n\n"
           "@pytest.mark.parametrize('value', [1, 2])\n"
           "def test_parameter(value):\n    assert value\n\n"
           "def test_skip():\n    pytest.skip('legitimate')\n\n"
           "@pytest.mark.xfail(reason='legitimate')\n"
           "def test_xfail():\n    assert False\n")
    record = _run(perf, root)
    assert record["baseline"]["written"] is True, record["baseline"]
    # tests/test_a.py + tests_smoke/test_b.py + 2 parameters + 1 skip + 1 xfail
    assert record["counts"]["tests"] == 6
    assert record["counts"]["skipped"] == 1
    assert record["counts"]["xfailed"] == 1
    assert baseline_mod.resolve(root).state == baseline_mod.STATE_VERIFIED


def test_failure_filtered_by_environment_cannot_establish_baseline(
        perf, baseline_mod, tmp_path, monkeypatch):
    root = _repo(tmp_path)
    _write(root, "tests/test_red.py", "def test_red():\n    assert False\n")
    monkeypatch.setenv("PYTEST_ADDOPTS", '-k "not red"')
    record = _run(perf, root)
    assert record["exit_code"] == 0
    assert record["baseline"]["written"] is False
    assert not (root / baseline_mod.BASELINE_REL).exists()


def test_real_failure_cannot_establish_baseline(perf, baseline_mod, tmp_path):
    root = _repo(tmp_path)
    _write(root, "tests/test_red.py", "def test_red():\n    assert False\n")
    record = _run(perf, root)
    assert record["exit_code"] != 0
    assert record["baseline"]["written"] is False


def test_source_mutation_after_run_blocks_publication(perf, baseline_mod, tmp_path):
    root = _repo(tmp_path)

    def mutate(repo):
        _write(repo, "src_changed.py", "CHANGED = True\n")

    record = _run(perf, root, mutate=mutate)
    assert record["source_stable"] is True
    assert record["baseline"]["written"] is False
    assert "publication" in record["baseline"]["reason"]
    assert baseline_mod.resolve(root).state == baseline_mod.STATE_UNKNOWN


def test_environment_plugin_deselection_is_refused(perf, baseline_mod, tmp_path):
    """A plugin that removes ONE test leaves every count and file list intact.

    pytest freezes the inventory AFTER collection plugins ran, so the executed
    set and the selected set agree by construction. What the publisher can and
    must observe is that the run inherited a deselecting plugin at all -- the
    environment is recorded, never sanitized away (T-1517 SCOUT).
    """
    root = _repo(tmp_path)
    _write(root, "tests/test_two.py",
           "def test_one():\n    assert True\n\n\ndef test_two():\n    assert True\n")
    _write(root, "keep_two.py",
           "def pytest_collection_modifyitems(config, items):\n"
           "    items[:] = [item for item in items if not item.nodeid.endswith('test_two')]\n")
    record = _run(perf, root, env={"PYTEST_PLUGINS": "keep_two"})
    assert record["exit_code"] == 0
    assert record["environment"]["PYTEST_PLUGINS"] == "keep_two"
    assert record["baseline"]["written"] is False
    assert "selection" in record["baseline"]["reason"]
    assert not (root / baseline_mod.BASELINE_REL).exists()


def test_truncated_inventory_cannot_establish_baseline(perf, baseline_mod, tmp_path):
    root = _repo(tmp_path)
    original = perf.subprocess.run

    def truncate(*args, **kwargs):
        result = original(*args, **kwargs)
        target = kwargs.get("env", {}).get("FASTPROMPTER_COMPLETE_PLANE_INVENTORY")
        if target:
            path = Path(target)
            payload = json.loads(path.read_text(encoding="utf-8"))
            payload["selected_nodes"].pop()
            path.write_text(json.dumps(payload), encoding="utf-8")
        return result

    perf.subprocess.run = truncate
    try:
        record = _run(perf, root)
    finally:
        perf.subprocess.run = original
    assert record["baseline"]["written"] is False
    assert "inventory" in record["baseline"]["reason"]
    assert not (root / baseline_mod.BASELINE_REL).exists()


def test_valid_record_rejects_tampering(perf, baseline_mod, tmp_path):
    root = _repo(tmp_path)
    _run(perf, root)
    path = root / baseline_mod.BASELINE_REL
    payload = json.loads(path.read_text(encoding="utf-8"))
    original = json.loads(json.dumps(payload))
    payload["source"]["head"] = "0" * 40
    path.write_text(json.dumps(payload), encoding="utf-8")
    ok, reason = baseline_mod.validate(root, payload)
    assert not ok
    assert "source" in reason
    payload = original
    payload["scope"]["counts"]["tests"] += 1
    ok, reason = baseline_mod.validate(root, payload)
    assert not ok
    assert "counts" in reason


def test_path_escape_is_rejected(perf, baseline_mod, tmp_path):
    root = _repo(tmp_path)
    _run(perf, root)
    path = root / baseline_mod.BASELINE_REL
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["junit"]["path"] = "../outside.xml"
    ok, reason = baseline_mod.validate(root, payload)
    assert not ok
    assert "path" in reason


def test_concurrent_publication_keeps_one_valid_record(perf, baseline_mod, tmp_path):
    root = _repo(tmp_path)
    _run(perf, root)
    first = (root / baseline_mod.BASELINE_REL).read_bytes()
    payload = json.loads(first)
    payload["dirty"]["concurrent.py"] = "a" * 64
    second = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode()

    script = (
        "import sys,time\n"
        "sys.path.insert(0, sys.argv[1])\n"
        "import verified_baseline as v\n"
        "with v.publication_lock(sys.argv[2]):\n"
        "    time.sleep(0.2)\n"
        "    v.write_record(sys.argv[2], __import__('json').loads(sys.argv[3]))\n")
    processes = [
        subprocess.Popen([sys.executable, "-c", script, str(TOOLS), str(root),
                          json.dumps(json.loads(first))], cwd=root),
        subprocess.Popen([sys.executable, "-c", script, str(TOOLS), str(root),
                          json.dumps(payload)], cwd=root),
    ]
    assert all(process.wait(timeout=10) == 0 for process in processes)
    survivor = (root / baseline_mod.BASELINE_REL).read_bytes()
    # Whichever writer won, the file is ONE whole payload -- never a torn or
    # interleaved record -- and its verdict matches its own content: the clean
    # payload verifies, the one carrying a non-tracked `dirty` entry does not.
    assert survivor in (first, second)
    assert json.loads(survivor)
    resolved = baseline_mod.resolve(root)
    if survivor == first:
        assert resolved.state == baseline_mod.STATE_VERIFIED
    else:
        assert resolved.state == baseline_mod.STATE_INVALID
        assert "dirty" in (resolved.reason or "")
    assert not list((root / baseline_mod.BASELINE_REL).parent.glob("*.tmp"))
