"""T-1511 — the verified baseline: the last source-bound verification record.

WHY THIS EXISTS
A verification planner must know WHICH source state was last verified. Reading
`git status` alone cannot see changes already committed after that state, so as
soon as another file is dirty the planner used to treat the dirty files as the
whole change set and forget the committed, unverified source. The user then
got a green focused run that excluded the earlier repair.

WHAT ESTABLISHES A BASELINE
Only a COMPLETE-PLANE pytest PASS that is
  * bound to an exact source identity (HEAD + index + worktree + untracked
    content = `tree_digest`),
  * attributed through its immutable run record (XML hash matches, the tree did
    not move during the run), and
  * executed without any selector (`-k`, `-m`, `--deselect`, `--ignore`, ...)
    and over every test root that exists in the repository,
can become the automatic baseline. HEAD is never a baseline because it is
recent; a commit is not a verification. A focused or partial PASS is recorded
as history but is NOT usable for change discovery: it proves only its
selection, and calling its tree "verified" would repeat the same bypass one
level up (T-1511 P1-E).

DIRTY VERIFIED TREES
A Git commit alone cannot describe a tree that was verified with uncommitted
edits. The record therefore carries the digests of every path that differed
from HEAD at verification time (`dirty`) and of every untracked file
(`untracked`). The planner compares the current bytes against those digests, so
an edit on top of a dirty verified tree, or a reverted dirty file, stays in
scope.

EXACT IDENTITY (T-1519)
A base-function count is not proof that the same parameter cases ran: pytest
renders `test_variant[expected]` and `test_variant[wrong]` as the same function
name. The inventory therefore keeps the whole node id, and the JUnit
`classname`/`name` pair of every case is reconstructed with pytest's own
splitting rule (`mangle_test_address`: partition at the first `[`, then split
`::`) and compared as an exact multiset. In addition the pytest plugin writes
an executed-node log from the runtest protocol; the executed multiset must
equal the frozen selected multiset, so a collection-only session can never
claim execution and a consistently rewritten inventory + JUnit pair is still
caught by the third, independently authenticated artifact.

SAFETY
Absent, unreadable or contradictory evidence never fails open: the planner
reports `BASELINE_UNKNOWN` (or `BASELINE_INVALID` with the exact reason) and
treats a dirty-only selection as a diagnostic, not a complete change set.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
import uuid
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

SCHEMA_VERSION = 2
KIND = "verified-baseline"
BASELINE_REL = ".saipen/evidence/verified_baseline.json"
#: Pre-T-1520 shared rollback journal. Still recognised on disk so a leftover
#: from the old single-journal protocol is reported instead of ignored, but no
#: writer creates it any more: one file cannot be owned by two transactions.
BASELINE_JOURNAL_REL = BASELINE_REL + ".previous"
#: Per-transaction rollback journals. Each file is owned by exactly one
#: publication, so a finishing writer can never delete a successor's rollback
#: state (T-1520 P0).
BASELINE_JOURNAL_DIR_REL = BASELINE_REL + ".journal"
JOURNAL_SCHEMA = 1
#: Bounded publication-lock acquisition. A writer that cannot get the lock in
#: this window refuses truthfully instead of hanging forever.
PUBLICATION_LOCK_TIMEOUT = 120.0
PUBLICATION_LOCK_POLL = 0.05
INVENTORY_SCHEMA = 2
OUTCOME_SCHEMA = 2
EXECUTED_SCHEMA = 2
JUNIT_IDENTITY_SCHEME = "pytest-junit-xunit2-pairs-v1"
TEST_ROOTS = ("tests", "tests_smoke")
#: Selection switches are rejected in public admission. The canonical runner
#: also enforces the effective pytest state in-process; this table protects
#: stored records and callers that inspect a command without executing it.
SELECTOR_FLAGS = (
    "-k", "-m", "--deselect", "--ignore", "--ignore-glob", "--lf", "--last-failed",
    "--ff", "--failed-first", "--sw", "--stepwise", "--co", "--collect-only",
    "--maxfail", "-x", "--setup-only", "--setup-plan", "--collect-in-virtualenv",
)
COMPLETE_PLANE_MODULE = "pytest_complete_plane"
COMPLETE_PLANE_INVENTORY_ENV = "FASTPROMPTER_COMPLETE_PLANE_INVENTORY"
_HEX64 = set("0123456789abcdef")
_TRANSACTION_ID_LENGTH = 32
_PREVIOUS_STATES = ("present", "absent")


def _is_transaction_id(value) -> bool:
    """A journal filename is part of its ownership proof: reject path syntax."""
    return (
        isinstance(value, str) and len(value) == _TRANSACTION_ID_LENGTH
        and set(value.lower()) <= _HEX64
    )

STATE_EXPLICIT = "EXPLICIT"
STATE_VERIFIED = "VERIFIED"
STATE_UNKNOWN = "UNKNOWN"
STATE_INVALID = "INVALID"


def _digest(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8", "surrogateescape")
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str | None:
    try:
        return _digest(path.read_bytes())
    except (OSError, ValueError, TypeError):
        return None


def _is_hex64(value) -> bool:
    return isinstance(value, str) and len(value) == 64 and set(value.lower()) <= _HEX64


def _relative(value, root: Path) -> str | None:
    """A project-relative POSIX path for `value`, or None when it escapes."""
    try:
        if not isinstance(value, (str, os.PathLike)) or not str(value):
            return None
        path = Path(value)
        candidate = path if path.is_absolute() else root / path
        rel = candidate.resolve().relative_to(root.resolve())
    except (OSError, RuntimeError, ValueError, TypeError):
        return None
    return rel.as_posix()


# ==========================================================================
# complete-plane command shape
# ==========================================================================

def command_tail(command: list[str]) -> list[str]:
    """The pytest arguments of `[python, -m, pytest, *tail]` (or [])."""
    args = [str(token) for token in command]
    for index in range(len(args) - 2):
        if args[index] == "-m" and args[index + 1] == "pytest":
            return args[index + 2:]
        if args[index].endswith("pytest") and not args[index].startswith("-"):
            return args[index + 1:]
    return []


def complete_plane_problem(root: Path, command: list[str], *, strict: bool = False) -> str | None:
    """Why this command is not the complete test plane (or None when it is).

    Literal screening intentionally remains available for old callers. A
    VERIFIED record additionally requires strict canonical runner proof; argv
    alone cannot expose environment, configuration or plugin deselection.
    """
    if not isinstance(command, (list, tuple)) or not all(
            isinstance(token, str) for token in command):
        return "the command is not a string argv list"
    tail = command_tail(command)
    if not tail:
        return "the command does not name a pytest invocation"
    normalized = {token.replace("\\", "/").rstrip("/") for token in tail
                  if not token.startswith("-")}
    required = [name for name in TEST_ROOTS if (root / name).is_dir()]
    if not required:
        return f"no declared test root exists under {root}"
    for name in required:
        if name not in normalized:
            return f"the command does not run the {name}/ root"
    for index, token in enumerate(tail):
        name = token.split("=", 1)[0]
        if name in SELECTOR_FLAGS:
            return f"a complete-plane run cannot carry the selector {token}"
        if name == "-p" and index + 1 < len(tail) and tail[index + 1].split("=", 1)[0] in (
                COMPLETE_PLANE_MODULE, "no:" + COMPLETE_PLANE_MODULE):
            if tail[index + 1] != COMPLETE_PLANE_MODULE:
                return "the complete-plane inventory plugin is disabled"
        if name == "--rootdir":
            value = (token.split("=", 1)[1] if "=" in token
                     else tail[index + 1] if index + 1 < len(tail) else None)
            if value is None or Path(value).resolve() != Path(root).resolve():
                return "the complete-plane root directory is not the project root"
    if strict:
        return canonical_command_problem(root, command)
    return None


def command_roots(root: Path) -> list[str]:
    """The test roots that exist in this repository, in canonical order."""
    return [name for name in TEST_ROOTS if (root / name).is_dir()]


def _positional_paths(tail: list[str]) -> list[str]:
    """Positional test paths in a pytest argv tail (option values skipped)."""
    out: list[str] = []
    index = 0
    while index < len(tail):
        token = tail[index]
        if token in ("-p", "--rootdir"):
            index += 2
            continue
        if token.startswith("-p") and token != "-p":
            index += 1
            continue
        if not token.startswith("-"):
            out.append(token.replace("\\", "/").rstrip("/"))
        index += 1
    return out


def canonical_command_problem(root: Path, command: list[str]) -> str | None:
    """Require the canonical observable invocation, not an emulated argv shape.

    The canonical shape is a plain pytest invocation of every existing test
    root with exactly one complete-plane inventory plugin and a root directory
    pinned to this repository. That is what makes the inventory produced by
    the SAME process reconcilable with the JUnit it wrote: rootdir resolution,
    the plugin and the selected files are then fixed by the command rather
    than guessed from the caller's working directory (T-1517 SCOUT).
    """
    tail = command_tail(command)
    if not tail:
        return "the command is not a canonical complete-plane invocation"
    required = command_roots(root)
    if not required:
        return f"no declared test root exists under {root}"
    positional = _positional_paths(tail)
    for name in required:
        if name not in positional:
            return f"the canonical command does not run the {name}/ root"
    for token in positional:
        if token not in required:
            return "the canonical command carries a test path outside the declared roots"
    plugin_loads = []
    index = 0
    while index < len(tail):
        token = tail[index]
        if token == "-p" and index + 1 < len(tail):
            plugin_loads.append(tail[index + 1])
            index += 2
            continue
        if token.startswith("-p") and token != "-p":
            plugin_loads.append(token[2:].lstrip("="))
        index += 1
    if plugin_loads.count(COMPLETE_PLANE_MODULE) != 1:
        return "the command must load exactly one complete-plane inventory plugin"
    roots_pinned = False
    index = 0
    while index < len(tail):
        token = tail[index]
        value = None
        if token == "--rootdir" and index + 1 < len(tail):
            value = tail[index + 1]
            index += 2
        elif token.startswith("--rootdir="):
            value = token.split("=", 1)[1]
            index += 1
        else:
            index += 1
        if value is not None:
            if roots_pinned or Path(value).resolve() != Path(root).resolve():
                return "the canonical command does not pin the root directory to the project"
            roots_pinned = True
    if not roots_pinned:
        return "the canonical command does not pin its root directory"
    return None


# ==========================================================================
# record
# ==========================================================================

@dataclass(frozen=True)
class Baseline:
    """One resolved comparison identity. `revision` is what git can diff."""

    state: str
    revision: str | None = None
    tree_digest: str | None = None
    dirty: dict[str, str] = field(default_factory=dict)
    untracked: dict[str, str] = field(default_factory=dict)
    scope: dict = field(default_factory=dict)
    recorded_utc: str | None = None
    record_path: str | None = None
    reason: str | None = None

    @property
    def known(self) -> bool:
        return self.state in (STATE_EXPLICIT, STATE_VERIFIED)


def baseline_path(root: Path) -> Path:
    return Path(root) / BASELINE_REL


def journal_dir(root: Path) -> Path:
    """Directory holding one rollback journal per in-flight publication."""
    return Path(root) / BASELINE_JOURNAL_DIR_REL


def journal_path(root: Path, transaction_id: str | None = None) -> Path:
    """The rollback journal of ONE publication transaction.

    With a transaction id the path is private to that transaction, so a writer
    that finishes late cannot delete a successor's rollback state. Without an
    id the legacy shared path is returned, used only to *report* a leftover
    from the pre-T-1520 protocol. An id that is not a plain 32-hex transaction
    identifier is refused: it would otherwise escape the journal directory and
    allow an unrelated file to be deleted during recovery (T-1521 C).
    """
    if transaction_id is None:
        return Path(root) / BASELINE_JOURNAL_REL
    if not _is_transaction_id(transaction_id):
        raise ValueError(f"invalid transaction identifier: {transaction_id!r}")
    return journal_dir(root) / f"{transaction_id}.journal.json"


def build_record(
    root: Path,
    run_record: dict,
    junit_path: Path,
    *,
    executed_tier: int,
    required_tier: int,
    verification_complete: bool,
    dirty: dict[str, str],
    untracked: dict[str, str],
    inventory: dict,
    inventory_path: Path,
    inventory_sha256: str,
    outcome: dict,
) -> dict:
    """The baseline payload for one attributable complete-plane PASS.

    The run record is cited by the digest of its FACTS (its content with the
    mutable publication block removed), so the record can be finalized from
    PENDING to COMMITTED after this payload exists without invalidating the
    reference it carries (T-1519: no circular digest dependency).
    """
    junit_path = Path(junit_path)
    record_path = Path(str(junit_path) + ".run.json")
    executed_path = Path(str(inventory_path) + ".executed.json")
    source = dict(run_record.get("source_before") or {})
    counts = dict(run_record.get("counts") or {})
    return {
        "schema": SCHEMA_VERSION,
        "kind": KIND,
        "tool": "tools/test_perf.py execute_run (T-1511/T-1517)",
        "recorded_utc": run_record.get("finished_utc")
        or run_record.get("started_utc"),
        "scope": {
            "kind": "full",
            "executed_tier": int(executed_tier),
            "required_tier": int(required_tier),
            "verification_complete": bool(verification_complete),
            "counts": counts,
            "selected_test_files": list(run_record.get("executed_test_files") or []),
            # Modules pytest skipped at collection are part of the executed
            # plane and their reasons must survive with the claim (T-1519).
            "skipped_modules": junit_collection_skips(root, junit_path)[0] or [],
        },
        "source": source,
        "command": list(run_record.get("command") or []),
        "exit_code": run_record.get("exit_code"),
        "source_stable": bool(run_record.get("source_stable")),
        "dirty": dict(sorted(dirty.items())),
        "untracked": dict(sorted(untracked.items())),
        "junit": {
            "path": _relative(junit_path, root) or str(junit_path),
            "sha256": run_record.get("junit_sha256"),
        },
        "run_record": {
            "path": _relative(record_path, root) or str(record_path),
            "schema_version": run_record.get("schema_version"),
            "facts_sha256": record_facts_digest(run_record),
        },
        "inventory": {
            "path": _relative(inventory_path, root) or str(inventory_path),
            "sha256": inventory_sha256,
            "schema": inventory.get("schema"),
            "identity_scheme": inventory.get("identity_scheme"),
            "selected_node_count": inventory.get("selected_node_count"),
            "selected_test_files": list(inventory.get("selected_test_files") or []),
            "effective": dict(inventory.get("effective") or {}),
            "executed": {
                "path": _relative(executed_path, root) or str(executed_path),
                "sha256": (outcome or {}).get("executed_sha256"),
                "count": (outcome or {}).get("executed_node_count"),
            },
            "outcome": dict(outcome),
        },
    }


def record_facts_digest(record: dict) -> str:
    """Digest of a run record's immutable facts.

    `baseline` is the record's own publication outcome and is written after the
    payload that cites this digest, so it must not participate -- otherwise the
    baseline would have to name a digest of bytes that do not exist yet.
    Everything else (command, counts, source identity, artifact hashes, dirty
    maps) is covered and therefore immutable in practice.
    """
    facts = {key: value for key, value in record.items() if key != "baseline"}
    return _digest(json.dumps(facts, indent=2, sort_keys=True).encode("utf-8"))


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    """Atomically replace `path` with exactly these bytes, durably.

    `write_text` would translate newlines. Rename atomicity alone does not
    survive power loss: the data must reach stable storage before the rename
    and the directory entry after it, or a crash can expose a torn file or
    revert a committed name (T-1521 C).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        try:
            directory_fd = os.open(path.parent, os.O_RDONLY)
        except OSError:
            # Windows does not expose directory handles to user processes; the
            # file fsync above is the strongest durable primitive available.
            directory_fd = None
        if directory_fd is not None:
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _json_bytes(payload: dict) -> bytes:
    return (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")


def write_record(root: Path, record: dict) -> Path:
    path = baseline_path(root)
    _atomic_write_bytes(path, _json_bytes(record))
    return path


class PublicationLockTimeout(RuntimeError):
    """The publication lock could not be acquired inside its bounded window."""


def _lock_handle(handle) -> None:
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock_handle(handle) -> None:
    handle.seek(0)
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


@contextmanager
def publication_lock(root: Path, timeout: float | None = None):
    """Serialize the WHOLE publication transaction across processes.

    The lock covers authoritative intent (the rollback journal), payload
    construction, publication, the record's final COMMITTED block and journal
    cleanup, so no second writer can begin a transaction inside another's
    unfinished one (T-1520 P0). Acquisition is bounded: a writer that cannot
    enter in `timeout` seconds raises `PublicationLockTimeout` instead of
    waiting forever.
    """
    import pathlib

    budget = PUBLICATION_LOCK_TIMEOUT if timeout is None else float(timeout)
    path = baseline_path(pathlib.Path(root)).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + budget
    with path.open("a+b") as handle:
        handle.seek(0, os.SEEK_END)
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        while True:
            try:
                _lock_handle(handle)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise PublicationLockTimeout(
                        "the publication lock "
                        f"{path} was still held after {budget:g}s; refusing "
                        "to publish without it") from None
                time.sleep(PUBLICATION_LOCK_POLL)
        try:
            yield
        finally:
            _unlock_handle(handle)


# ==========================================================================
# publication transaction journal
# ==========================================================================

JOURNAL_COMMITTED = "COMMITTED"
JOURNAL_ROLLED_BACK = "ROLLED_BACK"
JOURNAL_SUPERSEDED = "SUPERSEDED"
JOURNAL_BLOCKED = "BLOCKED"
JOURNAL_LEGACY = "LEGACY_UNOWNED"


def write_publication_journal(
    root: Path,
    transaction_id: str,
    *,
    previous: dict,
    expected_baseline_sha256: str,
    tree_digest: str | None,
) -> Path:
    """Establish this transaction's rollback intent BEFORE publishing.

    The journal names the bytes this transaction is about to publish
    (`expected_baseline_sha256`) and carries the bytes it is replacing, so a
    crash or a concurrent writer is decidable from the journal alone. Written
    under the publication lock.
    """
    import base64

    if not _is_transaction_id(transaction_id):
        raise ValueError(f"invalid transaction identifier: {transaction_id!r}")
    if not _is_hex64(expected_baseline_sha256):
        raise ValueError("the expected baseline digest is malformed")
    if tree_digest is not None and not _is_hex64(tree_digest):
        raise ValueError("the journal tree digest is malformed")
    if previous.get("state") not in _PREVIOUS_STATES:
        raise ValueError("the previous-state enum is malformed")
    if previous.get("state") == "present" and (
            not isinstance(previous.get("payload"), bytes)
            or not _is_hex64(previous.get("sha256"))):
        raise ValueError("a present previous state requires bytes and a digest")
    if previous.get("state") == "absent" and (
            previous.get("payload") is not None
            or previous.get("sha256") is not None):
        raise ValueError("an absent previous state cannot carry a payload")
    if previous.get("reason") is not None and not isinstance(previous["reason"], str):
        raise ValueError("the previous reason is malformed")

    path = journal_path(root, transaction_id)
    payload = {
        "schema": JOURNAL_SCHEMA,
        "transaction_id": transaction_id,
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "target": BASELINE_REL,
        "expected_baseline_sha256": expected_baseline_sha256,
        "tree_digest": tree_digest,
        "previous": {
            "state": previous.get("state"),
            "sha256": previous.get("sha256"),
            "reason": previous.get("reason"),
            "payload_b64": (
                base64.b64encode(previous["payload"]).decode("ascii")
                if previous.get("payload") is not None else None),
        },
    }
    _atomic_write_bytes(path, _json_bytes(payload))
    return path


def read_publication_journal(path: Path) -> dict | None:
    """The journal's previous-baseline record, or None when it is unusable.

    A journal whose stored bytes do not match its own digest is treated as
    unusable rather than trusted: a corrupted rollback journal must never be
    applied.
    """
    import base64

    try:
        journal = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(journal, dict) or journal.get("schema") != JOURNAL_SCHEMA:
        return None
    transaction_id = journal.get("transaction_id")
    expected_id = Path(path).name.split(".journal.json", 1)[0]
    if not _is_transaction_id(transaction_id) or transaction_id != expected_id:
        return None
    if journal.get("target") != BASELINE_REL:
        return None
    if not _is_hex64(journal.get("expected_baseline_sha256")):
        return None
    if journal.get("tree_digest") is not None and not _is_hex64(journal["tree_digest"]):
        return None
    if not isinstance(journal.get("created_utc"), str):
        return None
    previous = journal.get("previous")
    if not isinstance(previous, dict):
        return None
    state = previous.get("state")
    if state not in _PREVIOUS_STATES:
        return None
    encoded = previous.get("payload_b64")
    sha256 = previous.get("sha256")
    reason = previous.get("reason")
    if reason is not None and not isinstance(reason, str):
        return None
    payload = None
    if state == "present":
        if not isinstance(encoded, str) or not _is_hex64(sha256):
            return None
        try:
            payload = base64.b64decode(encoded.encode("ascii"), validate=True)
        except (AttributeError, ValueError, TypeError):
            return None
        if _digest(payload) != sha256:
            return None
    else:
        if encoded is not None or sha256 is not None:
            return None
    return {
        "journal": journal,
        "state": state,
        "sha256": sha256,
        "payload": payload,
        "reason": reason,
        "expected_baseline_sha256": journal["expected_baseline_sha256"],
        "transaction_id": transaction_id,
    }


def _current_baseline(root: Path) -> dict:
    """Tri-state read of the published baseline: absent / present / unreadable."""
    path = baseline_path(root)
    try:
        payload = path.read_bytes()
    except FileNotFoundError:
        return {"state": "absent", "sha256": None, "payload": None}
    except OSError as exc:
        return {
            "state": "unreadable",
            "sha256": None,
            "payload": None,
            "reason": f"{type(exc).__name__}: {exc}",
        }
    return {"state": "present", "sha256": _digest(payload), "payload": payload}


def read_previous_baseline(root: Path) -> dict:
    """Public tri-state read, so callers never conflate missing and unreadable."""
    return _current_baseline(root)


def delete_publication_journal(path: Path) -> None:
    try:
        Path(path).unlink()
    except FileNotFoundError:
        pass


def reconcile_stale_journals(root: Path, keep: set[str] | None = None) -> list[dict]:
    """Resolve journals left by transactions that no longer hold the lock.

    MUST be called with the publication lock held. Because the baseline is
    published by atomic rename, a journal never has to restore bytes to undo a
    torn write: the file is either the previous payload or the intended one.
    The decision is therefore:

      * current == the journal's expected digest -> the commit happened, keep
        it and drop the journal;
      * current == the journal's previous digest (including both absent) ->
        nothing changed, drop the journal;
      * anything else -> a successor owns the baseline. It is never touched.

    A journal whose target cannot be read is kept and reported: destroying
    rollback state we cannot interpret would be worse than leaving it.
    `keep` names transaction ids that the caller is handling itself.
    """
    root = Path(root)
    keep = keep or set()
    outcomes: list[dict] = []
    directory = journal_dir(root)
    try:
        paths = sorted(directory.glob("*.journal.json"))
    except OSError:
        paths = []
    for path in paths:
        transaction_id = path.name.split(".journal.json", 1)[0]
        if not _is_transaction_id(transaction_id):
            outcomes.append({
                "journal": _relative(path, root) or str(path),
                "outcome": JOURNAL_BLOCKED,
                "detail": "the journal filename is not a valid transaction id",
            })
            continue
        if transaction_id in keep:
            continue
        outcomes.append(_reconcile_one(root, path))

    legacy = journal_path(root)
    if legacy.exists():
        outcomes.append({
            "journal": _relative(legacy, root) or str(legacy),
            "outcome": JOURNAL_LEGACY,
            "detail": (
                "an unowned shared journal from the pre-T-1520 protocol is "
                "present; it is not applied automatically because it carries "
                "no transaction id and no intended digest"),
        })
    return outcomes


def _reconcile_one(root: Path, path: Path) -> dict:
    record = read_publication_journal(path)
    rel = _relative(path, root) or str(path)
    if record is None:
        return {
            "journal": rel,
            "outcome": JOURNAL_BLOCKED,
            "detail": "the journal is unreadable or its bytes do not match its digest",
        }
    current = _current_baseline(root)
    if current["state"] == "unreadable":
        return {
            "journal": rel,
            "outcome": JOURNAL_BLOCKED,
            "detail": f"the published baseline cannot be read: {current['reason']}",
        }
    expected = record["expected_baseline_sha256"]
    previous_sha = record["sha256"]
    previous_state = record["state"]
    if current["sha256"] is not None and current["sha256"] == expected:
        delete_publication_journal(path)
        return {"journal": rel, "outcome": JOURNAL_COMMITTED,
                "baseline_sha256": current["sha256"]}
    if previous_state == "present" and current["state"] == "absent":
        return {
            "journal": rel,
            "outcome": JOURNAL_BLOCKED,
            "detail": (
                "the journal requires a present predecessor but the baseline "
                "is absent; rollback state is preserved"),
        }
    unchanged = (
        (previous_state == "present" and current["sha256"] == previous_sha)
        or (previous_state == "absent" and current["state"] == "absent")
    )
    if unchanged:
        delete_publication_journal(path)
        return {"journal": rel, "outcome": JOURNAL_ROLLED_BACK,
                "baseline_sha256": current["sha256"]}
    delete_publication_journal(path)
    return {
        "journal": rel,
        "outcome": JOURNAL_SUPERSEDED,
        "baseline_sha256": current["sha256"],
        "detail": "a successor publication owns the baseline; nothing restored",
    }


def read_record(root: Path) -> dict | None:
    try:
        data = json.loads(baseline_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def validate(root: Path, data: dict) -> tuple[bool, str | None]:
    """Re-check a stored baseline against its own evidence. Never fails open.

    Every field is untrusted input: a malformed record must resolve to INVALID
    with a reason, never crash the planner. The catch is deliberately broad:
    a nested value of the wrong type surfaces as TypeError/ValueError/KeyError
    from deep inside the checks, and that is a verdict about the record, not an
    error in the planner (T-1517 SCOUT).
    """
    try:
        return _validate(root, data)
    except (AttributeError, KeyError, IndexError, OSError, TypeError, ValueError) as exc:
        return False, f"record is malformed: {exc}"


def _validate(root: Path, data: dict) -> tuple[bool, str | None]:
    root = Path(root)
    if not isinstance(data, dict):
        return False, "record root is not an object"
    if type(data.get("schema")) is not int or data.get("schema") != SCHEMA_VERSION:
        return False, "record schema or kind is not a verified baseline"
    if data.get("kind") != KIND:
        return False, "record schema or kind is not a verified baseline"
    scope = data.get("scope")
    if not isinstance(scope, dict):
        return False, "record scope is not an object"
    if scope.get("kind") != "full":
        return False, "record was not produced by a complete-plane verification"
    if scope.get("verification_complete") is not True:
        return False, "record does not claim a complete verification"
    for key in ("executed_tier", "required_tier"):
        value = scope.get(key)
        if type(value) is not int or value < 3:
            return False, "record was executed below the release tier"
    source = data.get("source")
    if not isinstance(source, dict):
        return False, "record source is not an object"
    if not _is_hex64(source.get("tree_digest")):
        return False, "record carries no source tree digest"
    if not _is_git_oid(source.get("head")):
        return False, "record carries no verified HEAD"
    if type(data.get("exit_code")) is not int or data["exit_code"] != 0:
        return False, "record belongs to a failing run"
    if data.get("source_stable") is not True:
        return False, "the tree changed during the recorded run"
    counts = scope.get("counts")
    if not isinstance(counts, dict):
        return False, "record counts are not an object"
    for key in ("tests", "failures", "errors", "skipped", "xfailed"):
        if type(counts.get(key)) is not int or counts[key] < 0:
            return False, f"record count {key} is malformed"
    if counts["tests"] <= 0:
        return False, "record carries no executed tests"
    if counts["failures"] or counts["errors"]:
        return False, "record belongs to a run with failures or errors"
    command = data.get("command")
    if not isinstance(command, list) or not all(isinstance(token, str) for token in command):
        return False, "record command is not a string argv list"
    problem = complete_plane_problem(root, command, strict=True)
    if problem is not None:
        return False, problem
    for group in ("dirty", "untracked"):
        values = data.get(group)
        if not isinstance(values, dict):
            return False, f"the record's {group} digests are malformed"
        for rel, digest in values.items():
            if not _valid_digest_entry(rel, digest):
                return False, f"the record's {group} digests are malformed"
    problem = _tracking_problem(root, data)
    if problem is not None:
        return False, problem
    junit = _evidence_reference(root, data.get("junit"), "JUnit XML")
    if isinstance(junit, str):
        return False, junit
    carrier = _run_record_reference(root, data.get("run_record"))
    if isinstance(carrier, str):
        return False, carrier
    inventory = _evidence_reference(root, data.get("inventory"), "execution inventory")
    if isinstance(inventory, str):
        return False, inventory
    try:
        run = json.loads(carrier.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return False, f"the recorded run record is unreadable: {exc}"
    if record_facts_digest(run) != data["run_record"].get("facts_sha256"):
        return False, "the recorded run record facts were altered"
    problem = _validate_run_binding(root, data, source, counts, command, junit, carrier, run)
    if problem is not None:
        return False, problem
    problem = _validate_inventory_binding(root, data, inventory, junit)
    if problem is not None:
        return False, problem
    problem = _validate_publication(root, data, run)
    if problem is not None:
        return False, problem
    return True, None


def _is_git_oid(value) -> bool:
    return isinstance(value, str) and len(value) in (40, 64) and set(value.lower()) <= _HEX64


def _valid_digest_entry(rel, digest) -> bool:
    if not isinstance(rel, str) or not rel or "\\" in rel:
        return False
    path = PurePosixPath(rel)
    if path.is_absolute() or not path.parts or ".." in path.parts or "." in path.parts:
        return False
    return digest == "MISSING" or _is_hex64(digest)


def _git_paths(root: Path, *args: str) -> set[str] | None:
    try:
        proc = subprocess.run(["git", *args], cwd=root, capture_output=True)
    except OSError:
        return None
    if proc.returncode != 0:
        return None
    return {rel.replace("\\", "/") for rel in
            proc.stdout.decode("utf-8", "replace").split("\0") if rel}


def _tracking_problem(root: Path, data: dict) -> str | None:
    """The record's own two digest groups must agree with Git's tracking.

    `dirty` means "tracked file whose bytes differ from HEAD" and `untracked`
    means "a file Git does not track". A record that mixes them is internally
    contradictory -- a concurrent or partial writer can otherwise store a
    plausible-looking payload that no verification produced (T-1517 SCOUT).
    HEAD is consulted as well so a staged rename is not called untracked.
    """
    index = _git_paths(root, "ls-files", "-z")
    head = _git_paths(root, "ls-tree", "-r", "--name-only", "-z", "HEAD")
    if index is None and head is None:
        return None
    tracked = (index or set()) | (head or set())
    for rel in data.get("dirty") or {}:
        if rel not in tracked:
            return "the record classifies a non-tracked path as a dirty source file"
    for rel in data.get("untracked") or {}:
        if rel in tracked:
            return "the record classifies a tracked path as an untracked source file"
    return None


def _evidence_reference(root: Path, value, label: str) -> Path | str:
    if not isinstance(value, dict):
        return f"the recorded {label} reference is not an object"
    rel = value.get("path")
    if _relative(rel, root) is None or rel != _relative(rel, root):
        return f"the recorded {label} path is invalid or escapes the project"
    if not _is_hex64(value.get("sha256")):
        return f"the recorded {label} hash is malformed"
    path = root / rel
    if _sha256_file(path) != value.get("sha256"):
        return f"the recorded {label} is missing or was substituted"
    return path


def _run_record_reference(root: Path, value) -> Path | str:
    """The run record is cited through its FACTS digest, not its file bytes.

    Its `baseline` block is written after the baseline payload exists (the
    publication outcome is the last thing the transaction knows), so hashing
    the whole file would create a digest that changes after the reference it
    supports was frozen (T-1519).
    """
    if not isinstance(value, dict):
        return "the recorded run record reference is not an object"
    rel = value.get("path")
    if _relative(rel, root) is None or rel != _relative(rel, root):
        return "the recorded run record path is invalid or escapes the project"
    if not _is_hex64(value.get("facts_sha256")):
        return "the recorded run record digest is malformed"
    path = root / rel
    if not path.is_file():
        return "the recorded run record is missing or was substituted"
    return path


def _source_fields(source: dict) -> set[str]:
    required = {"head", "index_digest", "worktree_digest", "untracked_digest", "tree_digest"}
    if not required <= source.keys():
        return required - source.keys()
    return {
        key for key in required - {"head"}
        if not _is_hex64(source.get(key))
    }


def _validate_run_binding(
    root: Path, data: dict, source: dict, counts: dict, command: list[str],
    junit: Path, carrier: Path, run: dict,
) -> str | None:
    if not isinstance(run, dict) or run.get("schema_version") != 1:
        return "the run record has an unsupported schema"
    for key in ("source_before", "source_after", "environment"):
        if not isinstance(run.get(key), dict):
            return f"the run record {key} is not an object"
    before = run["source_before"]
    after = run["source_after"]
    if _source_fields(before) or _source_fields(after):
        return "the run record source identity is incomplete"
    for key in ("head", "index_digest", "worktree_digest", "untracked_digest", "tree_digest"):
        if before.get(key) != source.get(key):
            return "the record and its run record name different source trees"
    calculated = _digest(
        f"{before.get('head')}\n{before.get('index_digest')}\n"
        f"{before.get('worktree_digest')}\n{before.get('untracked_digest')}")
    if calculated != before.get("tree_digest"):
        return "the run record tree digest contradicts its components"
    if before.get("tree_digest") != after.get("tree_digest"):
        return "the source identity changed during the recorded run"
    if run.get("source_stable") is not True:
        return "the run record is not a stable passing run"
    if run.get("exit_code") != 0 or run.get("command") != command:
        return "the run record command or exit status contradicts the baseline"
    if run.get("junit_sha256") != _sha256_file(junit):
        return "the run record and the baseline name different JUnit hashes"
    if run.get("counts") != counts:
        return "the baseline counts contradict the run record"
    if run.get("executed_test_files") != data["scope"].get("selected_test_files"):
        return "the baseline file inventory contradicts the run record"
    verified = run.get("source_dirty")
    if not isinstance(verified, dict):
        return "the run record does not carry the verified per-file digests"
    if verified.get("tracked") != data.get("dirty"):
        return "the baseline dirty digests contradict the run record"
    if verified.get("untracked") != data.get("untracked"):
        return "the baseline untracked digests contradict the run record"
    environment = run["environment"]
    if selection_env_value(environment.get("PYTEST_ADDOPTS")) or environment.get("PYTEST_PLUGINS"):
        return "the run inherited selection options or plugins from the environment"
    return _validate_junit(junit, counts)


def selection_env_value(addopts) -> str:
    """PYTEST_ADDOPTS with reporting-only options removed.

    A complete-plane run may be asked to emit JUnit XML through the
    environment (CI wrappers do this). That is a report sink, not a test
    selection; any other option still refuses publication.
    """
    import shlex
    if not addopts:
        return ""
    try:
        tokens = shlex.split(str(addopts))
    except ValueError:
        return str(addopts)
    remaining = []
    skip_next = False
    for token in tokens:
        if skip_next:
            skip_next = False
            continue
        if token == "--junitxml":
            skip_next = True
            continue
        if token.startswith("--junitxml="):
            continue
        remaining.append(token)
    return " ".join(remaining)


def _validate_publication(root: Path, data: dict, run: dict) -> str | None:
    """The durable publication claim must match the durable published bytes.

    Only a COMMITTED transaction may support a baseline. A record left in
    PENDING (an interrupted publication) or REFUSED (a rejected one) is a
    truthful report of what happened, and it must never be read as if an older
    or newer baseline file were its result (T-1519).
    """
    publication = run.get("baseline") if isinstance(run, dict) else None
    if not isinstance(publication, dict):
        return "the run record carries no publication outcome"
    if publication.get("state") != "COMMITTED":
        return (
            "the run record does not claim a committed baseline publication "
            f"(state {publication.get('state')!r})")
    if publication.get("written") is not True:
        return "the committed publication is not marked as written"
    if publication.get("path") != BASELINE_REL:
        return "the run record names a different baseline path"
    if publication.get("tree_digest") != data["source"].get("tree_digest"):
        return "the committed publication names a different source tree"
    if not _is_hex64(publication.get("baseline_sha256")):
        return "the committed publication carries no baseline digest"
    if _sha256_file(baseline_path(root)) != publication.get("baseline_sha256"):
        return "the published baseline bytes do not match the committed run record"
    return None


def _validate_junit(path: Path, counts: dict) -> str | None:
    try:
        xml = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as exc:
        return f"the recorded JUnit XML is unreadable: {exc}"
    actual = {"tests": 0, "failures": 0, "errors": 0, "skipped": 0, "xfailed": 0}
    identities = set()
    for case in xml.iter("testcase"):
        actual["tests"] += 1
        name = case.get("name") or ""
        classname = case.get("classname") or ""
        identities.add((classname, name))
        for child in case:
            if child.tag == "failure":
                actual["failures"] += 1
            elif child.tag == "error":
                actual["errors"] += 1
            elif child.tag == "skipped":
                key = "xfailed" if child.get("type") == "pytest.xfail" else "skipped"
                actual[key] += 1
    if actual != counts:
        return "the JUnit counts contradict the execution record"
    if len(identities) != actual["tests"]:
        return "the JUnit execution identities are missing or duplicated"
    return None


def _validate_inventory_binding(
    root: Path, data: dict, inventory_path: Path, junit_path: Path,
) -> str | None:
    try:
        inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return f"the execution inventory is unreadable: {exc}"
    outcome_path = inventory_path.with_name(inventory_path.name + ".outcome.json")
    try:
        outcome = json.loads(outcome_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return f"the execution outcome is unreadable: {exc}"
    counts = data["scope"].get("counts")
    problem = inventory_problem(
        root, inventory, junit_path, counts if isinstance(counts, dict) else None,
        inventory_path=inventory_path, outcome=outcome)
    if problem is not None:
        return problem
    files = inventory["selected_test_files"]
    if data["scope"].get("selected_test_files") != files:
        return "the baseline file list contradicts the execution inventory"
    skips, skip_problem = junit_collection_skips(root, junit_path)
    if skip_problem is not None:
        return skip_problem
    if data["scope"].get("skipped_modules") != skips:
        return (
            "the baseline skipped-module list contradicts the executed JUnit "
            "result")
    if data["inventory"].get("selected_node_count") != inventory.get("selected_node_count"):
        return "the baseline inventory count is contradictory"
    if data["inventory"].get("selected_test_files") != files:
        return "the baseline inventory file list is contradictory"
    effective = inventory.get("effective")
    if data["inventory"].get("effective") != effective:
        return "the baseline effective configuration contradicts the inventory"
    if data["inventory"].get("identity_scheme") != inventory.get("identity_scheme"):
        return "the baseline inventory identity scheme is contradictory"
    outcome_ref = data["inventory"].get("outcome")
    if not isinstance(outcome_ref, dict):
        return "the execution outcome reference is malformed"
    if (outcome_ref.get("exit_code") != 0
            or outcome_ref.get("session_testsfailed") != 0
            or outcome_ref.get("session_shouldfail")):
        return "the execution outcome is not a complete pass"
    companion = inventory_path.with_name(inventory_path.name + ".sha256")
    try:
        inventory_digest = _digest(inventory_path.read_bytes())
        companion_digest = companion.read_text(encoding="ascii").strip()
    except OSError as exc:
        return f"the execution inventory hash is unreadable: {exc}"
    if companion_digest != inventory_digest:
        return "the execution inventory hash does not match its bytes"
    if outcome != outcome_ref:
        return "the baseline outcome contradicts the execution outcome file"
    if (outcome.get("inventory_sha256") != inventory_digest
            or outcome.get("schema") != OUTCOME_SCHEMA
            or outcome.get("kind") != "complete-plane-execution-outcome"):
        return "the execution outcome does not authenticate its inventory"
    executed_ref = data["inventory"].get("executed")
    if not isinstance(executed_ref, dict):
        return "the executed-node reference is malformed"
    executed_path = root / str(executed_ref.get("path") or "")
    try:
        executed_digest = _digest(executed_path.read_bytes())
        executed_payload = json.loads(executed_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return f"the executed-node log is unreadable: {exc}"
    if executed_digest != executed_ref.get("sha256"):
        return "the executed-node log does not match its recorded digest"
    if outcome.get("executed_sha256") != executed_digest:
        return "the execution outcome does not authenticate the executed-node log"
    if executed_ref.get("count") != executed_payload.get("executed_node_count"):
        return "the baseline executed-node count is contradictory"
    return None


# ==========================================================================
# execution inventory reconciliation
# ==========================================================================

#: Selection state a complete-plane claim cannot hide. The inventory records
#: what the pytest PROCESS actually had, so `-k` arriving through
#: PYTEST_ADDOPTS or a plugin deselecting items is observed, not emulated.
EFFECTIVE_SELECTION_KEYS = (
    "keyword", "markexpr", "collect_only", "maxfail", "last_failed",
    "failed_first", "stepwise", "dist",
)


def inventory_identities(nodes: list[dict]) -> dict[str, int] | None:
    """Exact node id -> executed count, from the inventory's node rows.

    No parametrization is stripped: `test_x[expected]` and `test_x[wrong]` are
    different tests and must compare as such (T-1519).
    """
    counts: dict[str, int] = {}
    for row in nodes:
        if not isinstance(row, dict):
            return None
        nodeid = row.get("nodeid")
        if not isinstance(nodeid, str) or not nodeid:
            return None
        # Normalise the file half only: pytest's parametrization ids escape
        # non-ASCII and control characters as PYTHON escapes, so a global
        # backslash rewrite would corrupt `test_x[h\xe9llo]` (T-1519).
        file_part, separator, suffix = nodeid.partition("::")
        identity = file_part.replace("\\", "/") + separator + suffix
        counts[identity] = counts.get(identity, 0) + 1
    return counts


def identity_pairs(nodeid: str) -> tuple[str, str]:
    """The `(classname, name)` pair pytest renders for this node id.

    pytest's `mangle_test_address` partitions at the FIRST `[` and only then
    splits `::`, so a parameter case may contain brackets, `::` or spaces
    without disturbing the class/file split. Mirroring that rule makes the
    JUnit attributes comparable case by case without guessing where a module
    path ends and a class name begins (T-1519).
    """
    path, separator, params = nodeid.partition("[")
    names = path.split("::")
    file = names[0]
    dotted = file[:-3].replace("/", ".") if file.endswith(".py") else file.replace("/", ".")
    names[0] = dotted
    names[-1] += separator + params
    return ".".join(names[:-1]), names[-1]


def junit_cases(xml_path: Path) -> list[dict] | None:
    """Every JUnit testcase as `{classname, name, outcome}`, or None.

    Classless cases are kept: pytest writes a synthetic `<testcase
    classname="" name="tests.module">` for a module that skipped at COLLECTION
    time (one `<skipped message="collection skipped">` child), and a collection
    ERROR uses the same shape with an `<error>` child. Dropping them here would
    hide a whole module from reconciliation (T-1519).
    """
    try:
        root = ET.parse(xml_path).getroot()
    except (OSError, ET.ParseError):
        return None
    cases: list[dict] = []
    for case in root.iter("testcase"):
        classname = case.get("classname")
        name = case.get("name")
        if classname is None or not isinstance(name, str) or not name:
            return None
        outcome = "passed"
        message = ""
        for child in case:
            if child.tag == "failure":
                outcome = "failed"
            elif child.tag == "error":
                outcome = "error"
            elif child.tag == "skipped":
                outcome = ("xfailed" if child.get("type") == "pytest.xfail"
                           else "skipped")
                message = child.get("message") or ""
        cases.append({"classname": classname, "name": name,
                      "outcome": outcome, "message": message})
    return cases


def junit_pairs(xml_path: Path) -> dict[tuple[str, str], int] | None:
    """Exact `(classname, name)` pair -> case count, from the JUnit XML.

    Classless collection cases are excluded here and accounted for by
    `junit_collection_skips`, because they name a module, not a test.
    """
    cases = junit_cases(xml_path)
    if cases is None:
        return None
    counts: dict[tuple[str, str], int] = {}
    for case in cases:
        if not case["classname"]:
            continue
        key = (case["classname"], case["name"])
        counts[key] = counts.get(key, 0) + 1
    return counts


def junit_collection_skips(
    root: Path, xml_path: Path,
) -> tuple[list[dict] | None, str | None]:
    """The modules pytest skipped at collection, with their recorded reason.

    A module-level `pytest.skip(..., allow_module_level=True)` produces no
    selected node at all, so it cannot appear in the frozen inventory -- but it
    IS part of the executed plane and its reason must be captured, not refused
    (T-1519). The shape is narrowed as far as the evidence allows:

    * only a `<skipped>` child counts; a classless `<error>` is a collection
      error and proves nothing executed from that module;
    * the case's dotted name must resolve to an existing `test_*.py` file under
      a declared test root;
    * a module that ALSO has selected nodes in the inventory cannot be
      "skipped": that would let a forged skip mask executed tests.

    Returns `(records, problem)`; exactly one is None.
    """
    cases = junit_cases(xml_path)
    if cases is None:
        return None, "the executed JUnit result cannot name its test identities"
    roots = set(command_roots(root))
    records: list[dict] = []
    seen: set[str] = set()
    for case in cases:
        if case["classname"]:
            continue
        name = case["name"]
        if case["outcome"] != "skipped":
            return None, (
                "the JUnit result carries a classless "
                f"{case['outcome']} case ({name!r}); a collection failure "
                "cannot prove that a module's tests executed")
        rel = name.replace(".", "/") + ".py"
        parts = PurePosixPath(rel).parts
        if (not parts or parts[0] not in roots or ".." in parts
                or not (Path(root) / rel).is_file()):
            return None, (
                f"the JUnit result skipped {name!r}, which is not a test module "
                "under a declared test root of this tree")
        if rel in seen:
            return None, f"the JUnit result skips {rel} more than once"
        seen.add(rel)
        records.append({"file": rel, "reason": case["message"] or "collection skipped"})
    return sorted(records, key=lambda row: row["file"]), None


def junit_identities(xml_path: Path) -> dict[str, int] | None:
    """Base identity -> case count, reconstructed from the JUnit XML.

    Kept for callers that need a readable projection of the XML. It is NOT the
    reconciliation authority any more: parameter suffixes are preserved, and
    the authority is the exact `(classname, name)` multiset in `junit_pairs`,
    which cannot be fooled by a same-named substituted case (T-1519).
    """
    pairs = junit_pairs(xml_path)
    if pairs is None:
        return None
    counts: dict[str, int] = {}
    for (classname, name), count in pairs.items():
        identity = f"{classname.replace('.', '/')}::{name}" if classname else name
        counts[identity] = counts.get(identity, 0) + count
    return counts


def _junit_case_file(case: ET.Element) -> str:
    """The test module a JUnit case names, for readable projections only.

    Kept because reports group cases by module. It is NOT an identity: in the
    xunit2 family pytest omits the `file` attribute, so the boundary between a
    dotted module path and a class name is not recoverable here (T-1519).
    """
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


def _read_executed(inventory_path: Path) -> tuple[dict | None, str | None]:
    """Load the executed-node log and verify its published digest companion."""
    path = inventory_path.with_name(inventory_path.name + ".executed.json")
    companion = path.with_name(path.name + ".sha256")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        digest = _digest(path.read_bytes())
        recorded = companion.read_text(encoding="ascii").strip()
    except (OSError, ValueError) as exc:
        return None, f"the executed-node log is unreadable: {exc}"
    if recorded != digest:
        return None, "the executed-node log hash does not match its bytes"
    if not isinstance(payload, dict) or payload.get("schema") != EXECUTED_SCHEMA:
        return None, "the executed-node log has an unsupported schema"
    if payload.get("kind") != "complete-plane-executed-nodes":
        return None, "the executed-node log has the wrong kind"
    if payload.get("identity_scheme") != JUNIT_IDENTITY_SCHEME:
        return None, "the executed-node log uses an unknown identity scheme"
    return {"payload": payload, "sha256": digest}, None


def inventory_problem(
    root: Path, inventory: dict, junit_path: Path, counts: dict | None = None,
    *,
    inventory_path: Path | None = None,
    outcome: dict | None = None,
) -> str | None:
    """Why this inventory does not prove the plane that this XML executed.

    Three independently written artifacts must agree case by case:

    * the inventory (frozen at collection) names the selected node ids,
    * the executed-node log (written from the runtest protocol) names the node
      ids that really ran,
    * the JUnit XML (written by pytest's own reporter) names the
      `classname`/`name` pair of every executed case.

    Comparing base-function counts would accept `test_x[wrong]` for
    `test_x[expected]`; comparing the three multisets exactly cannot (T-1519).
    """
    if not isinstance(inventory, dict) or inventory.get("schema") != INVENTORY_SCHEMA:
        return "the execution inventory has an unsupported schema"
    if inventory.get("kind") != "complete-plane-execution-inventory":
        return "the execution inventory has the wrong kind"
    if inventory.get("identity_scheme") != JUNIT_IDENTITY_SCHEME:
        return "the execution inventory uses an unknown identity scheme"
    try:
        recorded_root = Path(inventory.get("root") or "").resolve()
    except (TypeError, ValueError):
        return "the execution inventory names an invalid project root"
    if recorded_root != root.resolve():
        return "the execution inventory belongs to another project root"
    nodes = inventory.get("selected_nodes")
    if not isinstance(nodes, list) or not nodes:
        return "the execution inventory is missing selected nodes"
    if inventory.get("selected_node_count") != len(nodes):
        return "the execution inventory count contradicts its nodes"
    for row in nodes:
        if not isinstance(row, dict):
            return "the execution inventory contains a malformed node"
        nodeid = row.get("nodeid")
        rel = row.get("file")
        if not isinstance(nodeid, str) or not isinstance(rel, str) or not rel:
            return "the execution inventory contains a malformed node identity"
        if not nodeid.startswith(rel + "::"):
            return "the execution inventory node/file identities disagree"
    identities = inventory_identities(nodes)
    if identities is None:
        return "the execution inventory contains a malformed node identity"
    files = {row["file"] for row in nodes}
    if len(set(row["nodeid"] for row in nodes)) != len(nodes):
        return "the execution inventory contains duplicate node identities"
    if inventory.get("selected_test_files") != sorted(files):
        return "the execution inventory file list contradicts its nodes"
    required = command_roots(root)
    covered = {str(PurePosixPath(rel).parts[0]) for rel in files
               if PurePosixPath(rel).parts}
    for name in required:
        if name not in covered:
            return f"the execution inventory does not cover the {name}/ test root"
    effective = inventory.get("effective")
    if not isinstance(effective, dict):
        return "the execution inventory carries no effective configuration"
    selected = [key for key in EFFECTIVE_SELECTION_KEYS if effective.get(key)]
    if selected:
        return (
            "the execution inventory carries effective test selection "
            f"({', '.join(selected)})")
    executed = junit_pairs(junit_path)
    if executed is None:
        return "the executed JUnit result cannot name its test identities"
    skips, skip_problem = junit_collection_skips(root, junit_path)
    if skip_problem is not None:
        return skip_problem
    skipped_files = {row["file"] for row in skips}
    for rel in sorted(skipped_files & files):
        return (
            f"the JUnit result calls {rel} a collection skip while the "
            "execution inventory selects tests from it")
    expected: dict[tuple[str, str], int] = {}
    for nodeid, count in identities.items():
        pair = identity_pairs(nodeid)
        expected[pair] = expected.get(pair, 0) + count
    if executed != expected:
        missing = sorted(pair for pair in expected if pair not in executed)[:3]
        extra = sorted(pair for pair in executed if pair not in expected)[:3]
        changed = sorted(
            pair for pair in expected
            if pair in executed and executed[pair] != expected[pair])[:3]
        return (
            "the execution inventory and the JUnit result name different tests "
            f"(unexecuted {missing or '-'}, unexplained {extra or '-'}, "
            f"case counts {changed or '-'})")
    if counts is not None and int(counts.get("tests") or 0) != (
            sum(identities.values()) + len(skips)):
        return "the execution inventory node count contradicts the run counts"
    if inventory_path is not None:
        problem = _executed_problem(inventory_path, identities, outcome)
        if problem is not None:
            return problem
    return None


def _executed_problem(
    inventory_path: Path, identities: dict[str, int], outcome: dict | None,
) -> str | None:
    """The executed-node log must equal the frozen selection and be authenticated."""
    loaded, problem = _read_executed(inventory_path)
    if problem is not None:
        return problem
    payload = loaded["payload"]
    rows = payload.get("executed_nodes")
    if not isinstance(rows, list):
        return "the executed-node log carries no node identities"
    if payload.get("executed_node_count") != len(rows):
        return "the executed-node log count contradicts its nodes"
    executed: dict[str, int] = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("nodeid"), str):
            return "the executed-node log contains a malformed identity"
        nodeid = row["nodeid"]
        file_part, separator, suffix = nodeid.partition("::")
        executed[file_part.replace("\\", "/") + separator + suffix] = (
            executed.get(file_part.replace("\\", "/") + separator + suffix, 0) + 1)
    if executed != identities:
        missing = sorted(set(identities) - set(executed))[:3]
        extra = sorted(set(executed) - set(identities))[:3]
        return (
            "the execution inventory and the executed-node log name different tests "
            f"(unexecuted {missing or '-'}, unexplained {extra or '-'})")
    if outcome is None:
        return "the execution outcome is missing"
    if outcome.get("schema") != OUTCOME_SCHEMA:
        return "the execution outcome has an unsupported schema"
    if outcome.get("kind") != "complete-plane-execution-outcome":
        return "the execution outcome has the wrong kind"
    if outcome.get("executed_sha256") != loaded["sha256"]:
        return "the execution outcome does not authenticate the executed-node log"
    if outcome.get("executed_node_count") != len(rows):
        return "the execution outcome count contradicts the executed-node log"
    return None


# ==========================================================================
# resolution and comparison
# ==========================================================================

PUBLICATION_NO_RECORD = "NO_RECORD"
PUBLICATION_REFUSED = "REFUSED"
PUBLICATION_PENDING = "PENDING"
PUBLICATION_CURRENT = "COMMITTED_CURRENT"
PUBLICATION_SUPERSEDED = "COMMITTED_SUPERSEDED"


def publication_state(root: Path, record: dict | None) -> str:
    """Classify what a run record durably says about its publication.

    A COMMITTED record whose `baseline_sha256` no longer matches the file was
    validly published once and then replaced by a later transaction: it is
    SUPERSEDED, never "current". A REFUSED record is a truthful refusal and its
    run must not be confused with the older baseline that survived it.
    """
    if not isinstance(record, dict):
        return PUBLICATION_NO_RECORD
    block = record.get("baseline")
    if not isinstance(block, dict):
        return PUBLICATION_NO_RECORD
    state = block.get("state")
    if state == PUBLICATION_PENDING:
        return PUBLICATION_PENDING
    if state != "COMMITTED":
        return PUBLICATION_REFUSED
    if (block.get("written") is not True
            or block.get("path") != BASELINE_REL
            or not _is_hex64(block.get("baseline_sha256"))):
        return PUBLICATION_REFUSED
    if _sha256_file(baseline_path(root)) != block["baseline_sha256"]:
        return PUBLICATION_SUPERSEDED
    return PUBLICATION_CURRENT


def resolve(root: Path, explicit: str | None = None) -> Baseline:
    """The baseline the planner should compare against, in priority order.

    Explicit operator input wins (its resolvability is the caller's check).
    Otherwise the last VALID complete-plane record is used. Everything else is
    reported as UNKNOWN/INVALID with the reason, never guessed.
    """
    root = Path(root).resolve()
    if explicit:
        return Baseline(state=STATE_EXPLICIT, revision=explicit,
                        reason="supplied on the command line")
    data = read_record(root)
    if data is None:
        return Baseline(
            state=STATE_UNKNOWN,
            reason=f"no verified-baseline record at {BASELINE_REL}",
        )
    ok, problem = validate(root, data)
    if not ok:
        return Baseline(state=STATE_INVALID, reason=problem)
    source = data["source"]
    return Baseline(
        state=STATE_VERIFIED,
        revision=str(source.get("head") or ""),
        tree_digest=str(source.get("tree_digest") or ""),
        dirty=dict(data.get("dirty") or {}),
        untracked=dict(data.get("untracked") or {}),
        scope=dict(data.get("scope") or {}),
        recorded_utc=data.get("recorded_utc"),
        record_path=BASELINE_REL,
    )


def current_digest(path: Path) -> str:
    return _sha256_file(path) or "MISSING"


def changed_since(baseline: Baseline, root: Path) -> list[tuple[str, str]]:
    """Paths whose bytes differ from the verified tree, as (path, status).

    The Git side (committed changes since the verified HEAD, staged, unstaged,
    untracked) is the caller's `git status` / `git diff` union. This function
    adds what Git alone cannot report: a dirty verified tree compared with the
    bytes it had when it was verified. A file that was dirty then and is HEAD
    content now is a CHANGE even though `git status` is clean.
    """
    out: list[tuple[str, str]] = []
    if not baseline.known:
        return out
    seen: set[str] = set()
    for group, values in (("dirty", baseline.dirty), ("untracked", baseline.untracked)):
        for rel, recorded in values.items():
            normalized = PurePosixPath(rel).as_posix()
            if normalized in seen or not str(rel):
                continue
            seen.add(normalized)
            path = root / rel
            now = current_digest(path)
            if now == recorded:
                continue
            if now == "MISSING":
                out.append((normalized, "D"))
            else:
                out.append((normalized, "M"))
    return out
