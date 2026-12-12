"""T-1519 P1-B — atomic verification receipt publication.

The defect: `execute_run` wrote the run record with `baseline.written = true`
BEFORE the final source check under the publication lock, and only mutated the
in-memory copy when that check failed. The caller then reported `written:
false` while the durable record still claimed `true`, and a crash in the same
window left a receipt nobody could reconcile.

The controls below drive the real writer against a real temporary Git
repository. Every externally observable claim is compared with the bytes on
disk, not with the in-memory copy.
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
sys.path.insert(0, str(TOOLS))
import verified_baseline as vb  # noqa: E402


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def perf():
    return _load("perf_t1519_publication", "test_perf.py")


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
    _git(root, "config", "user.email", "t1519@example.invalid")
    _git(root, "config", "user.name", "T-1519")
    _git(root, "config", "core.autocrlf", "false")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root


def _run(perf, root: Path, *, name: str = "run", mutate=None) -> dict:
    original = perf.dirty_digests
    if mutate is not None:
        def dirty_then_mutate(*args, **kwargs):
            result = original(*args, **kwargs)
            mutate(root)
            return result

        perf.dirty_digests = dirty_then_mutate
    try:
        return perf.execute_run(
            root, ["tests/", "tests_smoke/", "-q", "-p", "no:randomly"],
            root / ".saipen" / "evidence" / f"{name}.xml",
            scope="full", tier=3, baseline=True, timeout=120)
    finally:
        perf.dirty_digests = original


def _record_on_disk(root: Path, name: str = "run") -> dict:
    path = root / ".saipen" / "evidence" / f"{name}.xml.run.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _baseline_bytes(root: Path) -> bytes | None:
    try:
        return (root / vb.BASELINE_REL).read_bytes()
    except OSError:
        return None


# ==========================================================================
# the reported defect: disk and caller must agree
# ==========================================================================

def test_refused_publication_agrees_on_disk_and_in_memory(perf, tmp_path):
    root = _repo(tmp_path)

    def mutate(repo):
        _write(repo, "src_changed.py", "CHANGED = True\n")

    record = _run(perf, root, mutate=mutate)
    assert record["source_stable"] is True
    assert record["baseline"]["written"] is False
    assert record["baseline"]["state"] == "REFUSED"
    assert "publication" in record["baseline"]["reason"]
    durable = _record_on_disk(root)["baseline"]
    assert durable == record["baseline"]
    assert durable["written"] is False
    assert durable["state"] == "REFUSED"
    assert _baseline_bytes(root) is None
    assert vb.resolve(root).state == vb.STATE_UNKNOWN


def test_committed_publication_is_durable_and_current(perf, tmp_path):
    root = _repo(tmp_path)
    record = _run(perf, root)
    assert record["baseline"]["written"] is True, record["baseline"]
    durable = _record_on_disk(root)["baseline"]
    assert durable == record["baseline"]
    assert durable["state"] == "COMMITTED"
    assert durable["baseline_sha256"] == vb._digest((root / vb.BASELINE_REL).read_bytes())
    assert durable["tree_digest"] == record["source_before"]["tree_digest"]
    assert vb.publication_state(root, _record_on_disk(root)) == vb.PUBLICATION_CURRENT
    assert vb.resolve(root).state == vb.STATE_VERIFIED


def test_the_whole_returned_record_matches_the_durable_record(perf, tmp_path):
    root = _repo(tmp_path)
    record = _run(perf, root)
    durable = _record_on_disk(root)
    assert durable["baseline"] == record["baseline"]
    assert durable["source_dirty"] == record["source_dirty"]
    assert vb.record_facts_digest(durable) == vb.record_facts_digest(record)


# ==========================================================================
# a rejected run never inherits (or destroys) an older valid baseline
# ==========================================================================

def test_old_baseline_survives_a_refused_new_run(perf, tmp_path):
    root = _repo(tmp_path)
    first = _run(perf, root, name="first")
    assert first["baseline"]["written"] is True
    first_bytes = _baseline_bytes(root)

    def mutate(repo):
        _write(repo, "src_changed.py", "CHANGED = True\n")

    second = _run(perf, root, name="second", mutate=mutate)
    assert second["baseline"]["written"] is False
    assert second["baseline"]["previous_baseline_sha256"] == vb._digest(first_bytes)
    assert _baseline_bytes(root) == first_bytes
    assert vb.publication_state(root, _record_on_disk(root, "second")) == \
        vb.PUBLICATION_REFUSED
    resolved = vb.resolve(root)
    assert resolved.state == vb.STATE_VERIFIED
    assert resolved.tree_digest == first["source_before"]["tree_digest"]


def test_a_successor_publication_supersedes_the_earlier_record(perf, tmp_path):
    root = _repo(tmp_path)
    first = _run(perf, root, name="first")
    second = _run(perf, root, name="second")
    assert first["baseline"]["written"] is True
    assert second["baseline"]["written"] is True
    assert first["baseline"]["baseline_sha256"] != second["baseline"]["baseline_sha256"]
    assert vb.publication_state(root, _record_on_disk(root, "first")) == \
        vb.PUBLICATION_SUPERSEDED
    assert vb.publication_state(root, _record_on_disk(root, "second")) == \
        vb.PUBLICATION_CURRENT
    assert vb.resolve(root).state == vb.STATE_VERIFIED


# ==========================================================================
# crash recovery of an interrupted two-phase transaction
# ==========================================================================

def test_pending_record_is_recovered_as_committed(perf, tmp_path):
    root = _repo(tmp_path)
    record = _run(perf, root)
    assert record["baseline"]["written"] is True
    record_path = root / ".saipen" / "evidence" / "run.xml.run.json"

    # Simulate a crash after the baseline was published but before the record
    # was finalized: the facts stay, only the publication block is PENDING.
    durable = json.loads(record_path.read_text(encoding="utf-8"))
    durable["baseline"] = {
        "state": "PENDING",
        "written": False,
        "path": vb.BASELINE_REL,
        "tree_digest": record["source_before"]["tree_digest"],
        "previous_baseline_sha256": None,
    }
    record_path.write_text(
        json.dumps(durable, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    assert vb.validate(root, json.loads(
        (root / vb.BASELINE_REL).read_text(encoding="utf-8")))[0] is False

    outcome = perf.recover_interrupted_publication(root, record_path)
    assert outcome["state"] == "COMMITTED"
    assert outcome["recovered"] is True
    healed = json.loads(record_path.read_text(encoding="utf-8"))
    assert healed["baseline"]["state"] == "COMMITTED"
    assert healed["baseline"]["recovered"] is True
    assert vb.publication_state(root, healed) == vb.PUBLICATION_CURRENT
    assert vb.resolve(root).state == vb.STATE_VERIFIED


def test_interrupted_before_commit_is_rolled_back(perf, tmp_path, monkeypatch):
    root = _repo(tmp_path)

    def crash(*args, **kwargs):
        raise SystemExit("simulated crash inside the publication transaction")

    monkeypatch.setattr(vb, "write_record", crash)
    with pytest.raises(SystemExit):
        _run(perf, root)
    monkeypatch.undo()

    record_path = root / ".saipen" / "evidence" / "run.xml.run.json"
    pending = json.loads(record_path.read_text(encoding="utf-8"))
    assert pending["baseline"]["state"] == "PENDING"
    assert vb.resolve(root).state == vb.STATE_UNKNOWN

    outcome = perf.recover_interrupted_publication(root, record_path)
    assert outcome["state"] == "REFUSED"
    refused = json.loads(record_path.read_text(encoding="utf-8"))
    assert refused["baseline"]["state"] == "REFUSED"
    assert _baseline_bytes(root) is None
    assert vb.resolve(root).state == vb.STATE_UNKNOWN


def test_rollback_restores_the_previous_baseline_after_a_crash(perf, tmp_path):
    root = _repo(tmp_path)
    first = _run(perf, root, name="first")
    assert first["baseline"]["written"] is True
    first_bytes = _baseline_bytes(root)

    original = vb.write_record

    def crash(*args, **kwargs):
        raise SystemExit("simulated crash inside the publication transaction")

    vb.write_record = crash
    try:
        with pytest.raises(SystemExit):
            _run(perf, root, name="second")
    finally:
        vb.write_record = original

    record_path = root / ".saipen" / "evidence" / "second.xml.run.json"
    assert json.loads(record_path.read_text(encoding="utf-8"))["baseline"]["state"] \
        == "PENDING"
    # Nothing was published, so the previous baseline is still there.
    assert _baseline_bytes(root) == first_bytes

    outcome = perf.recover_interrupted_publication(root, record_path)
    assert outcome["state"] == "REFUSED"
    assert _baseline_bytes(root) == first_bytes
    assert vb.resolve(root).state == vb.STATE_VERIFIED


# ==========================================================================
# publication failures and post-publication source movement
# ==========================================================================

def test_failed_write_refuses_and_keeps_the_previous_baseline(perf, tmp_path):
    root = _repo(tmp_path)
    first = _run(perf, root, name="first")
    first_bytes = _baseline_bytes(root)

    original = vb.write_record

    def broken(*args, **kwargs):
        raise OSError("disk full")

    vb.write_record = broken
    try:
        second = _run(perf, root, name="second")
    finally:
        vb.write_record = original
    assert second["baseline"]["written"] is False
    assert second["baseline"]["state"] == "REFUSED"
    assert "publication failed" in second["baseline"]["reason"]
    assert _record_on_disk(root, "second")["baseline"] == second["baseline"]
    assert _baseline_bytes(root) == first_bytes
    assert vb.resolve(root).tree_digest == first["source_before"]["tree_digest"]


def test_source_change_immediately_after_publication_is_withdrawn(perf, tmp_path):
    root = _repo(tmp_path)
    _run(perf, root, name="first")
    first_bytes = _baseline_bytes(root)

    original = vb.write_record

    def write_then_mutate(*args, **kwargs):
        written = original(*args, **kwargs)
        _write(root, "src_changed.py", "CHANGED = True\n")
        return written

    vb.write_record = write_then_mutate
    try:
        second = _run(perf, root, name="second")
    finally:
        vb.write_record = original

    assert second["baseline"]["written"] is False
    assert second["baseline"]["state"] == "REFUSED"
    assert "immediately after" in second["baseline"]["reason"]
    # The transaction was withdrawn: the previous baseline came back intact.
    assert _baseline_bytes(root) == first_bytes
    assert vb.publication_state(root, _record_on_disk(root, "first")) == \
        vb.PUBLICATION_CURRENT
    assert _record_on_disk(root, "second")["baseline"] == second["baseline"]


# ==========================================================================
# concurrent writers
# ==========================================================================

CONCURRENT = """
import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import test_perf as perf
root = Path(sys.argv[2])
record = perf.execute_run(
    root, ["tests/", "tests_smoke/", "-q", "-p", "no:randomly"],
    root / ".saipen" / "evidence" / (sys.argv[3] + ".xml"),
    scope="full", tier=3, baseline=True, timeout=180)
print(json.dumps(record["baseline"]))
"""


def test_concurrent_writers_leave_one_current_baseline(perf, tmp_path):
    root = _repo(tmp_path)
    report_dir = root / ".saipen" / "evidence"
    processes = [
        subprocess.Popen(
            [sys.executable, "-c", CONCURRENT, str(TOOLS), str(root), name],
            cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for name in ("alpha", "beta")
    ]
    results = [process.communicate(timeout=240) for process in processes]
    for process, (stdout, stderr) in zip(processes, results):
        assert process.returncode == 0, (stdout, stderr)
        outcome = json.loads(stdout.strip().splitlines()[-1])
        assert outcome["written"] is True, outcome

    states = {
        name: vb.publication_state(
            root, json.loads((report_dir / f"{name}.xml.run.json").read_text(
                encoding="utf-8")))
        for name in ("alpha", "beta")
    }
    assert states == {"alpha": vb.PUBLICATION_SUPERSEDED,
                      "beta": vb.PUBLICATION_CURRENT} or states == {
        "alpha": vb.PUBLICATION_CURRENT,
        "beta": vb.PUBLICATION_SUPERSEDED,
    }, states
    assert vb.resolve(root).state == vb.STATE_VERIFIED
    # No torn or stale transaction artifacts survive a clean transaction.
    assert not list(report_dir.glob("*.tmp"))
    assert not (root / vb.BASELINE_JOURNAL_REL).exists()
