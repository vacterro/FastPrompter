"""T-1521 waves A/B — recovery ownership and lock-time transaction admission.

Two independently reproduced P0 defects are pinned here:

A. ``_withdraw_to(..., expected=None)`` treated an unknown intended digest as
   permission to restore the journal's previous bytes over an unrelated
   successor publication.
B. ``recover_interrupted_publication()`` read the run record BEFORE taking the
   publication lock, so a writer that finalized while recovery waited could
   have its COMMITTED record rewritten as REFUSED.

Every control uses the real writer and the real recovery path; only the
named boundary is patched.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import threading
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
    return _load("perf_t1521_recovery", "test_perf.py")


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
    _git(root, "config", "user.email", "t1521@example.invalid")
    _git(root, "config", "user.name", "T-1521")
    _git(root, "config", "core.autocrlf", "false")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root


def _run(perf, root: Path, *, name: str = "run") -> dict:
    return perf.execute_run(
        root, ["tests/", "tests_smoke/", "-q", "-p", "no:randomly"],
        root / ".saipen" / "evidence" / f"{name}.xml",
        scope="full", tier=3, baseline=True, timeout=120)


def _record_path(root: Path, name: str = "run") -> Path:
    return root / ".saipen" / "evidence" / f"{name}.xml.run.json"


def _record(root: Path, name: str = "run") -> dict:
    return json.loads(_record_path(root, name).read_text(encoding="utf-8"))


def _baseline_bytes(root: Path) -> bytes | None:
    try:
        return (root / vb.BASELINE_REL).read_bytes()
    except OSError:
        return None


def _journals(root: Path) -> list[Path]:
    try:
        return sorted(vb.journal_dir(root).glob("*.journal.json"))
    except OSError:
        return []


def _crash_publish(*args, **kwargs):
    raise SystemExit("crash after the journal, before the payload")


def _abandon(perf, root: Path, name: str) -> None:
    with pytest.raises(SystemExit):
        _run(perf, root, name=name)


def _write_record(path: Path, payload: dict) -> None:
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")


# ==========================================================================
# Wave A — unknown ownership never authorizes mutation
# ==========================================================================

def test_unknown_intent_cannot_restore_previous_bytes_over_a_successor(
    perf, tmp_path, monkeypatch,
):
    """The exact reported control: P in the journal, B current, no expected."""
    root = _repo(tmp_path)
    first = _run(perf, root, name="first")
    previous_bytes = _baseline_bytes(root)
    assert first["baseline"]["written"] is True

    monkeypatch.setattr(vb, "write_record", _crash_publish)
    _abandon(perf, root, "abandoned")
    monkeypatch.undo()

    # Publish B without consuming A's rollback journal.
    monkeypatch.setattr(vb, "reconcile_stale_journals", lambda *a, **k: [])
    successor = _run(perf, root, name="successor")
    monkeypatch.undo()
    assert successor["baseline"]["written"] is True
    successor_bytes = _baseline_bytes(root)
    assert successor_bytes != previous_bytes
    journal = _journals(root)[0]

    # Force the reported path: evidence re-derivation fails, expected is None.
    def broken_derivation(*args, **kwargs):
        raise ValueError("simulated missing JUnit evidence")

    monkeypatch.setattr(vb, "build_record", broken_derivation)
    outcome = perf.recover_interrupted_publication(
        root, _record_path(root, "abandoned"))

    assert outcome["state"] == vb.PUBLICATION_PENDING
    assert outcome["withdrawal"] == "none"
    assert _record(root, "abandoned")["baseline"]["state"] == "PENDING"
    assert _baseline_bytes(root) == successor_bytes
    assert journal.exists(), "unresolved rollback evidence was destroyed"
    assert vb.publication_state(root, _record(root, "successor")) == \
        vb.PUBLICATION_CURRENT


def test_no_journal_with_successor_bytes_is_left_untouched(perf, tmp_path):
    root = _repo(tmp_path)
    _run(perf, root, name="first")

    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(vb, "write_record", _crash_publish)
    _abandon(perf, root, "abandoned")
    monkeypatch.undo()
    for path in _journals(root):
        path.unlink()

    replacement = b"unrelated successor baseline\n"
    baseline = root / vb.BASELINE_REL
    baseline.parent.mkdir(parents=True, exist_ok=True)
    baseline.write_bytes(replacement)
    outcome = perf.recover_interrupted_publication(
        root, _record_path(root, "abandoned"))
    assert outcome["state"] == "REFUSED"
    assert outcome["withdrawal"] in ("unowned", "successor")
    assert baseline.read_bytes() == replacement


def test_explicitly_absent_baseline_is_distinct_from_unknown_ownership(
    perf, tmp_path,
):
    root = _repo(tmp_path)
    (root / vb.BASELINE_REL).unlink(missing_ok=True)
    outcome = perf._withdraw_to(
        root, {"state": "absent", "sha256": None, "payload": None}, None)
    assert outcome == "untouched"
    assert not (root / vb.BASELINE_REL).exists()

    # A present but unrecognized file with no expected digest is not ours.
    baseline = root / vb.BASELINE_REL
    baseline.parent.mkdir(parents=True, exist_ok=True)
    baseline.write_bytes(b"foreign\n")
    outcome = perf._withdraw_to(
        root, {"state": "absent", "sha256": None, "payload": None}, None)
    assert outcome == "unowned"
    assert baseline.read_bytes() == b"foreign\n"


def test_previous_equal_to_current_does_not_authorize_a_write(perf, tmp_path):
    root = _repo(tmp_path)
    path = root / vb.BASELINE_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"same bytes\n")
    digest = perf._digest(b"same bytes\n")
    outcome = perf._withdraw_to(
        root, {"state": "present", "sha256": digest, "payload": b"other\n"},
        None)
    assert outcome == "untouched"
    assert path.read_bytes() == b"same bytes\n"


def test_repeated_recovery_is_idempotent(perf, tmp_path, monkeypatch):
    root = _repo(tmp_path)
    monkeypatch.setattr(vb, "write_record", _crash_publish)
    _abandon(perf, root, "abandoned")
    monkeypatch.undo()

    first = perf.recover_interrupted_publication(
        root, _record_path(root, "abandoned"))
    second = perf.recover_interrupted_publication(
        root, _record_path(root, "abandoned"))
    assert first["recovered"] is True
    assert second["recovered"] is False
    assert second["state"] == vb.PUBLICATION_REFUSED
    assert _record(root, "abandoned")["baseline"] == _record(root, "abandoned")["baseline"]


def test_multiple_abandoned_transactions_preserve_the_valid_successor(
    perf, tmp_path, monkeypatch,
):
    root = _repo(tmp_path)
    monkeypatch.setattr(vb, "write_record", _crash_publish)
    monkeypatch.setattr(vb, "reconcile_stale_journals", lambda *a, **k: [])
    _abandon(perf, root, "old-a")

    def second_journal(*args, **kwargs):
        payload = json.loads(_journals(root)[0].read_text(encoding="utf-8"))
        payload["transaction_id"] = "b" * 32
        path = vb.journal_path(root, "b" * 32)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n",
                        encoding="utf-8")
        return path

    monkeypatch.setattr(vb, "write_publication_journal", second_journal)
    _abandon(perf, root, "old-b")
    monkeypatch.undo()

    assert len(_journals(root)) == 2
    successor = _run(perf, root, name="successor")
    assert successor["baseline"]["written"] is True
    successor_bytes = _baseline_bytes(root)

    outcomes = [
        perf.recover_interrupted_publication(root, _record_path(root, name))
        for name in ("old-a", "old-b")
    ]
    assert [item["state"] for item in outcomes] == ["REFUSED", "REFUSED"]
    assert _baseline_bytes(root) == successor_bytes
    assert vb.publication_state(root, _record(root, "successor")) == \
        vb.PUBLICATION_CURRENT


# ==========================================================================
# Wave B — lock-time authoritative admission
# ==========================================================================

def test_committed_finalization_during_lock_wait_is_terminal(
    perf, tmp_path, monkeypatch,
):
    """Barrier A: writer finalizes COMMITTED while recovery waits for the lock."""
    root = _repo(tmp_path)
    _run(perf, root, name="first")

    def crash_finalize(*args, **kwargs):
        raise SystemExit("crash between payload publication and finalization")

    monkeypatch.setattr(vb, "write_record", crash_finalize)
    with pytest.raises(SystemExit):
        _run(perf, root, name="transaction")
    monkeypatch.undo()

    path = _record_path(root, "transaction")
    committed = _record(root, "transaction")
    committed["baseline"] = {
        "state": "COMMITTED",
        "written": True,
        "path": vb.BASELINE_REL,
        "transaction_id": committed["baseline"]["transaction_id"],
        "tree_digest": committed["source_before"]["tree_digest"],
        "baseline_sha256": perf._digest(_baseline_bytes(root)),
        "previous_baseline_sha256": committed["baseline"].get(
            "previous_baseline_sha256"),
        "previous_baseline_state": committed["baseline"].get(
            "previous_baseline_state"),
        "committed_utc": perf._utc_now(),
    }
    _write_record(path, committed)
    before = path.read_bytes()
    baseline_before = _baseline_bytes(root)

    def finalize_while_waiting(_root, timeout=None):
        # Stand in for the writer that owns the lock at recovery entry.
        assert path.read_bytes() == before
        return _real_lock(_root, timeout=timeout)

    _real_lock = vb.publication_lock
    monkeypatch.setattr(vb, "publication_lock", finalize_while_waiting)

    def broken_derivation(*args, **kwargs):
        raise ValueError("simulated missing evidence")

    monkeypatch.setattr(vb, "build_record", broken_derivation)
    outcome = perf.recover_interrupted_publication(root, path)

    assert outcome["recovered"] is False
    assert outcome["state"] == vb.PUBLICATION_CURRENT
    assert path.read_bytes() == before, "a finalized transaction was rewritten"
    assert _baseline_bytes(root) == baseline_before
    assert vb.resolve(root).state == vb.STATE_VERIFIED


def test_change_of_transaction_identity_while_waiting_is_refused(
    perf, tmp_path, monkeypatch,
):
    """Barrier D: identity changes before recovery obtains the lock."""
    root = _repo(tmp_path)
    monkeypatch.setattr(vb, "write_record", _crash_publish)
    _abandon(perf, root, "transaction")
    monkeypatch.undo()

    path = _record_path(root, "transaction")
    before = path.read_bytes()
    baseline_before = _baseline_bytes(root)

    def replace_identity(_root, timeout=None):
        current = _record(root, "transaction")
        current["baseline"]["transaction_id"] = "f" * 32
        _write_record(path, current)
        return _real_lock(_root, timeout=timeout)

    _real_lock = vb.publication_lock
    monkeypatch.setattr(vb, "publication_lock", replace_identity)
    outcome = perf.recover_interrupted_publication(root, path)

    assert outcome["recovered"] is False
    assert outcome["state"] == vb.PUBLICATION_PENDING
    assert "transaction identity" in outcome["reason"]
    assert path.read_bytes() != before  # the other writer's new identity survived
    assert _baseline_bytes(root) == baseline_before
    assert vb.resolve(root).state == vb.STATE_UNKNOWN


def test_two_recovery_processes_cannot_both_mutate_one_transaction(
    perf, tmp_path, monkeypatch,
):
    """Barrier B: two recoveries observe the same initial PENDING record."""
    root = _repo(tmp_path)
    monkeypatch.setattr(vb, "write_record", _crash_publish)
    _abandon(perf, root, "transaction")
    monkeypatch.undo()

    path = _record_path(root, "transaction")
    original = vb.publication_lock
    entered = threading.Event()
    release = threading.Event()
    stale = path.read_text(encoding="utf-8")

    def first_lock(root_arg, timeout=None):
        # Recovery 1 holds the real lock, but a stale snapshot of the record
        # survives in memory in recovery 2 until it too obtains the lock.
        entered.set()
        assert release.wait(60)
        handle = original(root_arg, timeout=timeout)
        path.write_text(stale, encoding="utf-8")
        return handle

    monkeypatch.setattr(vb, "publication_lock", first_lock)
    errors: list[BaseException] = []
    outcomes: list[dict] = []

    def recover():
        try:
            outcomes.append(perf.recover_interrupted_publication(root, path))
        except BaseException as exc:
            errors.append(exc)

    first = threading.Thread(target=recover)
    first.start()
    assert entered.wait(30)
    second = threading.Thread(target=recover)
    second.start()
    second.join(1.0)
    assert second.is_alive(), "a second recovery entered the same transaction"
    release.set()
    first.join(60)
    second.join(60)
    monkeypatch.undo()

    assert errors == []
    assert len(outcomes) == 2
    assert sum(1 for item in outcomes if item["recovered"] is True) == 1
    assert _record(root, "transaction")["baseline"]["state"] == "REFUSED"
    assert not _journals(root)


def test_recovery_refuses_when_incomplete_evidence_follows_finalization(
    perf, tmp_path, monkeypatch,
):
    """Barrier E: a finalized record plus broken evidence is not a rollback."""
    root = _repo(tmp_path)
    _run(perf, root, name="first")

    monkeypatch.setattr(vb, "write_record", _crash_publish)
    _abandon(perf, root, "transaction")
    monkeypatch.undo()

    path = _record_path(root, "transaction")
    committed = _record(root, "transaction")
    committed["baseline"]["state"] = "COMMITTED"
    committed["baseline"]["written"] = True
    committed["baseline"]["baseline_sha256"] = perf._digest(_baseline_bytes(root))
    _write_record(path, committed)
    before = path.read_bytes()
    baseline_before = _baseline_bytes(root)

    def broken_derivation(*args, **kwargs):
        raise ValueError("evidence disappeared")

    monkeypatch.setattr(vb, "build_record", broken_derivation)
    outcome = perf.recover_interrupted_publication(root, path)

    assert outcome["recovered"] is False
    assert outcome["state"] == vb.PUBLICATION_CURRENT
    assert path.read_bytes() == before
    assert _baseline_bytes(root) == baseline_before


def test_malformed_transaction_id_refuses_without_crashing(perf, tmp_path):
    path = _record_path(tmp_path, "transaction")
    baseline = path.parent / "verified_baseline.json"
    baseline.parent.mkdir(parents=True, exist_ok=True)
    baseline.write_bytes(b"baseline\n")
    record = {
        "schema_version": 1,
        "junit_path": str(path.parent / "missing.xml"),
        "complete_plane": {"path": "missing.inventory.json"},
        "source_before": {"tree_digest": "0" * 64},
        "source_dirty": {"tracked": {}, "untracked": {}},
        "scope": {"tier": 3},
        "baseline": {
            "state": "PENDING", "written": False,
            "path": vb.BASELINE_REL, "transaction_id": "short",
        },
    }
    _write_record(path, record)
    before = path.read_bytes()
    outcome = perf.recover_interrupted_publication(tmp_path, path)
    assert outcome["recovered"] is False
    assert outcome["state"] == vb.PUBLICATION_PENDING
    assert "malformed" in outcome["reason"]
    assert path.read_bytes() == before
    assert (tmp_path / vb.BASELINE_REL).read_bytes() == b"baseline\n"
