"""T-1520 P0 — the baseline publication transaction is atomic end to end.

THE REPORTED DEFECT
`execute_run` published the baseline inside the publication lock, then LEFT
the lock before it wrote the final COMMITTED record and before it deleted the
rollback journal. Two consequences, both real:

  * writer A could release the lock, writer B could enter and write its own
    journal, and then A could delete that shared journal on its way out;
  * `recover_interrupted_publication` took no lock at all, so it could run
    against an active writer or restore a stale journal over a newer commit.

The controls here pause a REAL writer at every publication boundary with a
threading barrier. Nothing depends on a race showing up by luck: each test
deterministically enters the window the old code left open.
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
    return _load("perf_t1520_transaction", "test_perf.py")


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
    _git(root, "config", "user.email", "t1520@example.invalid")
    _git(root, "config", "user.name", "T-1520")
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


def _record_on_disk(root: Path, name: str = "run") -> dict:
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


# ==========================================================================
# the reported interleaving: A must not delete B's journal
# ==========================================================================

def test_a_finishing_writer_never_deletes_a_successors_journal(
    perf, tmp_path, monkeypatch,
):
    """The exact reported race, without relying on timing.

    Writer B's journal is created while A is INSIDE its transaction (after A's
    own reconciliation sweep and before A's cleanup). A may only delete its
    own journal.
    """
    root = _repo(tmp_path)
    foreign = vb.journal_path(root, "b" * 32)
    original = vb.write_publication_journal

    def journal_and_inject(*args, **kwargs):
        path = original(*args, **kwargs)
        if not foreign.exists():
            foreign.parent.mkdir(parents=True, exist_ok=True)
            foreign.write_text(
                json.dumps({
                    "schema": vb.JOURNAL_SCHEMA,
                    "transaction_id": "b" * 32,
                    "target": vb.BASELINE_REL,
                    "expected_baseline_sha256": "0" * 64,
                    "tree_digest": None,
                    "previous": {"state": "absent", "sha256": None,
                                 "payload_b64": None},
                }, indent=2, sort_keys=True) + "\n",
                encoding="utf-8")
        return path

    monkeypatch.setattr(vb, "write_publication_journal", journal_and_inject)
    record = _run(perf, root)
    assert record["baseline"]["state"] == "COMMITTED"
    # A removed only the journal it owned.
    assert foreign.exists(), "the finishing writer deleted a successor's journal"
    own = [path for path in _journals(root) if not path.name.startswith("b" * 32)]
    assert own == []


def test_the_lock_is_still_held_after_the_payload_is_published(
    perf, tmp_path, monkeypatch,
):
    """The precise defect: the lock used to be released right after publish.

    The barrier sits where the old code had already left the lock: while the
    final COMMITTED record is being written. A successor must not be able to
    establish its own rollback intent at that moment.
    """
    root = _repo(tmp_path)
    original = perf._write_json
    finalizing = threading.Event()
    release = threading.Event()

    def blocking_finalize(path, payload):
        block = payload.get("baseline") if isinstance(payload, dict) else None
        if isinstance(block, dict) and block.get("state") == "COMMITTED":
            finalizing.set()
            assert release.wait(120)
        return original(path, payload)

    monkeypatch.setattr(perf, "_write_json", blocking_finalize)
    errors: list[BaseException] = []

    def worker():
        try:
            _run(perf, root)
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    try:
        assert finalizing.wait(60), "the writer never reached finalization"
        with pytest.raises(vb.PublicationLockTimeout):
            with vb.publication_lock(root, timeout=0.3):
                pass
    finally:
        release.set()
        thread.join(180)
    assert errors == []
    assert not thread.is_alive()


def test_a_second_writer_cannot_enter_until_the_first_transaction_ends(
    perf, tmp_path, monkeypatch,
):
    root = _repo(tmp_path)
    original = vb.write_record
    published = threading.Event()
    release = threading.Event()

    def publish_and_wait(*args, **kwargs):
        written = original(*args, **kwargs)
        published.set()
        assert release.wait(120)
        return written

    monkeypatch.setattr(vb, "write_record", publish_and_wait)
    results: dict[str, dict] = {}
    errors: list[BaseException] = []

    def worker(name: str):
        try:
            results[name] = _run(perf, root, name=name)
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    first = threading.Thread(target=worker, args=("alpha",))
    first.start()
    assert published.wait(60)

    second = threading.Thread(target=worker, args=("beta",))
    second.start()
    # Beta is inside its transaction only if the lock leaked; it must still be
    # waiting after a full second.
    second.join(1.0)
    assert second.is_alive(), "a second writer entered an unfinished transaction"

    release.set()
    first.join(180)
    second.join(180)
    monkeypatch.setattr(vb, "write_record", original)

    assert errors == []
    assert results["alpha"]["baseline"]["written"] is True
    assert results["beta"]["baseline"]["written"] is True
    states = {
        name: vb.publication_state(root, _record_on_disk(root, name))
        for name in ("alpha", "beta")
    }
    assert sorted(states.values()) == [
        vb.PUBLICATION_CURRENT, vb.PUBLICATION_SUPERSEDED]
    assert _journals(root) == []
    assert not vb.journal_path(root).exists()


# ==========================================================================
# bounded lock acquisition
# ==========================================================================

def test_a_writer_that_cannot_take_the_lock_refuses_truthfully(
    perf, tmp_path, monkeypatch,
):
    root = _repo(tmp_path)
    monkeypatch.setattr(vb, "PUBLICATION_LOCK_TIMEOUT", 0.2)
    with vb.publication_lock(root):
        record = _run(perf, root)
    assert record["baseline"]["state"] == "REFUSED"
    assert "publication lock" in record["baseline"]["reason"]
    assert _record_on_disk(root)["baseline"] == record["baseline"]
    assert vb.resolve(root).state == vb.STATE_UNKNOWN


# ==========================================================================
# crash at every publication boundary
# ==========================================================================

def _crash_journal(*args, **kwargs):
    raise SystemExit("crash before the rollback intent exists")


def _crash_publish(*args, **kwargs):
    raise SystemExit("crash after the journal, before the payload")


def test_crash_before_any_intent_leaves_nothing_to_recover(perf, tmp_path, monkeypatch):
    root = _repo(tmp_path)
    monkeypatch.setattr(vb, "write_publication_journal", _crash_journal)
    with pytest.raises(SystemExit):
        _run(perf, root)
    monkeypatch.undo()

    assert _journals(root) == []
    assert _baseline_bytes(root) is None
    assert _record_on_disk(root)["baseline"]["state"] == "PENDING"

    outcome = perf.recover_interrupted_publication(root, _record_path(root))
    assert outcome["state"] == "REFUSED"
    assert outcome["withdrawal"] == "untouched"
    assert _baseline_bytes(root) is None
    assert vb.resolve(root).state == vb.STATE_UNKNOWN


def test_crash_after_the_journal_and_before_the_payload_rolls_back(
    perf, tmp_path, monkeypatch,
):
    root = _repo(tmp_path)
    first = _run(perf, root, name="first")
    first_bytes = _baseline_bytes(root)
    assert first["baseline"]["written"] is True

    monkeypatch.setattr(vb, "write_record", _crash_publish)
    with pytest.raises(SystemExit):
        _run(perf, root, name="second")
    monkeypatch.undo()

    assert len(_journals(root)) == 1
    assert _baseline_bytes(root) == first_bytes

    outcome = perf.recover_interrupted_publication(
        root, _record_path(root, "second"))
    assert outcome["state"] == "REFUSED"
    assert outcome["withdrawal"] == "untouched"
    assert _baseline_bytes(root) == first_bytes
    assert _journals(root) == []
    assert vb.resolve(root).state == vb.STATE_VERIFIED


def test_crash_after_the_payload_and_before_the_record_finalizes_commits(
    perf, tmp_path, monkeypatch,
):
    root = _repo(tmp_path)
    original = perf._write_json

    def crash_on_commit(path, payload):
        if isinstance(payload, dict):
            block = payload.get("baseline") or {}
            if block.get("state") == "COMMITTED":
                raise SystemExit("crash before the COMMITTED record was written")
        return original(path, payload)

    monkeypatch.setattr(perf, "_write_json", crash_on_commit)
    with pytest.raises(SystemExit):
        _run(perf, root)
    monkeypatch.undo()

    assert _record_on_disk(root)["baseline"]["state"] == "PENDING"
    assert len(_journals(root)) == 1
    assert _baseline_bytes(root) is not None

    outcome = perf.recover_interrupted_publication(root, _record_path(root))
    assert outcome["state"] == "COMMITTED"
    assert _journals(root) == []
    assert vb.publication_state(root, _record_on_disk(root)) == vb.PUBLICATION_CURRENT
    assert vb.resolve(root).state == vb.STATE_VERIFIED


def test_crash_after_the_record_finalizes_leaves_only_a_committed_journal(
    perf, tmp_path, monkeypatch,
):
    root = _repo(tmp_path)

    def crash_cleanup(*args, **kwargs):
        raise SystemExit("crash before the journal was deleted")

    monkeypatch.setattr(vb, "delete_publication_journal", crash_cleanup)
    with pytest.raises(SystemExit):
        _run(perf, root)
    monkeypatch.undo()

    assert _record_on_disk(root)["baseline"]["state"] == "COMMITTED"
    stale = _journals(root)
    assert len(stale) == 1

    # The record is final, so recovery reports it as such and the next writer
    # reconciles the orphan journal instead of restoring anything.
    assert perf.recover_interrupted_publication(root, _record_path(root))[
        "recovered"] is False
    with vb.publication_lock(root):
        outcomes = vb.reconcile_stale_journals(root)
    assert [item["outcome"] for item in outcomes] == [vb.JOURNAL_COMMITTED]
    assert _journals(root) == []


# ==========================================================================
# recovery never races a writer and never resurrects stale state
# ==========================================================================

def test_recovery_waits_for_the_publication_lock(perf, tmp_path, monkeypatch):
    root = _repo(tmp_path)
    original = vb.write_record
    published = threading.Event()
    release = threading.Event()

    def publish_and_wait(*args, **kwargs):
        written = original(*args, **kwargs)
        published.set()
        assert release.wait(120)
        return written

    monkeypatch.setattr(vb, "write_record", publish_and_wait)
    errors: list[BaseException] = []

    def worker():
        try:
            _run(perf, root)
        except BaseException as exc:  # pragma: no cover - reported below
            errors.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    assert published.wait(60)
    try:
        outcome = perf.recover_interrupted_publication(
            root, _record_path(root), timeout=0.3)
        assert outcome["recovered"] is False
        assert outcome["state"] == "PENDING"
        assert "publication lock" in outcome["reason"]
        # The in-flight transaction was NOT touched by the recovery attempt.
        assert _record_on_disk(root)["baseline"]["state"] == "PENDING"
    finally:
        release.set()
        thread.join(180)
    assert errors == []
    assert perf.recover_interrupted_publication(root, _record_path(root))[
        "state"] in ("COMMITTED", vb.PUBLICATION_CURRENT)


def test_recovery_after_a_successor_committed_keeps_the_successor(
    perf, tmp_path, monkeypatch,
):
    root = _repo(tmp_path)
    monkeypatch.setattr(vb, "write_record", _crash_publish)
    with pytest.raises(SystemExit):
        _run(perf, root, name="abandoned")
    monkeypatch.undo()
    assert _record_on_disk(root, "abandoned")["baseline"]["state"] == "PENDING"

    successor = _run(perf, root, name="successor")
    assert successor["baseline"]["written"] is True
    successor_bytes = _baseline_bytes(root)

    outcome = perf.recover_interrupted_publication(
        root, _record_path(root, "abandoned"))
    assert outcome["state"] == "REFUSED"
    assert outcome["withdrawal"] == "successor"
    assert _baseline_bytes(root) == successor_bytes
    assert vb.publication_state(root, _record_on_disk(root, "successor")) == \
        vb.PUBLICATION_CURRENT
    assert vb.resolve(root).state == vb.STATE_VERIFIED


# ==========================================================================
# damaged rollback state is reported, never applied
# ==========================================================================

def test_a_corrupt_journal_is_never_applied(perf, tmp_path, monkeypatch):
    root = _repo(tmp_path)
    first = _run(perf, root, name="first")
    first_bytes = _baseline_bytes(root)
    assert first["baseline"]["written"] is True

    monkeypatch.setattr(vb, "write_record", _crash_publish)
    with pytest.raises(SystemExit):
        _run(perf, root, name="second")
    monkeypatch.undo()

    journal = _journals(root)[0]
    journal.write_bytes(b"{not json at all")
    assert vb.read_publication_journal(journal) is None

    outcome = perf.recover_interrupted_publication(
        root, _record_path(root, "second"))
    assert outcome["state"] == "REFUSED"
    assert outcome["withdrawal"] == "untouched"
    assert _baseline_bytes(root) == first_bytes
    assert vb.resolve(root).state == vb.STATE_VERIFIED


def test_a_journal_whose_bytes_do_not_match_its_digest_is_rejected(tmp_path):
    root = _repo(tmp_path)
    journal = vb.write_publication_journal(
        root, "c" * 32,
        previous={"state": "present", "sha256": "0" * 64,
                  "payload": b"not the previous baseline"},
        expected_baseline_sha256="1" * 64,
        tree_digest="2" * 64)
    assert vb.read_publication_journal(journal) is None


def test_a_missing_journal_cannot_restore_or_delete_anything(
    perf, tmp_path, monkeypatch,
):
    root = _repo(tmp_path)
    first = _run(perf, root, name="first")
    first_bytes = _baseline_bytes(root)
    assert first["baseline"]["written"] is True

    monkeypatch.setattr(vb, "write_record", _crash_publish)
    with pytest.raises(SystemExit):
        _run(perf, root, name="second")
    monkeypatch.undo()

    for path in _journals(root):
        path.unlink()

    outcome = perf.recover_interrupted_publication(
        root, _record_path(root, "second"))
    assert outcome["state"] == "REFUSED"
    assert outcome["withdrawal"] == "untouched"
    assert _baseline_bytes(root) == first_bytes
    assert vb.resolve(root).state == vb.STATE_VERIFIED


# ==========================================================================
# an unreadable predecessor is refused, not mistaken for "no baseline"
# ==========================================================================

def test_an_unreadable_previous_baseline_refuses_the_transaction(perf, tmp_path):
    root = _repo(tmp_path)
    # A directory where the baseline belongs: it exists, and it cannot be read.
    (root / vb.BASELINE_REL).mkdir(parents=True)

    record = _run(perf, root)
    assert record["baseline"]["state"] == "REFUSED"
    assert record["baseline"]["written"] is False
    assert "cannot be read" in record["baseline"]["reason"]
    assert record["baseline"]["previous_baseline_state"] == "unreadable"
    assert _record_on_disk(root)["baseline"] == record["baseline"]
    # The unreadable predecessor was NOT deleted or replaced.
    assert (root / vb.BASELINE_REL).is_dir()


# ==========================================================================
# a clean transaction leaves no rollback state behind
# ==========================================================================

def test_a_clean_transaction_removes_its_own_journal_and_locks_alone(
    perf, tmp_path,
):
    root = _repo(tmp_path)
    record = _run(perf, root)
    assert record["baseline"]["state"] == "COMMITTED"
    assert record["baseline"]["transaction_id"]
    assert _journals(root) == []
    assert not vb.journal_path(root).exists()
    assert not list((root / vb.BASELINE_REL).parent.glob("*.tmp"))


# ==========================================================================
# disk-full / permission / interrupted writes refuse truthfully
# ==========================================================================

def test_a_failed_intent_write_refuses_without_a_half_transaction(
    perf, tmp_path, monkeypatch,
):
    root = _repo(tmp_path)
    first = _run(perf, root, name="first")
    first_bytes = _baseline_bytes(root)
    assert first["baseline"]["written"] is True

    def no_space(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(vb, "write_publication_journal", no_space)
    second = _run(perf, root, name="second")

    assert second["baseline"]["state"] == "REFUSED"
    assert "baseline publication failed" in second["baseline"]["reason"]
    assert "nothing was published" in second["baseline"]["reason"]
    assert _baseline_bytes(root) == first_bytes
    assert _record_on_disk(root, "second")["baseline"] == second["baseline"]
    assert vb.resolve(root).state == vb.STATE_VERIFIED


def test_a_failed_finalize_withdraws_the_published_bytes(
    perf, tmp_path, monkeypatch,
):
    root = _repo(tmp_path)
    _run(perf, root, name="first")
    first_bytes = _baseline_bytes(root)
    original = perf._write_json

    def denied(path, payload):
        block = payload.get("baseline") if isinstance(payload, dict) else None
        if isinstance(block, dict) and block.get("state") == "COMMITTED":
            raise OSError(13, "Permission denied")
        return original(path, payload)

    monkeypatch.setattr(perf, "_write_json", denied)
    second = _run(perf, root, name="second")
    monkeypatch.setattr(perf, "_write_json", original)

    assert second["baseline"]["state"] == "REFUSED"
    assert "withdrawn" in second["baseline"]["reason"]
    assert _baseline_bytes(root) == first_bytes
    assert _journals(root) == []
    assert vb.resolve(root).state == vb.STATE_VERIFIED
