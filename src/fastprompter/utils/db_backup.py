"""Versioned disaster-recovery generations of the authoritative SQLite store.

This is concept **B** of the Backup & Recovery Center and it is deliberately
separate from the other three:

* **A** the authoritative ``local_data_v15.db`` — the file the application
  reads and writes;
* **B** versioned, integrity-verified database generations (this module);
* **C** human-readable Markdown export (``portable_backup``);
* **D** one-way disk synchronisation (``main._capture_sync_snapshot``);
* **E** Silo bundle retention (``silo_bundle`` history).

An operator recovering data must never have to reason about which of C/D/E
might contain the note they lost. Only B is a database generation, and only B
can restore one note, a profile, or everything.

Guarantees, in the order they matter:

* **One ownership graph.** A ``db_set.<id>.json`` manifest names every
  component a recoverable set needs — profile generations, their manifests,
  the attachment inventory and (transitively) every blob it references.
  Retention selects complete sets; protection propagates to every component.
* **Positive ownership before deletion.** A filename matching ``GEN_RE`` is
  not ownership. A file is deleted only when its manifest proves producer,
  kind, schema, generation identity, size and recorded hash. Unknown files
  are left alone.
* **Content identity, never a stat hint.** Size+mtime only selects a fast
  path; the source bytes are hashed and an existing blob is verified before
  it may be referenced. A same-size, same-mtime replacement is stored as a
  new body.
* **Verified restore.** An attachment inventory is untrusted input: schema,
  hash syntax, size, relative-path safety and blob bytes are all validated
  before anything is written, publication is staged, and a failure leaves
  the destination untouched.
* **Storage authority.** Every physical destination passes the canonical
  :class:`~fastprompter.utils.storage_context.StorageContext`; a sandbox can
  never be pointed at production storage by a copied settings file.
* **Atomic publication.** A generation is built as a temp file, verified, and
  only then renamed next to its manifest; a set manifest is written last.
"""

from __future__ import annotations

import calendar
import errno
import hashlib
import json
import os
import pathlib
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
from contextlib import contextmanager

from fastprompter.utils.backup_config import BackupConfig, plan_prune
from fastprompter.utils.path_safety import (
    is_within_resolved,
    validate_component,
)
from fastprompter.utils.paths import sqlite_read_uri

GEN_DIR = "db"
MANIFEST_SUFFIX = ".manifest.json"
#: Persisted monotonic publication counter, one file per backup root. It is
#: advanced only while the destination package lock is held, before the
#: generation/set manifest that carries the value is published, so the
#: recorded sequence IS the publication order a later prune can trust --
#: unlike second-resolution stamps (rapid publishes collide) or the random
#: filename nonce (identity, not chronology). See T-1602.
SEQ_NAME = ".fp-publish-seq"
SEQ_SCHEMA = 1
#: Durable high-water mirror of the counter (XIII P0): written with every
#: allocation, read only when the counter itself is damaged/rolled back.
#: Losing one file can no longer reset chronology; losing both still
#: reconciles upward from the surviving manifests.
SEQ_HW_NAME = ".fp-publish-seq.hw"
SEQ_HW_SCHEMA = 1
GEN_RE = re.compile(r"^local_data_v15\.(\d{8}T\d{6}Z)\.([0-9a-f]{8})\.db$")
PROTECTED_SUFFIX = ".protected"

SET_PREFIX = "db_set."
SET_SUFFIX = ".json"
SET_RE = re.compile(r"^db_set\.([0-9a-f]{16})\.json$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

KIND_GENERATION = "fastprompter-db-generation"
KIND_SET = "fastprompter-db-generation-set"
KIND_INVENTORY = "fastprompter-attachment-inventory"

GENERATION_SCHEMA = 2
SET_SCHEMA = 2
INVENTORY_SCHEMA = 3
INVENTORY_SCHEMAS = (1, 2, INVENTORY_SCHEMA)
INVENTORY_BINDING_SCHEMA = 1
COVERAGE_SCHEMA = 1

#: What a package honestly claims to be able to reconstruct. A database-only
#: checkpoint is a real, useful package; it is not a complete installation and
#: must never earn a complete-installation recovery verdict.
SCOPE_COMPLETE = "complete-installation"
SCOPE_DATABASE = "database-only"
SCOPE_INCOMPLETE = "incomplete"
SET_SCOPES = (SCOPE_COMPLETE, SCOPE_DATABASE, SCOPE_INCOMPLETE)

#: The canonical generation state machine. Only VERIFIED may advance a
#: "complete backup" success or authorize destructive pruning.
PENDING = "PENDING"
CAPTURING = "CAPTURING"
STAGED = "STAGED"
VALIDATED = "VALIDATED"
PUBLISHED = "PUBLISHED"
VERIFIED = "VERIFIED"
PARTIAL = "PARTIAL"
FAILED = "FAILED"

STATES = (PENDING, CAPTURING, STAGED, VALIDATED, PUBLISHED, VERIFIED,
          PARTIAL, FAILED)

#: XV §6: how many incomplete (PARTIAL/FAILED) sets maintenance keeps as
#: recovery anchors. Retry backoff alone bounds the RATE of failed
#: publications, not their accumulated storage: at the 3600 s cap a
#: persistently failing capture still mints ~24 sets/day forever. The
#: newest few incomplete sets are kept (a partial capture whose missing
#: piece later becomes available may complete the picture); older
#: incomplete sets past this bound are retired by maintenance through
#: the same transactional path as ordinary retention. VERIFIED sets
#: are never counted or touched here.
MAX_INCOMPLETE_SETS_RETAINED = 5

# Verification verdicts (distinct from publication states). A status refresh
# may report STRUCTURAL_OK. HISTORICALLY_VERIFIED is a recorded proof whose
# recorded stat identity still matches — it is evidence about the past, never
# a current verdict and never a destructive authorization. Only a deep run
# that hashed the payload now reports VERIFIED (CURRENT_VERIFIED).
STRUCTURAL_OK = "STRUCTURAL_OK"
HISTORICALLY_VERIFIED = "HISTORICALLY_VERIFIED"
STALE = "STALE"
CORRUPT = "CORRUPT"
CURRENT_VERIFIED = "VERIFIED"

ATTACH_DIR = "attachments"
BLOBS_SUBDIR = "blobs"
BLOB_INDEX_NAME = "blobs.index.json"
INVENTORY_PREFIX = "inventory."

#: Files captured with every set even when the operator did not opt into
#: attachments: they live beside the database and are needed to reconstruct
#: the installation (they are also the P1-F defect this prevents).
ALWAYS_CAPTURED = ("backup_config.json", "profiles.json")
AUDIO_FILES = ("audio.db", "personal_audio.json")


class VerificationCancelled(RuntimeError):
    """The operator cancelled a deep verification between components."""


class ChronologyUnavailable(RuntimeError):
    """Publication chronology could not be established (XV §2).

    Raised when the backup root exists (or its counter files' absence
    cannot be proven to mean a fresh root) but enumeration or a manifest
    read fails. Callers that allocate sequences or retire history must
    fail closed: an unreadable root is not an empty history, and handing
    out a sequence from an empty scan would reuse one already issued.
    The condition is transient by nature -- a later retry after the
    filesystem recovers proceeds normally, nothing is latched.
    """


class BackupRefused(RuntimeError):
    """A recovery candidate failed admission. Carries machine-readable reasons."""

    def __init__(self, code: str, detail: str, reasons: list[dict] | None = None):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.reasons = list(reasons or [{"code": code, "detail": detail}])

    def as_dict(self) -> dict:
        return {"refused": True, "code": self.code, "detail": self.detail,
                "reasons": self.reasons}


_DISK_FULL_ERRNOS = {errno.ENOSPC}
if hasattr(errno, "EDQUOT"):
    _DISK_FULL_ERRNOS.add(errno.EDQUOT)
# ERROR_HANDLE_DISK_FULL / ERROR_DISK_FULL on Windows.
_DISK_FULL_WINERRORS = {39, 112}


def _is_destination_full(exc) -> bool:
    """True when the OS/sqlite said the destination ran out of space/quota."""
    if isinstance(exc, BackupRefused):
        return exc.code == "destination_full"
    if isinstance(exc, OSError):
        if exc.errno in _DISK_FULL_ERRNOS:
            return True
        if getattr(exc, "winerror", None) in _DISK_FULL_WINERRORS:
            return True
    if isinstance(exc, sqlite3.OperationalError):
        text = str(exc).lower()
        return "disk is full" in text or "disk full" in text
    return False


def _destination_full_refusal(path: str, exc) -> BackupRefused:
    if isinstance(exc, BackupRefused) and exc.code == "destination_full":
        return exc
    return BackupRefused(
        "destination_full",
        f"the destination {path!r} is full or over quota ({exc}); nothing was "
        f"published and the previous package is unchanged. Free space on that "
        f"destination, then retry.")


def _free_space_for(path: str) -> int | None:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def _require_space(path: str, needed: int, what: str) -> None:
    """Refuse BEFORE a write that the destination cannot hold.

    The final manifest/rename needs a little room too, so a small reserve is
    included; an unknown free-space answer never blocks a write.
    """
    free = _free_space_for(path)
    if free is None or needed <= 0:
        return
    reserve = 64 * 1024
    if needed + reserve > free:
        raise _destination_full_refusal(
            path, f"{what} needs about {needed} bytes but only {free} are free")


# --- storage authority -----------------------------------------------------


def _ctx():
    from fastprompter.utils.storage_context import current_context
    return current_context()


def _admit(path: str, what: str = "path") -> str:
    """Every write destination in this module passes through here."""
    return _ctx().admit(path, what)


def _admit_existing(path: str, what: str = "path") -> str:
    """Admission for a READ that decides what may be copied or restored."""
    if not path:
        raise BackupRefused("empty_path", f"{what} is empty")
    return _ctx().admit(path, what)


def _test_barrier(stage: str) -> None:
    """Deterministic crash point for native child-process drills.

    A no-op unless ``FASTPROMPTER_TEST_BARRIER_DIR`` names a disposable
    directory.  The child publishes ``<stage>.ready``, flushes it to disk and
    waits for ``<stage>.release``; a parent that terminates the child at the
    ready signal therefore kills it exactly between two durable steps.  No
    production path sets the variable, and the wait is bounded.
    """
    base = os.environ.get("FASTPROMPTER_TEST_BARRIER_DIR")
    if not base:
        return
    target = os.environ.get("FASTPROMPTER_TEST_BARRIER_STAGE")
    if target and target != stage:
        return
    os.makedirs(base, exist_ok=True)
    ready = os.path.join(base, f"{stage}.ready")
    release = os.path.join(base, f"{stage}.release")
    with open(ready, "w", encoding="utf-8") as handle:
        handle.write(f"{os.getpid()}\n{time.time()}\n")
        handle.flush()
        os.fsync(handle.fileno())
    deadline = time.time() + 180.0
    while time.time() < deadline:
        if os.path.exists(release):
            return
        time.sleep(0.05)
    raise RuntimeError(f"test barrier {stage} timed out")


# --- primitives ------------------------------------------------------------


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _sqlite_read_uri(path: str) -> str:
    """Read-only URI for a LIVE database, without resolving the path.

    SQLite derives ``-wal``/``-shm`` from the name string it was handed, not
    from the OS target of a symlink. A live writer opening ``data/db`` writes
    ``data/db-wal`` even when ``data/db`` is a symlink, so the capture
    connection and :func:`_file_identity` must both use the same unresolved
    spelling; resolving one side made the WAL commit invisible.
    """
    return sqlite_read_uri(path)


def _file_identity_key(path: str) -> tuple:
    """Stable file identity for transaction-local evidence.

    Identity is size + mtime + inode, NOT the path: a same-volume rename (the
    mirror staging publish) is the same file and may reuse its verdict. When
    the filesystem reports no inode, the path is included so two unrelated
    files of identical size and mtime cannot share evidence.
    """
    try:
        stat = os.stat(path)
    except OSError:
        return (os.path.normcase(os.path.abspath(path)), None)
    if not stat.st_ino:
        return (os.path.normcase(os.path.abspath(path)), stat.st_size,
                stat.st_mtime_ns)
    return (stat.st_size, stat.st_mtime_ns, stat.st_dev, stat.st_ino)


def _evidence_stats(evidence: dict | None) -> dict | None:
    if evidence is None:
        return None
    return evidence.setdefault(
        "stats", {"hashes": 0, "cache_hits": 0, "bytes": 0})


def _blob_current(blob: str, digest: str, size: int,
                  evidence: dict | None, *, immutable: bool = False) -> bool:
    """(size, content) verdict for one blob body.

    A verdict may be reused only when the caller can prove the object was not
    mutated since it was checked: ``immutable=True`` for an object this
    transaction created, or a one-pass retention evidence scope that starts
    empty and is discarded when the pass ends. The expected digest and size are
    part of the key, so a different expectation can never be answered by an
    earlier verdict. A destructive pass re-hashes every admitted generation
    immediately before it moves anything.
    """
    key = ("blob", str(digest), int(size)) + _file_identity_key(blob)
    cacheable = immutable or bool(
        evidence is not None and evidence.get("package_pass"))
    stats = _evidence_stats(evidence)
    if cacheable and evidence is not None and key in evidence:
        if stats is not None:
            stats["cache_hits"] += 1
        return bool(evidence[key])
    try:
        ok = os.path.getsize(blob) == size and sha256_file(blob) == digest
    except OSError:
        ok = False
    if stats is not None:
        stats["hashes"] += 1
        if ok:
            stats["bytes"] += int(size)
    if cacheable and evidence is not None:
        evidence[key] = ok
    return ok


def _generation_verdict(path: str, evidence: dict | None,
                        expected_digest: str | None = None) -> dict:
    """Current generation verdict, cached per transaction and file identity.

    ``expected_digest`` participates in the cache key: a verdict earned for one
    expected identity must never answer a request for another. Callers that
    decide destruction must pass ``evidence=None`` -- a cached verdict is
    historical evidence, not a current destructive authorization.
    """
    key = ("generation", str(expected_digest)) + _file_identity_key(path)
    stats = _evidence_stats(evidence)
    if evidence is not None and key in evidence:
        if stats is not None:
            stats["cache_hits"] += 1
        cached = dict(evidence[key])
        cached["content_check"] = "cached"
        cached["verification_basis"] = "transaction-cache"
        cached["evidence_reused"] = True
        return cached
    verdict = verify_generation(path, deep=True)
    if stats is not None:
        stats["hashes"] += 1
        try:
            stats["bytes"] += int(os.path.getsize(path))
        except OSError:
            pass
    if evidence is not None:
        evidence[key] = verdict
    return verdict


def _content_digest(path: str) -> str | None:
    """Content identity for a small control document, or None."""
    try:
        return sha256_file(path)
    except OSError:
        return None


def _utc_stamp(ts: float | None = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ",
                         time.gmtime(time.time() if ts is None else ts))


def _parse_utc(text) -> float | None:
    if not isinstance(text, str):
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%SZ",):
        try:
            return float(calendar.timegm(time.strptime(text, fmt)))
        except (ValueError, OSError):
            continue
    return None


def _atomic_json(path: str, payload: dict) -> None:
    tmp = f"{path}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def _read_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _read_json_strict(path: str) -> dict:
    """Chronology-grade read: absence stays visible, failure RAISES.

    ``_read_json`` deliberately collapses every failure to ``{}`` for
    lenient inventory/display callers. Chronology may not: a manifest
    that exists but cannot be read is unknown evidence, and treating it
    as "no sequence recorded" is exactly how a sequence gets reissued
    (XV §2). Missing file -> ``{}`` (genuinely no evidence). Any other
    ``OSError``/``ValueError`` propagates as :class:`ChronologyUnavailable`
    so allocation fails closed until the condition recovers.
    """
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ChronologyUnavailable(
            f"manifest {path!r} exists but could not be read "
            f"({type(exc).__name__}); chronology cannot be established"
        ) from exc
    return data if isinstance(data, dict) else {}


# --- cross-process exclusion ----------------------------------------------


def _os_lock(fd: int) -> None:
    """Non-blocking exclusive lock on one byte of an open file."""
    if os.name == "nt":
        import msvcrt

        if os.fstat(fd).st_size == 0:
            os.write(fd, b"\0")
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _os_unlock(fd: int) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


_PACKAGE_LOCKS: dict[str, dict] = {}
_PACKAGE_LOCKS_GUARD = threading.Lock()


@contextmanager
def package_lock(root: str, timeout: float = 900.0):
    """One owner for publication, protection changes and garbage collection.

    A backup in progress writes attachment blobs before it commits its set
    manifest; a concurrent prune would see those blobs as unreferenced. The
    lock is re-entrant within one process and exclusive across processes (an
    OS byte-range lock), so the scheduled worker, a manual backup and the
    Backup Center cannot overlap on one destination.
    """
    path = os.path.join(root, ".fp-package.lock")
    _admit(path, "package lock")
    with _PACKAGE_LOCKS_GUARD:
        entry = _PACKAGE_LOCKS.setdefault(
            os.path.normcase(os.path.realpath(os.path.abspath(path))),
            {"lock": threading.RLock(), "depth": 0, "fd": None})
    lock = entry["lock"]
    if not lock.acquire(timeout=max(0.1, timeout)):
        raise RestoreBusy(f"another thread owns the backup package {root!r}")
    try:
        if entry["depth"] == 0:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            fd = os.open(path, os.O_CREAT | os.O_RDWR)
            deadline = time.monotonic() + max(0.1, timeout)
            while True:
                try:
                    _os_lock(fd)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        os.close(fd)
                        stamp = _lock_owner_stamp(path)
                        raise RestoreBusy(
                            f"another process owns the backup package "
                            f"{root!r} (owner: {stamp or 'unreadable'})",
                            owner=stamp)
                    time.sleep(0.05)
            entry["fd"] = fd
            try:
                os.lseek(fd, 0, os.SEEK_SET)
                os.truncate(fd, 0)
                os.write(fd, f"pid={os.getpid()} {_utc_stamp()}\n".encode())
            except OSError:
                pass
            _write_lock_owner(path)
        entry["depth"] += 1
        try:
            yield
        finally:
            entry["depth"] -= 1
            if entry["depth"] == 0 and entry["fd"] is not None:
                fd = entry["fd"]
                entry["fd"] = None
                _os_unlock(fd)
                os.close(fd)
    finally:
        lock.release()


def default_root(cfg: BackupConfig | None = None) -> str:
    """Where generations live when the operator has not chosen a destination."""
    from fastprompter.utils.storage_context import current_context

    ctx = current_context()
    if ctx.sandboxed:
        return _admit(os.path.join(ctx.full_backup_root, GEN_DIR),
                      "sandbox backup root")
    cfg = cfg or BackupConfig()
    if cfg.primary_dir:
        return _admit(os.path.join(cfg.primary_dir, GEN_DIR),
                      "primary backup root")
    from fastprompter.utils.paths import get_data_dir
    return _admit(os.path.join(get_data_dir(), "backups", GEN_DIR),
                  "default backup root")


def root_for(cfg: BackupConfig | None = None) -> str:
    return default_root(cfg)


def secondary_root(cfg: BackupConfig) -> str:
    """Generation directory inside the operator's secondary destination."""
    secondary = (cfg.secondary_dir or "").strip()
    if not secondary:
        return ""
    return _admit(os.path.join(secondary, GEN_DIR), "secondary backup root")


def _manifest_path(db_path: str) -> str:
    return db_path + MANIFEST_SUFFIX


def verify(path: str) -> tuple[bool, str]:
    """(ok, detail) for one generation file."""
    try:
        con = sqlite3.connect(pathlib.Path(path).resolve().as_uri() + "?mode=ro",
                              uri=True, timeout=30.0)
        try:
            con.execute("PRAGMA query_only=ON")
            quick = con.execute("PRAGMA quick_check").fetchone()[0]
            integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            con.close()
    except sqlite3.Error as e:
        return False, f"{type(e).__name__}: {e}"
    ok = quick == "ok" and integrity == "ok"
    return ok, f"quick_check={quick} integrity_check={integrity}"


def read_manifest(db_path: str) -> dict:
    return _read_json(_manifest_path(db_path))


def _write_manifest(db_path: str, payload: dict) -> None:
    _atomic_json(_manifest_path(db_path), payload)


# --- publication order (T-1602) ---------------------------------------------
#
# The filename stamp has one-second resolution and the nonce is random, so
# neither is chronological evidence when publications collide in one second
# (or the clock rolls back). The authoritative order is a persisted monotonic
# counter advanced under the package lock BEFORE the manifest carrying it is
# published. A crash between counter and manifest burns one value (a gap is
# harmless); a manifest can never carry a value a later publisher does not
# exceed. Legacy manifests without the field are ambiguous evidence: they
# sort below every sequenced peer and retention preserves them rather than
# guessing.

def _seq_path(root: str) -> str:
    return os.path.join(root, SEQ_NAME)


def _valid_seq(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _read_seq_counter(root: str) -> tuple[int | None, str]:
    """Strict counter read: ``(highest handed out, state)``.

    State is ``present`` (schema-valid counter), ``absent`` (no file -- a
    fresh root) or ``damaged`` (anything else: empty, malformed, wrong
    schema, bool/negative/non-int ``next``). Damaged is NOT zero: a counter
    that cannot be read must never reset chronology (XIII P0).
    """
    try:
        with open(_seq_path(root), encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None, "absent"
    except (OSError, ValueError):
        return None, "damaged"
    if not isinstance(data, dict) or data.get("schema") != SEQ_SCHEMA:
        return None, "damaged"
    value = _valid_seq(data.get("next"))
    if value is None:
        return None, "damaged"
    return value - 1, "present"


def _read_publish_seq(root: str) -> int:
    """Highest sequence the VALID counter records (0 when absent/damaged).

    This is a diagnostic/status read only. Allocation must never be based
    on it alone: a damaged or rolled-back counter reconciles against the
    manifest high-water mark first (XIII P0).
    """
    high, _state = _read_seq_counter(root)
    return high or 0


def _seq_owners_high_water_full(root: str) -> tuple[dict, dict | None, str]:
    """Chronology scan with an explicit state (XV §2). See its body."""
    """One bounded scan of published manifests: seq -> owners, and the max.

    Owners are generation filenames and set ids. A set repeating a
    component generation's sequence is the same publication, not a second
    owner -- sharing is resolved by :func:`_chronology_conflicts`, not here.
    Foreign/unowned files still count toward the high-water mark: their
    sequences were handed out and must never be reissued.

    XIV §2: a generation MANIFEST SIDECAR is chronology evidence even
    when its body is gone. Scanning only bodies missed surviving
    sidecars, so deleting the newest body plus both counter files
    reused its sequence. Sidecars are read independently of body
    presence and deduplicated against body-derived owners (same
    filename, same owner set). Sidecar evidence proves chronology
    only -- never deletion ownership (_generation_identity still
    governs that). A sidecar whose ``generation`` field disagrees
    with its filename is contradictory evidence: counted toward the
    high-water mark (the sequence WAS handed out) and left for
    conflict reporting, never silently dropped.

    XV §2: the scan state is explicit. ``high is None`` together with
    ``scan_state == "complete"`` means a successfully enumerated root
    genuinely holds no sequenced manifest. ``scan_state`` values:

    * ``new_root``      -- the root does not exist (nothing to read);
    * ``scanned_empty`` -- enumerated successfully, no evidence found;
    * ``scanned``       -- enumerated successfully, evidence found;
    * ``unreadable``    -- enumeration or a manifest read FAILED. The
      owners dict may be partially populated and MUST NOT be treated
      as the complete history. Allocation raises
      :class:`ChronologyUnavailable` in this state; conflict reporting
      surfaces it instead of silently reporting "no conflicts".
    """
    owners: dict[int, set[str]] = {}
    if not os.path.lexists(root):
        return owners, None, "new_root"
    try:
        names = os.listdir(root)
    except OSError:
        return owners, None, "unreadable"
    try:
        bodies = set()
        for name in names:
            if GEN_RE.match(name):
                bodies.add(name)
                seq = _valid_seq(
                    _read_json_strict(os.path.join(root, name)
                                      + MANIFEST_SUFFIX)
                    .get("publish_seq"))
                if seq is not None:
                    owners.setdefault(seq, set()).add(name)
            elif SET_RE.match(name):
                manifest = _read_json_strict(os.path.join(root, name))
                seq = _valid_seq(manifest.get("publish_seq"))
                if seq is not None:
                    owner = manifest.get("set_id") or name
                    owners.setdefault(seq, set()).add(str(owner))
        for name in names:
            if not name.endswith(MANIFEST_SUFFIX):
                continue
            gen_name = name[:-len(MANIFEST_SUFFIX)]
            if gen_name in bodies or not GEN_RE.match(gen_name):
                continue
            manifest = _read_json_strict(os.path.join(root, name))
            seq = _valid_seq(manifest.get("publish_seq"))
            if seq is not None:
                owners.setdefault(seq, set()).add(gen_name)
    except ChronologyUnavailable:
        return owners, (max(owners) if owners else None), "unreadable"
    return owners, (max(owners) if owners else None), \
        ("scanned" if owners else "scanned_empty")


def _chronology_scan(root: str) -> tuple[dict, dict | None, str]:
    """Full-state scan: the single production entry point (XV §2).

    Goes straight to the full scan so the ``unreadable`` state can
    never be collapsed into a benign-looking empty result by a
    two-value wrapper. Scan-counting tests wrap
    ``_seq_owners_high_water_full`` (the real implementation), never
    the wrapper -- wrapping the wrapper would count a function the
    production path no longer calls through.
    """
    return _seq_owners_high_water_full(root)


def _seq_owners_high_water(root: str) -> tuple[dict, dict | None]:
    """Back-compatible two-value view of the chronology scan.

    Deliberately drops the scan state: existing callers/tests that only
    need owners+high keep working, while chronology-affecting code
    uses :func:`_chronology_scan` so an ``unreadable`` state can never
    be silently discarded again (XV §2).
    """
    owners, high, _state = _seq_owners_high_water_full(root)
    return owners, high


def _read_seq_high_water_file(root: str) -> int | None:
    """Strict high-water mirror read; None when absent or damaged."""
    try:
        with open(os.path.join(root, SEQ_HW_NAME), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("schema") != SEQ_HW_SCHEMA:
        return None
    return _valid_seq(data.get("high_water"))


def _seq_files_coherent(root: str) -> tuple[int | None, int | None, str]:
    """``(counter_high, mirror_high, counter_state)`` in two tiny reads."""
    recorded, state = _read_seq_counter(root)
    mirrored = _read_seq_high_water_file(root)
    return recorded, mirrored, state


def _manifest_seq_high_water(root: str) -> int:
    """Highest sequence handed out (0 = none known). HUNT X1000 hardening.

    Every allocation reconciles against the surviving manifests:
    taking the MAXIMUM of the manifest scan, the counter, and the
    mirror is the only rule that survives a COHERENT joint rollback
    of both small files (a restored-backup pair agrees with itself
    and is indistinguishable from a healthy older root), a forged
    low mirror, a torn write, or a deleted file. The scan stays
    cheap by construction: it reads only ``publish_seq`` from
    manifest JSON -- no body hashing, no SQLite opens -- and runs
    under the package lock beside an ~83 MB body copy. Chronology
    only ever reconciles upward.

    XV §2 fail-closed rule, XVI §3 correction: an ``unreadable`` scan
    (enumeration or a manifest read failed on an existing root) raises
    :class:`ChronologyUnavailable` instead of returning a number
    derived from incomplete evidence. The XV exception -- "proceed
    when both counter files are present, coherent, and above every
    partially-read sequence" -- is REMOVED: agreement between two
    mutable files proves nothing about freshness. Both files can be
    restored together to an older coherent state (next=2,
    high_water=1 while sequence 2 is already issued on disk), and
    allocating from that pair reissues a live sequence. There is no
    exception: unreadable evidence fails closed, and allocation
    recovers on its own once enumeration works again. A ``new_root``
    (nothing on disk) returns 0 and allocates from the floor, as before.
    """
    recorded, mirrored, _state = _seq_files_coherent(root)
    _owners, high, scan_state = _chronology_scan(root)
    if scan_state == "unreadable":
        raise ChronologyUnavailable(
            f"backup root {root!r} could not be enumerated or a "
            "manifest could not be read; publication chronology "
            "cannot be established and no sequence will be issued "
            "from incomplete evidence")
    return max(high or 0, recorded or 0, mirrored or 0)


def _write_seq_files(root: str, value: int) -> None:
    """Persist counter + high-water mirror for one allocation."""
    _atomic_json(_seq_path(root),
                 {"schema": SEQ_SCHEMA, "next": value + 1})
    _atomic_json(os.path.join(root, SEQ_HW_NAME),
                 {"schema": SEQ_HW_SCHEMA, "high_water": value})


def _chronology_conflicts(root: str) -> dict:
    """Duplicate-sequence ownership conflicts, shared publications excluded.

    A sequence is conflicted when two DISTINCT generation publications (or
    a generation and an unrelated set) carry it, OR when the sets carrying
    it are not exactly the sets that own the generation(s) carrying it.
    Legitimate sharing is narrow (HUNT X1000): one set whose
    ``publish_seq`` equals its own component generation's, where that
    generation is carried by no other set. Sharing a generation does NOT
    launder a duplicate: two sets naming one body but claiming one
    sequence for two publications are both conflicted.

    XV §2: when the root cannot be scanned, the report carries
    ``scan_state="unreadable"`` and empty conflict lists -- "no
    conflicts found" would be a lie about evidence nobody read.
    Callers deciding deletion must treat that state as ambiguous.
    """
    owners, _high, scan_state = _chronology_scan(root)
    if scan_state == "unreadable":
        return {"conflicted_seqs": [], "conflicted_owners": [],
                "scan_state": "unreadable"}
    sets_by_id: dict[str, dict] = {}
    gen_owner_sets: dict[str, set[str]] = {}
    for path in _set_paths(root):
        manifest, _why = _read_set(path)
        if manifest is None:
            continue
        set_id = str(manifest.get("set_id") or "")
        sets_by_id[set_id] = manifest
        for gen in manifest.get("generations") or []:
            gen_owner_sets.setdefault(gen.get("generation"), set()).add(set_id)
    conflicted: set[str] = set()
    conflicted_seqs: list[int] = []
    for seq in sorted(owners):
        holders = owners[seq]
        gen_holders = {h for h in holders if GEN_RE.match(h)}
        set_holders = {h for h in holders if SET_RE.match(h) or h in sets_by_id}
        # Explained ONLY when every generation holder is owned exclusively
        # by exactly the set holders: the classic publish_set shape (one
        # set, its own components, one sequence). Any sharing across sets
        # or any extra set holder breaks the explanation.
        explained = bool(gen_holders) and bool(set_holders) and all(
            gen_owner_sets.get(g) == set_holders for g in gen_holders)
        if len(gen_holders) > 1 and not explained:
            conflicted_seqs.append(seq)
            conflicted |= gen_holders | set_holders
        elif gen_holders and set_holders and not explained:
            conflicted_seqs.append(seq)
            conflicted |= gen_holders | set_holders
        elif not gen_holders and len(set_holders) > 1:
            # Two sets, one sequence, no generation carries it: still two
            # publications claiming one slot.
            conflicted_seqs.append(seq)
            conflicted |= set_holders
    return {"conflicted_seqs": conflicted_seqs,
            "conflicted_owners": sorted(conflicted),
            "scan_state": scan_state}


def _allocate_publish_seq(root: str) -> int:
    """Hand out the next publication sequence. Package lock MUST be held.

    The counter is authoritative only while it is schema-valid AND at or
    above every surviving manifest sequence. A missing, damaged or
    rolled-back counter reconciles upward from the manifest high-water
    mark (XIII P0) -- never downward. A healthy counter writes straight
    back with no manifest scan, so ordinary publication stays O(1).
    """
    recorded, state = _read_seq_counter(root)
    if state == "present" and recorded is not None:
        if recorded >= _manifest_seq_high_water(root):
            value = recorded + 1
            _write_seq_files(root, value)
            return value
    high_water = _manifest_seq_high_water(root)
    value = max(high_water, recorded or 0) + 1
    _write_seq_files(root, value)
    return value


def _generation_identity(path: str) -> dict | None:
    """Positive proof that ``path`` is a generation this producer owns.

    A matching filename is not evidence. The manifest must exist, name the
    same file, carry the producer kind and schema, and record a syntactically
    valid hash and the size actually on disk. A contradiction returns None —
    which makes the file unowned and therefore undeletable.
    """
    name = os.path.basename(path)
    if not GEN_RE.match(name):
        return None
    manifest = read_manifest(path)
    if not manifest:
        return None
    if manifest.get("kind") != KIND_GENERATION:
        return None
    if manifest.get("schema") not in (1, GENERATION_SCHEMA):
        return None
    if manifest.get("generation") != name:
        return None
    sha = str(manifest.get("sha256") or "")
    if not SHA256_RE.match(sha):
        return None
    size = manifest.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        return None
    try:
        actual = os.stat(path).st_size
    except OSError:
        return None
    if actual != size:
        return None                      # contradictory: do not own, do not delete
    return manifest


def _describe_generation(path: str, entry: str) -> dict:
    match = GEN_RE.match(entry)
    manifest = read_manifest(path)
    owned = _generation_identity(path) is not None
    protected = os.path.exists(path + PROTECTED_SUFFIX) or \
        bool(manifest.get("protected"))
    try:
        stat = os.stat(path)
        size, mtime = stat.st_size, stat.st_mtime
    except OSError:
        size, mtime = 0, 0.0
    return {
        "id": entry,
        "path": path,
        "stamp": match.group(1),
        "nonce": match.group(2),
        "size": size,
        "mtime": mtime,
        "protected": bool(protected),
        "has_manifest": os.path.isfile(_manifest_path(path)),
        "owned": bool(owned),
        "state": manifest.get("state") or "PUBLISHED",
        "profile_id": manifest.get("profile_id"),
        "silo_count": manifest.get("silo_count"),
        "archive_count": manifest.get("archive_count"),
        "verified": manifest.get("verified"),
        "reason": manifest.get("reason"),
        "source_db": manifest.get("source"),
        "manifest_sha256": manifest.get("sha256"),
        "publish_seq": _valid_seq(manifest.get("publish_seq")),
    }


def _scope_key(gen: dict) -> str:
    """Stable workspace/profile identity for last-good accounting.

    A legacy generation without a recorded profile id is scoped by the source
    database path it was taken from, so two unknown profiles do not collapse
    into one protection slot.
    """
    if gen.get("profile_id") is not None:
        return f"profile:{gen['profile_id']}"
    source = gen.get("source_db")
    if source:
        return "source:" + os.path.normcase(str(source))
    return "unknown"


def list_generations(root: str) -> list[dict]:
    """Every generation-shaped file, newest first. Foreign files are ignored.

    ``owned`` says whether the manifest contract actually proves ownership;
    unowned entries are listed (so a human can see them) but every mutable
    operation treats them as untouchable.
    """
    out = []
    try:
        entries = os.listdir(root)
    except OSError:
        return out
    for entry in entries:
        if not GEN_RE.match(entry):
            continue
        path = os.path.join(root, entry)
        if not os.path.isfile(path):
            continue
        out.append(_describe_generation(path, entry))
    # Authoritative order: persisted publication sequence first; the stamp
    # only separates different seconds; the nonce NEVER orders (identity).
    out.sort(key=lambda g: (g.get("publish_seq") if g.get("publish_seq") is not None
                            else -1, g["stamp"]), reverse=True)
    return out


def _generation_ts(gen: dict) -> float:
    try:
        return float(calendar.timegm(time.strptime(gen["stamp"],
                                                   "%Y%m%dT%H%M%SZ")))
    except (ValueError, OSError, KeyError):
        return float(gen.get("mtime") or 0.0)


def _generation_order_key(gen: dict) -> tuple:
    """Newest-first key: publication sequence, then stamp (never nonce)."""
    seq = gen.get("publish_seq") if isinstance(gen, dict) else None
    seq = seq if isinstance(seq, int) and not isinstance(seq, bool) else -1
    return (seq, _generation_ts(gen))


def _set_order_key(s: dict) -> tuple:
    """Newest-first key for a set row (``list_sets`` / prune units)."""
    seq = _valid_seq((s.get("manifest") or {}).get("publish_seq"))
    return (seq if seq is not None else -1, float(s.get("ts") or 0.0))


def _profile_id(db_path: str):
    try:
        con = sqlite3.connect(_sqlite_read_uri(db_path), uri=True, timeout=10.0)
        try:
            row = con.execute(
                "SELECT value FROM settings WHERE key='profile_id'").fetchone()
            return row[0] if row else None
        finally:
            con.close()
    except sqlite3.Error:
        return None


def count_notes(db_path: str) -> tuple[int, int]:
    """(normal, archived) non-empty notes. Read-only; never mutates.

    Each table is counted independently: a legacy or partially migrated store
    may carry only one of them, and a missing archive table must not discard
    the normal count as well.
    """
    try:
        con = sqlite3.connect(_sqlite_read_uri(db_path), uri=True, timeout=15.0)
    except sqlite3.Error:
        return 0, 0
    try:
        con.execute("PRAGMA query_only=ON")
        counts = []
        for table in ("temp_presets_v2", "archive_temp_presets_v2"):
            try:
                counts.append(int(con.execute(
                    f'SELECT COUNT(*) FROM "{table}" '  # nosec B608 - closed table constant
                    "WHERE TRIM(content)<>''").fetchone()[0]))
            except sqlite3.Error:
                counts.append(0)
        return counts[0], counts[1]
    finally:
        con.close()


# --- semantic identity of a database --------------------------------------


def _digest_rows(con, sql: str, params=()) -> tuple[int, str]:
    """(row count, deterministic digest) for one ordered row set."""
    h = hashlib.sha256()
    count = 0
    try:
        cursor = con.execute(sql, params)
    except sqlite3.Error:
        return 0, "absent"
    for row in cursor:
        h.update(repr(row).encode("utf-8", "backslashreplace"))
        h.update(b"\n")
        count += 1
    return count, h.hexdigest()


def database_semantics(path: str) -> dict:
    """What the store MEANS, not merely that SQLite can read it.

    Integrity alone accepts any valid database, including one whose notes were
    replaced, archived, reordered or stripped of identity/history/settings.
    This fingerprint covers the ordered note bodies in both spaces, settings,
    stable silo identities and text history, so a recovered installation can
    be compared with the generation it came from.
    """
    out = {"ok": False, "error": "", "user_version": None, "tables": [],
           "normal_count": 0, "normal_digest": "absent",
           "archive_count": 0, "archive_digest": "absent",
           "settings_count": 0, "settings_digest": "absent",
           "identity_count": 0, "identity_digest": "absent",
           "history_count": 0, "history_digest": "absent"}
    try:
        con = sqlite3.connect(pathlib.Path(path).resolve().as_uri()
                              + "?mode=ro", uri=True, timeout=30.0)
    except sqlite3.Error as e:
        out["error"] = f"{type(e).__name__}: {e}"
        return out
    try:
        con.execute("PRAGMA query_only=ON")
        tables = [row[0] for row in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")]
        out["tables"] = sorted(tables)
        try:
            out["user_version"] = int(con.execute(
                "PRAGMA user_version").fetchone()[0])
        except sqlite3.Error:
            out["user_version"] = None
        out["normal_count"], out["normal_digest"] = _digest_rows(
            con, "SELECT category, slot, content FROM temp_presets_v2 "
                 "ORDER BY category, slot")
        out["archive_count"], out["archive_digest"] = _digest_rows(
            con, "SELECT category, slot, content FROM archive_temp_presets_v2 "
                 "ORDER BY category, slot")
        out["settings_count"], out["settings_digest"] = _digest_rows(
            con, "SELECT key, value FROM settings ORDER BY key")
        out["identity_count"], out["identity_digest"] = _digest_rows(
            con, "SELECT category, is_archive, slot, silo_id "
                 "FROM silo_identity_v1 ORDER BY category, is_archive, slot")
        out["history_count"], out["history_digest"] = _digest_rows(
            con, "SELECT seq, silo_id, before_hash, after_hash, timestamp, "
                 "reason FROM silo_text_history_v1 ORDER BY seq")
    except sqlite3.Error as e:
        out["error"] = f"{type(e).__name__}: {e}"
        return out
    finally:
        con.close()
    out["ok"] = True
    return out


def _semantics_equal(first: dict, second: dict) -> list[str]:
    """Named differences between two semantic fingerprints."""
    keys = ("user_version", "normal_count", "normal_digest", "archive_count",
            "archive_digest", "settings_count", "settings_digest",
            "identity_count", "identity_digest", "history_count",
            "history_digest")
    return [f"{key}: {first.get(key)!r} != {second.get(key)!r}"
            for key in keys if first.get(key) != second.get(key)]


# --- one generation --------------------------------------------------------


def publish(db_path: str, cfg: BackupConfig | None = None, root: str | None = None,
            protected: bool = False, reason: str = "scheduled",
            profile_id=None) -> dict:
    """Publish one verified generation. Raises on any failure.

    A partial or unverified generation is never published under a final name:
    it is built as a temp file, verified, and only then renamed. The previous
    good generation is never touched.

    The package lock is taken here (re-entrant for the ``publish_set``
    caller) so the publication sequence can be allocated atomically with
    respect to every other publisher, process included (T-1602).
    """
    cfg = cfg or BackupConfig()
    root = root or root_for(cfg)
    with package_lock(root):
        return _publish_locked(db_path, cfg, root, protected, reason,
                               profile_id)


def _publish_locked(db_path: str, cfg: BackupConfig, root: str,
                    protected: bool, reason: str, profile_id) -> dict:
    _admit(root, "generation root")
    _admit_existing(db_path, "source database")
    os.makedirs(root, exist_ok=True)
    # Allocate BEFORE the body is renamed into place: a crash after this
    # point burns one sequence value (a harmless gap) but can never leave a
    # published manifest carrying a value another publisher reuses.
    publish_seq = _allocate_publish_seq(root)

    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    nonce = hashlib.sha256(f"{stamp}{os.getpid()}{time.time_ns()}"
                           .encode()).hexdigest()[:8]
    name = f"local_data_v15.{stamp}.{nonce}.db"
    final = os.path.join(root, name)
    staging = final + f".staging.{os.getpid()}.{secrets.token_hex(3)}"
    if os.path.exists(final):
        raise FileExistsError(
            f"refusing to overwrite the existing generation {final}")
    _require_space(root, os.path.getsize(db_path), "database generation")

    try:
        # SQLite backup gives a consistent revision, but a writer may commit
        # while it runs. Re-capture until the source witness is unchanged
        # across the copy, so the generation is a demonstrated revision of the
        # database rather than a mixture with an unrecorded concurrent commit.
        for _attempt in range(3):
            before = _file_identity(db_path)
            # Read-only: the capture must never checkpoint, recover or write
            # the source. A writer connection's close can checkpoint the WAL
            # and change the very identity this pass is about to compare.
            src = sqlite3.connect(_sqlite_read_uri(db_path), uri=True,
                                  timeout=30.0)
            try:
                dst = sqlite3.connect(staging)
                try:
                    src.backup(dst)
                    dst.execute("PRAGMA journal_mode = DELETE")
                finally:
                    dst.close()
            finally:
                src.close()
            after = _file_identity(db_path)
            if before == after:
                break
        else:
            raise RuntimeError(
                f"{db_path!r} kept changing during capture; refusing to "
                f"publish an incoherent generation")

        ok, detail = verify(staging)
        if not ok:
            raise RuntimeError(
                f"the new generation failed verification ({detail}); the "
                "previous generation is unchanged")

        digest = sha256_file(staging)
        size = os.path.getsize(staging)
        silo_count, archive_count = count_notes(staging)
        _test_barrier("directory_rename")
        os.replace(staging, final)
        final_mtime_ns = os.stat(final).st_mtime_ns
    except BaseException as exc:
        for leftover in (staging,):
            try:
                os.remove(leftover)
            except OSError:
                pass
        if _is_destination_full(exc):
            raise _destination_full_refusal(root, exc) from exc
        raise

    manifest = {
        "schema": GENERATION_SCHEMA,
        "kind": KIND_GENERATION,
        "state": VERIFIED,
        "source": db_path,
        "generation": name,
        "stamp": stamp,
        "nonce": nonce,
        "created_utc": _utc_stamp(),
        "size": size,
        "sha256": digest,
        "verified": True,
        "verify_after_write": bool(getattr(cfg, "verify_after_write", True)),
        "protected": bool(protected),
        "reason": reason,
        "profile_id": (profile_id if profile_id is not None
                       else _profile_id(db_path)),
        # counted here, once, while the database is already open: the history
        # browser must be able to say what a generation holds without opening
        # every file it lists
        "silo_count": silo_count,
        "archive_count": archive_count,
        # Content identity was proven at publication; the mtime lets retention
        # reuse that proof only while the file is byte-for-byte untouched.
        "file_mtime_ns": final_mtime_ns,
        "deep_verified": bool(getattr(cfg, "verify_after_write", True)),
        "verified_at_utc": _utc_stamp(),
        # Authoritative publication order (T-1602): allocated under the
        # package lock before the body was renamed into place.
        "publish_seq": publish_seq,
    }
    try:
        _write_manifest(final, manifest)
    except BaseException as exc:
        # A file without a manifest is not a generation; do not leave a body
        # that no contract can ever own or restore.
        try:
            os.remove(final)
        except OSError:
            pass
        if _is_destination_full(exc):
            raise _destination_full_refusal(root, exc) from exc
        raise
    _test_barrier("generation_manifest")
    if protected:
        try:
            with open(final + PROTECTED_SUFFIX, "w", encoding="utf-8") as f:
                f.write(manifest["created_utc"])
        except OSError:
            pass

    return {"id": name, "path": final, "sha256": digest, "size": size,
            "protected": bool(protected), "state": VERIFIED,
            "publish_seq": publish_seq, "manifest": manifest}


def admit_generation(gen_path: str) -> dict:
    """Prove one generation is the fully intended candidate; raise otherwise.

    Existence is not identity. The manifest, generation name, size, recorded
    SHA-256, blob bytes and SQLite integrity must all agree.
    """
    _admit_existing(gen_path, "recovery candidate")
    name = os.path.basename(gen_path)
    if not GEN_RE.match(name):
        raise BackupRefused("bad_name", f"{name!r} is not a generation name")
    manifest = read_manifest(gen_path)
    if not manifest:
        raise BackupRefused("no_manifest",
                            f"{name} has no authoritative manifest")
    reasons = []
    if manifest.get("kind") != KIND_GENERATION:
        reasons.append({"code": "bad_kind",
                        "detail": f"kind={manifest.get('kind')!r}"})
    if manifest.get("schema") not in (1, GENERATION_SCHEMA):
        reasons.append({"code": "bad_schema",
                        "detail": f"schema={manifest.get('schema')!r}"})
    if manifest.get("generation") != name:
        reasons.append({"code": "generation_mismatch",
                        "detail": f"manifest names "
                                  f"{manifest.get('generation')!r}"})
    want = str(manifest.get("sha256") or "")
    if not SHA256_RE.match(want):
        reasons.append({"code": "bad_sha_syntax",
                        "detail": f"recorded sha256={want!r}"})
    size = manifest.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        reasons.append({"code": "bad_size", "detail": f"size={size!r}"})
    if reasons:
        raise BackupRefused("manifest_invalid", f"{name}: manifest is not "
                            "a valid generation record", reasons)

    actual_size = os.path.getsize(gen_path)
    if actual_size != size:
        raise BackupRefused(
            "size_mismatch",
            f"{name}: {actual_size} bytes on disk, manifest records {size}")
    actual = sha256_file(gen_path)
    if actual != want:
        raise BackupRefused(
            "hash_mismatch",
            f"{name}: content hash {actual} does not match the recorded {want}")
    ok, detail = verify(gen_path)
    if not ok:
        raise BackupRefused("sqlite_invalid",
                            f"{name}: {detail}")
    return manifest


def verify_generation(gen_path: str, deep: bool = True,
                      use_cache: bool = False) -> dict:
    """Canonical verdict for ONE generation. Never raises for bad content.

    ``deep=True`` means the payload is READ AND HASHED NOW. ``use_cache=True``
    is an explicit historical query: when the recorded deep proof and the
    recorded stat identity still match it returns HISTORICALLY_VERIFIED with
    ``content_check="cached"``, which is never VERIFIED and never authorizes a
    destructive operation. A same-size, same-mtime edit is detected because
    the bytes are hashed; a file that moves during the read becomes STALE
    instead of being reported as verified.
    """
    out = {"path": gen_path, "generation": os.path.basename(gen_path),
           "state": STRUCTURAL_OK, "problems": [], "deep": bool(deep),
           "content_check": "none", "sha256": None, "hash_sha256": None,
           "verification_basis": "structural"}
    name = os.path.basename(gen_path)
    if not GEN_RE.match(name):
        out["state"] = CORRUPT
        out["problems"].append("not a generation name")
        return out
    manifest = read_manifest(gen_path)
    if not manifest:
        out["state"] = CORRUPT
        out["problems"].append("no manifest")
        return out
    if manifest.get("kind") != KIND_GENERATION:
        out["problems"].append(f"kind={manifest.get('kind')!r}")
    if manifest.get("schema") not in (1, GENERATION_SCHEMA):
        out["problems"].append(f"schema={manifest.get('schema')!r}")
    if manifest.get("generation") != name:
        out["problems"].append("manifest names another generation")
    want = str(manifest.get("sha256") or "")
    if not SHA256_RE.match(want):
        out["problems"].append("recorded sha256 is invalid")
    size = manifest.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size < 0:
        out["problems"].append("recorded size is invalid")
    if out["problems"]:
        out["state"] = CORRUPT
        return out
    try:
        stat = os.stat(gen_path)
    except OSError as e:
        out["state"] = CORRUPT
        out["problems"].append(str(e))
        return out
    if stat.st_size != size:
        out["state"] = CORRUPT
        out["problems"].append(
            f"size {stat.st_size} != recorded {size}")
        return out
    if not deep:
        return out

    recorded_mtime = manifest.get("file_mtime_ns")
    recorded_proof = bool(manifest.get("deep_verified"))
    cache_identity = bool(
        use_cache and recorded_proof and isinstance(recorded_mtime, int)
        and stat.st_mtime_ns == recorded_mtime)
    if cache_identity:
        # A historical proof is still useful for a cheap status refresh, but
        # it is not a current verdict: return a distinct state and never the
        # string any destructive gate treats as "verified".
        out["state"] = HISTORICALLY_VERIFIED
        out["content_check"] = "cached"
        out["verification_basis"] = "historical"
        out["sha256"] = want
        out["proven_sha256"] = want
        out["proven_at_utc"] = manifest.get("verified_at_utc")
        return out

    try:
        actual, after = _hash_stable(gen_path)
    except OSError as e:
        out["state"] = CORRUPT
        out["content_check"] = "failed"
        out["problems"].append(f"payload could not be read: {e}")
        return out
    except RuntimeError as e:
        out["state"] = STALE
        out["content_check"] = "failed"
        out["problems"].append(str(e))
        return out
    out["content_check"] = "hashed"
    out["verification_basis"] = "current"
    out["sha256"] = actual
    out["hash_sha256"] = actual
    # Stable file identity: a replacement between the admission stat and the
    # hashed read is a different file even when size and mtime were forged.
    if (stat.st_dev, stat.st_ino) and \
            (after.st_dev, after.st_ino) != (stat.st_dev, stat.st_ino):
        out["state"] = STALE
        out["problems"].append(
            "the generation was replaced while it was being verified")
        return out
    if after.st_size != size:
        out["state"] = CORRUPT
        out["problems"].append(
            f"size changed during verification: {after.st_size} != {size}")
        return out
    if actual != want:
        out["state"] = CORRUPT
        out["problems"].append(
            f"content hash {actual} != recorded {want}")
        return out
    try:
        ok, detail = verify(gen_path)
    except OSError as e:
        out["state"] = CORRUPT
        out["problems"].append(f"sqlite check could not read the file: {e}")
        return out
    if not ok:
        out["state"] = CORRUPT
        out["problems"].append(f"sqlite: {detail}")
        return out
    try:
        post = os.stat(gen_path)
    except OSError as e:
        out["state"] = STALE
        out["problems"].append(f"file disappeared during verification: {e}")
        return out
    if (post.st_size, post.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        out["state"] = STALE
        out["problems"].append(
            "the file changed while it was being verified; its content "
            "identity is not current")
        return out
    out["state"] = CURRENT_VERIFIED
    return out


def _members_digest(files: dict) -> str:
    """Canonical identity of the COMPLETE member set.

    Sorted case-insensitively so two inventories that differ only by member
    order cannot hash differently, and two inventories that differ by ANY
    member (removed, added, substituted, duplicated) cannot hash the same.
    """
    h = hashlib.sha256()
    for rel in sorted(files, key=lambda value: (value.casefold(), value)):
        meta = files.get(rel) or {}
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        h.update(str(meta.get("size")).encode("ascii", "replace"))
        h.update(b"\0")
        h.update(str(meta.get("sha256")).encode("ascii", "replace"))
        h.update(b"\n")
    return h.hexdigest()


def _case_collisions(files: dict) -> list[str]:
    """Member names that alias on a case-insensitive filesystem."""
    seen: dict[str, str] = {}
    problems = []
    for rel in files:
        key = rel.casefold()
        if key in seen and seen[key] != rel:
            problems.append(f"{seen[key]!r} aliases {rel!r} by case")
        else:
            seen[key] = rel
    return problems


def _strict_inventory(inv_path: str, deep: bool = True,
                      package_root: str | None = None,
                      evidence: dict | None = None,
                      cancel=None) -> dict:
    """Canonical attachment-inventory verdict. Untrusted input, never raises."""
    out = {"path": inv_path, "state": STRUCTURAL_OK, "problems": [],
           "files": {}, "referenced": set(), "deep": bool(deep),
           "member_count": 0, "members_digest": None, "schema": None,
           "capture_scope": None, "skipped_count": 0}
    path = os.path.abspath(inv_path)
    if os.path.islink(path):
        out["state"] = CORRUPT
        out["problems"].append("the inventory is a link, not a file")
        return out
    inv = _read_json(path)
    if not inv:
        out["state"] = CORRUPT
        out["problems"].append("inventory is unreadable")
        return out
    out["schema"] = inv.get("schema")
    scope = inv.get("capture_scope")
    if isinstance(scope, dict):
        out["capture_scope"] = scope
        skipped = scope.get("skipped")
        if isinstance(skipped, list):
            out["skipped_count"] = len(skipped)
    if inv.get("kind") != KIND_INVENTORY:
        out["problems"].append(f"kind={inv.get('kind')!r}")
    if inv.get("schema") not in INVENTORY_SCHEMAS:
        out["problems"].append(f"schema={inv.get('schema')!r}")
    files = inv.get("files")
    if not isinstance(files, dict):
        out["state"] = CORRUPT
        out["problems"].append("files is not an object")
        return out
    for problem in _case_collisions(files):
        out["problems"].append(problem)
    root = package_root or os.path.dirname(os.path.dirname(path))
    blob_root = os.path.join(root, ATTACH_DIR, BLOBS_SUBDIR)
    if os.path.islink(blob_root) or not is_within_resolved(root, blob_root):
        out["state"] = CORRUPT
        out["problems"].append("the blob root escapes the package root")
        return out
    for rel, meta in files.items():
        if cancel is not None and cancel():
            raise VerificationCancelled("deep verification cancelled")
        clean, why = _safe_member(rel)
        if clean is None:
            out["problems"].append(f"{rel!r}: {why}")
            continue
        if not isinstance(meta, dict):
            out["problems"].append(f"{rel!r}: entry is not an object")
            continue
        digest = str(meta.get("sha256") or "")
        if not SHA256_RE.match(digest):
            out["problems"].append(f"{rel!r}: invalid digest {digest!r}")
            continue
        size = meta.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            out["problems"].append(f"{rel!r}: invalid size {size!r}")
            continue
        blob = os.path.join(blob_root, digest)
        if not is_within_resolved(blob_root, blob) or os.path.islink(blob):
            out["problems"].append(
                f"{rel!r}: blob {digest} escapes the blob root")
            continue
        if not os.path.isfile(blob):
            out["problems"].append(f"{rel!r}: blob {digest} is missing")
            continue
        if deep:
            if not _blob_current(blob, digest, size, evidence):
                out["problems"].append(
                    f"{rel!r}: blob size/content is corrupt or missing")
                continue
        out["files"][rel] = meta
        out["referenced"].add(digest)
    out["member_count"] = len(out["files"])
    out["members_digest"] = _members_digest(out["files"])
    recorded_count = inv.get("file_count")
    if recorded_count is not None and recorded_count != len(files):
        out["problems"].append(
            f"the inventory declares {recorded_count!r} members but lists "
            f"{len(files)}")
    recorded_digest = inv.get("members_digest")
    if inv.get("schema") == INVENTORY_SCHEMA:
        if not isinstance(recorded_digest, str) or \
                not SHA256_RE.match(recorded_digest):
            out["problems"].append(
                "the inventory carries no canonical member digest")
        elif recorded_digest != out["members_digest"]:
            out["problems"].append(
                "the inventory member digest does not match its own members")
    if out["problems"]:
        out["state"] = CORRUPT
    return out


def _registry_declared_ids(data: dict) -> list[int] | None:
    """Profile ids a profiles.json registry actually declares, or None."""
    entries = data.get("profiles") if isinstance(data.get("profiles"), list) \
        else data
    if not isinstance(entries, list):
        return None
    found: list[int] = []
    for entry in entries:
        if isinstance(entry, dict):
            value = entry.get("id")
            if isinstance(value, int) and not isinstance(value, bool) \
                    and value >= 1:
                found.append(value)
    return found


def _package_coverage_evidence(manifest: dict, inventory_files: dict | None,
                               inventory_ok: bool,
                               capture_scope: dict | None = None) -> dict:
    """Artifact-derived evidence for re-stating what THIS package covers."""
    gen_count = len(manifest.get("generations") or [])
    scope = manifest.get("scope")
    recorded_scan = (capture_scope or {}).get("files_scan")
    if inventory_ok and recorded_scan in ("complete", "empty"):
        scan_state = recorded_scan
    elif inventory_ok and inventory_files is not None and not capture_scope:
        scan_state = "complete"
    elif manifest.get("attachments") is None and scope == SCOPE_DATABASE:
        scan_state = "disabled"
    elif manifest.get("attachments") is None:
        scan_state = "disabled" if not manifest.get("include_attachments", True) \
            else "failed"
    else:
        scan_state = "failed"
    captured = sorted(inventory_files or {})
    expected = manifest.get("expected_profile_count")
    return {
        "captured": captured,
        "profile_count": gen_count,
        "expected_profile_count": (expected if isinstance(expected, int)
                                   and not isinstance(expected, bool)
                                   else gen_count),
        "expected_profile_ids": manifest.get("profile_ids"),
        "attachment_scan_state": scan_state,
        "attachment_inventory": bool(inventory_ok),
        "audio_captured": ("audio.db" in captured
                           or "personal_audio.json" in captured),
        "source_registry_present": manifest.get("source_registry_present"),
        "source_config_present": manifest.get("source_config_present"),
    }


def _set_evidence_key(root: str, set_id: str, manifest: dict) -> tuple:
    """Control identities a cached set verdict is bound to.

    A control document's stat identity is not its content identity, and a
    generation file's expected digest is part of what was verified. Both the
    set manifest and the bound inventory are therefore keyed by their SHA-256,
    and every generation by its recorded digest plus current file identity.
    Attachment BODY bytes are not in this key: they are re-hashed at destructive
    admission by ``_retire_units``, which is the only step that may delete them.
    """
    set_path = os.path.join(root, f"{SET_PREFIX}{set_id}{SET_SUFFIX}")
    manifest_binding = _content_digest(set_path)
    paths = []
    for gen in manifest.get("generations") or []:
        paths.append((str(gen.get("sha256") or ""),
                      _file_identity_key(
                          os.path.join(root, gen["generation"]))))
    att = manifest.get("attachments")
    inventory_binding = None
    if att:
        inventory_path = os.path.join(
            root, ATTACH_DIR, os.path.basename(str(att.get("inventory") or "")))
        inventory_binding = _content_digest(inventory_path)
        paths.append((inventory_binding, _file_identity_key(inventory_path)))
    return ("set", set_id, manifest_binding, inventory_binding, tuple(paths))


def _set_verdict(root: str, set_id: str, evidence: dict) -> dict:
    """Current set verdict, cached per transaction and component identity."""
    manifest, _why = _read_set(
        os.path.join(root, f"{SET_PREFIX}{set_id}{SET_SUFFIX}"))
    if manifest is None:
        return verify_set(root, set_id, deep=True, evidence=evidence)
    key = _set_evidence_key(root, set_id, manifest)
    if key in evidence:
        cached = dict(evidence[key])
        cached["content_check"] = "cached"
        cached["verification_basis"] = "transaction-cache"
        cached["evidence_reused"] = True
        return cached
    verdict = verify_set(root, set_id, deep=True, evidence=evidence)
    evidence[key] = verdict
    return verdict


def verify_set(root: str, set_id: str, deep: bool = True,
               evidence: dict | None = None, cancel=None) -> dict:
    """Canonical verdict for one complete set: DBs, inventory, blobs, coverage.

    Admission is strict and artifact-derived. An empty or truncated set is not
    a recovery package; coverage is re-stated from what the package actually
    holds rather than trusted from ``coverage.complete``; profile identity is
    reconciled between the manifest and each database; and a database-only
    package can never earn a complete-installation verdict.
    """
    out = {"set_id": set_id, "state": STRUCTURAL_OK, "problems": [],
           "deep": bool(deep), "generations": [], "components": [],
           "scope": None, "coverage": None, "database_ready": False}
    path = os.path.join(root, f"{SET_PREFIX}{set_id}{SET_SUFFIX}")
    if cancel is not None and cancel():
        raise VerificationCancelled("deep verification cancelled")
    manifest, why = _read_set(path)
    if manifest is None:
        out["state"] = CORRUPT
        out["problems"].append(why)
        return out
    state = manifest.get("state") or "PUBLISHED"
    consistency = manifest.get("capture_consistency")
    if isinstance(consistency, dict) and consistency.get("consistent") is False:
        out["state"] = PARTIAL
        out["problems"].append(
            "the package was captured across a changing source "
            f"({consistency.get('window')!r}); its snapshot is not coherent")
    failures = manifest.get("failures")
    if failures is None:
        failures = []
    if not isinstance(failures, list):
        out["state"] = CORRUPT
        out["problems"].append("the set failure list is malformed")
    if state in (PENDING, CAPTURING, STAGED, VALIDATED, PARTIAL, FAILED):
        out["state"] = PARTIAL
        out["problems"].append(f"set state is {state}")
    if state == VERIFIED and failures:
        out["state"] = CORRUPT
        out["problems"].append(
            "the set claims VERIFIED while naming publication failures")

    # --- admitted generations ------------------------------------------
    profile_ids: list[int] = []
    for gen in manifest.get("generations") or []:
        if cancel is not None and cancel():
            raise VerificationCancelled("deep verification cancelled")
        profile_ids.append(gen["profile_id"])
        gen_path = os.path.join(root, gen["generation"])
        # A destructive/recovery verdict must hash the payload: a recorded
        # proof and a matching mtime are historical evidence, not identity.
        if deep:
            verdict = _generation_verdict(gen_path, evidence,
                                          gen.get("sha256"))
        else:
            verdict = verify_generation(gen_path, deep=False, use_cache=False)
        out["generations"].append(verdict)
        out["components"].append(gen_path)
        if deep and verdict["state"] != VERIFIED:
            out["state"] = CORRUPT
        elif not deep and verdict["state"] != STRUCTURAL_OK:
            out["state"] = CORRUPT
        out["problems"].extend(verdict["problems"])
        actual = verdict.get("hash_sha256") or verdict.get("sha256")
        if deep and actual and gen.get("sha256") and actual != gen["sha256"]:
            out["state"] = CORRUPT
            out["problems"].append(
                f"generation {gen['generation']} actual digest {actual} != "
                f"set digest {gen['sha256']}")
        recorded = _generation_identity(gen_path)
        if recorded is None or recorded.get("sha256") != gen.get("sha256"):
            out["state"] = CORRUPT
            out["problems"].append(
                f"generation {gen['generation']} disagrees with the set")
            continue
        if not is_within_resolved(root, gen_path):
            out["state"] = CORRUPT
            out["problems"].append(
                f"generation {gen['generation']} escapes the package root")
            continue
        if deep:
            actual_pid = _profile_id(gen_path)
            if actual_pid is not None:
                try:
                    actual_pid = int(actual_pid)
                except (TypeError, ValueError):
                    out["state"] = CORRUPT
                    out["problems"].append(
                        f"generation {gen['generation']} records an invalid "
                        f"profile identity")
                else:
                    if actual_pid != gen["profile_id"]:
                        out["state"] = CORRUPT
                        out["problems"].append(
                            f"generation {gen['generation']} is profile "
                            f"{actual_pid} but the set names profile "
                            f"{gen['profile_id']}")
    if len(set(profile_ids)) != len(profile_ids):
        out["state"] = CORRUPT
        out["problems"].append("the set names the same profile more than once")
    expected_ids = manifest.get("profile_ids")
    if expected_ids is None:
        # Missing evidence is not false evidence: a package published before
        # profile ids were recorded can still hold verified databases. Report
        # limited confidence instead of inventing the identity set.
        if out["state"] != CORRUPT:
            out["state"] = PARTIAL
        out["problems"].append(
            "limited confidence: the set does not declare its profile id set")
    elif sorted(expected_ids) != sorted(profile_ids):
        out["state"] = CORRUPT
        out["problems"].append(
            f"the declared profile set {sorted(expected_ids)} does not match "
            f"the admitted generations {sorted(profile_ids)}")

    # --- attachment inventory ------------------------------------------
    att = manifest.get("attachments")
    inventory_files: dict | None = None
    inventory_ok = False
    if att is not None:
        inv_name = os.path.basename(str(att.get("inventory") or ""))
        inv_path = os.path.join(root, ATTACH_DIR, inv_name)
        out["components"].append(inv_path)
        if not is_within_resolved(root, inv_path):
            out["state"] = CORRUPT
            out["problems"].append("inventory escapes the package root")
        elif not os.path.isfile(inv_path):
            out["state"] = CORRUPT
            out["problems"].append(
                f"attachment inventory {inv_name} is missing")
        else:
            inv = _strict_inventory(inv_path, deep=deep, package_root=root,
                                    evidence=evidence, cancel=cancel)
            if inv["state"] == CORRUPT:
                out["state"] = CORRUPT
            else:
                inventory_ok = True
            inventory_files = inv["files"]
            out["problems"].extend(inv["problems"])
            if att.get("file_count") != len(inv["files"]):
                out["state"] = CORRUPT
                out["problems"].append(
                    f"the set records {att.get('file_count')!r} attachment "
                    f"members but the inventory lists {len(inv['files'])}")

    # --- the inventory must be cryptographically bound to the commit ----
    binding = manifest.get("inventory_binding")
    if att is not None:
        if binding is None:
            if out["state"] != CORRUPT:
                out["state"] = PARTIAL
            out["problems"].append(
                "limited confidence: the attachment inventory is not bound to "
                "the set commit, so a silently removed member cannot be "
                "ruled out")
        elif inventory_ok:
            try:
                actual_inv_sha = sha256_file(inv_path)
            except OSError as e:
                out["state"] = CORRUPT
                out["problems"].append(
                    f"the inventory could not be read for its binding: {e}")
            else:
                if actual_inv_sha != binding["sha256"]:
                    out["state"] = CORRUPT
                    out["problems"].append(
                        "the inventory bytes do not match the set binding")
                members = inventory_files or {}
                if binding["member_count"] != len(members):
                    out["state"] = CORRUPT
                    out["problems"].append(
                        f"the binding names {binding['member_count']} members "
                        f"but the inventory holds {len(members)}")
                if binding["members_digest"] != _members_digest(members):
                    out["state"] = CORRUPT
                    out["problems"].append(
                        "the inventory member digest does not match the set "
                        "binding")
                for required in binding.get("required_members") or []:
                    if required not in members:
                        out["state"] = CORRUPT
                        out["problems"].append(
                            f"required member {required!r} is declared by the "
                            f"binding but absent from the inventory")
                if manifest.get("source_registry_present") and \
                        "profiles.json" not in members:
                    out["state"] = CORRUPT
                    out["problems"].append(
                        "profiles.json existed at the source but is absent "
                        "from the bound inventory")
                if manifest.get("source_config_present") and \
                        "backup_config.json" not in members:
                    out["state"] = CORRUPT
                    out["problems"].append(
                        "backup_config.json existed at the source but is "
                        "absent from the bound inventory")

    # --- coverage must be derived from admitted artifacts --------------
    coverage = manifest.get("coverage")
    if coverage is None:
        # A legacy package may be structurally sound but it cannot prove
        # completeness; report limited confidence instead of inventing it.
        out["state"] = PARTIAL
        out["problems"].append(
            "no completeness evidence: the package predates coverage "
            "recording, so only limited confidence is possible")
        out["coverage"] = None
    else:
        if coverage.get("schema") != COVERAGE_SCHEMA:
            out["state"] = CORRUPT
            out["problems"].append(
                f"coverage schema is {coverage.get('schema')!r}, expected "
                f"{COVERAGE_SCHEMA}")
        if coverage.get("derived_from") != "published-artifacts":
            out["state"] = CORRUPT
            out["problems"].append(
                "coverage was not derived from published artifacts")
        items = coverage.get("items")
        canonical = {key: mandatory for key, mandatory, _d in COVERAGE_ITEMS}
        claimed: dict[str, dict] = {}
        if not isinstance(items, list):
            out["state"] = CORRUPT
            out["problems"].append("coverage has no item list")
        else:
            for item in items:
                if not isinstance(item, dict) or item.get("item") not in canonical:
                    out["state"] = CORRUPT
                    out["problems"].append("coverage carries an unknown item")
                    continue
                key = item["item"]
                if key in claimed:
                    out["state"] = CORRUPT
                    out["problems"].append(
                        f"coverage names item {key} more than once")
                    continue
                claimed[key] = item
                if item.get("mandatory") != canonical[key]:
                    out["state"] = CORRUPT
                    out["problems"].append(
                        f"coverage item {key} changes its mandatory flag")
                if not isinstance(item.get("included"), bool):
                    out["state"] = CORRUPT
                    out["problems"].append(
                        f"coverage item {key} has no boolean inclusion")
        if set(claimed) != set(canonical):
            out["state"] = CORRUPT
            out["problems"].append(
                "coverage does not describe every required item")
        derived = coverage_inventory(
            "", include_attachments=(att is not None),
            include_audio=bool(manifest.get("include_audio")),
            evidence=_package_coverage_evidence(
                manifest, inventory_files, inventory_ok,
                inv.get("capture_scope") if att is not None and
                inventory_ok else None))
        out["coverage"] = derived
        if coverage.get("complete") is not derived["complete"]:
            out["state"] = CORRUPT
            out["problems"].append(
                f"coverage claims complete={coverage.get('complete')!r} but "
                f"the admitted artifacts prove complete="
                f"{derived['complete']!r}")
        if sorted(coverage.get("mandatory_missing") or []) != \
                sorted(derived["mandatory_missing"]):
            out["state"] = CORRUPT
            out["problems"].append(
                "coverage mandatory_missing disagrees with the admitted "
                "artifacts: " + ", ".join(derived["mandatory_missing"]))
        for key, item in claimed.items():
            proven = next((value["included"] for value in derived["items"]
                           if value["item"] == key), None)
            if item.get("included") is not proven:
                out["state"] = CORRUPT
                out["problems"].append(
                    f"coverage item {key} claims included="
                    f"{item.get('included')!r} but the package proves "
                    f"{proven!r}")
        if not derived["complete"]:
            if out["state"] != CORRUPT:
                out["state"] = PARTIAL
            missing = ", ".join(derived["mandatory_missing"])
            out["problems"].append(f"coverage incomplete: {missing}")

        # --- scope honesty ----------------------------------------------
        if derived["complete"] and att is not None and inventory_ok:
            derived_scope = SCOPE_COMPLETE
        elif att is None:
            derived_scope = SCOPE_DATABASE
        else:
            derived_scope = SCOPE_INCOMPLETE
        scope = manifest.get("scope")
        if scope is None:
            out["state"] = PARTIAL if out["state"] != CORRUPT else out["state"]
            out["problems"].append(
                "the package does not declare its recovery scope")
        elif scope != derived_scope:
            out["state"] = CORRUPT
            out["problems"].append(
                f"the package claims scope {scope!r} but its admitted "
                f"components support {derived_scope!r}")
        out["scope"] = derived_scope
        checkpoint = manifest.get("checkpoint")
        if isinstance(checkpoint, dict):
            proven_items = {value["item"]: value["included"]
                            for value in derived["items"]}
            for required_item in checkpoint.get("required_items") or []:
                if proven_items.get(required_item) is not True:
                    out["state"] = CORRUPT
                    out["problems"].append(
                        f"the checkpoint requires {required_item!r} but the "
                        f"package does not cover it")

        # --- registry identity -----------------------------------------
        if deep and inventory_ok and "profiles.json" in (inventory_files or {}):
            meta = inventory_files["profiles.json"]
            blob = os.path.join(root, ATTACH_DIR, BLOBS_SUBDIR,
                                meta["sha256"])
            data = _read_json(blob)
            declared = _registry_declared_ids(data) if data else None
            if declared:
                if sorted(declared) != sorted(profile_ids):
                    out["state"] = CORRUPT
                    out["problems"].append(
                        f"profiles.json declares {sorted(declared)} but the "
                        f"package holds profiles {sorted(profile_ids)}")

    if out["problems"] and out["state"] != PARTIAL:
        out["state"] = CORRUPT
    if deep and out["state"] == STRUCTURAL_OK:
        out["state"] = VERIFIED
    attachment_items = {"attachments", "local_files"}
    out["database_ready"] = bool(
        deep
        and out["generations"]
        and all(verdict["state"] == VERIFIED
                for verdict in out["generations"])
        and out["state"] != CORRUPT
        and (out["coverage"] is None or all(
            item["included"] for item in out["coverage"]["items"]
            if item["mandatory"] and item["item"] not in attachment_items)))
    return out


def export_generation(gen_path: str, dest_path: str) -> str:
    """Copy one generation out for sharing. Never modifies the original."""
    if not os.path.isfile(gen_path):
        raise FileNotFoundError(gen_path)
    _admit(dest_path, "export destination")
    manifest = read_manifest(gen_path)
    want = str(manifest.get("sha256") or "")
    parent = os.path.dirname(os.path.abspath(dest_path)) or "."
    staging = f"{dest_path}.staging-{os.getpid()}-{secrets.token_hex(4)}"
    try:
        _require_space(parent, os.path.getsize(gen_path),
                       "generation export")
        shutil.copy2(gen_path, staging)
        got = sha256_file(staging)
        if want and want != got:
            raise RuntimeError(
                f"exported copy does not match the recorded hash: "
                f"{got} != {want}")
        os.replace(staging, dest_path)
    except BaseException as exc:
        try:
            os.remove(staging)
        except OSError:
            pass
        if _is_destination_full(exc):
            raise _destination_full_refusal(dest_path, exc) from exc
        raise
    return got


# --- coverage inventory ----------------------------------------------------

#: What a FastPrompter installation actually needs to be reconstructed.
#: ``mandatory`` content is the difference between "recovered" and "recovered
#: your notes but lost your projects, colours and identity"; ``optional`` is
#: reproducible or non-essential. A SQLite-only backup must never be advertised
#: as a complete application backup, so every entry states whether THIS package
#: carries it.
COVERAGE_ITEMS = (
    ("profile_databases", True,
     "every profile's SQLite store (silos, snippets, settings, history)"),
    ("profile_registry", True,
     "which profiles exist and how they are addressed"),
    ("normal_silos", True, "active note text"),
    ("archived_silos", True, "archived note text"),
    ("snippets", True, "snippet text and names"),
    ("settings", True, "settings that are not reconstructible"),
    ("colors_and_tags", True, "per-silo colours and tick marks"),
    ("ordering", True, "project and silo order"),
    ("revision_history", True,
     "silo_text_history_v1: per-note before/after revisions"),
    ("stable_identities", True,
     "silo_identity_v1: identity, not slot number"),
    ("nested_hierarchy", True, "silo_children / gap structure"),
    ("sync_configuration", True, "sync mode and destination, from settings"),
    ("backup_configuration", True,
     "backup_config.json, stored beside the database so a damaged store "
     "cannot lose its own policy"),
    ("attachments", True,
     "the File Container tree the notes reference"),
    ("local_files", True, "files written through the File Container"),
    ("user_audio", False,
     "operator-local audio; optional because it is large and not required to "
     "read the notes"),
    ("recovery_metadata", True,
     "manifest, hashes, schema versions and profile identity needed to "
     "reconstruct"),
)


def coverage_inventory(data_dir: str, *, include_attachments: bool,
                       include_audio: bool, evidence: dict | None = None) -> dict:
    """Versioned statement of what a package built from ``data_dir`` covers.

    With ``evidence`` (what the published package actually holds) the answer
    is derived from artifacts, not from configuration intent: the admitted
    profile count must EQUAL the expected count, attachments require an
    inventory (an empty-but-enumerated source still counts as complete), and
    registry/configuration inclusion is proven by the captured member or by a
    recorded absence at the source. Without evidence the answer falls back to
    inspecting the source tree, which is what the policy preview needs before a
    package exists; a preview is marked as such and is never accepted as a
    published coverage statement.
    """
    ev = evidence or {}
    published = evidence is not None
    captured = set(ev.get("captured") or ())
    expected_profiles = ev.get("expected_profile_count")
    expected_ids = ev.get("expected_profile_ids")
    profile_count = ev.get("profile_count")
    if profile_count is None:
        profile_count = len(discover_profile_databases(data_dir))
    if published:
        profile_complete = (
            bool(profile_count)
            and expected_profiles is not None
            and int(profile_count) == int(expected_profiles)
            and (expected_ids is None
                 or int(profile_count) == len(set(expected_ids))))
        if expected_profiles is None:
            profile_complete = False
    else:
        profile_complete = bool(profile_count) and (
            expected_profiles is None
            or int(profile_count) >= int(expected_profiles))
    registry_exists = ev.get("source_registry_present")
    if registry_exists is None:
        registry_exists = os.path.isfile(os.path.join(data_dir, "profiles.json"))
    config_exists = ev.get("source_config_present")
    if config_exists is None:
        config_exists = os.path.isfile(os.path.join(data_dir, "backup_config.json"))
    scan_state = ev.get("attachment_scan_state")
    if scan_state is None:
        if not include_attachments:
            scan_state = "disabled"
        elif published:
            scan_state = "failed"
        else:
            scan_state = ("complete" if os.path.isdir(
                os.path.join(data_dir, "files")) else "missing")
    inventory_present = ev.get("attachment_inventory")
    if inventory_present is None:
        # A preview describes what a package WOULD carry; a published answer
        # must be given the actual inventory fact by its caller.
        inventory_present = bool(
            include_attachments and scan_state == "complete" and not published)
    audio_captured = ev.get("audio_captured")
    if audio_captured is None:
        audio_captured = bool(include_audio) and (
            os.path.isfile(os.path.join(data_dir, "audio.db"))
            or os.path.isfile(os.path.join(data_dir, "personal_audio.json")))

    items = []
    for key, mandatory, description in COVERAGE_ITEMS:
        detail = ""
        if key in ("attachments", "local_files"):
            included = bool(include_attachments
                            and scan_state in ("complete", "empty")
                            and inventory_present)
            reason = "" if included else (
                "attachment archiving is disabled in the backup policy"
                if not include_attachments else
                f"the attachment capture state is {scan_state!r}")
        elif key == "user_audio":
            included = bool(include_audio and audio_captured)
            reason = "" if included else (
                "operator audio is not selected in the backup policy")
        elif key == "profile_registry":
            # Absent registry means a single-profile install addressed by
            # convention; nothing is lost. Present-but-uncaptured is the defect.
            included = ("profiles.json" in captured or not registry_exists)
            reason = "" if included else (
                "profiles.json exists but is not in the published package")
        elif key == "backup_configuration":
            included = ("backup_config.json" in captured or not config_exists)
            reason = "" if included else (
                "backup_config.json exists but is not in the published package")
            if not config_exists:
                detail = "no backup_config.json: shipped defaults are in force"
        else:
            included = profile_complete
            reason = "" if included else (
                f"only {profile_count} of {expected_profiles} profile stores "
                f"were published" if expected_profiles is not None
                else "no profile database found")
        items.append({
            "item": key,
            "mandatory": mandatory,
            "included": bool(included),
            "description": description,
            "reason_missing": reason,
            "detail": detail,
        })
    mandatory_missing = [i["item"] for i in items
                         if i["mandatory"] and not i["included"]]
    return {
        "schema": COVERAGE_SCHEMA,
        "complete": not mandatory_missing,
        "mandatory_missing": mandatory_missing,
        "items": items,
        "derived_from": "published-artifacts" if published
                        else "source-tree-preview",
        "note": ("A database-only package is NOT a complete application "
                 "backup. 'complete' here means every mandatory item is "
                 "present in THIS package."),
    }


def recover_into_clean_installation(generation_path: str,
                                    target_data_dir: str,
                                    profile_id: int = 1) -> dict:
    """Place a generation in an empty data directory and prove it reads back.

    §3 requires verifying recovery without access to the original production
    directory. This never touches the source installation: it writes into
    ``target_data_dir`` (a fresh directory) and reads the result back.
    """
    manifest = admit_generation(generation_path)
    _admit(target_data_dir, "clean-install target")
    os.makedirs(target_data_dir, exist_ok=True)
    existing = os.listdir(target_data_dir)
    name = ("local_data_v15.db" if int(profile_id) == 1
            else f"local_data_v15_p{int(profile_id)}.db")
    target = os.path.join(target_data_dir, name)
    if os.path.exists(target):
        raise FileExistsError(f"target already holds a database: {target}")

    _require_space(target_data_dir, os.path.getsize(generation_path),
                   "recovered profile database")
    try:
        shutil.copy2(generation_path, target)
    except BaseException as exc:
        try:
            os.remove(target)
        except OSError:
            pass
        if _is_destination_full(exc):
            raise _destination_full_refusal(target_data_dir, exc) from exc
        raise
    got = sha256_file(target)
    if got != manifest.get("sha256"):
        try:
            os.remove(target)
        except OSError:
            pass
        raise RuntimeError(
            f"recovered copy does not match the recorded hash: "
            f"{got} != {manifest.get('sha256')}")
    ok, detail = verify(target)
    if not ok:
        raise RuntimeError(f"recovered copy does not verify: {detail}")

    notes, archived = count_notes(target)
    con = sqlite3.connect(pathlib.Path(target).as_uri() + "?mode=ro", uri=True)
    try:
        con.execute("PRAGMA query_only=ON")
        tables = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        settings = con.execute(
            "SELECT COUNT(*) FROM settings").fetchone()[0] \
            if "settings" in tables else 0
        history = con.execute(
            "SELECT COUNT(*) FROM silo_text_history_v1").fetchone()[0] \
            if "silo_text_history_v1" in tables else 0
        identities = con.execute(
            "SELECT COUNT(*) FROM silo_identity_v1").fetchone()[0] \
            if "silo_identity_v1" in tables else 0
    finally:
        con.close()
    return {"target": target, "profile_id": profile_id,
            "verified": True, "silo_count": notes, "archive_count": archived,
            "settings_rows": settings, "history_rows": history,
            "identity_rows": identities,
            "preexisting_entries": existing,
            "scope": "database-only"}


# --- semantic anomaly detection (§7) --------------------------------------

#: A single commit that empties at least this many notes, or at least this
#: fraction of a project's non-empty notes, is treated as worth flagging.
#: Both are deliberately conservative: a legitimate bulk cleanup is common, a
#: structurally valid store whose notes silently vanished is not, and the cost
#: of a false positive is only a protected copy and a warning.
MASS_CLEAR_MIN_COUNT = 5
MASS_CLEAR_FRACTION = 0.5


RECOVERY_INTENT_SCHEMA = 1
RECOVERY_INTENT_PREFIX = ".fp-recovery-intent-"
RECOVERY_OWNERSHIP = ".fp-recovery-ownership.json"
RECOVERY_OWNERSHIP_SCHEMA = 1
RECOVERY_KIND = "fastprompter-recovered-installation"
_RECOVERY_TXN_RE = re.compile(r"^[0-9a-f]{16,64}$")
_RECOVERY_LOCKS: dict[str, threading.RLock] = {}
_RECOVERY_LOCKS_GUARD = threading.Lock()


def _profile_db_name(profile_id) -> str:
    pid = int(profile_id)
    return ("local_data_v15.db" if pid == 1
            else f"local_data_v15_p{pid}.db")


def _recovery_intent_path(target_data_dir: str) -> str:
    absolute = os.path.abspath(target_data_dir)
    return os.path.join(os.path.dirname(absolute),
                        RECOVERY_INTENT_PREFIX
                        + os.path.basename(absolute) + ".json")


def _plain_absolute(path: str) -> str | None:
    """Absolute path that is not itself a link or reparse point.

    Containment is decided separately by :func:`is_within_resolved`, which
    resolves every ancestor; requiring the path to equal its own ``realpath``
    here would reject a legitimate junction above the recovery parent.
    """
    if not isinstance(path, str) or not path:
        return None
    try:
        absolute = os.path.abspath(path)
        if os.path.islink(absolute):
            return None
    except (OSError, ValueError):
        return None
    return absolute


def _recovery_staging_name_ok(staging: str, target: str) -> bool:
    """The staging name that ``recover_set`` itself creates, nothing else."""
    target_base = os.path.basename(os.path.normpath(target))
    if not target_base:
        return False
    pattern = re.compile(r"^\." + re.escape(target_base)
                         + r"\.fp-recovery-\d{1,10}-[0-9a-f]{4,}$")
    return bool(pattern.match(os.path.basename(os.path.normpath(staging))))


def _recovery_ownership_valid(staging: str, intent: dict) -> bool:
    """Positive proof that this exact staging tree was created by us."""
    try:
        if os.path.islink(staging) or not os.path.isdir(staging):
            return False
        stat = os.stat(staging)
    except OSError:
        return False
    marker = _read_json(os.path.join(staging, RECOVERY_OWNERSHIP))
    if not isinstance(marker, dict):
        return False
    if marker.get("schema") != RECOVERY_OWNERSHIP_SCHEMA:
        return False
    if marker.get("producer") != "fastprompter" or \
            marker.get("kind") != RECOVERY_KIND:
        return False
    if marker.get("txn") != intent.get("txn"):
        return False
    if os.path.normcase(os.path.abspath(str(marker.get("staging") or ""))) != \
            os.path.normcase(os.path.abspath(staging)):
        return False
    if os.path.normcase(os.path.abspath(str(marker.get("target") or ""))) != \
            os.path.normcase(os.path.abspath(str(intent.get("target") or ""))):
        return False
    return (marker.get("dev"), marker.get("ino")) == (stat.st_dev, stat.st_ino)


def _recovery_intent_problems(intent: dict, parent: str, name: str) \
        -> list[str]:
    """Everything an intent must prove before it may authorize a mutation."""
    problems: list[str] = []
    if not isinstance(intent, dict):
        return ["unreadable recovery intent"]
    if intent.get("schema") != RECOVERY_INTENT_SCHEMA:
        problems.append(f"schema={intent.get('schema')!r}")
    if intent.get("producer") != "fastprompter" or \
            intent.get("kind") != RECOVERY_KIND:
        problems.append(f"producer/kind={intent.get('producer')!r}/"
                        f"{intent.get('kind')!r}")
    txn = intent.get("txn")
    if not isinstance(txn, str) or not _RECOVERY_TXN_RE.match(txn):
        problems.append(f"transaction identity {txn!r}")
    state = intent.get("state")
    if state not in ("prepared", "committed"):
        problems.append(f"state {state!r}")
    staging = intent.get("staging")
    target = intent.get("target")
    if not isinstance(staging, str) or not isinstance(target, str):
        problems.append("missing staging/target")
        return problems
    plain_staging = _plain_absolute(staging)
    plain_target = _plain_absolute(target)
    if plain_staging is None or plain_target is None:
        problems.append("a recovery path resolves through a link or "
                        "reparse point")
        return problems
    if os.path.normcase(plain_staging) == os.path.normcase(plain_target):
        problems.append("staging equals target")
    parent_plain = _plain_absolute(parent)
    if parent_plain is None or \
            not is_within_resolved(parent_plain, plain_staging) or \
            not is_within_resolved(parent_plain, plain_target):
        problems.append("a recovery path escapes the recovery parent")
    if os.path.normcase(plain_staging) == \
            os.path.normcase(parent_plain):
        problems.append("staging equals the recovery parent")
    if os.path.normcase(plain_target) == os.path.normcase(parent_plain):
        problems.append("target equals the recovery parent")
    expected_name = RECOVERY_INTENT_PREFIX + \
        os.path.basename(os.path.normpath(plain_target)) + ".json"
    if name != expected_name:
        problems.append(f"intent name {name!r} does not name its target")
    if not _recovery_staging_name_ok(plain_staging, plain_target):
        problems.append("staging is not a recovery staging tree")
    if os.path.islink(plain_target):
        problems.append("target is a link or reparse point")
    if problems:
        return problems
    if os.path.exists(plain_staging) and \
            not _recovery_ownership_valid(plain_staging, intent):
        problems.append("staging carries no ownership proof for this "
                        "transaction")
    return problems


@contextmanager
def _recovery_lock(parent: str):
    """Serialize recovery transactions that share one recovery parent."""
    key = os.path.normcase(os.path.realpath(os.path.abspath(parent)))
    with _RECOVERY_LOCKS_GUARD:
        lock = _RECOVERY_LOCKS.setdefault(key, threading.RLock())
    if not lock.acquire(timeout=30.0):
        raise RestoreBusy(f"another thread is recovering {parent!r}")
    fd = None
    try:
        os.makedirs(parent, exist_ok=True)
        lock_path = os.path.join(parent, ".fp-recovery.lock")
        _admit(lock_path, "recovery lock")
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR)
        try:
            _os_lock(fd)
        except OSError:
            os.close(fd)
            raise RestoreBusy(f"another process is recovering {parent!r}")
        try:
            yield
        finally:
            _os_unlock(fd)
            os.close(fd)
    finally:
        lock.release()


def _recovered_installation_problems(staging: str, root: str, manifest: dict,
                                     scope: str) -> list[str]:
    """Prove the staged installation is the package, semantically."""
    problems: list[str] = []
    for gen in manifest.get("generations") or []:
        profile_id = int(gen["profile_id"])
        target = os.path.join(staging, _profile_db_name(profile_id))
        if not os.path.isfile(target):
            problems.append(f"profile {profile_id}: recovered database is "
                            f"missing")
            continue
        try:
            if sha256_file(target) != gen["sha256"]:
                problems.append(f"profile {profile_id}: recovered bytes do "
                                f"not match the generation digest")
                continue
        except OSError as e:
            problems.append(f"profile {profile_id}: {e}")
            continue
        ok, detail = verify(target)
        if not ok:
            problems.append(f"profile {profile_id}: sqlite {detail}")
            continue
        recorded_pid = _profile_id(target)
        if recorded_pid is not None:
            try:
                recorded_pid = int(recorded_pid)
            except (TypeError, ValueError):
                recorded_pid = None
            if recorded_pid is not None and recorded_pid != profile_id:
                problems.append(
                    f"profile {profile_id}: recovered database declares "
                    f"profile {recorded_pid}")
        source = os.path.join(root, gen["generation"])
        expected = database_semantics(source)
        actual = database_semantics(target)
        if not actual["ok"]:
            problems.append(f"profile {profile_id}: semantic readback failed: "
                            f"{actual['error']}")
            continue
        differences = _semantics_equal(expected, actual)
        if differences:
            problems.append(
                f"profile {profile_id}: recovered content differs: "
                + "; ".join(differences[:5]))
        generation_manifest = read_manifest(source) or {}
        if isinstance(generation_manifest.get("silo_count"), int) and \
                generation_manifest["silo_count"] != actual["normal_count"]:
            problems.append(
                f"profile {profile_id}: {actual['normal_count']} normal notes "
                f"but the generation recorded "
                f"{generation_manifest['silo_count']}")
        if isinstance(generation_manifest.get("archive_count"), int) and \
                generation_manifest["archive_count"] != actual["archive_count"]:
            problems.append(
                f"profile {profile_id}: {actual['archive_count']} archived "
                f"notes but the generation recorded "
                f"{generation_manifest['archive_count']}")

    if scope != SCOPE_COMPLETE:
        return problems
    att = manifest.get("attachments")
    if att is None:
        return problems
    inv_path = os.path.join(root, ATTACH_DIR,
                            os.path.basename(str(att.get("inventory") or "")))
    inventory, reasons = _load_inventory_for_restore(inv_path)
    if reasons or inventory is None:
        problems.append("the source inventory is not restorable")
        return problems
    for rel, meta in inventory["files"].items():
        target = os.path.join(staging, rel.replace("/", os.sep))
        if not is_within_resolved(staging, target):
            problems.append(f"{rel!r}: restored path escapes the installation")
            continue
        if not os.path.isfile(target):
            problems.append(f"{rel!r}: attachment was not restored")
            continue
        try:
            if os.path.getsize(target) != meta["size"] or \
                    sha256_file(target) != meta["sha256"]:
                problems.append(f"{rel!r}: restored attachment differs from "
                                f"the inventory")
        except OSError as e:
            problems.append(f"{rel!r}: {e}")

    profile_ids = sorted(int(gen["profile_id"])
                         for gen in manifest.get("generations") or [])
    if manifest.get("source_config_present"):
        config = os.path.join(staging, "backup_config.json")
        if not os.path.isfile(config):
            problems.append("backup_config.json existed at the source but was "
                            "not restored")
        else:
            try:
                with open(config, encoding="utf-8") as handle:
                    json.load(handle)
            except (OSError, ValueError):
                problems.append("restored backup_config.json is not valid JSON")
    if manifest.get("source_registry_present"):
        registry = os.path.join(staging, "profiles.json")
        if not os.path.isfile(registry):
            problems.append("profiles.json existed at the source but was not "
                            "restored")
        else:
            data = _read_json(registry)
            declared = _registry_declared_ids(data) if data else None
            if declared and sorted(declared) != profile_ids:
                problems.append(
                    f"restored profiles.json declares {sorted(declared)} but "
                    f"the package holds {profile_ids}")
    return problems


def _write_recovery_ownership(staging: str, target: str, txn: str) -> str:
    """Record, inside the staging tree, who created it and for which target."""
    stat = os.stat(staging)
    marker = {
        "schema": RECOVERY_OWNERSHIP_SCHEMA,
        "producer": "fastprompter",
        "kind": RECOVERY_KIND,
        "txn": txn,
        "staging": os.path.abspath(staging),
        "target": os.path.abspath(target),
        "dev": stat.st_dev,
        "ino": stat.st_ino,
        "created_utc": _utc_stamp(),
    }
    path = os.path.join(staging, RECOVERY_OWNERSHIP)
    _admit(path, "recovery ownership marker")
    _atomic_json(path, marker)
    return path


def _looks_like_installation(target: str) -> bool:
    """A recovered installation must contain at least one profile store."""
    try:
        names = os.listdir(target)
    except OSError:
        return False
    return any(PROFILE_DB_RE.match(name) for name in names)


def _publish_recovered_installation(staging: str, target_data_dir: str) -> None:
    """Atomically publish a fully accepted staging installation.

    The target was admitted empty. A durable PREPARED intent names the staging
    and target paths, a transaction identity and whether the target
    pre-existed; the staging tree carries a matching ownership marker. A crash
    between the empty-directory removal and the rename is therefore a
    classified recoverable state, never a silent half-installation, and a
    forged or legacy intent can never authorize deletion.
    """
    target = os.path.abspath(target_data_dir)
    staging = os.path.abspath(staging)
    parent = os.path.dirname(target)
    if os.path.normcase(staging) == os.path.normcase(target):
        raise BackupRefused("staging_equals_target",
                            "recovery staging and destination are the same "
                            "tree")
    if not is_within_resolved(parent, staging) or \
            os.path.normcase(os.path.dirname(staging)) != \
            os.path.normcase(parent):
        raise BackupRefused(
            "staging_outside_parent",
            f"recovery staging {staging!r} is not a sibling of {target!r}")
    if not _recovery_staging_name_ok(staging, target):
        raise BackupRefused(
            "staging_not_owned",
            f"recovery staging {os.path.basename(staging)!r} is not a "
            f"FastPrompter staging tree for {target!r}")
    intent_path = _recovery_intent_path(target)
    with _recovery_lock(parent):
        if os.path.exists(intent_path):
            # A preserved or unfinished journal owns this destination until the
            # operator or a recovery pass resolves it. Overwriting it would
            # erase the only record of the earlier transaction.
            raise BackupRefused(
                "recovery_journal_present",
                f"{os.path.basename(intent_path)} already exists beside "
                f"{target}; resolve it before publishing again")
        target_preexisted = os.path.isdir(target)
        if os.path.lexists(target) and not target_preexisted:
            raise BackupRefused(
                "target_not_directory",
                f"{target} exists and is not a directory; refusing to "
                f"replace it")
        if target_preexisted and os.listdir(target):
            raise BackupRefused(
                "target_not_empty",
                f"{target} is not an empty installation")
        txn = secrets.token_hex(16)
        _write_recovery_ownership(staging, target, txn)
        intent = {"schema": RECOVERY_INTENT_SCHEMA,
                  "producer": "fastprompter", "kind": RECOVERY_KIND,
                  "txn": txn, "state": "prepared",
                  "staging": staging, "target": target,
                  "target_preexisted": bool(target_preexisted),
                  "created_utc": _utc_stamp()}
        _admit(intent_path, "recovery transaction intent")
        _atomic_json(intent_path, intent)
        try:
            if target_preexisted:
                os.rmdir(target)
            os.replace(staging, target)
        except BaseException:
            if target_preexisted and not os.path.exists(target):
                try:
                    os.makedirs(target, exist_ok=True)
                except OSError:
                    pass
            try:
                os.remove(intent_path)
            except OSError:
                pass
            raise
        # The rename is the publication. Mark the journal committed before
        # removing anything, then drop the ownership marker and the journal.
        # A failure at any of these steps leaves a journal every later pass
        # can finish from; nothing is swallowed.
        intent["state"] = "committed"
        try:
            _atomic_json(intent_path, intent)
        except OSError:
            return                    # PREPARED + renamed: recovery resolves it
        try:
            os.remove(os.path.join(target, RECOVERY_OWNERSHIP))
        except OSError:
            # The marker is harmless where it is; the committed journal stays
            # so a later pass can retry the cleanup and report it.
            return
        try:
            os.remove(intent_path)
        except OSError:
            pass


def recover_installations(parent_dir: str) -> dict:
    """Resolve installation publication intents left by an interrupted run.

    Admission is strict: only a FastPrompter intent carrying a valid schema,
    producer, transaction identity, canonical contained paths, the exact
    staging name this program creates and a matching ownership marker for the
    exact staging object may authorize a mutation. Everything else -- legacy,
    malformed, forged, contradictory or ambiguous -- is preserved and
    reported.

    PREPARED + staging present + target absent: the destination was empty (or
    never created) before publication, so the staging tree is discarded and
    the empty destination is restored only when it pre-existed.
    PREPARED + staging absent + non-empty target: the rename completed but the
    commit marker did not; the recovered installation stands and the intent is
    cleared. A committed intent whose target is missing or empty is preserved:
    that is a recovery incident, not cleanup.
    """
    parent_dir = os.path.abspath(parent_dir)
    _admit(parent_dir, "recovery parent")
    if not os.path.isdir(parent_dir):
        return {"resolved": [], "preserved": []}
    resolved: list[dict] = []
    preserved: list[str] = []
    with _recovery_lock(parent_dir):
        for name in sorted(os.listdir(parent_dir)):
            if not name.startswith(RECOVERY_INTENT_PREFIX) or \
                    not name.endswith(".json"):
                continue
            path = os.path.join(parent_dir, name)
            intent = _read_json(path)
            problems = _recovery_intent_problems(intent, parent_dir, name)
            if problems:
                preserved.append(
                    f"{name}: {'; '.join(problems)}; preserved")
                continue
            staging = os.path.abspath(intent["staging"])
            target = os.path.abspath(intent["target"])
            state = intent["state"]
            if state == "committed":
                if not os.path.isdir(target) or os.path.islink(target) or \
                        not _looks_like_installation(target):
                    preserved.append(
                        f"{name}: committed intent has no target "
                        f"installation; preserved")
                    continue
                if os.path.exists(staging):
                    if not _recovery_ownership_valid(staging, intent):
                        preserved.append(
                            f"{name}: staging ownership proof does not match; "
                            f"preserved")
                        continue
                    try:
                        shutil.rmtree(staging)
                    except OSError as e:
                        preserved.append(
                            f"{name}: staging could not be removed ({e}); "
                            f"preserved")
                        continue
                    if os.path.exists(staging):
                        preserved.append(
                            f"{name}: staging survived cleanup; preserved")
                        continue
                if not os.path.exists(target):
                    preserved.append(
                        f"{name}: target disappeared while resolving; "
                        f"preserved")
                    continue
                marker = os.path.join(target, RECOVERY_OWNERSHIP)
                try:
                    if os.path.isfile(marker):
                        os.remove(marker)
                except OSError as e:
                    preserved.append(
                        f"{name}: ownership marker could not be cleared "
                        f"({e}); journal preserved")
                    continue
                try:
                    os.remove(path)
                except OSError as e:
                    preserved.append(
                        f"{name}: intent could not be removed ({e}); "
                        f"preserved")
                    continue
                resolved.append({"intent": name, "state": "committed_cleaned"})
                continue
            # --- prepared ---------------------------------------------
            if os.path.isdir(staging) and not os.path.exists(target):
                if not _recovery_ownership_valid(staging, intent):
                    preserved.append(
                        f"{name}: staging ownership proof does not match; "
                        f"preserved")
                    continue
                try:
                    shutil.rmtree(staging)
                except OSError as e:
                    preserved.append(
                        f"{name}: staging could not be removed ({e}); "
                        f"preserved")
                    continue
                if os.path.exists(staging):
                    preserved.append(
                        f"{name}: staging survived cleanup; preserved")
                    continue
                if intent.get("target_preexisted"):
                    try:
                        os.makedirs(target, exist_ok=True)
                    except OSError as e:
                        preserved.append(
                            f"{name}: target could not be restored ({e}); "
                            f"preserved")
                        continue
                    if not os.path.isdir(target):
                        preserved.append(
                            f"{name}: target restoration did not take; "
                            f"preserved")
                        continue
                try:
                    os.remove(path)
                except OSError as e:
                    preserved.append(
                        f"{name}: intent could not be removed ({e}); "
                        f"preserved")
                    continue
                resolved.append({"intent": name, "state": "rolled_back"})
            elif not os.path.exists(staging) and os.path.isdir(target):
                if not os.listdir(target) or \
                        not _looks_like_installation(target):
                    preserved.append(
                        f"{name}: staging is gone but the target holds no "
                        f"profile installation; state is ambiguous; preserved")
                    continue
                marker = os.path.join(target, RECOVERY_OWNERSHIP)
                try:
                    if os.path.isfile(marker):
                        os.remove(marker)
                except OSError as e:
                    preserved.append(
                        f"{name}: ownership marker could not be cleared "
                        f"({e}); journal preserved")
                    continue
                try:
                    os.remove(path)
                except OSError as e:
                    preserved.append(
                        f"{name}: intent could not be removed ({e}); "
                        f"preserved")
                    continue
                resolved.append({"intent": name, "state": "published"})
            else:
                preserved.append(
                    f"{name}: staging/target state is ambiguous; preserved")
    return {"resolved": resolved, "preserved": preserved}


def recover_set(root: str, set_id: str, target_data_dir: str,
                scope: str = SCOPE_COMPLETE,
                lock_timeout: float = 900.0) -> dict:
    """Recover one set under the destination package lock.

    Retention moves a set's components into quarantine before deleting them;
    without this lock a restore could read a manifest and then lose the
    generation it names halfway through, or retain a half-read package as if
    it were intact. The lock serializes restore against publish and prune.

    ``lock_timeout`` lets a caller refuse promptly when another process owns
    the package (the Backup Center must report "busy", never hang behind a
    15-minute maintenance pass).
    """
    _admit(root, "recovery root")
    with package_lock(root, timeout=lock_timeout):
        _test_barrier("restore_locked")
        return _recover_set_locked(root, set_id, target_data_dir, scope)


def _recover_set_locked(root: str, set_id: str, target_data_dir: str,
                        scope: str = SCOPE_COMPLETE) -> dict:
    """Recover a set into a clean installation, atomically and semantically.

    ``scope=SCOPE_COMPLETE`` (the default) demands a complete-installation
    package: every database, the attachment inventory and an artifact-derived
    coverage statement that includes every mandatory item. ``scope=
    SCOPE_DATABASE`` is the explicit database-only contract.

    Every component is materialized into a disposable sibling staging
    directory and compared with the source generation: byte digest, SQLite
    integrity, ordered note content in both spaces, settings, stable silo
    identities, text history and every attachment digest. The installation is
    published by a single directory rename only after that acceptance; a
    failure leaves the intended destination exactly as it was. A crash during
    publication is a classified recoverable intent, resolved by the next
    recovery pass.
    """
    if scope not in (SCOPE_COMPLETE, SCOPE_DATABASE):
        raise ValueError(f"unknown recovery scope {scope!r}")
    verdict = verify_set(root, set_id, deep=True)
    manifest, why = _read_set(
        os.path.join(root, f"{SET_PREFIX}{set_id}{SET_SUFFIX}"))
    if manifest is None:
        raise BackupRefused("no_manifest", why)
    if scope == SCOPE_COMPLETE:
        if verdict["state"] != VERIFIED:
            raise BackupRefused(
                "package_not_verified",
                f"set {set_id} is {verdict['state']}",
                [{"code": "verify", "detail": p} for p in verdict["problems"]])
        if manifest.get("scope") != SCOPE_COMPLETE or \
                manifest.get("attachments") is None:
            raise BackupRefused(
                "package_not_complete",
                f"set {set_id} declares scope {manifest.get('scope')!r}; it "
                f"cannot be recovered as a complete installation")
    else:
        if not verdict["database_ready"]:
            raise BackupRefused(
                "database_not_recoverable",
                f"set {set_id} does not admit a database-only recovery",
                [{"code": "verify", "detail": p} for p in verdict["problems"]])
        if manifest.get("scope") not in (SCOPE_DATABASE, SCOPE_COMPLETE):
            raise BackupRefused(
                "scope_unknown",
                f"set {set_id} does not declare a known recovery scope")

    target = os.path.abspath(target_data_dir)
    parent = os.path.dirname(target)
    _admit(parent, "recovery parent")
    os.makedirs(parent, exist_ok=True)
    recovery = recover_installations(parent)
    _admit(target, "clean-install target")
    if os.path.lexists(target) and not os.path.isdir(target):
        # os.replace(dir, existing_file) would clobber an operator file that
        # merely shares the destination name. A clean-install target is an
        # installation directory or nothing.
        raise BackupRefused(
            "target_not_directory",
            f"{target} exists and is not a directory; refusing to replace it")
    if os.path.isdir(target) and os.listdir(target):
        raise BackupRefused(
            "target_not_empty",
            f"{target} is not an empty installation")

    required_bytes = 0
    for gen in manifest.get("generations") or []:
        try:
            required_bytes += os.path.getsize(
                os.path.join(root, gen["generation"]))
        except OSError:
            pass
    if scope == SCOPE_COMPLETE and manifest.get("attachments"):
        inventory = _read_json(os.path.join(
            root, ATTACH_DIR,
            os.path.basename(str(manifest["attachments"].get("inventory")
                                 or ""))))
        for meta in (inventory.get("files") or {}).values():
            if isinstance(meta, dict):
                required_bytes += int(meta.get("size") or 0)
    _require_space(parent, required_bytes, "clean-install recovery")

    staging = os.path.join(
        parent, f".{os.path.basename(target)}.fp-recovery-"
                f"{os.getpid()}-{secrets.token_hex(4)}")
    _admit(staging, "recovery staging installation")
    os.makedirs(staging)
    try:
        recovered_profiles = []
        for gen in manifest.get("generations") or []:
            info = recover_into_clean_installation(
                os.path.join(root, gen["generation"]), staging,
                profile_id=int(gen.get("profile_id") or 1))
            recovered_profiles.append(info)
        attachments = None
        if scope == SCOPE_COMPLETE and manifest.get("attachments"):
            inv = os.path.join(
                root, ATTACH_DIR,
                os.path.basename(str(manifest["attachments"].get(
                    "inventory") or "")))
            restored = restore_attachments(inv, staging)
            if not restored.get("complete"):
                raise BackupRefused(
                    "attachments_incomplete",
                    "the package databases were staged but the attachment "
                    "inventory did not materialize",
                    restored.get("reasons") or [])
            attachments = {"written": restored["written"]}
        problems = _recovered_installation_problems(
            staging, root, manifest, scope)
        if problems:
            raise BackupRefused(
                "recovered_installation_invalid",
                "the staged installation did not pass semantic acceptance",
                [{"code": "installation", "detail": problem}
                 for problem in problems])
        _publish_recovered_installation(staging, target)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    return {"set_id": set_id, "scope": scope,
            "verified": True, "installation_verified": True,
            "target": target,
            "profiles": recovered_profiles, "attachments": attachments,
            "coverage": manifest.get("coverage"),
            "recovery": recovery,
            "state": verdict["state"]}

def assess_mass_change(removed: int, remaining: int, *,
                       min_count: int = MASS_CLEAR_MIN_COUNT,
                       fraction: float = MASS_CLEAR_FRACTION) -> dict:
    """Decide whether a single commit looks like silent mass destruction.

    ``removed`` is how many non-empty notes this commit removes; ``remaining``
    is how many non-empty notes the project still has. A store can be
    structurally perfect and still have lost its content, so this asks about
    *semantics*, not integrity.
    """
    before = removed + remaining
    share = (removed / before) if before else 0.0
    suspicious = removed >= min_count and share >= fraction
    return {
        "suspicious": suspicious,
        "removed": removed,
        "remaining": remaining,
        "share": round(share, 3),
        "thresholds": {"min_count": min_count, "fraction": fraction},
    }


def assess_content_collapse(old_by_slot: dict, new_by_slot: dict, *,
                            min_count: int = MASS_CLEAR_MIN_COUNT,
                            max_distinct: int = 2) -> dict:
    """Detect many notes replaced by the same one or two bodies.

    The incident's fingerprint was not only "notes vanished": surviving slots
    were overwritten with the SAME generated text. A pure count comparison has
    to wait for the count to drop; this signal fires even when the number of
    notes is unchanged, which is what a mass replacement looks like.
    """
    changed = []
    for key, new_text in new_by_slot.items():
        old_text = old_by_slot.get(key)
        if old_text is None:
            continue
        if (old_text or "") != (new_text or "") and (new_text or "").strip():
            changed.append(new_text)
    distinct = len({t for t in changed})
    suspicious = len(changed) >= min_count and 1 <= distinct <= max_distinct
    return {
        "suspicious": suspicious,
        "changed": len(changed),
        "distinct_new_contents": distinct,
        "thresholds": {"min_count": min_count, "max_distinct": max_distinct},
    }


def protect_newest_generation(root: str | None = None,
                             cfg: BackupConfig | None = None) -> dict | None:
    """Mark the newest usable generation protected. Cheap and synchronous.

    This is the action a detected anomaly takes: the scheduled generation that
    already exists predates the change being committed, so protecting it turns
    a five-minute window into a guaranteed recovery point without copying a
    megabyte on the editing path.
    """
    root = root or root_for(cfg)
    newest = latest_good(root)
    if newest is None:
        return None
    sidecar = newest["path"] + PROTECTED_SUFFIX
    try:
        if not os.path.exists(sidecar):
            with open(sidecar, "w", encoding="utf-8") as f:
                f.write(_utc_stamp())
        manifest = read_manifest(newest["path"])
        if manifest and not manifest.get("protected"):
            manifest["protected"] = True
            manifest["protected_reason"] = "semantic anomaly"
            _write_manifest(newest["path"], manifest)
    except OSError:
        return {"protected": False, "path": newest["path"],
                "error": "could not mark the generation protected"}
    return {"protected": True, "path": newest["path"], "id": newest["id"]}


def record_anomaly(reason: str, detail: dict) -> None:
    """Loud, structured warning. Never blocks the edit that triggered it."""
    from fastprompter.core.logging import logger
    logger.warning(
        "SEMANTIC ANOMALY: %s -- %s. The newest backup generation was marked "
        "protected so it cannot be pruned; this edit was still committed.",
        reason, detail)


# --- multi-profile coverage ------------------------------------------------

PROFILE_DB_RE = re.compile(r"^local_data_v15(?:_p(\d+))?\.db$")


def discover_profile_databases(data_dir: str) -> list[tuple[int, str]]:
    """Every profile store in ``data_dir``, ordered by profile id.

    The naming mirrors ``paths.get_db_path``: profile 1 is
    ``local_data_v15.db``, profile N is ``local_data_v15_pN.db``. Without this
    a backup covered exactly one profile and an operator recovering another
    profile would find nothing.
    """
    found: list[tuple[int, str]] = []
    try:
        entries = os.listdir(data_dir)
    except OSError:
        return found
    for entry in entries:
        match = PROFILE_DB_RE.match(entry)
        if not match:
            continue
        pid = int(match.group(1)) if match.group(1) else 1
        path = os.path.join(data_dir, entry)
        if os.path.isfile(path):
            found.append((pid, path))
    found.sort()
    return found


# --- attachment package ---------------------------------------------------


def _attachments_dir(root: str) -> str:
    return os.path.join(root, ATTACH_DIR)


def _blob_root(root: str) -> str:
    return os.path.join(_attachments_dir(root), BLOBS_SUBDIR)


def _inventory_path(root: str, set_id: str) -> str:
    return os.path.join(_attachments_dir(root), INVENTORY_PREFIX + set_id
                        + ".json")


def _reusable_inventory_path(root: str, inventory: dict) -> str | None:
    """Existing inventory file for an identical member set, or None.

    Content-addressed attachment BODIES are already stored once
    (``store_attachments``); the inventory DOCUMENT was nevertheless
    re-minted per attempt under a fresh set id, so a persistently
    failing capture accumulated one inventory file per retry even
    when nothing changed (XV §6). An inventory whose canonical
    members digest AND file count match the new capture exactly is
    the same document: reuse its path instead of writing a twin.
    Identity is the members digest (path->size/sha256 over the whole
    member set) plus the count -- never a filename guess. A digest
    collision across different member sets is cryptographically
    negligible and would still name identical members by
    construction of the digest input.
    """
    digest = inventory.get("members_digest")
    count = inventory.get("file_count")
    if not digest or not isinstance(count, int):
        return None
    # Owner-state discipline (XV §6): a VERIFIED set's inventory is
    # bound to that set by _read_set and must never be lent to another
    # set -- the borrower would fail admission as a VERIFIED set
    # naming a foreign inventory. Only an inventory whose owning set
    # is PARTIAL/FAILED (never a restorable unit) may be shared.
    owner_states: dict[str, str] = {}
    for set_path in _set_paths(root):
        manifest = _read_json(set_path)
        att = manifest.get("attachments") or {}
        inv_name = os.path.basename(str(att.get("inventory") or ""))
        if inv_name:
            owner_states[inv_name] = str(manifest.get("state") or "")
    for path in _list_inventories(root):
        if owner_states.get(os.path.basename(path)) not in (PARTIAL, FAILED):
            continue
        existing = _read_json(path)
        if existing.get("kind") != KIND_INVENTORY:
            continue
        if existing.get("members_digest") == digest and \
                existing.get("file_count") == count:
            return path
    return None


def _list_inventories(root: str) -> list[str]:
    """Absolute paths of attachment inventories, newest name first."""
    folder = _attachments_dir(root)
    try:
        names = [n for n in os.listdir(folder)
                 if n.startswith(INVENTORY_PREFIX) and n.endswith(".json")]
    except OSError:
        return []
    names.sort(reverse=True)
    return [os.path.join(folder, n) for n in names]


def _cheap_signature(path: str) -> dict:
    """(size, mtime_ns) — a reuse HINT, never the authority.

    Content addressing is what makes reuse safe: the source bytes are hashed
    and the stored blob is verified before it may be referenced. Size+mtime
    can only make a fast path faster, never make a stale blob authoritative.
    """
    st = os.stat(path)
    return {"size": st.st_size, "mtime_ns": st.st_mtime_ns}


def _previous_attachment_inventory(root: str) -> dict | None:
    """Newest attachment inventory, used only as a reuse HINT."""
    for path in _list_inventories(root):
        data = _read_json(path)
        if data.get("kind") == KIND_INVENTORY and isinstance(data.get("files"),
                                                            dict):
            return data
    return None


def _copy_and_hash(src: str, dest: str) -> str:
    """One streaming pass: copy the bytes and hash them as they go.

    The digest is the identity of exactly the bytes written to ``dest``, so a
    source that mutates mid-copy can never be stored under a wrong name; the
    caller additionally compares source stat before/after and retries.
    """
    h = hashlib.sha256()
    with open(src, "rb") as fsrc, open(dest, "wb") as fdst:
        for chunk in iter(lambda: fsrc.read(1 << 20), b""):
            h.update(chunk)
            fdst.write(chunk)
        fdst.flush()
        os.fsync(fdst.fileno())
    return h.hexdigest()


def _hash_stable(path: str, attempts: int = 3) -> tuple[str, os.stat_result]:
    """Hash a source only while its identity is stable across the read."""
    last = None
    for _attempt in range(max(1, attempts)):
        before = os.stat(path)
        digest = sha256_file(path)
        after = os.stat(path)
        if (before.st_size, before.st_mtime_ns) == \
                (after.st_size, after.st_mtime_ns):
            return digest, after
        last = (before, after)
    raise RuntimeError(
        f"{path!r} kept changing while it was being captured "
        f"(size/mtime moved between reads: {last})")


def _copy_stable(path: str, dest: str, attempts: int = 3) -> tuple[str, os.stat_result]:
    """Copy a source only while its identity is stable across the copy."""
    last = None
    for _attempt in range(max(1, attempts)):
        before = os.stat(path)
        digest = _copy_and_hash(path, dest)
        after = os.stat(path)
        if (before.st_size, before.st_mtime_ns) == \
                (after.st_size, after.st_mtime_ns):
            return digest, after
        last = (before, after)
        try:
            os.remove(dest)
        except OSError:
            pass
    raise RuntimeError(
        f"{path!r} kept changing while it was being captured "
        f"(size/mtime moved between reads: {last})")


def _verify_blob(blob: str, digest: str) -> bool:
    try:
        return os.path.isfile(blob) and sha256_file(blob) == digest
    except OSError:
        return False


def _source_identity(path: str, digest: str, st: os.stat_result) -> dict:
    """Everything the capture proved about one source file.

    ``sha256`` is the body the inventory records; the remaining fields are the
    identity that must still hold at the final consistency report. ``real``
    catches a parent directory redirected through a junction between the two
    passes; ``dev``/``ino`` catch an atomic replacement even when the bytes
    and timestamps were restored.
    """
    try:
        real = os.path.normcase(os.path.realpath(path))
    except OSError:
        real = os.path.normcase(os.path.abspath(path))
    return {"path": path, "sha256": digest, "size": st.st_size,
            "mtime_ns": st.st_mtime_ns, "dev": st.st_dev, "ino": st.st_ino,
            "real": real}


def _attachment_snapshot_report(data_dir: str, source_before: dict,
                                files_root: str | None,
                                include_audio: bool,
                                deep_content: bool = True) -> dict:
    """Re-prove the capture source against the body the inventory recorded.

    Namespace: the source tree is enumerated a SECOND time, so a file created,
    removed or renamed while the first pass ran cannot be mistaken for a
    complete snapshot. Identity: size, mtime_ns, file id and resolved path are
    compared for every captured file; a same-size/same-mtime in-place rewrite
    is found by re-hashing the source content. The existing-blob reuse branch
    never copies the source, so only this read can prove it did not change.

    This is a BOUNDED mutation-detection window, not a filesystem snapshot. A
    same-stat rewrite that lands after this report returns is outside the
    capture and is what the next pass sees; an OS-level snapshot or change
    journal would be required to eliminate that window, so no universal atomic
    snapshot is claimed.
    """
    current, scan_state, skipped = _attachment_scan(
        data_dir, include_audio, files_root=files_root)
    current_paths = {rel: full for full, rel in current}
    recorded = set(source_before)
    added = sorted(set(current_paths) - recorded)
    removed = sorted(recorded - set(current_paths))
    changed: list[dict] = []
    hashed = 0
    bytes_hashed = 0
    for rel in sorted(recorded & set(current_paths)):
        expected = source_before[rel]
        path = expected.get("path") or current_paths[rel]
        try:
            st = os.stat(path)
            real = os.path.normcase(os.path.realpath(path))
        except OSError:
            removed.append(rel)
            continue
        reasons = []
        if st.st_size != expected["size"]:
            reasons.append("size_changed")
        if st.st_mtime_ns != expected["mtime_ns"]:
            reasons.append("mtime_changed")
        if (st.st_dev, st.st_ino) != (expected["dev"], expected["ino"]):
            reasons.append("file_replaced")
        if real != expected["real"]:
            reasons.append("path_redirected")
        if not reasons and deep_content:
            hashed += 1
            bytes_hashed += st.st_size
            try:
                actual = sha256_file(path)
            except OSError:
                reasons.append("unreadable")
            else:
                if actual != expected["sha256"]:
                    reasons.append("content_changed_same_stat")
        if reasons:
            changed.append({"path": rel, "reasons": reasons})
    consistent = (not added and not removed and not changed
                  and scan_state in ("complete", "empty"))
    return {
        "consistent": consistent,
        "mode": "namespace+content" if deep_content else "namespace+stat",
        "scan_state": scan_state,
        "added": added[:50],
        "removed": sorted(set(removed))[:50],
        "changed": changed[:50],
        "changed_count": len(changed),
        "hashed_count": hashed,
        "bytes_hashed": bytes_hashed,
        "skipped_count": len(skipped),
        "limitation": ("a same-stat rewrite after this report is outside the "
                       "capture boundary and is detected by the next pass"),
    }


def _attachment_scan(data_dir: str, include_audio: bool,
                     files_root: str | None = None
                     ) -> tuple[list[tuple[str, str]], str, list[dict]]:
    """Enumerate the capture source and SAY what the enumeration proved.

    The returned state is one of:

    * ``complete``      - every candidate regular file was enumerated
    * ``empty``         - the source was successfully enumerated and holds none
    * ``missing``       - the expected files path exists as something else
    * ``inaccessible``  - the source exists but could not be read
    * ``skipped_unsafe``- links, reparse points or out-of-root entries existed

    A package may only claim attachment coverage on ``complete`` or ``empty``;
    a skipped or unreadable source is reported instead of being mistaken for
    nothing to capture.
    """
    data_root = os.path.abspath(data_dir)
    # The operator may point the File Container at an external "Files Folder".
    # Scanning <data>/files then would prove nothing while claiming coverage.
    custom_root = files_root is not None
    scan_root = (os.path.abspath(files_root) if custom_root
                 else os.path.join(data_root, "files"))
    found: list[tuple[str, str]] = []
    skipped: list[dict] = []
    saw_complete = False
    saw_empty = False
    saw_missing = False
    saw_inaccessible = False

    if not os.path.lexists(scan_root):
        if custom_root:
            # A CONFIGURED root that is gone is a missing source, not an
            # honestly empty one.
            saw_missing = True
        else:
            saw_empty = True
    elif not os.path.isdir(scan_root):
        saw_missing = True
    elif os.path.islink(scan_root) or not is_within_resolved(
            os.path.dirname(scan_root), scan_root):
        skipped.append({"path": "files/", "reason": "link or outside root"})
    else:
        saw_empty = True

        def _walk_error(error):
            nonlocal saw_inaccessible
            saw_inaccessible = True
            skipped.append({
                "path": "files/",
                "reason": f"unreadable: {getattr(error, 'filename', error)}"})

        try:
            for base, dirs, names in os.walk(scan_root, onerror=_walk_error):
                kept_dirs = []
                for directory in dirs:
                    full = os.path.join(base, directory)
                    rel = os.path.relpath(full, scan_root).replace(os.sep, "/")
                    if os.path.islink(full) or \
                            not is_within_resolved(scan_root, full):
                        skipped.append({"path": "files/" + rel + "/",
                                        "reason": "link or outside root"})
                        continue
                    kept_dirs.append(directory)
                dirs[:] = kept_dirs
                for name in names:
                    full = os.path.join(base, name)
                    rel = os.path.relpath(full, scan_root).replace(os.sep, "/")
                    if os.path.islink(full) or \
                            not is_within_resolved(scan_root, full):
                        skipped.append({"path": "files/" + rel,
                                        "reason": "link or outside root"})
                        continue
                    try:
                        with open(full, "rb") as probe:
                            probe.read(0)
                    except OSError:
                        skipped.append({"path": "files/" + rel,
                                        "reason": "unreadable"})
                        saw_inaccessible = True
                        continue
                    found.append((full, "files/" + rel))
                    saw_empty = False
                    saw_complete = True
        except OSError:
            saw_inaccessible = True

    def _required(names, label):
        nonlocal saw_complete, saw_empty, saw_inaccessible
        for name in names:
            full = os.path.join(data_root, name)
            if not os.path.isfile(full):
                continue
            if os.path.islink(full) or \
                    not is_within_resolved(data_root, full):
                skipped.append({"path": name, "reason": "link or outside root"})
                continue
            try:
                with open(full, "rb") as probe:
                    probe.read(0)
            except OSError:
                skipped.append({"path": name, "reason": "unreadable"})
                saw_inaccessible = True
                continue
            found.append((full, name))
            saw_empty = False
            saw_complete = True
        del label

    _required(ALWAYS_CAPTURED, "always-captured")
    if include_audio:
        _required(AUDIO_FILES, "audio")

    if saw_inaccessible:
        state = "inaccessible"
    elif skipped:
        state = "skipped_unsafe"
    elif saw_missing:
        state = "missing"
    elif saw_complete:
        state = "complete"
    else:
        state = "empty"
    return found, state, skipped


def _contained_blob_root(root: str) -> str:
    """The blob root, proven to live inside this package and not be a link."""
    blobs = _blob_root(root)
    if os.path.islink(blobs) or not is_within_resolved(root, blobs):
        raise RuntimeError(
            "the attachment blob root escapes the package root")
    return blobs


def _clear_stale_blob_staging(blobs: str) -> int:
    """Remove staging bodies an interrupted/failed capture left behind.

    A destination-full write fails after the file was created; keeping the
    partial body would turn one full-disk event into permanent debris that the
    next capture never reuses. Only this producer's reserved prefix is touched.
    """
    removed = 0
    try:
        names = os.listdir(blobs)
    except OSError:
        return 0
    for name in names:
        if not name.startswith(".staging-"):
            continue
        path = os.path.join(blobs, name)
        try:
            if os.path.isfile(path):
                os.remove(path)
                removed += 1
        except OSError:
            pass
    return removed


def _blob_index_path(root: str) -> str:
    return os.path.join(_attachments_dir(root), BLOB_INDEX_NAME)


def _load_blob_index(root: str) -> dict | None:
    """The producer's own record of blob bodies it created. None = unusable."""
    data = _read_json(_blob_index_path(root))
    if data.get("kind") != "fastprompter-blob-index":
        return None
    digests = data.get("digests")
    if not isinstance(digests, list) or any(
            not isinstance(d, str) or not SHA256_RE.match(d) for d in digests):
        return None
    return data


def _record_blob_owners(root: str, digests) -> None:
    owned = {d for d in digests if isinstance(d, str) and SHA256_RE.match(d)}
    path = _blob_index_path(root)
    index = _load_blob_index(root)
    if index is None:
        if not owned and not os.path.isdir(_blob_root(root)):
            return
        index = {"schema": 1, "kind": "fastprompter-blob-index",
                 "digests": []}
    index["digests"] = sorted(set(index["digests"]) | owned)
    _admit(path, "blob ownership index")
    _atomic_json(path, index)


def store_attachments(data_dir: str, root: str,
                      previous: dict | None = None,
                      include_audio: bool = False,
                      cancel=None, files_root: str | None = None,
                      registry_ids=None) -> dict:
    """Content-addressed attachment inventory — store each body once.

    Re-archiving every attachment on every publish made a backup set cost as
    much disk as the whole attachment tree, every five minutes. Here each file
    body lives once under ``attachments/blobs/<sha256>``; a generation is a
    small inventory mapping relative path to blob hash.

    Reuse is decided by CONTENT: the source is hashed under a stable-stat
    check, and the existing blob is re-hashed before it may be referenced. A
    same-size, same-mtime replacement therefore becomes a new body instead of
    silently restoring stale content.
    """
    _admit(data_dir, "attachment source")
    _admit(root, "attachment package root")
    os.makedirs(_blob_root(root), exist_ok=True)
    blobs = _contained_blob_root(root)
    _admit(blobs, "attachment blob directory")
    del previous                       # a hint, never the authority

    candidates, scan_state, skipped = _attachment_scan(
        data_dir, include_audio, files_root=files_root)
    _clear_stale_blob_staging(blobs)
    files: dict[str, dict] = {}
    source_before: dict[str, dict] = {}
    observed_mutations: list[dict] = []
    reused = 0
    stored = 0
    repaired = 0
    for index, (full, rel) in enumerate(candidates):
        if cancel is not None and cancel():
            raise RuntimeError("attachment capture cancelled by the operator")
        digest, st = _hash_stable(full)
        _test_barrier("attachment_hash")
        source_before[rel] = _source_identity(full, digest, st)
        blob = os.path.join(blobs, digest)
        if not is_within_resolved(blobs, blob):
            raise RuntimeError(f"blob path {blob!r} escapes the blob root")
        if _verify_blob(blob, digest):
            reused += 1
            files[rel] = {"sha256": digest, "size": st.st_size,
                          "mtime_ns": st.st_mtime_ns}
            continue
        # Blob absent or corrupt: materialise the body from the source. The
        # copy is hashed while it is written and the source must stay stable.
        staging = os.path.join(
            blobs, f".staging-{os.getpid()}-{secrets.token_hex(4)}-{index}")
        if not is_within_resolved(blobs, staging):
            raise RuntimeError(
                f"staging path {staging!r} escapes the blob root")
        try:
            _require_space(blobs, st.st_size, f"attachment {rel!r}")
            copy_digest, st = _copy_stable(full, staging)
        except BaseException as exc:
            try:
                os.remove(staging)
            except OSError:
                pass
            if _is_destination_full(exc):
                raise _destination_full_refusal(blobs, exc) from exc
            raise
        if copy_digest != digest:
            # The source changed between the hash and the copy (atomic
            # replacement). Retry from the top of the capture, bounded, but
            # remember that this capture window straddled two revisions.
            observed_mutations.append(
                {"path": rel, "reasons": ["changed_between_hash_and_copy"]})
            try:
                os.remove(staging)
            except OSError:
                pass
            digest, st = _hash_stable(full)
            source_before[rel] = _source_identity(full, digest, st)
            blob = os.path.join(blobs, digest)
            if _verify_blob(blob, digest):
                reused += 1
                files[rel] = {"sha256": digest, "size": st.st_size,
                              "mtime_ns": st.st_mtime_ns}
                continue
            try:
                _require_space(blobs, st.st_size, f"attachment {rel!r}")
                copy_digest, st = _copy_stable(full, staging)
            except BaseException as exc:
                try:
                    os.remove(staging)
                except OSError:
                    pass
                if _is_destination_full(exc):
                    raise _destination_full_refusal(blobs, exc) from exc
                raise
            if copy_digest != digest:
                try:
                    os.remove(staging)
                except OSError:
                    pass
                raise RuntimeError(
                    f"attachment {rel!r} changed between hash and copy; "
                    "refusing to record a body that is not a stable snapshot")
        source_before[rel] = _source_identity(full, digest, st)
        if _verify_blob(blob, digest):
            try:
                os.remove(staging)
            except OSError:
                pass
            reused += 1
        else:
            existed = os.path.exists(blob)
            os.replace(staging, blob)
            stored += 1
            if existed:
                repaired += 1
        files[rel] = {"sha256": digest, "size": st.st_size,
                      "mtime_ns": st.st_mtime_ns}

    generated_registry = False
    if "profiles.json" not in files and registry_ids:
        # The production app has no profiles.json writer, so a complete set
        # had no independent profile identity at all. Emit a producer registry
        # INSIDE the package (never into the source tree): it binds the
        # profile set to the commit and is restored on a clean install.
        body = json.dumps(
            [{"id": int(pid)} for pid in sorted(set(registry_ids))],
            sort_keys=True).encode("utf-8")
        registry_digest = hashlib.sha256(body).hexdigest()
        registry_blob = os.path.join(blobs, registry_digest)
        if not _verify_blob(registry_blob, registry_digest):
            staging = os.path.join(
                blobs, f".staging-registry-{os.getpid()}-"
                        f"{secrets.token_hex(4)}")
            try:
                _require_space(blobs, len(body), "generated profile registry")
                with open(staging, "wb") as handle:
                    handle.write(body)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(staging, registry_blob)
            except BaseException as exc:
                try:
                    os.remove(staging)
                except OSError:
                    pass
                if _is_destination_full(exc):
                    raise _destination_full_refusal(blobs, exc) from exc
                raise
        files["profiles.json"] = {"sha256": registry_digest,
                                  "size": len(body), "mtime_ns": 0}
        generated_registry = True

    snapshot = _attachment_snapshot_report(
        data_dir, source_before, files_root, include_audio,
        deep_content=True)
    if observed_mutations:
        # A clean retry can end on a coherent newer revision, but the capture
        # window still straddled a mutation. Report that boundary instead of
        # presenting the later bytes as if nothing moved.
        snapshot["consistent"] = False
        snapshot["mutations"] = observed_mutations
        snapshot["changed"] = list(snapshot["changed"]) + observed_mutations
        snapshot["changed_count"] = len(snapshot["changed"])
    source_changed = sorted(
        {entry["path"] for entry in snapshot["changed"]}
        | set(snapshot["removed"]))
    source_consistent = snapshot["consistent"]

    _record_blob_owners(root, (meta["sha256"] for meta in files.values()))
    required = [name for name in ALWAYS_CAPTURED if name in files]
    if include_audio:
        required.extend(name for name in AUDIO_FILES if name in files)
    return {
        "schema": INVENTORY_SCHEMA,
        "kind": KIND_INVENTORY,
        "state": VERIFIED,
        "files": files,
        "file_count": len(files),
        "members_digest": _members_digest(files),
        "required_members": required,
        "source_consistent": source_consistent,
        "source_changed": source_changed[:50],
        "source_added": snapshot["added"],
        "source_snapshot": snapshot,
        "capture_scope": {
            "include_audio": bool(include_audio),
            "files_scan": scan_state,
            "custom_files_root": bool(files_root),
            "source_files_root": (
                os.path.abspath(files_root) if files_root
                else os.path.join(os.path.abspath(data_dir), "files")),
            "generated_registry": generated_registry,
            "skipped_count": len(skipped),
            "skipped": skipped[:50],
        },
        "reused": reused,
        "stored": stored,
        "repaired": repaired,
        "include_audio": bool(include_audio),
        "blob_root": blobs,
        # Kept out of the published inventory: the commit-time check in
        # _publish_set_locked needs the exact identities, not paths in a file.
        "_source_identities": source_before,
    }


# --- attachment restore ---------------------------------------------------


def _safe_member(rel) -> tuple[str | None, str]:
    """Validate one inventory-relative member before it becomes a path."""
    if not isinstance(rel, str):
        return None, "the member name is not a string"
    if not rel:
        return None, "the member name is empty"
    if "\\" in rel:
        return None, "the member name contains a backslash"
    if rel.startswith("/"):
        return None, "the member name is absolute"
    if os.path.splitdrive(rel)[0]:
        return None, "the member name is drive-qualified"
    parts = rel.split("/")
    clean_parts = []
    for part in parts:
        if part in ("", ".", ".."):
            return None, "the member name contains a traversal component"
        clean, reason = validate_component(part)
        if clean is None:
            return None, f"{reason} in {rel!r}"
        if clean != part:
            return None, f"the member name is not canonical ({rel!r})"
        clean_parts.append(clean)
    return os.path.join(*clean_parts), ""


def _load_inventory_for_restore(inventory_path: str) -> tuple[dict | None, list[dict]]:
    reasons: list[dict] = []
    path = os.path.abspath(inventory_path)
    if os.path.islink(path):
        return None, [{"code": "inventory_is_link",
                       "detail": "the inventory is a link, not a file"}]
    try:
        with open(path, encoding="utf-8") as f:
            inv = json.load(f)
    except (OSError, ValueError) as e:
        return None, [{"code": "inventory_unreadable",
                       "detail": f"{os.path.basename(path)}: {e}"}]
    if not isinstance(inv, dict):
        return None, [{"code": "inventory_not_object",
                       "detail": "the inventory is not a JSON object"}]
    if inv.get("kind") != KIND_INVENTORY:
        reasons.append({"code": "inventory_kind",
                        "detail": f"kind={inv.get('kind')!r}"})
    if inv.get("schema") not in INVENTORY_SCHEMAS:
        reasons.append({"code": "inventory_schema",
                        "detail": f"schema={inv.get('schema')!r}"})
    files = inv.get("files")
    if not isinstance(files, dict):
        reasons.append({"code": "inventory_files",
                        "detail": "files is not an object"})
        return None, reasons
    for problem in _case_collisions(files):
        reasons.append({"code": "case_collision", "detail": problem})
    for rel, meta in files.items():
        clean, why = _safe_member(rel)
        if clean is None:
            reasons.append({"code": "unsafe_member", "path": rel,
                            "detail": why})
            continue
        if not isinstance(meta, dict):
            reasons.append({"code": "bad_entry", "path": rel,
                            "detail": "the entry is not an object"})
            continue
        digest = str(meta.get("sha256") or "")
        if not SHA256_RE.match(digest):
            reasons.append({"code": "bad_sha_syntax", "path": rel,
                            "detail": f"sha256={digest!r}"})
        size = meta.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            reasons.append({"code": "bad_size", "path": rel,
                            "detail": f"size={size!r}"})
    if inv.get("schema") == INVENTORY_SCHEMA:
        recorded = inv.get("members_digest")
        if not isinstance(recorded, str) or not SHA256_RE.match(recorded):
            reasons.append({"code": "no_members_digest",
                            "detail": "the inventory carries no canonical "
                                      "member digest"})
        elif recorded != _members_digest(files):
            reasons.append({"code": "members_digest_mismatch",
                            "detail": "the inventory member digest does not "
                                      "match its members"})
    required = inv.get("required_members")
    if required is not None:
        if not isinstance(required, list) or any(
                not isinstance(name, str) for name in required):
            reasons.append({"code": "bad_required_members",
                            "detail": "required_members is not a name list"})
        else:
            for name in required:
                if name not in files:
                    reasons.append({"code": "missing_required_member",
                                    "path": name,
                                    "detail": "a required member is absent "
                                              "from the inventory"})
    return inv, reasons


def restore_attachments(inventory_path: str, dest_data_dir: str) -> dict:
    """Materialise an attachment inventory into a (clean) data directory.

    The inventory is UNTRUSTED INPUT. Nothing is written until every member
    name, hash syntax, size and blob body has been validated; publication is
    staged inside the destination and rolled back on failure. The blob
    location is derived from the admitted package root, never from the
    inventory's own ``blob_root`` claim.
    """
    package = os.path.dirname(os.path.dirname(os.path.abspath(inventory_path)))
    inv, reasons = _load_inventory_for_restore(inventory_path)
    _admit(dest_data_dir, "attachment restore destination")
    if os.path.basename(os.path.dirname(os.path.abspath(inventory_path))) != \
            ATTACH_DIR:
        reasons.append({"code": "inventory_location",
                        "detail": "the inventory does not live in an "
                                  "attachments/ package directory"})
    if inv is None or reasons:
        return {"written": 0, "missing": [], "complete": False,
                "verified": False, "reasons": reasons}

    blob_root = os.path.join(package, ATTACH_DIR, BLOBS_SUBDIR)
    if os.path.islink(blob_root) or not is_within_resolved(package, blob_root):
        return {"written": 0, "missing": [], "complete": False,
                "verified": False,
                "reasons": [{"code": "unsafe_blob_root",
                             "detail": "the blob root escapes the package"}]}
    _admit(blob_root, "attachment blob root")

    prepared: list[tuple[str, str, str]] = []
    missing: list[str] = []
    for rel, meta in inv["files"].items():
        digest = meta["sha256"]
        blob = os.path.join(blob_root, digest)
        if not is_within_resolved(blob_root, blob) or os.path.islink(blob):
            reasons.append({"code": "unsafe_blob", "path": rel,
                            "detail": f"blob {digest} escapes the blob root"})
            continue
        if not os.path.isfile(blob):
            missing.append(rel)
            reasons.append({"code": "missing_blob", "path": rel,
                            "detail": f"blob {digest} is absent"})
            continue
        ok_size = os.path.getsize(blob) == meta["size"]
        ok_hash = sha256_file(blob) == digest
        if not ok_size or not ok_hash:
            reasons.append({
                "code": "corrupt_blob", "path": rel,
                "detail": f"blob {digest} fails "
                          f"{'size' if not ok_size else 'content'} verification"})
            continue
        prepared.append((rel, blob, digest))
    if missing or reasons:
        return {"written": 0, "missing": missing, "complete": False,
                "verified": False, "reasons": reasons}

    dest_root = os.path.abspath(dest_data_dir)
    os.makedirs(dest_root, exist_ok=True)
    try:
        _require_space(
            dest_root,
            sum(int(meta.get("size") or 0) for meta in inv["files"].values()),
            "attachment restore")
    except BackupRefused as exc:
        return {"written": 0, "missing": [], "complete": False,
                "verified": False, "reasons": exc.reasons}
    staging = os.path.join(dest_root,
                           f".fp-attachment-staging-{os.getpid()}-"
                           f"{secrets.token_hex(4)}")
    os.makedirs(staging, exist_ok=True)
    # Rollback copies live OUTSIDE the member namespace: an inventory member
    # named ".rollback-0" must never be able to collide with a saved original.
    rollback_dir = tempfile.mkdtemp(prefix=".fp-restore-rollback-",
                                    dir=dest_root)
    published: list[tuple[str, str | None]] = []
    preserved: str | None = None
    try:
        staged: list[tuple[str, str]] = []
        for rel, blob, digest in prepared:
            target = os.path.join(staging, rel.replace("/", os.sep))
            if not is_within_resolved(staging, target):
                raise RuntimeError(
                    f"staged member {rel!r} resolves outside the staging root")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            shutil.copy2(blob, target)
            if sha256_file(target) != digest:
                raise RuntimeError(f"staged copy of {rel!r} does not verify")
            staged.append((target, rel))
        for target, rel in staged:
            final = os.path.join(dest_root, rel.replace("/", os.sep))
            if not is_within_resolved(dest_root, final):
                raise RuntimeError(
                    f"restore member {rel!r} resolves outside the target")
            os.makedirs(os.path.dirname(final), exist_ok=True)
            if os.path.isdir(final) or os.path.islink(final):
                raise RuntimeError(
                    f"restore destination {rel!r} is a directory or link; "
                    "refusing to replace it")
            original = None
            if os.path.exists(final):
                original = os.path.join(
                    rollback_dir, f"{len(published)}-"
                                  f"{secrets.token_hex(3)}")
                os.replace(final, original)
            # Recorded BEFORE the replaced file is published, so a failure here
            # still restores the original in the handler below.
            published.append((final, original))
            os.replace(target, final)
        return {"written": len(published), "missing": [], "complete": True,
                "verified": True, "reasons": [],
                "package_root": package, "scope": "attachments"}
    except Exception as e:                                # noqa: BLE001
        rollback_failures = []
        for final, original in reversed(published):
            try:
                if original and os.path.exists(original):
                    os.replace(original, final)
                elif not original and os.path.exists(final):
                    os.remove(final)
            except OSError as rollback_error:
                rollback_failures.append(
                    {"code": "rollback_failed", "path": final,
                     "detail": str(rollback_error)})
        reasons_out = ([{"code": "destination_full",
                         "detail": str(_destination_full_refusal(dest_root, e))}]
                       if _is_destination_full(e) else
                       [{"code": "publication_failed", "detail": str(e)}])
        if rollback_failures:
            # The originals could not all be put back: keep every saved copy on
            # disk and name it, instead of deleting the only recovery evidence.
            preserved = rollback_dir
            reasons_out.extend(rollback_failures)
            reasons_out.append({
                "code": "originals_preserved", "path": rollback_dir,
                "detail": "the pre-restore bytes are preserved in this "
                          "directory because rollback was incomplete"})
        return {"written": 0, "missing": [], "complete": False,
                "verified": False, "reasons": reasons_out,
                "preserved_rollback": preserved}
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        if preserved is None:
            shutil.rmtree(rollback_dir, ignore_errors=True)


def prune_attachment_blobs(root: str, keep_inventories: list[str] | None = None) -> dict:
    """Delete blobs no retained inventory references.

    FAIL CLOSED on an unreadable inventory: skipping it and carrying on would
    treat that generation's bodies as unreferenced and delete them, leaving a
    generation that lists files it can no longer restore. Refusing the whole
    pass costs disk; guessing costs recovery. Foreign files are untouched.
    """
    _admit(root, "blob prune root")
    try:
        blobs = _contained_blob_root(root)
    except RuntimeError as exc:
        return {"removed": 0, "kept": 0, "foreign": 0, "staged": 0,
                "skipped": str(exc)}
    _admit(blobs, "attachment blob directory")
    if not os.path.isdir(blobs):
        return {"removed": 0, "kept": 0, "foreign": 0, "staged": 0}
    paths = list(keep_inventories) if keep_inventories is not None \
        else _list_inventories(root)
    referenced: set[str] = set()
    for path in paths:
        # An inventory is a REACHABILITY ROOT only when it validates and is
        # owned by a readable set manifest. A hash-shaped entry is not enough,
        # and a malformed entry must never authorize deletion: one bad digest
        # would otherwise make every real body look unreferenced.
        verdict = _strict_inventory(path, deep=False, package_root=root)
        if verdict["state"] == CORRUPT:
            return {"removed": 0, "kept": len(os.listdir(blobs)),
                    "foreign": 0, "staged": 0,
                    "skipped": f"invalid inventory {os.path.basename(path)}: "
                               + "; ".join(verdict["problems"][:3])}
        name = os.path.basename(path)
        match = re.match(r"^inventory\.([0-9a-f]{16})\.json$", name)
        if not match:
            return {"removed": 0, "kept": len(os.listdir(blobs)),
                    "foreign": 0, "staged": 0,
                    "skipped": f"unowned inventory {name}"}
        set_manifest, why = _read_set(
            os.path.join(root, f"{SET_PREFIX}{match.group(1)}{SET_SUFFIX}"))
        if set_manifest is None:
            return {"removed": 0, "kept": len(os.listdir(blobs)),
                    "foreign": 0, "staged": 0,
                    "skipped": f"inventory {name} has no owning set: {why}"}
        binding = set_manifest.get("inventory_binding")
        try:
            actual_inv_sha = sha256_file(path)
        except OSError as e:
            return {"removed": 0, "kept": len(os.listdir(blobs)),
                    "foreign": 0, "staged": 0,
                    "skipped": f"inventory {name} could not be read: {e}"}
        if not isinstance(binding, dict) or \
                binding.get("sha256") != actual_inv_sha:
            return {"removed": 0, "kept": len(os.listdir(blobs)),
                    "foreign": 0, "staged": 0,
                    "skipped": f"inventory {name} is not bound to its owning "
                               f"set; deletion refused"}
        referenced.update(verdict["referenced"])
    index = _load_blob_index(root)
    if index is None:
        return {"removed": 0, "kept": len(os.listdir(blobs)),
                "foreign": 0, "staged": 0,
                "skipped": "blob ownership index is missing or malformed; "
                           "deletion refused"}
    owned_blobs = set(index["digests"])
    removed = kept = foreign = staged = 0
    now = time.time()
    for name in os.listdir(blobs):
        path = os.path.join(blobs, name)
        if not is_within_resolved(blobs, path):
            foreign += 1                 # a junction/symlink escape: not ours
            continue
        if name.startswith(".staging-"):
            staged += 1
            try:
                if now - os.path.getmtime(path) > 86400:
                    os.remove(path)
            except OSError:
                pass
            continue
        if not SHA256_RE.match(name):
            foreign += 1
            continue
        if name in referenced:
            kept += 1
            continue
        if name not in owned_blobs:
            # Hash-shaped is not ownership evidence: this body was not created
            # by this producer (or its index was lost), so it is not ours.
            foreign += 1
            continue
        try:
            os.remove(path)
            removed += 1
        except OSError:
            pass
    return {"removed": removed, "kept": kept, "foreign": foreign,
            "staged": staged}


def archive_attachments(data_dir: str, dest_path: str,
                        include_audio: bool = False) -> dict:
    """Zip the File Container tree (and optionally operator audio).

    §7 requires a recovery package to preserve attachments and operator-local
    audio, or to state its consistency boundary honestly. A SQLite generation
    alone silently omits both. The archive is built beside its final name,
    re-read to prove the central directory is intact, and only then renamed.
    """
    import zipfile

    _admit(dest_path, "attachment archive destination")
    staging = f"{dest_path}.staging.{os.getpid()}"
    members = 0
    try:
        with zipfile.ZipFile(staging, "w", zipfile.ZIP_DEFLATED,
                             compresslevel=6) as zf:
            files_root = os.path.join(data_dir, "files")
            data_root = os.path.abspath(data_dir)
            if os.path.isdir(files_root) and \
                    is_within_resolved(data_root, files_root):
                for base, dirs, names in os.walk(files_root):
                    dirs[:] = [d for d in dirs
                               if not os.path.islink(os.path.join(base, d))]
                    for name in names:
                        full = os.path.join(base, name)
                        if os.path.islink(full) or \
                                not is_within_resolved(data_root, full):
                            continue
                        rel = os.path.relpath(full, data_root)
                        zf.write(full, rel.replace(os.sep, "/"))
                        members += 1
            if include_audio:
                for name in AUDIO_FILES:
                    full = os.path.join(data_dir, name)
                    if os.path.isfile(full):
                        zf.write(full, name)
                        members += 1
        with zipfile.ZipFile(staging) as zf:
            bad = zf.testzip()
            if bad is not None:
                raise RuntimeError(f"attachment archive is corrupt at {bad}")
        size = os.path.getsize(staging)
        digest = sha256_file(staging)
        os.replace(staging, dest_path)
        return {"path": dest_path, "size": size, "sha256": digest,
                "members": members}
    except BaseException as exc:
        try:
            os.remove(staging)
        except OSError:
            pass
        if _is_destination_full(exc):
            raise _destination_full_refusal(dest_path, exc) from exc
        raise


def _file_identity(path: str) -> dict | None:
    """Current identity of one component, including SQLite sidecars.

    A WAL-only commit changes neither the database file's size nor its mtime.
    The witness therefore covers the database and its ``-wal`` companion, and
    it records device/inode so a same-stat replacement is not mistaken for the
    same object. ``-shm`` is deliberately absent: it is a shared-memory index
    whose mtime moves when a reader merely attaches, and treating a read as a
    source mutation would make every coherent capture look incoherent. This is
    a change-detection witness, not a content proof: destructive authority is
    re-hashed elsewhere.
    """
    real = os.path.abspath(path)
    try:
        stat = os.stat(real)
    except OSError:
        return None
    out = {"size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
           "dev": stat.st_dev, "ino": stat.st_ino}
    for suffix in ("-wal",):
        try:
            sidecar = os.stat(real + suffix)
        except OSError:
            out[suffix] = None
            continue
        out[suffix] = {"size": sidecar.st_size,
                       "mtime_ns": sidecar.st_mtime_ns,
                       "dev": sidecar.st_dev, "ino": sidecar.st_ino}
    return out


def _source_profile_identities(profiles) -> list[dict]:
    out = []
    for profile_id, path in profiles:
        out.append({"profile_id": int(profile_id),
                    "identity": _file_identity(path)})
    return out


# --- set manifests --------------------------------------------------------


def _set_paths(root: str, *, strict: bool = False) -> list[str]:
    """Set manifest paths, newest name first.

    Lenient (default): an unlistable root yields ``[]``, matching the
    display/inventory callers. ``strict=True`` (XV §2, deletion paths
    only): an existing-but-unreadable root raises
    :class:`ChronologyUnavailable` -- returning ``[]`` there would let
    prune conclude "no sets exist" and retire generations whose sets
    it merely failed to see. A genuinely missing root still yields
    ``[]`` under strict, because absence was positively established.
    """
    if strict and not os.path.lexists(root):
        return []
    try:
        names = [n for n in os.listdir(root) if SET_RE.match(n)]
    except OSError as exc:
        if strict:
            raise ChronologyUnavailable(
                f"set enumeration failed for {root!r} "
                f"({type(exc).__name__}); refusing to treat an "
                "unreadable root as an empty one") from exc
        return []
    names.sort(reverse=True)
    return [os.path.join(root, n) for n in names]


def _read_set(path: str) -> tuple[dict | None, str]:
    """Admit ONE set manifest structurally. Identity is not completeness.

    A recovery set is a positive claim: it names at least one profile
    generation, every generation is unique, the recorded profile count agrees
    with the list, and an attachment claim names THIS set's inventory. A
    FAILED set may legitimately hold an empty list (it published nothing);
    anything else with no generations is not a recovery set.
    """
    name = os.path.basename(path)
    match = SET_RE.match(name)
    if not match:
        return None, f"{name} is not a set manifest name"
    manifest = _read_json(path)
    if not manifest:
        return None, f"{name} is unreadable or not a JSON object"
    if manifest.get("kind") != KIND_SET:
        return None, f"{name} kind={manifest.get('kind')!r}"
    if manifest.get("schema") not in (1, SET_SCHEMA):
        return None, f"{name} schema={manifest.get('schema')!r}"
    if manifest.get("set_id") != match.group(1):
        return None, f"{name} carries set_id={manifest.get('set_id')!r}"
    generations = manifest.get("generations")
    if not isinstance(generations, list):
        return None, f"{name} has no generation list"
    state = manifest.get("state") or "PUBLISHED"
    if state not in STATES:
        return None, f"{name} carries unknown state {state!r}"
    if not generations:
        if state == FAILED:
            return manifest, ""
        return None, (f"{name} names no profile generation; a non-FAILED set "
                      f"is not a recovery package")
    seen_names: set[str] = set()
    seen_profiles: set[int] = set()
    for gen in generations:
        if not isinstance(gen, dict) or \
                not isinstance(gen.get("generation"), str) or \
                not GEN_RE.match(gen["generation"]):
            return None, f"{name} names an invalid generation"
        if gen["generation"] in seen_names:
            return None, f"{name} names generation {gen['generation']} twice"
        seen_names.add(gen["generation"])
        sha = gen.get("sha256")
        if not isinstance(sha, str) or not SHA256_RE.match(sha):
            return None, f"{name} carries an invalid generation hash"
        profile_id = gen.get("profile_id")
        if not isinstance(profile_id, int) or isinstance(profile_id, bool) \
                or profile_id < 1:
            return None, (f"{name} generation {gen['generation']} has no "
                          f"valid profile identity")
        if profile_id in seen_profiles:
            return None, f"{name} names profile {profile_id} twice"
        seen_profiles.add(profile_id)
        size = gen.get("size")
        if size is not None and (
                not isinstance(size, int) or isinstance(size, bool) or size < 0):
            return None, f"{name} carries an invalid generation size"
    profile_count = manifest.get("profile_count")
    if profile_count is not None and (
            not isinstance(profile_count, int) or isinstance(profile_count, bool)
            or profile_count != len(generations)):
        return None, (f"{name} declares profile_count={profile_count!r} but "
                      f"names {len(generations)} generation(s)")
    profile_ids = manifest.get("profile_ids")
    if profile_ids is not None:
        if not isinstance(profile_ids, list) or any(
                not isinstance(value, int) or isinstance(value, bool)
                or value < 1 for value in profile_ids):
            return None, f"{name} carries an invalid profile id list"
        if sorted(profile_ids) != sorted(seen_profiles):
            return None, (f"{name} profile id list {sorted(profile_ids)} does "
                          f"not match the generations {sorted(seen_profiles)}")
    attachments = manifest.get("attachments")
    if attachments is not None:
        if not isinstance(attachments, dict):
            return None, f"{name} carries a malformed attachment object"
        inventory = attachments.get("inventory")
        # XV §6: a PARTIAL/FAILED capture may RECORD a shared,
        # content-addressed inventory (identical member set reused
        # across equivalent failed attempts) -- it is never a
        # restorable unit, so the strict this-set's-own-inventory
        # binding that protects VERIFIED recovery packages must not
        # reject it. State-gated: PUBLISHED/VERIFIED keep the rule.
        if state not in (PARTIAL, FAILED):
            if not isinstance(inventory, str) or \
                    os.path.basename(inventory) != f"{INVENTORY_PREFIX}" \
                    f"{manifest['set_id']}.json":
                return None, (f"{name} attachment inventory is not this "
                              f"set's inventory: {inventory!r}")
        file_count = attachments.get("file_count")
        if not isinstance(file_count, int) or isinstance(file_count, bool) \
                or file_count < 0:
            return None, f"{name} carries an invalid attachment count"
    coverage = manifest.get("coverage")
    if coverage is not None and not isinstance(coverage, dict):
        return None, f"{name} carries a malformed coverage object"
    binding = manifest.get("inventory_binding")
    if binding is not None:
        if not isinstance(binding, dict):
            return None, f"{name} carries a malformed inventory binding"
        if binding.get("schema") != INVENTORY_BINDING_SCHEMA:
            return None, (f"{name} inventory binding schema is "
                          f"{binding.get('schema')!r}")
        bound_name = binding.get("inventory")
        if state not in (PARTIAL, FAILED):
            if not isinstance(bound_name, str) or \
                    os.path.basename(bound_name) != \
                    f"{INVENTORY_PREFIX}{manifest['set_id']}.json":
                return None, (f"{name} inventory binding does not name "
                              f"this set's inventory")
        if not SHA256_RE.match(str(binding.get("sha256") or "")):
            return None, f"{name} inventory binding has no valid sha256"
        member_count = binding.get("member_count")
        if not isinstance(member_count, int) or isinstance(member_count, bool) \
                or member_count < 0:
            return None, f"{name} inventory binding has an invalid count"
        if not SHA256_RE.match(str(binding.get("members_digest") or "")):
            return None, (f"{name} inventory binding has no valid member "
                          f"digest")
        required = binding.get("required_members")
        if required is not None:
            if not isinstance(required, list) or any(
                    not isinstance(value, str) for value in required):
                return None, (f"{name} inventory binding has an invalid "
                              f"required member list")
            for value in required:
                if _safe_member(value)[0] is None:
                    return None, (f"{name} inventory binding names an unsafe "
                                  f"required member {value!r}")
        if attachments is None:
            return None, (f"{name} binds an inventory it does not declare")
    checkpoint = manifest.get("checkpoint")
    if checkpoint is not None:
        if not isinstance(checkpoint, dict):
            return None, f"{name} carries a malformed checkpoint record"
        if checkpoint.get("schema") != 1:
            return None, f"{name} checkpoint schema is unknown"
        if checkpoint.get("operation") not in CHECKPOINT_REASONS:
            return None, (f"{name} checkpoint names an unknown operation "
                          f"{checkpoint.get('operation')!r}")
        if not isinstance(checkpoint.get("source_db"), str) or                 not checkpoint["source_db"]:
            return None, f"{name} checkpoint has no source database"
        checkpoint_ids = checkpoint.get("profile_ids")
        if not isinstance(checkpoint_ids, list) or any(
                not isinstance(value, int) or isinstance(value, bool)
                or value < 1 for value in checkpoint_ids):
            return None, f"{name} checkpoint has an invalid profile id list"
        if sorted(checkpoint_ids) != sorted(seen_profiles):
            return None, (f"{name} checkpoint profile ids do not match its "
                          f"generations")
        expected_profiles = checkpoint.get("expected_profile_count")
        if not isinstance(expected_profiles, int) or                 isinstance(expected_profiles, bool) or expected_profiles < 1:
            return None, f"{name} checkpoint has an invalid profile count"
        if not isinstance(checkpoint.get("storage_root"), str):
            return None, f"{name} checkpoint has no storage root"
        if "scope" in checkpoint and checkpoint["scope"] not in SET_SCOPES:
            return None, f"{name} checkpoint carries an unknown scope"
        required = checkpoint.get("required_items")
        valid_items = {key for key, _mandatory, _description in COVERAGE_ITEMS}
        if not isinstance(required, list) or any(
                value not in valid_items for value in required):
            return None, f"{name} checkpoint carries an invalid requirement list"
    scope = manifest.get("scope")
    if scope is not None and scope not in SET_SCOPES:
        return None, f"{name} carries unknown scope {scope!r}"
    return manifest, ""


def list_sets(root: str) -> list[dict]:
    """Every readable set manifest, newest first, with its components."""
    out = []
    for path in _set_paths(root):
        manifest, _why = _read_set(path)
        if manifest is None:
            continue
        ts = _parse_utc(manifest.get("created_utc"))
        if ts is None:
            try:
                ts = os.path.getmtime(path)
            except OSError:
                ts = 0.0
        out.append({"id": manifest["set_id"], "path": path,
                    "manifest": manifest, "ts": ts,
                    "publish_seq": _valid_seq(manifest.get("publish_seq")),
                    "protected": bool(manifest.get("protected")),
                    "state": manifest.get("state") or "PUBLISHED",
                    "generations": [g["generation"] for g
                                    in manifest["generations"]],
                    "attachments": manifest.get("attachments")})
    out.sort(key=_set_order_key, reverse=True)
    return out


def _set_manifest_payload(set_id: str, reason: str, protected: bool,
                          published: list[dict], failures: list[dict],
                          attachments: dict | None, coverage: dict,
                          cfg: BackupConfig, state: str, *,
                          expected_profile_count: int = 0,
                          source_registry_present: bool = False,
                          source_config_present: bool = False,
                          inventory_binding: dict | None = None,
                          capture_consistency: dict | None = None,
                          checkpoint_binding: dict | None = None,
                          publish_seq: int | None = None) -> dict:
    profile_ids = sorted(int(gen["profile_id"]) for gen in published)
    if coverage.get("complete") and attachments is not None:
        scope = SCOPE_COMPLETE
    elif not published:
        scope = SCOPE_INCOMPLETE
    elif attachments is None:
        scope = SCOPE_DATABASE
    else:
        scope = SCOPE_INCOMPLETE
    return {
        "schema": SET_SCHEMA,
        "kind": KIND_SET,
        "state": state,
        "set_id": set_id,
        "created_utc": _utc_stamp(),
        "reason": reason,
        "protected": bool(protected),
        "profile_count": len(published),
        "profile_ids": profile_ids,
        "expected_profile_count": int(expected_profile_count),
        "generations": published,
        "failures": failures,
        "attachments": attachments,
        "inventory_binding": inventory_binding,
        "capture_consistency": capture_consistency,
        "checkpoint": checkpoint_binding,
        "coverage": coverage,
        "scope": scope,
        "include_audio": bool(cfg.include_audio),
        "source_registry_present": bool(source_registry_present),
        "source_config_present": bool(source_config_present),
        "deep_verified": False,
        "verified_at_utc": "",
        # Authoritative publication order (T-1602): the newest component
        # generation's sequence, allocated under the package lock before
        # that generation was published. Sets whose components predate the
        # counter carry None and sort as legacy-ambiguous.
        "publish_seq": publish_seq,
        "consistency_boundary": (
            "each database generation is a transaction-consistent snapshot of "
            "one profile store at publish time; the attachment archive is a "
            "separate snapshot, so a file written or replaced between the two "
            "reads is not guaranteed to match the database row that references "
            "it"),
    }


def _components_changed_after(root: str, manifest: dict, verified_at: float) -> bool:
    """True when any component was touched after the recorded deep verdict."""
    paths = [os.path.join(root, g["generation"])
             for g in manifest.get("generations") or []]
    att = manifest.get("attachments")
    if att:
        inv_name = os.path.basename(str(att.get("inventory") or ""))
        paths.append(os.path.join(root, ATTACH_DIR, inv_name))
        blobs = os.path.join(root, ATTACH_DIR, BLOBS_SUBDIR)
        try:
            for entry in os.scandir(blobs):
                if entry.is_file():
                    paths.append(entry.path)
        except OSError:
            pass
    for path in paths:
        try:
            # verified_at is stored with second granularity; a component
            # written in the same second is not "changed after" it.
            if os.path.getmtime(path) > verified_at + 1.0:
                return True
        except OSError:
            return True
    return False


def _package_health(root: str, set_id: str | None = None,
                    verify_each: bool = False) -> list[str]:
    """Structural + optional full verification of one published package."""
    problems: list[str] = []
    sets, set_problems = [], []
    for path in _set_paths(root):
        manifest, why = _read_set(path)
        if manifest is None:
            set_problems.append(why)
            continue
        sets.append(manifest)
    problems.extend(set_problems)
    if not sets:
        problems.append("no readable set manifest in the package")
    chosen = [s for s in sets if s["set_id"] == set_id] if set_id else sets
    if set_id and not chosen:
        problems.append(f"set {set_id} is not present")
    for manifest in chosen:
        state = manifest.get("state") or "PUBLISHED"
        if state in (PENDING, CAPTURING, STAGED, VALIDATED, PARTIAL, FAILED):
            problems.append(f"set {manifest.get('set_id')} is {state}")
        coverage = manifest.get("coverage")
        if not coverage:
            problems.append(
                f"set {manifest.get('set_id')} has no completeness evidence; "
                f"only limited confidence is possible")
        else:
            if coverage.get("schema") != COVERAGE_SCHEMA:
                problems.append(
                    f"set {manifest.get('set_id')} coverage schema is "
                    f"unknown")
            if coverage.get("derived_from") != "published-artifacts":
                problems.append(
                    f"set {manifest.get('set_id')} coverage was not derived "
                    f"from published artifacts")
            if coverage.get("complete") is False:
                missing = ", ".join(coverage.get("mandatory_missing") or [])
                problems.append(
                    f"set {manifest.get('set_id')} coverage is incomplete "
                    f"({missing or 'mandatory components missing'})")
        if manifest.get("profile_ids") is None:
            problems.append(
                f"set {manifest.get('set_id')} does not declare its profile "
                f"identity set")
        scope = manifest.get("scope")
        if scope is None:
            problems.append(
                f"set {manifest.get('set_id')} does not declare its recovery "
                f"scope")
        elif state == VERIFIED and scope != SCOPE_COMPLETE:
            problems.append(
                f"set {manifest.get('set_id')} claims VERIFIED with scope "
                f"{scope!r}")
        # A status refresh may trust a recorded deep verdict, but only while
        # nothing it covered has changed. It must never invent one.
        if not manifest.get("deep_verified"):
            problems.append(
                f"set {manifest.get('set_id')} has no recorded deep "
                f"verification")
        else:
            verified_at = _parse_utc(manifest.get("verified_at_utc"))
            if verified_at is None:
                problems.append(
                    f"set {manifest.get('set_id')} has no deep verification "
                    f"timestamp")
            elif _components_changed_after(root, manifest, verified_at):
                problems.append(
                    f"set {manifest.get('set_id')} STALE: a component changed "
                    f"after the recorded deep verification")
        for gen in manifest.get("generations") or []:
            name = gen["generation"]
            path = os.path.join(root, name)
            if not os.path.isfile(path):
                problems.append(f"generation {name} is missing")
                continue
            owned = _generation_identity(path)
            if owned is None:
                problems.append(f"generation {name} has no valid manifest")
                continue
            if owned.get("sha256") != gen.get("sha256"):
                problems.append(f"generation {name} hash disagrees with the set")
            if verify_each:
                ok, detail = verify(path)
                if not ok:
                    problems.append(f"generation {name} fails integrity: {detail}")
        att = manifest.get("attachments")
        if att:
            inv_name = os.path.basename(str(att.get("inventory") or ""))
            inv_path = os.path.join(root, ATTACH_DIR, inv_name)
            binding = manifest.get("inventory_binding")
            if not isinstance(binding, dict):
                problems.append(
                    f"set {manifest.get('set_id')} inventory {inv_name} is "
                    f"not bound to the commit")
            else:
                try:
                    if sha256_file(inv_path) != binding.get("sha256"):
                        problems.append(
                            f"set {manifest.get('set_id')} inventory bytes do "
                            f"not match the commit binding")
                except OSError:
                    problems.append(
                        f"set {manifest.get('set_id')} inventory {inv_name} "
                        f"cannot be read")
            inv = _read_json(inv_path)
            if not inv:
                problems.append(f"attachment inventory {inv_name} is missing")
            elif inv.get("kind") != KIND_INVENTORY:
                problems.append(f"attachment inventory {inv_name} is malformed")
            else:
                blobs = os.path.join(root, ATTACH_DIR, BLOBS_SUBDIR)
                for meta in (inv.get("files") or {}).values():
                    digest = (meta or {}).get("sha256")
                    if not isinstance(digest, str) or \
                            not os.path.isfile(os.path.join(blobs, digest)):
                        problems.append(
                            f"attachment blob {digest!r} is missing")
                        break
    return problems


def publish_set(db_path: str, cfg: BackupConfig | None = None,
                root: str | None = None, protected: bool = False,
                reason: str = "scheduled", cancel=None,
                checkpoint_binding: dict | None = None) -> dict:
    """Publish one complete set under the destination's package lock.

    The lock is what makes publication atomic with respect to retention: a
    prune can never observe the blobs of a half-published set as orphans.
    """
    cfg = cfg or BackupConfig()
    lock_root = root or root_for(cfg)
    with package_lock(lock_root):
        return _publish_set_locked(db_path, cfg, lock_root, protected, reason,
                                   cancel, checkpoint_binding)


def _files_root_setting(db_path: str) -> str:
    """The operator's configured File Container root, or "" for the default."""
    try:
        con = sqlite3.connect(_sqlite_read_uri(db_path), uri=True, timeout=10.0)
    except sqlite3.Error:
        return ""
    try:
        con.execute("PRAGMA query_only=ON")
        row = con.execute(
            "SELECT value FROM settings WHERE key='files_root'").fetchone()
        value = str(row[0]).strip() if row and row[0] else ""
        return value if value else ""
    except sqlite3.Error:
        return ""
    finally:
        con.close()


def _publish_set_locked(db_path: str, cfg: BackupConfig,
                        root: str | None = None, protected: bool = False,
                        reason: str = "scheduled", cancel=None,
                        checkpoint_binding: dict | None = None) -> dict:
    """Publish one generation per profile store, plus a set manifest.

    The set manifest is the authoritative recovery unit: it names every
    generation, the attachment inventory and the coverage statement, and is
    written last. Its ``state`` says truthfully whether the package verified.
    """
    root = root or root_for(cfg)
    _admit(root, "set root")
    _admit_existing(db_path, "source database")
    data_dir = os.path.dirname(os.path.abspath(db_path))
    _admit(data_dir, "profile data directory")
    os.makedirs(root, exist_ok=True)
    _test_barrier("prepare")
    retention_recovery = _recover_retention_locked(root)

    profiles = discover_profile_databases(data_dir)
    if not profiles:
        profiles = [(1, db_path)]
    source_registry_present = os.path.isfile(
        os.path.join(data_dir, "profiles.json"))
    source_config_present = os.path.isfile(
        os.path.join(data_dir, "backup_config.json"))

    # The coherent-snapshot window opens BEFORE the first component is copied.
    # Capturing the baseline after the publication loop made every mutation
    # during the loop invisible.
    profiles_before = _source_profile_identities(profiles)
    registry_before = _file_identity(os.path.join(data_dir, "profiles.json"))

    published = []
    failures = []
    for pid, path in profiles:
        if cancel is not None and cancel():
            failures.append({"profile_id": pid, "source": path,
                             "error": "cancelled by the operator"})
            break
        try:
            info = publish(path, cfg, root=root, protected=protected,
                           reason=reason, profile_id=pid)
            published.append({"profile_id": pid, "source": path,
                              "path": info["path"],
                              "generation": info["id"],
                              "sha256": info["sha256"],
                              "size": info["size"],
                              "publish_seq": info.get("publish_seq"),
                              "protected": bool(protected)})
        except Exception as e:                            # noqa: BLE001
            if _is_destination_full(e):
                e = _destination_full_refusal(root, e)
            failures.append({"profile_id": pid, "source": path,
                             "error": str(e)})

    set_id = hashlib.sha256(
        f"{time.time_ns()}{os.getpid()}{secrets.token_hex(4)}".encode()
    ).hexdigest()[:16]

    attachments = None
    inventory_binding = None
    attachment_source_consistent = True
    attachment_scan_state = ("disabled" if not cfg.include_attachments
                             else "failed")
    attachment_identities = None
    attachment_snapshot = None
    custom_files_root = None
    captured: set[str] = set()
    if cfg.include_attachments:
        try:
            custom_files_root = _files_root_setting(db_path) or None
            if custom_files_root and os.path.isdir(custom_files_root):
                _admit_existing(custom_files_root, "attachment source root")
            inventory = store_attachments(
                data_dir, root,
                previous=_previous_attachment_inventory(root),
                include_audio=cfg.include_audio, cancel=cancel,
                files_root=custom_files_root,
                registry_ids=[pid for pid, _path in profiles])
            attachment_source_consistent = bool(
                inventory.get("source_consistent", True))
            attachment_snapshot = inventory.get("source_snapshot")
            attachment_identities = inventory.pop("_source_identities", None)
            inv_path = _inventory_path(root, set_id)
            _admit(inv_path, "attachment inventory")
            if not is_within_resolved(root, inv_path):
                raise RuntimeError(
                    f"inventory {inv_path!r} escapes the package root")
            _atomic_json(inv_path, inventory)
            _test_barrier("attachment_snapshot")
            captured = set(inventory["files"])
            attachment_scan_state = str(
                (inventory.get("capture_scope") or {}).get("files_scan")
                or "failed")
            inventory_binding = {
                "schema": INVENTORY_BINDING_SCHEMA,
                "inventory": os.path.basename(inv_path),
                "sha256": sha256_file(inv_path),
                "member_count": inventory["file_count"],
                "members_digest": inventory["members_digest"],
                "required_members": list(inventory.get("required_members")
                                         or []),
            }
            attachments = {
                "inventory": inv_path,
                "inventory_name": os.path.basename(inv_path),
                "file_count": inventory["file_count"],
                "reused": inventory["reused"],
                "stored": inventory["stored"],
                "repaired": inventory["repaired"],
            }
        except Exception as e:                            # noqa: BLE001
            if _is_destination_full(e):
                e = _destination_full_refusal(root, e)
            failures.append({"profile_id": None, "source": "attachments",
                             "error": str(e)})

    profiles_after = _source_profile_identities(
        discover_profile_databases(data_dir) or [(1, db_path)])
    registry_after = _file_identity(os.path.join(data_dir, "profiles.json"))
    # The window between the content re-hash in store_attachments and the set
    # commit is still a capture boundary: re-enumerate names and stats here so
    # an ordinary write/rename in between cannot leave a falsely coherent set.
    # This pass deliberately does not re-read every body (the content proof was
    # just made); a same-stat rewrite in these few milliseconds is the stated
    # bounded limitation, not a claimed filesystem snapshot.
    late_attachment = None
    if attachment_identities is not None:
        late_attachment = _attachment_snapshot_report(
            data_dir, attachment_identities, custom_files_root,
            cfg.include_audio, deep_content=False)
        if not late_attachment["consistent"]:
            attachment_source_consistent = False
    capture_consistency = {
        "consistent": (profiles_before == profiles_after
                       and registry_before == registry_after
                       and attachment_source_consistent),
        "window": ("databases-then-attachments"
                   if cfg.include_attachments else "databases-only"),
        "profile_set_changed": ([item["profile_id"] for item in profiles_before]
                                != [item["profile_id"]
                                    for item in profiles_after]),
        "registry_changed": registry_before != registry_after,
        "attachments_consistent": attachment_source_consistent,
        "attachment_snapshot": attachment_snapshot,
        "attachment_snapshot_after_capture": late_attachment,
        "profiles_before": profiles_before,
        "profiles_after": profiles_after,
    }
    evidence = {
        "captured": sorted(captured),
        "profile_count": len(published),
        "expected_profile_count": len(profiles),
        "expected_profile_ids": [pid for pid, _path in profiles],
        "attachment_scan_state": attachment_scan_state,
        "attachment_inventory": attachments is not None,
        "attachments_consistent": attachment_source_consistent,
        "audio_captured": bool(cfg.include_audio),
        "source_registry_present": source_registry_present,
        "source_config_present": source_config_present,
    }
    coverage = coverage_inventory(
        data_dir,
        include_attachments=bool(cfg.include_attachments),
        include_audio=bool(cfg.include_audio),
        evidence=evidence)

    if not published:
        state = FAILED
    elif failures or not coverage["complete"] or \
            len(published) != len(profiles) or \
            not capture_consistency["consistent"]:
        state = PARTIAL
    else:
        state = VERIFIED

    component_seqs = [g.get("publish_seq") for g in published
                      if _valid_seq(g.get("publish_seq")) is not None]
    manifest = _set_manifest_payload(
        set_id, reason, protected, published, failures, attachments, coverage,
        cfg, state, expected_profile_count=len(profiles),
        source_registry_present=source_registry_present,
        source_config_present=source_config_present,
        inventory_binding=inventory_binding,
        capture_consistency=capture_consistency,
        checkpoint_binding=checkpoint_binding,
        publish_seq=max(component_seqs) if component_seqs else None)
    set_path = os.path.join(root, f"{SET_PREFIX}{set_id}{SET_SUFFIX}")
    _atomic_json(set_path, manifest)
    _test_barrier("manifest_publish")

    # Deep verification happens BEFORE any mirror is allowed to copy the
    # package, and only a deep verdict may set deep_verified. A structural
    # check is never recorded as if content had been verified.
    problems: list[str] = []
    if cfg.verify_after_write and state == VERIFIED:
        verdict = verify_set(root, set_id, deep=True)
        if verdict["state"] == VERIFIED:
            manifest["deep_verified"] = True
            manifest["verified_at_utc"] = _utc_stamp()
        else:
            state = PARTIAL if published else FAILED
            problems = verdict["problems"] or [
                f"deep verification state {verdict['state']}"]
            manifest["state"] = state
            manifest["deep_verified"] = False
            manifest["verification_problems"] = problems
        _atomic_json(set_path, manifest)
    elif state != VERIFIED:
        manifest["deep_verified"] = False
    _test_barrier("durable_commit")

    mirror = mirror_set(root, manifest, cfg, set_path=set_path)
    manifest["mirror"] = mirror
    _test_barrier("cleanup")
    return {"set_id": set_id, "manifest": set_path, "manifest_data": manifest,
            "generations": published, "failures": failures, "mirror": mirror,
            "attachments": attachments, "coverage": coverage,
            "retention_recovery": retention_recovery,
            "state": state,
            "verified": state == VERIFIED,
            "status": state}


# --- secondary mirror -----------------------------------------------------


def _publish_verified_file(src: str, dest: str, expected_sha: str | None,
                           counted: list[str]) -> None:
    """Copy ``src`` to ``dest`` and prove the destination bytes.

    An existing destination filename is never evidence: an existing file is
    re-hashed, and a mismatching one is repaired from the source. ``counted``
    records destinations that were actually (re)written.
    """
    if os.path.isfile(dest) and expected_sha:
        if sha256_file(dest) == expected_sha:
            return
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    parent = os.path.dirname(os.path.abspath(dest)) or "."
    staging = f"{dest}.staging-{os.getpid()}-{secrets.token_hex(4)}"
    try:
        _require_space(parent, os.path.getsize(src), "mirrored component")
        shutil.copy2(src, staging)
        if expected_sha and sha256_file(staging) != expected_sha:
            raise RuntimeError(
                f"mirrored copy {os.path.basename(dest)} does not verify")
        os.replace(staging, dest)
    except BaseException as exc:
        try:
            os.remove(staging)
        except OSError:
            pass
        if _is_destination_full(exc):
            raise _destination_full_refusal(dest, exc) from exc
        raise
    counted.append(dest)


def mirror_set(root: str, manifest: dict, cfg: BackupConfig,
               set_path: str | None = None) -> dict:
    """Build a COMPLETE, independently recoverable secondary package.

    The secondary destination must be able to recover the declared workspace
    with the primary destination and the source install deleted, so it
    receives the generations AND their manifests, the set manifest, the
    attachment inventory and every referenced blob. Nothing is published until
    the staged tree verifies. A missing or unwritable secondary is reported as
    degraded, never allowed to fail the primary backup.
    """
    secondary = (cfg.secondary_dir or "").strip()
    if not secondary:
        return {"state": "not_configured"}
    if not manifest.get("generations"):
        return {"state": "degraded",
                "error": "the primary set holds no generation to mirror",
                "root": os.path.join(secondary, GEN_DIR)}
    if (manifest.get("state") or "") == FAILED:
        return {"state": "degraded",
                "error": "the primary set FAILED; nothing is mirrored",
                "root": os.path.join(secondary, GEN_DIR)}
    staging = ""
    dest_lock = None
    mirrored_binding_sha = ""
    try:
        dest_root = secondary_root(cfg)          # admits the destination
        _admit(secondary, "secondary backup root")
        dest_lock = package_lock(dest_root)
        dest_lock.__enter__()
        # A killed mirror leaves staging copies behind. The primary is
        # authoritative and staging never claims a set; clearing it is safe.
        try:
            for entry in os.listdir(secondary):
                if entry.startswith(".mirror-staging-"):
                    shutil.rmtree(os.path.join(secondary, entry),
                                  ignore_errors=True)
        except OSError:
            pass
        set_id = str(manifest.get("set_id") or "")
        staging = os.path.join(secondary,
                               f".mirror-staging-{set_id}-{os.getpid()}-"
                               f"{secrets.token_hex(3)}")
        _admit(staging, "secondary staging directory")
        os.makedirs(staging, exist_ok=True)

        counted: list[str] = []
        for gen in manifest.get("generations") or []:
            name = gen["generation"]
            src = os.path.join(root, name)
            if not os.path.isfile(src):
                raise RuntimeError(f"primary generation {name} is missing")
            _publish_verified_file(src, os.path.join(staging, name),
                                   gen.get("sha256"), counted)
            src_manifest = _manifest_path(src)
            if not os.path.isfile(src_manifest):
                raise RuntimeError(
                    f"primary generation {name} has no manifest")
            _publish_verified_file(src_manifest,
                                   os.path.join(staging, name + MANIFEST_SUFFIX),
                                   None, [])
            src_protected = src + PROTECTED_SUFFIX
            if os.path.isfile(src_protected):
                _publish_verified_file(
                    src_protected,
                    os.path.join(staging, name + PROTECTED_SUFFIX), None, [])

        att = manifest.get("attachments")
        if att:
            inv_name = os.path.basename(str(att.get("inventory") or ""))
            inv_src = os.path.join(root, ATTACH_DIR, inv_name)
            inv = _read_json(inv_src)
            if inv.get("kind") != KIND_INVENTORY or \
                    not isinstance(inv.get("files"), dict):
                raise RuntimeError(
                    f"attachment inventory {inv_name} cannot be mirrored")
            inv_dest = os.path.join(staging, ATTACH_DIR, inv_name)
            # A mirrored package must be SELF-CONTAINED: the inventory's blob
            # root becomes the package-relative location, never the primary's
            # absolute path. That intentional representation change makes the
            # mirrored inventory bytes new, so its commit binding is recomputed
            # below; the member list digest is unchanged.
            mirrored_inv = json.loads(json.dumps(inv))
            mirrored_inv["blob_root"] = f"{ATTACH_DIR}/{BLOBS_SUBDIR}"
            os.makedirs(os.path.dirname(inv_dest), exist_ok=True)
            _atomic_json(inv_dest, mirrored_inv)
            mirrored_binding_sha = sha256_file(inv_dest)
            blob_dest_root = os.path.join(staging, ATTACH_DIR, BLOBS_SUBDIR)
            for meta in inv["files"].values():
                digest = (meta or {}).get("sha256")
                if not isinstance(digest, str) or not SHA256_RE.match(digest):
                    raise RuntimeError(
                        "attachment inventory carries an invalid blob id")
                blob_src = os.path.join(root, ATTACH_DIR, BLOBS_SUBDIR, digest)
                if not os.path.isfile(blob_src):
                    raise RuntimeError(f"attachment blob {digest} is missing")
                _publish_verified_file(blob_src,
                                       os.path.join(blob_dest_root, digest),
                                       digest, [])
            index_src = _blob_index_path(root)
            if os.path.isfile(index_src):
                _publish_verified_file(
                    index_src,
                    os.path.join(staging, ATTACH_DIR, BLOB_INDEX_NAME),
                    None, [])

        # The secondary manifest must reference the package relatively; the
        # ids are names, never absolute paths into the primary storage.
        mirrored = json.loads(json.dumps(manifest))
        for gen in mirrored.get("generations") or []:
            gen["path"] = gen.get("generation")
            if gen.get("source"):
                gen["source"] = os.path.basename(str(gen["source"]))
        mirrored_checkpoint = mirrored.get("checkpoint")
        if isinstance(mirrored_checkpoint, dict):
            if mirrored_checkpoint.get("source_db"):
                mirrored_checkpoint["source_db"] = os.path.basename(
                    str(mirrored_checkpoint["source_db"]))
            mirrored_checkpoint["storage_root"] = ""
        mirrored_att = mirrored.get("attachments")
        if mirrored_att:
            mirrored_att["inventory"] = (
                f"{ATTACH_DIR}/{os.path.basename(str(mirrored_att.get('inventory') or ''))}")
        mirrored_binding = mirrored.get("inventory_binding")
        if isinstance(mirrored_binding, dict):
            # The mirrored package is its own commit record: its inventory
            # bytes were rewritten package-relative, so their file identity is
            # recomputed. The member digest is untouched.
            mirrored_binding["sha256"] = mirrored_binding_sha
        commit_name = f"{SET_PREFIX}{set_id}{SET_SUFFIX}"
        mirrored["deep_verified"] = False
        mirrored["verified_at_utc"] = ""
        commit_src = os.path.join(staging, commit_name)
        _atomic_json(commit_src, mirrored)

        mirror_evidence: dict = {}
        verdict = verify_set(staging, set_id, deep=True,
                             evidence=mirror_evidence)
        if verdict["state"] != VERIFIED:
            raise RuntimeError(
                "secondary staging failed verification: "
                + "; ".join(verdict["problems"][:5]))
        # The mirrored bytes were deep-verified just now; stamp that fact so a
        # status refresh can trust it without re-hashing, and only until a
        # component changes.
        mirrored["deep_verified"] = True
        mirrored["verified_at_utc"] = _utc_stamp()
        _atomic_json(commit_src, mirrored)

        os.makedirs(dest_root, exist_ok=True)
        _admit(dest_root, "secondary package root")
        written = 0
        for base, _dirs, names in os.walk(staging):
            rel_dir = os.path.relpath(base, staging)
            for name in names:
                if rel_dir == "." and name == commit_name:
                    continue                  # commit manifest is published LAST
                src = os.path.join(base, name)
                rel = name if rel_dir == "." else os.path.join(rel_dir, name)
                dest = os.path.join(dest_root, rel)
                if not is_within_resolved(dest_root, dest):
                    raise RuntimeError(
                        f"mirror target {rel!r} resolves outside its root")
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                expected = None
                if GEN_RE.match(name):
                    expected = _read_json(src + MANIFEST_SUFFIX).get("sha256")
                elif SHA256_RE.match(name):
                    expected = name
                if os.path.isfile(dest) and expected and \
                        sha256_file(dest) == expected:
                    continue
                # os.replace overwrites atomically; deleting first would
                # destroy the previous valid anchor on an interrupted update.
                os.replace(src, dest)
                written += 1

        # The set manifest is the commit record: publish it only after every
        # component it names is in place, so a crash cannot leave a mirror that
        # claims completeness it does not have.
        commit_src = os.path.join(staging, commit_name)
        if not os.path.isfile(commit_src):
            raise RuntimeError("secondary staging lost its set manifest")
        commit_dest = os.path.join(dest_root, commit_name)
        if not is_within_resolved(dest_root, commit_dest):
            raise RuntimeError("mirror commit manifest escapes its root")
        os.replace(commit_src, commit_dest)
        written += 1

        final_verdict = verify_set(dest_root, set_id, deep=True,
                                   evidence=mirror_evidence)
        if final_verdict["state"] != VERIFIED:
            raise RuntimeError("secondary package does not verify after "
                               "publication: "
                               + "; ".join(final_verdict["problems"][:5]))
        return {"state": "ok", "copied": len(counted), "written": written,
                "root": dest_root, "set_id": set_id, "verified": True}
    except Exception as e:                                # noqa: BLE001
        return {"state": "degraded", "error": str(e),
                "root": os.path.join(secondary, GEN_DIR)}
    finally:
        if dest_lock is not None:
            dest_lock.__exit__(None, None, None)
        if staging:
            shutil.rmtree(staging, ignore_errors=True)


# --- retention transaction ------------------------------------------------


RETIREMENT_DIR = ".fp-retention"
RETIREMENT_INTENT = "intent.json"
RETIREMENT_SCHEMA = 1


#: Maintenance lifecycle states (XII §4). ``prune`` reports the terminal
#: states; ``maintenance_status`` derives the in-flight ones from durable
#: evidence (live lock owner stamp, quarantine intents) without touching
#: the package.
MAINTENANCE_STATES = (
    "IDLE", "WAITING_FOR_SAFE_BOUNDARY", "BUSY", "SCANNING", "VERIFYING",
    "PREPARED", "COMMITTING", "RECOVERING", "COMPLETED",
    "COMPLETED_WITH_REFUSALS", "FAILED",
)


def maintenance_status(root: str) -> dict:
    """Best-effort current maintenance state, from durable evidence only.

    Distinguishes an ACTIVE lock owner (the ``.fp-package.lock`` file
    exists and its stamp names a live pid) from a historical owner stamp
    left behind by a finished pass. An interrupted retirement transaction
    reports RECOVERING/PREPARED from its intent, never IDLE.
    """
    lock_path = os.path.join(root, ".fp-package.lock")
    owner = _lock_owner_stamp(lock_path) if os.path.exists(lock_path) else ""
    match = re.search(r"pid=(\d+)", owner or "")
    owner_pid = int(match.group(1)) if match else None
    lock_active = bool(owner_pid is not None and _pid_alive(owner_pid))
    state = "BUSY" if lock_active else "IDLE"
    transactions: list[dict] = []
    txn_root = _retirement_root(root)
    if os.path.isdir(txn_root):
        for name in sorted(os.listdir(txn_root)):
            txn_dir = os.path.join(txn_root, name)
            if not os.path.isdir(txn_dir):
                continue
            intent = _read_json(os.path.join(txn_dir, RETIREMENT_INTENT))
            istate = intent.get("state") if isinstance(intent, dict) else None
            transactions.append({"txn": name, "state": istate})
            if istate == "prepared":
                state = "RECOVERING"
            elif istate == "committed":
                state = "COMMITTING" if state == "IDLE" else state
    return {
        "root": root,
        "maintenance_state": state,
        "lock_active": lock_active,
        "lock_owner": owner,
        "lock_owner_pid": owner_pid,
        "transactions": transactions,
        "seq_recorded": max(_read_publish_seq(root),
                            _read_seq_high_water_file(root) or 0),
    }


def _pid_alive(pid: int) -> bool:
    """True when ``pid`` names a live process on this host (best effort)."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _retirement_root(root: str) -> str:
    return os.path.join(root, RETIREMENT_DIR)


def _clear_retirement_folder(root: str) -> None:
    """Remove the quarantine folder itself when no transaction remains."""
    folder = _retirement_root(root)
    try:
        if os.path.isdir(folder) and not os.listdir(folder):
            os.rmdir(folder)
    except OSError:
        pass


def _unit_components(root: str, unit: dict) -> list[str]:
    """Every filesystem path a deletion unit owns, package-relative."""
    name = unit["id"]
    if unit["kind"] == "set":
        set_manifest = unit["set"]
        rels = [os.path.relpath(set_manifest["path"], root)]
        for generation in set_manifest["generations"]:
            base = os.path.join(root, generation)
            for suffix in ("", MANIFEST_SUFFIX, PROTECTED_SUFFIX):
                candidate = base + suffix
                if os.path.exists(candidate):
                    rels.append(os.path.relpath(candidate, root))
        att = set_manifest.get("attachments")
        if att:
            inv = os.path.join(root, ATTACH_DIR,
                               os.path.basename(str(att.get("inventory") or "")))
            if os.path.exists(inv):
                rels.append(os.path.relpath(inv, root))
    else:
        base = unit["generation"]["path"]
        rels = []
        for suffix in ("", MANIFEST_SUFFIX, PROTECTED_SUFFIX):
            candidate = base + suffix
            if os.path.exists(candidate):
                rels.append(os.path.relpath(candidate, root))
    out = []
    seen = set()
    for rel in rels:
        canonical = rel.replace(os.sep, "/")
        if not is_within_resolved(root, os.path.join(root, rel)):
            raise RuntimeError(f"{name}: component {canonical!r} escapes the "
                               f"package root")
        if canonical not in seen:
            seen.add(canonical)
            out.append(canonical)
    return out


def _component_identity(root: str, rel: str) -> dict | None:
    try:
        stat = os.stat(os.path.join(root, rel.replace("/", os.sep)))
    except OSError:
        return None
    return {"path": rel, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
            "dev": stat.st_dev, "ino": stat.st_ino}


def _unit_generation_hashes(root: str, unit: dict) -> dict[str, str]:
    """Content identity captured by the admission that authorizes deletion.

    Stage 3 stores the hashes it actually verified on the unit. Recomputing
    them here would be a tautology: the live file would always equal itself,
    and a same-size/mtime content swap between admission and the move would
    pass. Only a unit admitted by this transaction carries the map; a direct
    caller falls back to a fresh hash (and must accept that it is not a
    cross-time proof).
    """
    admitted = unit.get("admitted_hashes")
    if isinstance(admitted, dict) and admitted:
        return dict(admitted)
    if unit["kind"] == "set":
        names = list(unit["set"]["generations"])
    else:
        names = [unit["generation"]["id"]]
    out = {}
    for name in names:
        path = os.path.join(root, name)
        try:
            out[name] = sha256_file(path)
        except OSError:
            out[name] = ""
    return out


def _unit_blob_hashes(root: str, unit: dict) -> dict[str, str] | None:
    """Blob path -> expected digest for every body a complete set references.

    ``None`` means the unit claims attachments but its inventory is no longer
    readable; retention must abort rather than treat that as "no blobs".
    """
    if unit.get("kind") != "set":
        return {}
    att = unit["set"].get("attachments")
    if not att:
        return {}
    name = os.path.basename(str(att.get("inventory") or ""))
    if not name:
        return None
    inventory = _read_json(os.path.join(root, ATTACH_DIR, name))
    files = inventory.get("files")
    if inventory.get("kind") != KIND_INVENTORY or not isinstance(files, dict):
        return None
    blobs = _blob_root(root)
    out: dict[str, str] = {}
    for rel, meta in files.items():
        if not isinstance(meta, dict):
            return None
        digest = str(meta.get("sha256") or "")
        if not SHA256_RE.match(digest):
            return None
        out[os.path.join(blobs, digest)] = digest
    return out


def _recover_retention_locked(root: str) -> dict:
    """Deterministically finish or roll back interrupted retention transactions.

    A PREPARED transaction was interrupted before its commit marker: every
    component still in quarantine is restored, so the set it belonged to
    remains whole. A COMMITTED transaction had every component quarantined
    already: the remaining quarantine bytes are deleted. Unreadable or
    contradictory state is PRESERVED and reported, never guessed about.
    """
    folder = _retirement_root(root)
    if not os.path.isdir(folder):
        return {"recovered": 0, "committed": 0, "preserved": 0,
                "problems": []}
    recovered = committed = preserved = 0
    problems: list[str] = []
    for transaction in sorted(os.listdir(folder)):
        txn_dir = os.path.join(folder, transaction)
        if not os.path.isdir(txn_dir):
            continue
        intent_path = os.path.join(txn_dir, RETIREMENT_INTENT)
        intent = _read_json(intent_path)
        state = intent.get("state") if isinstance(intent, dict) else None
        if state == "committed":
            if intent.get("schema") != RETIREMENT_SCHEMA or \
                    intent.get("txn") != transaction:
                problems.append(f"{transaction}: committed retirement intent "
                                f"does not match its transaction; preserved")
                preserved += 1
                continue
            try:
                shutil.rmtree(txn_dir)
                committed += 1
            except OSError as e:
                problems.append(f"{transaction}: committed quarantine could "
                                f"not be cleared: {e}")
                preserved += 1
            continue
        if state != "prepared":
            problems.append(f"{transaction}: unreadable retirement intent; "
                            f"preserved for inspection")
            preserved += 1
            continue
        moved_back = 0
        conflicts = []
        units = intent.get("units")
        if not isinstance(units, list):
            problems.append(f"{transaction}: retirement unit list is "
                            f"malformed; preserved for inspection")
            preserved += 1
            continue
        for entry in units:
            if not isinstance(entry, dict):
                conflicts.append(f"{transaction}: retirement unit is not an "
                                 f"object")
                continue
            components = entry.get("components")
            if not isinstance(components, list):
                conflicts.append(f"{transaction}: retirement component list "
                                 f"is malformed")
                continue
            for component in components:
                if not isinstance(component, dict):
                    conflicts.append(f"{transaction}: invalid component")
                    continue
                rel = component.get("path")
                if not isinstance(rel, str):
                    conflicts.append(f"{transaction}: invalid component")
                    continue
                source = os.path.join(root, rel.replace("/", os.sep))
                if not is_within_resolved(root, source):
                    conflicts.append(f"{transaction}: {rel!r} escapes the "
                                     f"package root")
                    continue
                quarantined = os.path.join(
                    txn_dir, "files", rel.replace("/", os.sep))
                has_quarantine = os.path.isfile(quarantined)
                has_source = os.path.exists(source)
                if not has_quarantine and not has_source:
                    conflicts.append(
                        f"{transaction}: component {rel!r} is neither in "
                        f"quarantine nor live")
                    continue
                if not has_quarantine:
                    continue
                if has_source:
                    conflicts.append(
                        f"{transaction}: both the live and the quarantined "
                        f"copy of {rel!r} exist")
                    continue
                try:
                    os.makedirs(os.path.dirname(source), exist_ok=True)
                    os.replace(quarantined, source)
                    moved_back += 1
                except OSError as e:
                    conflicts.append(f"{transaction}: {rel!r} could not be "
                                     f"restored: {e}")
        if conflicts:
            problems.extend(conflicts)
            preserved += 1
            continue
        try:
            shutil.rmtree(txn_dir)
        except OSError as e:
            problems.append(f"{transaction}: restored but its intent could "
                            f"not be cleared: {e}")
            preserved += 1
            continue
        recovered += moved_back
    _clear_retirement_folder(root)
    return {"recovered": recovered, "committed": committed,
            "preserved": preserved, "problems": problems}


def recover_retention(root: str, lock_timeout: float = 900.0) -> dict:
    """Finish or roll back interrupted retention work under the package lock."""
    _admit(root, "retention recovery root")
    with package_lock(root, timeout=lock_timeout):
        return _recover_retention_locked(root)


def _retire_units(root: str, plan: list[dict]) -> dict:
    """Retire whole units through a recoverable same-volume transaction.

    Order: stat+hash revalidation of every component (nothing is admitted on a
    stale plan), durable PREPARED intent, quarantine moves, COMMITTED marker,
    quarantine cleanup. Any failure before the commit marker rolls every moved
    component back; an interrupted process is recovered on the next maintenance
    pass. Borrowed bytes (blobs) are NOT part of a unit; a committed reachability
    graph decides those afterwards.
    """
    refusals: list[str] = []
    entries = []
    seen_components: set[str] = set()
    for unit in plan:
        components = []
        try:
            unit_components = _unit_components(root, unit)
        except RuntimeError as e:
            return {"committed": False, "retired_units": [],
                    "retired_generations": [],
                    "refusals": [f"{unit['id']}: {e}; kept"]}
        for rel in unit_components:
            if rel in seen_components:
                continue
            seen_components.add(rel)
            identity = _component_identity(root, rel)
            if identity is None:
                return {"committed": False, "retired_units": [],
                        "retired_generations": [],
                        "refusals": [f"{unit['id']}: component {rel!r} "
                                     f"disappeared before retirement; kept"]}
            components.append(identity)
        entries.append({
            "id": unit["id"],
            "kind": unit["kind"],
            "components": components,
            "generations": (list(unit["set"]["generations"])
                            if unit["kind"] == "set"
                            else [unit["generation"]["id"]]),
        })
    txn = f"txn-{secrets.token_hex(8)}-{os.getpid()}"
    txn_dir = os.path.join(_retirement_root(root), txn)
    files_dir = os.path.join(txn_dir, "files")
    intent_path = os.path.join(txn_dir, RETIREMENT_INTENT)
    intent = {"schema": RETIREMENT_SCHEMA, "txn": txn, "state": "prepared",
              "created_utc": _utc_stamp(), "units": entries}
    try:
        _admit(files_dir, "retention quarantine")
        os.makedirs(files_dir, exist_ok=True)
        _atomic_json(intent_path, intent)
    except OSError as e:
        shutil.rmtree(txn_dir, ignore_errors=True)
        _clear_retirement_folder(root)
        return {"committed": False, "retired_units": [],
                "retired_generations": [],
                "refusals": [f"retention refused: the transaction intent "
                             f"could not be written: {e}"]}

    # Revalidate the exact admitted bytes immediately before any move.
    for unit in plan:
        for name, expected in _unit_generation_hashes(root, unit).items():
            if not expected:
                shutil.rmtree(txn_dir, ignore_errors=True)
                _clear_retirement_folder(root)
                return {"committed": False, "retired_units": [],
                        "retired_generations": [],
                        "refusals": [f"{unit['id']}: generation {name} could "
                                     f"not be re-read; kept"]}
            try:
                actual = sha256_file(os.path.join(root, name))
            except OSError:
                actual = ""
            if actual != expected:
                shutil.rmtree(txn_dir, ignore_errors=True)
                _clear_retirement_folder(root)
                return {"committed": False, "retired_units": [],
                        "retired_generations": [],
                        "refusals": [f"{unit['id']}: generation {name} changed "
                                     f"after admission; retention aborted"]}
        # The generation bytes were re-hashed above; every attachment body the
        # set references is re-hashed here too. A same-stat blob mutation after
        # admission must not let the last complete package for a unit be
        # retired on a cached verdict.
        blob_hashes = _unit_blob_hashes(root, unit)
        if blob_hashes is None:
            shutil.rmtree(txn_dir, ignore_errors=True)
            _clear_retirement_folder(root)
            return {"committed": False, "retired_units": [],
                    "retired_generations": [],
                    "refusals": [f"{unit['id']}: its attachment inventory "
                                 f"could not be re-read; retention aborted"]}
        for blob_path, digest in blob_hashes.items():
            try:
                actual = sha256_file(blob_path)
            except OSError:
                actual = ""
            if actual != digest:
                shutil.rmtree(txn_dir, ignore_errors=True)
                _clear_retirement_folder(root)
                return {"committed": False, "retired_units": [],
                        "retired_generations": [],
                        "refusals": [f"{unit['id']}: attachment body {digest} "
                                     f"changed after admission; retention "
                                     f"aborted"]}
        for entry in entries:
            if entry["id"] != unit["id"]:
                continue
            for component in entry["components"]:
                current = _component_identity(root, component["path"])
                if current is None or (
                        current["size"], current["mtime_ns"],
                        current["dev"], current["ino"]) != (
                        component["size"], component["mtime_ns"],
                        component["dev"], component["ino"]):
                    shutil.rmtree(txn_dir, ignore_errors=True)
                    _clear_retirement_folder(root)
                    return {"committed": False, "retired_units": [],
                            "retired_generations": [],
                            "refusals": [f"{unit['id']}: {component['path']!r} "
                                         f"changed after admission; retention "
                                         f"aborted"]}

    moved: list[tuple[str, str]] = []
    try:
        for entry in entries:
            for component in entry["components"]:
                rel = component["path"]
                source = os.path.join(root, rel.replace("/", os.sep))
                destination = os.path.join(files_dir,
                                           rel.replace("/", os.sep))
                os.makedirs(os.path.dirname(destination), exist_ok=True)
                _move_to_quarantine(source, destination)
                moved.append((source, destination))
    except Exception as e:                            # noqa: BLE001
        rollback_failures = []
        for source, destination in reversed(moved):
            try:
                os.makedirs(os.path.dirname(source), exist_ok=True)
                os.replace(destination, source)
            except OSError as rollback_error:
                rollback_failures.append(f"{source}: {rollback_error}")
        if rollback_failures:
            refusals.append(
                f"retention rollback was incomplete; the transaction intent "
                f"and quarantined bytes are preserved at {txn_dir}")
            refusals.extend(rollback_failures)
        else:
            shutil.rmtree(txn_dir, ignore_errors=True)
            _clear_retirement_folder(root)
        refusals.append(f"retention aborted: {e}")
        return {"committed": False, "retired_units": [],
                "retired_generations": [], "refusals": refusals}

    intent["state"] = "committed"
    _test_barrier("retention_retirement")
    try:
        _atomic_json(intent_path, intent)
    except OSError as e:
        # Without the commit marker every component is already quarantined.
        # Restore them NOW instead of leaving the destination short of
        # admitted sets until a later recovery pass.
        rollback_failures = []
        for source, destination in reversed(moved):
            try:
                os.makedirs(os.path.dirname(source), exist_ok=True)
                os.replace(destination, source)
            except OSError as rollback_error:
                rollback_failures.append(f"{source}: {rollback_error}")
        if rollback_failures:
            refusals.append(
                f"retention commit marker could not be written ({e}) and the "
                f"rollback was incomplete; the transaction is preserved at "
                f"{txn_dir}")
            refusals.extend(rollback_failures)
            return {"committed": False, "retired_units": [],
                    "retired_generations": [], "refusals": refusals,
                    "preserved": txn_dir}
        shutil.rmtree(txn_dir, ignore_errors=True)
        _clear_retirement_folder(root)
        refusals.append(
            f"retention commit marker could not be written ({e}); every "
            f"component was restored")
        return {"committed": False, "retired_units": [],
                "retired_generations": [], "refusals": refusals}
    try:
        _test_barrier("retention_gc")
        shutil.rmtree(txn_dir)
    except OSError as e:
        refusals.append(f"retention committed but its quarantine could not be "
                        f"cleared ({e}); it will be finished on recovery")
    else:
        _clear_retirement_folder(root)
    retired_generations = []
    for entry in entries:
        retired_generations.extend(entry["generations"])
    return {"committed": True,
            "retired_units": [entry["id"] for entry in entries],
            "retired_generations": list(dict.fromkeys(retired_generations)),
            "refusals": refusals}


def _move_to_quarantine(source: str, destination: str) -> None:
    """Same-volume atomic rename into the transaction quarantine."""
    os.replace(source, destination)


# --- retention and ownership ---------------------------------------------


def prune(root: str, cfg: BackupConfig, now: float | None = None,
          dry_run: bool = False, lock_timeout: float = 900.0) -> dict:
    """Retire complete sets past retention under the destination package lock.

    Selection happens over the ownership graph, not over filenames: a set is
    retained with every component it names, protection propagates, and the
    last manifest-bearing generation of EVERY profile is kept. A foreign file,
    an orphan generation, an unreadable set manifest or a contradictory
    inventory stops deletion rather than being guessed about.
    """
    _admit(root, "prune root")
    started = _utc_stamp()
    try:
        with package_lock(root, timeout=lock_timeout):
            recovery = _recover_retention_locked(root)
            result = _prune_locked(root, cfg, now=now, dry_run=dry_run)
            result["recovery"] = recovery
            result.setdefault("maintenance_state", "COMPLETED")
            result["maintenance_started_utc"] = started
            result["maintenance_finished_utc"] = _utc_stamp()
            return result
    except RestoreBusy as e:
        # XI §2: bounded, informative refusal — BUSY is a state, not a
        # failure. The caller may retry later (scheduled maintenance
        # does); nothing was deleted, nothing was half-done.
        return {"kept": [], "pruned": [],
                "maintenance_state": "BUSY",
                "lock_owner": getattr(e, "owner", ""),
                "refusals": [str(e)]}


def prune_incomplete_sets(root: str, cfg: BackupConfig | None = None,
                          *, dry_run: bool = False,
                          lock_timeout: float = 900.0) -> dict:
    """Bound incomplete-set storage (XV §6), independently of retry backoff.

    Retry admission (``note_failure``/``is_due``) bounds how OFTEN a
    failing capture may try again; it cannot bound how much a
    persistently failing capture accumulates, because every attempt
    publishes real generation bodies. This maintenance pass is the
    storage bound: it keeps the newest
    :data:`MAX_INCOMPLETE_SETS_RETAINED` PARTIAL/FAILED sets as
    recovery anchors and retires older incomplete sets through the
    SAME transactional retirement ordinary retention uses
    (``_retire_units``: revalidation, durable intent, quarantine,
    rollback on failure; borrowed blobs are NOT deleted here, and
    shared inventories survive because a reused inventory file is a
    component of several sets -- ``_retire_units`` only moves a
    component when the retiring unit owns its path, and the plan
    below only ever includes sets whose components are exclusively
    theirs).

    Safety discipline, deliberately stricter than ordinary prune:

    * VERIFIED sets are never candidates and never counted.
    * A protected set (manifest flag OR ``.protected`` marker on the
      set manifest or any component generation) is never a candidate
      and does not consume an anchor slot.
    * A generation shared with any surviving set (VERIFIED or kept
      incomplete anchor) disqualifies the candidate -- partially
      recoverable content shared with a kept set is not disposable.
    * An unreadable root or manifest fails closed (``UNSCANNABLE``,
      nothing retired) -- the XV §2 evidence rule.
    * Unreadable set manifests stop the pass: without the
      authoritative graph, ownership of components cannot be proven.

    Returns ``{"retired": [...], "kept_incomplete": [...],
    "refusals": [...], "maintenance_state": ...}``. ``retired`` are
    set ids actually removed (empty under ``dry_run``);
    ``would_retire`` lists what a dry run WOULD remove (XVI §7: a plan
    is never reported as an accomplished retirement).

    XVI §2 (P0 correction of the XV §6 twin dedup): an inventory
    DOCUMENT named by any surviving set is untouchable. Each set binds
    its OWN inventory filename and, when bound, its exact bytes
    (``inventory_binding`` sha256) -- equal recorded members digests
    do not make separately named documents interchangeable, so the
    old "drop PARTIAL/FAILED twins" pass corrupted surviving sets
    (PARTIAL -> CORRUPT), including protected ones. Dedup now removes
    only documents positively unreferenced by every surviving set
    (after retirement, a retired set's own inventory is already gone
    transactionally via ``_retire_units``); documents whose content
    cannot be proven identical to a kept twin are kept too.
    """
    _admit(root, "incomplete-set maintenance root")
    result: dict = {"retired": [], "kept_incomplete": [], "refusals": [],
                    "maintenance_state": "COMPLETED"}
    try:
        with package_lock(root, timeout=lock_timeout):
            try:
                set_paths = _set_paths(root, strict=True)
                _manifest_seq_high_water(root)
            except ChronologyUnavailable as exc:
                result["maintenance_state"] = "UNSCANNABLE"
                result["refusals"].append(str(exc))
                return result

            sets: list[dict] = []
            for path in set_paths:
                manifest, why = _read_set(path)
                if manifest is None:
                    result["refusals"].append(
                        f"incomplete-set maintenance refused: {why}")
                    result["maintenance_state"] = "UNSCANNABLE"
                    return result
                sets.append({
                    "id": manifest["set_id"], "path": path,
                    "manifest": manifest,
                    "publish_seq": _valid_seq(manifest.get("publish_seq")),
                    "state": manifest.get("state") or PUBLISHED,
                    "protected": bool(manifest.get("protected")),
                    "generations": [g["generation"] for g
                                     in manifest["generations"]],
                    "attachments": manifest.get("attachments"),
                })

            def _set_protected(s: dict) -> bool:
                if s["protected"] or \
                        os.path.exists(s["path"] + PROTECTED_SUFFIX):
                    return True
                return any(
                    os.path.exists(os.path.join(root, g + PROTECTED_SUFFIX))
                    for g in s["generations"])

            incomplete = [s for s in sets
                          if s["state"] in (PARTIAL, FAILED)]
            # Newest first by publication sequence (ts fallback).
            incomplete.sort(key=lambda s: (s["publish_seq"] or 0), reverse=True)
            candidates = [s for s in incomplete if not _set_protected(s)]
            # XVI STREAM A (T-1613): the retention bound is PER PROFILE,
            # not a global newest-N. A global count alone does not prove
            # per-profile recovery safety (five anchors of profile 1
            # leave profile 2 with none). keep_incomplete_max mirrors
            # MAX_INCOMPLETE_SETS_RETAINED when the operator has not set
            # a policy value; anchored profiles are recomputed below.
            keep_max = MAX_INCOMPLETE_SETS_RETAINED
            if cfg is not None:
                try:
                    keep_max = max(0, int(cfg.keep_incomplete_max or 0)) \
                        or MAX_INCOMPLETE_SETS_RETAINED
                except (TypeError, ValueError, AttributeError):
                    keep_max = MAX_INCOMPLETE_SETS_RETAINED

            def _set_profiles(s: dict) -> set[int]:
                profs: set[int] = set()
                for gen in s["manifest"].get("generations") or []:
                    pid = gen.get("profile_id")
                    if isinstance(pid, int) and not isinstance(pid, bool):
                        profs.add(pid)
                return profs

            anchors: list[dict] = []
            per_profile_kept: dict[int, int] = {}
            for s in candidates:
                profs = _set_profiles(s)
                if profs and all(per_profile_kept.get(p, 0) >= keep_max
                                 for p in profs):
                    continue
                anchors.append(s)
                for p in profs:
                    per_profile_kept[p] = per_profile_kept.get(p, 0) + 1
            anchor_ids = {s["id"] for s in anchors}
            result["kept_incomplete"] = [s["id"] for s in anchors]
            result["keep_incomplete_max"] = keep_max

            anchored_gens = {g for s in sets
                             if s["state"] == VERIFIED
                             or s["id"] in anchor_ids
                             or _set_protected(s)
                             for g in s["generations"]}
            plan: list[dict] = []
            for s in candidates:
                if s["id"] in anchor_ids:
                    continue
                if anchored_gens & set(s["generations"]):
                    result["refusals"].append(
                        f"set {s['id']}: components still referenced by a "
                        "kept set; kept")
                    continue
                admitted: dict[str, str] = {}
                ok = True
                for gen in s["manifest"].get("generations") or []:
                    name = gen.get("generation")
                    digest = str(gen.get("sha256") or "")
                    if not name or not SHA256_RE.match(digest):
                        ok = False
                        break
                    path = os.path.join(root, name)
                    if not os.path.isfile(path):
                        continue  # already gone: nothing to prove
                    if _generation_identity(path) is None:
                        ok = False
                        break
                    admitted[name] = digest
                if not ok:
                    result["refusals"].append(
                        f"set {s['id']}: component ownership unproven; kept")
                    continue
                unit = {"id": "set:" + s["id"], "kind": "set", "set": s}
                if admitted:
                    unit["admitted_hashes"] = admitted
                plan.append(unit)

            # XVI §7: measure the ADMITTED before-state now. After a
            # committed retirement the component paths no longer exist,
            # so measuring them afterwards reports a dishonest zero.
            planned_bytes: dict[str, int] = {}
            for unit in plan:
                total = 0
                try:
                    for rel in _unit_components(root, unit):
                        try:
                            total += os.path.getsize(os.path.join(root, rel))
                        except OSError:
                            pass
                except RuntimeError:
                    total = 0
                planned_bytes[unit["id"]] = total

            if plan and not dry_run:
                outcome = _retire_units(root, plan)
                result["refusals"].extend(outcome["refusals"])
                if outcome["committed"]:
                    result["retired"] = [
                        uid[4:] if uid.startswith("set:") else uid
                        for uid in outcome["retired_units"]]
                    result["bytes_freed_estimate"] = sum(
                        planned_bytes.get(uid, 0)
                        for uid in outcome["retired_units"])
                else:
                    # Failed retirement must not report success (XVI §7).
                    result["maintenance_state"] = "FAILED"
            elif plan:
                result["would_retire"] = [
                    u["id"][4:] if u["id"].startswith("set:") else u["id"]
                    for u in plan]
                result["bytes_planned"] = sum(planned_bytes.values())
                result["maintenance_state"] = "DRY_RUN"

            # XVI §2/§7 inventoryDocument bound (replaces the unsafe XV
            # §6 twin pass): a document named by ANY surviving set is
            # untouchable -- protection and owner state are irrelevant,
            # because a surviving set's own-reference contract points at
            # its own filename. A retired set's inventory is already
            # removed transactionally by _retire_units. What remains
            # droppable: documents NO surviving set references AND whose
            # actual content (schema/kind/files/members_digest, bytes
            # re-read) is identical to a kept referenced twin. Claimed
            # digests alone never prove equivalence. Removal rides the
            # package lock held by this pass; a crash mid-pass leaves
            # only unreferenced docs, which a later pass re-evaluates.
            if not dry_run:
                retired_ids = set(result["retired"])
                referenced: dict[str, dict] = {}
                for s in sets:
                    if s["id"] in retired_ids:
                        continue
                    name = os.path.basename(
                        str((s.get("attachments") or {}).get("inventory") or ""))
                    binding = (s.get("manifest") or {}).get("inventory_binding")
                    bound_name = ""
                    if isinstance(binding, dict):
                        bound_name = os.path.basename(
                            str(binding.get("inventory") or ""))
                    for ref in (name, bound_name):
                        if ref:
                            referenced.setdefault(ref, s)
                kept_content: dict[tuple, bytes] = {}
                for name in referenced:
                    path = os.path.join(root, ATTACH_DIR, name)
                    try:
                        with open(path, "rb") as fh:
                            kept_content[name] = fh.read()
                    except OSError:
                        result["refusals"].append(
                            f"referenced inventory {name} unreadable; "
                            "left untouched")
                dropped = 0
                for inv_path in _list_inventories(root):
                    name = os.path.basename(inv_path)
                    if name in referenced:
                        continue  # XVI §2: never delete a referenced doc
                    try:
                        with open(inv_path, "rb") as fh:
                            raw = fh.read()
                    except OSError:
                        continue
                    if raw not in kept_content.values():
                        continue  # not proven identical to a kept twin
                    try:
                        _admit(inv_path, "unreferenced attachment inventory")
                        os.remove(inv_path)
                        dropped += 1
                    except OSError:
                        pass
                result["duplicate_inventories_dropped"] = dropped
            return result
    except RestoreBusy as e:
        result["maintenance_state"] = "BUSY"
        result["refusals"].append(str(e))
        return result


def _prune_locked(root: str, cfg: BackupConfig, now: float | None = None,
                  dry_run: bool = False) -> dict:
    now = time.time() if now is None else now
    # One evidence scope for THIS pass only. It starts empty, is discarded when
    # the pass returns, keys every content decision by expected digest and
    # size, and never crosses into another operation. Retention admission may
    # reuse a verdict computed moments earlier in this pass; before anything
    # moves, `_retire_units` re-hashes every admitted generation AND every
    # attachment body the set references, so the destructive step still reads
    # current bytes.
    evidence_stats = {"hashes": 0, "cache_hits": 0, "bytes": 0}
    evidence = {"stats": evidence_stats, "package_pass": True}

    def _fresh_evidence() -> dict:
        return evidence

    # XV §2: destructive retention needs positively-established
    # evidence. An unreadable root (or unreadable manifest content,
    # which also makes chronology unrankable) stops the pass before
    # anything is selected for deletion; BUSY-shaped refusal, nothing
    # retired, and a later retry after recovery proceeds normally.
    try:
        set_paths = _set_paths(root, strict=True)
        _manifest_seq_high_water(root)
    except ChronologyUnavailable as exc:
        return {"kept": [], "pruned": [],
                "maintenance_state": "UNSCANNABLE",
                "refusals": [str(exc)]}
    gens = list_generations(root)
    if not gens and not set_paths and not _list_inventories(root):
        return {"kept": [], "pruned": [], "refusals": []}

    owned = [g for g in gens if g["owned"]]
    unowned = [g for g in gens if not g["owned"]]
    refusals: list[str] = []
    for g in unowned:
        refusals.append(f"{g['id']} has no valid ownership evidence; kept")

    sets, set_problems = [], []
    for path in set_paths:
        manifest, why = _read_set(path)
        if manifest is None:
            set_problems.append(why)
        else:
            ts = _parse_utc(manifest.get("created_utc"))
            if ts is None:
                try:
                    ts = os.path.getmtime(path)
                except OSError:
                    ts = 0.0
            sets.append({"id": manifest["set_id"], "path": path,
                         "manifest": manifest, "ts": ts,
                         "publish_seq": _valid_seq(
                             manifest.get("publish_seq")),
                         "protected": bool(manifest.get("protected")),
                         "state": manifest.get("state") or "PUBLISHED",
                         "generations": [g["generation"] for g
                                         in manifest["generations"]],
                         "attachments": manifest.get("attachments")})
    if set_problems:
        # Fail closed: without the authoritative graph we cannot tell which
        # components are reachable, so nothing is deleted at all.
        return {"kept": [g["id"] for g in gens], "pruned": [],
                "refusals": refusals +
                ["prune refused: " + p for p in set_problems[:5]]}

    claimed = set()
    for s in sets:
        claimed.update(s["generations"])

    # Legacy ambiguity (T-1602): a set or unclaimed generation without a
    # publication sequence cannot be ordered against its same-stamp peers --
    # no evidence ranks them, so retention preserves every uncertain anchor
    # instead of deleting on an arbitrary tie-break. A unit is certain only
    # when its own sequence exists AND its timestamp differs from every
    # other unsequenced unit's timestamp (then the stamp separates them).
    legacy_meta = [g["id"] for g in owned if g.get("publish_seq") is None]
    legacy_stamps: dict[float, int] = {}
    for g in owned:
        if g.get("publish_seq") is None:
            legacy_stamps[_generation_ts(g)] = \
                legacy_stamps.get(_generation_ts(g), 0) + 1
    for s in sets:
        if s.get("publish_seq") is None:
            legacy_stamps[s["ts"]] = legacy_stamps.get(s["ts"], 0) + 1

    # XIII P0: distinct publications carrying one sequence are contradictory
    # chronology -- neither claimant can be ranked, so both stay (anchors),
    # exactly like same-stamp legacy units. Legitimate sharing (a set naming
    # its own component generation's seq) is excluded inside the helper.
    _chron = _chronology_conflicts(root)
    conflicted_owners = set(_chron["conflicted_owners"])
    # A set is conflicted when its bare set_id is an owner OR any of its
    # component generations is -- either way its chronology is unrankable.
    # Unit ids are built as "set:" + set_id below, so store the unit form.
    conflicted_set_ids: set[str] = set()
    for s in sets:
        if s["id"] in conflicted_owners or \
                {g["generation"] for g in s["manifest"].get("generations") or []} \
                & conflicted_owners:
            conflicted_set_ids.add("set:" + s["id"])

    def _unit_ambiguous(unit: dict) -> bool:
        if unit["kind"] == "set":
            if unit["id"] in conflicted_set_ids:
                return True
            if unit["set"].get("publish_seq") is not None:
                return False
            stamp = unit["ts"]
        else:
            if unit["generation"]["id"] in conflicted_owners:
                return True
            if unit["generation"].get("publish_seq") is not None:
                return False
            stamp = _generation_ts(unit["generation"])
        # Unsequenced, and another unsequenced unit shares its stamp: the
        # relative order of the pair is unknowable from recorded evidence.
        return legacy_stamps.get(stamp, 0) > 1

    units = []
    for s in sets:
        units.append({"id": "set:" + s["id"], "ts": s["ts"],
                      "publish_seq": s.get("publish_seq"),
                      "protected": s["protected"], "kind": "set",
                      "set": s})
    for g in owned:
        if g["id"] not in claimed:
            units.append({"id": "gen:" + g["id"], "ts": _generation_ts(g),
                          "publish_seq": g.get("publish_seq"),
                          "protected": g["protected"], "kind": "gen",
                          "generation": g})
    for unit in units:
        unit["ambiguous"] = _unit_ambiguous(unit)
    if legacy_meta:
        refusals.append(
            f"{len(legacy_meta)} generation(s) predate publication ordering; "
            f"same-stamp legacy units are preserved as ambiguous anchors")
    if _chron["conflicted_seqs"]:
        refusals.append(
            f"duplicate publication sequence(s) "
            f"{_chron['conflicted_seqs']} across distinct owners; "
            f"claimants preserved as ambiguous anchors")
    if not units:
        return {"kept": [g["id"] for g in gens], "pruned": [],
                "refusals": refusals}

    # --- P0-A recoverability anchors ------------------------------------
    # Ownership (a manifest-shaped file) is not recoverability. Before any
    # destructive retention, prove at least one DEEP-verified anchor per scope.
    # The newest two verified anchors are the safety floor; a suspect
    # (unverified) generation is preserved as evidence but never counted.
    set_of_generation: dict[str, dict] = {}
    for unit in units:
        if unit["kind"] == "set":
            for name in unit["set"]["generations"]:
                set_of_generation[name] = unit["set"]
    scopes: dict[str, list[dict]] = {}
    for gen in owned:
        scopes.setdefault(_scope_key(gen), []).append(gen)
    anchors: dict[str, list[dict]] = {}
    suspect_ids: set[str] = set()
    for scope, scope_gens in scopes.items():
        verified: list[dict] = []
        for gen in sorted(scope_gens, key=_generation_order_key, reverse=True):
            if len(verified) >= 2:
                break                     # safety floor is already proven
            # A destructive anchor is proven by a current deep read, never by
            # a verdict cached earlier in this process.
            verdict = _generation_verdict(
                gen["path"], _fresh_evidence(), gen.get("manifest_sha256"))
            if verdict["state"] != VERIFIED:
                suspect_ids.add(gen["id"])
                refusals.append(
                    f"{gen['id']} failed deep verification; kept as suspect")
                continue
            owning = set_of_generation.get(gen["id"])
            if owning is not None:
                set_verdict = _set_verdict(root, owning["id"],
                                            _fresh_evidence())
                if set_verdict["state"] != VERIFIED:
                    suspect_ids.add(gen["id"])
                    refusals.append(
                        f"{gen['id']} set failed deep verification; kept")
                    continue
            verified.append(gen)
        anchors[scope] = verified
        if not verified:
            # Nothing here can be proven recoverable. Deleting anything could
            # erase the last healthy copy; refuse the whole pass.
            return {"kept": [g["id"] for g in gens], "pruned": [],
                    "refusals": refusals + [
                        f"prune refused: no deep-verified recovery anchor "
                        f"for {scope}"]}
    anchor_ids = {g["id"] for group in anchors.values() for g in group}

    protected_units = {u["id"] for u in units if u["protected"]}
    # Ambiguous legacy units (T-1602) are anchors too: same-stamp units with
    # no recorded order cannot be ranked, so none of them is retired on a
    # tie-break. Each kept ambiguous unit is reported, never silent.
    ambiguous_ids = {u["id"] for u in units if u.get("ambiguous")}
    for unit in units:
        if unit["id"] in ambiguous_ids:
            refusals.append(
                f"{unit['id']} has ambiguous legacy publication order; kept")
    keep_ids, prune_ids = plan_prune(
        [(u["id"], u["ts"], u.get("publish_seq")) for u in units], cfg,
        now=now, protected=protected_units | ambiguous_ids)
    keep_ids = set(keep_ids) | ambiguous_ids
    prune_ids = [uid for uid in prune_ids if uid not in ambiguous_ids]

    # The last complete installation package is a recovery anchor in its own
    # right: anchors are per profile, but a multi-profile package that can
    # actually reconstruct the installation is stronger evidence than any
    # single generation.
    complete_sets = [
        unit for unit in units
        if unit["kind"] == "set"
        and (unit["set"].get("state") or "") == VERIFIED
        and unit["set"]["manifest"].get("scope") == SCOPE_COMPLETE
        and isinstance(unit["set"]["manifest"].get("inventory_binding"), dict)]
    if complete_sets:
        last_complete = max(
            complete_sets,
            key=lambda unit: (unit.get("publish_seq")
                              if unit.get("publish_seq") is not None else -1,
                              unit["ts"]))
        if last_complete["id"] not in keep_ids:
            keep_ids.add(last_complete["id"])
            refusals.append(
                f"{last_complete['id']} is the last complete installation "
                f"package; kept")
    kept_units = [u for u in units if u["id"] in keep_ids or u["protected"]]
    pruned_units = [u for u in units if u["id"] in prune_ids
                    and u["id"] not in keep_ids and not u["protected"]]

    # --- newest-N verified-set ceiling (T-1603) ---------------------------
    # Opt-in (keep_verified_max > 0): at most N deep-verified SET units are
    # kept by tier selection; older verified sets beyond the ceiling join
    # the prune plan. Anchors always win and are never counted: protected,
    # ambiguous-legacy, suspect-backed, last-complete and anchor-backed
    # units stay, each reported as an extra. Verified-ness here is the
    # manifest state (deep re-proof still gates the actual retirement in
    # Stage 3); ordering is publication sequence first (T-1602).
    ceiling_report: dict = {"enabled": False, "limit": 0,
                            "verified_kept_by_tiers": 0,
                            "verified_kept_total": 0,
                            "extras": {"protected": [], "ambiguous": [],
                                       "suspect_backed": [], "anchor_backed": [],
                                       "last_complete": [], "shared_promoted": []},
                            "ceiling_pruned": []}
    _cap = getattr(cfg, "keep_verified_max", 0) or 0
    if isinstance(_cap, bool) or not isinstance(_cap, int) or _cap < 0:
        _cap = 0
    if _cap:
        ceiling_report["enabled"] = True
        ceiling_report["limit"] = _cap
        verified_sets = [
            u for u in units if u["kind"] == "set"
            and (u["set"].get("state") or "") == VERIFIED]
        verified_sets.sort(
            key=lambda u: ((u.get("publish_seq")
                            if u.get("publish_seq") is not None else -1),
                           u["ts"]),
            reverse=True)
        ceiling_report["verified_kept_by_tiers"] = sum(
            1 for u in verified_sets if u["id"] in keep_ids)
        # Exempt from the ceiling: protected, ambiguous, suspect-backed and
        # anchor-backed sets (newest-2 per scope by construction) plus the
        # last complete package. Tier-kept sets are NOT exempt -- they are
        # exactly what the ceiling bounds.
        must_keep_ids = {u["id"] for u in units if u["protected"]}
        must_keep_ids |= ambiguous_ids
        must_keep_ids |= {u["id"] for u in units if u["kind"] == "set"
                          and set(u["set"]["generations"]) & suspect_ids}
        must_keep_ids |= {u["id"] for u in units if u["kind"] == "set"
                          and set(u["set"]["generations"]) & anchor_ids}
        if complete_sets:
            must_keep_ids.add(last_complete["id"])
            ceiling_report["extras"]["last_complete"].append(last_complete["id"])
        for u in verified_sets:
            if u["protected"]:
                ceiling_report["extras"]["protected"].append(u["id"])
            elif u.get("ambiguous"):
                ceiling_report["extras"]["ambiguous"].append(u["id"])
            elif set(u["set"]["generations"]) & suspect_ids:
                ceiling_report["extras"]["suspect_backed"].append(u["id"])
            elif set(u["set"]["generations"]) & anchor_ids:
                ceiling_report["extras"]["anchor_backed"].append(u["id"])
        counted_extras = [
            u for u in verified_sets
            if u["id"] in must_keep_ids
            and (u["protected"] or u.get("ambiguous")
                 or (complete_sets and u["id"] == last_complete["id"]))]
        room = max(0, _cap - len(counted_extras))
        tier_kept = [u for u in verified_sets if u["id"] in keep_ids]
        for u in tier_kept:
            if u["id"] in must_keep_ids:
                continue
            if room > 0:
                room -= 1
                continue
            keep_ids.discard(u["id"])
            prune_ids = list(prune_ids) + [u["id"]]
            ceiling_report["ceiling_pruned"].append(u["id"])
        ceiling_report["verified_kept_total"] = sum(
            1 for u in verified_sets if u["id"] in keep_ids or u["id"] in must_keep_ids)
        if ceiling_report["ceiling_pruned"]:
            kept_units = [u for u in units if u["id"] in keep_ids or u["protected"]]
            pruned_units = [u for u in units if u["id"] in prune_ids
                            and u["id"] not in keep_ids and not u["protected"]]
            refusals.append(
                f"verified-set ceiling {_cap}: pruned "
                f"{len(ceiling_report['ceiling_pruned'])} verified set(s) "
                f"beyond the newest {_cap} (anchors/extras preserved)")

    referenced_gens: set[str] = set()
    kept_inventories: list[str] = []
    for unit in kept_units:
        if unit["kind"] == "set":
            referenced_gens.update(unit["set"]["generations"])
            att = unit["set"].get("attachments")
            if att:
                name = os.path.basename(str(att.get("inventory") or ""))
                kept_inventories.append(
                    os.path.join(root, ATTACH_DIR, name))
        else:
            referenced_gens.add(unit["generation"]["id"])

    # Last-good coverage per profile: one generation per stable profile id is
    # never pruned, regardless of which global newest won the age race.
    by_profile: dict[str, dict] = {}
    for g in owned:
        key = _scope_key(g)
        current = by_profile.get(key)
        if current is None or _generation_order_key(g) > _generation_order_key(current):
            by_profile[key] = g
    # Every ambiguous legacy unit is a last-good candidate for its scope:
    # when order is unknowable, keep each claimant whole (T-1602).
    for unit in units:
        if not unit.get("ambiguous"):
            continue
        if unit["kind"] == "gen":
            referenced_gens.add(unit["generation"]["id"])
        else:
            referenced_gens.update(unit["set"]["generations"])
    for g in by_profile.values():
        referenced_gens.add(g["id"])
    referenced_gens.update(anchor_ids)
    referenced_gens.update(suspect_ids)

    # Protection propagates: a protected generation claimed by a non-kept set
    # must still survive, and the refusal is reported. A protected component
    # that would otherwise be expired is reported even when a kept set already
    # references it, so the operator can see why retention kept an old copy.
    monthly_limit = cfg.keep_monthly_months * 30 * 24 * 3600
    for g in owned:
        expired = (now - _generation_ts(g)) > monthly_limit
        if g["protected"] and (expired or g["id"] not in referenced_gens):
            referenced_gens.add(g["id"])
            refusals.append(f"{g['id']} is protected; kept")

    # A set whose generation is still needed (last-good coverage, protection)
    # must be retained WHOLE: deleting its inventory or blobs while leaving the
    # database behind would leave a generation that lists files it cannot
    # restore. This runs AFTER protection has been added to the reachable set
    # and iterates to a fixed point, because promoting one set can make another
    # set's generation needed. Promotion is one-way; nothing is demoted here.
    promoted_sets: set[str] = set()
    changed = True
    while changed:
        changed = False
        for unit in units:
            if unit["kind"] != "set" or unit["id"] in promoted_sets:
                continue
            if set(unit["set"]["generations"]) & referenced_gens:
                promoted_sets.add(unit["id"])
                referenced_gens.update(unit["set"]["generations"])
                att = unit["set"].get("attachments")
                if att:
                    name = os.path.basename(str(att.get("inventory") or ""))
                    kept_inventories.append(
                        os.path.join(root, ATTACH_DIR, name))
                changed = True
    pruned_units = [u for u in pruned_units if u["id"] not in promoted_sets
                    and not (u["kind"] == "gen"
                             and u["generation"]["id"] in (anchor_ids
                                                           | suspect_ids))]

    # --- whole-set ownership: shared generations retire together ---------
    set_units = [u for u in units if u["kind"] == "set"]
    parent: dict[str, str] = {}

    def _find(node: str) -> str:
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def _union(first: str, second: str) -> None:
        left, right = _find(first), _find(second)
        if left != right:
            parent[left] = right

    by_generation: dict[str, list[str]] = {}
    for unit in set_units:
        for name in unit["set"]["generations"]:
            by_generation.setdefault(name, []).append(unit["id"])
    for shared in by_generation.values():
        for other in shared[1:]:
            _union(shared[0], other)
    kept_set_ids = {u["id"] for u in kept_units} | promoted_sets
    groups: dict[str, list[str]] = {}
    for unit in set_units:
        groups.setdefault(_find(unit["id"]), []).append(unit["id"])
    shared_keep: set[str] = set()
    for group in groups.values():
        if set(group) & kept_set_ids:
            shared_keep.update(group)
    pruned_ids = {u["id"] for u in pruned_units}
    promoted_by_sharing = shared_keep & pruned_ids
    if promoted_by_sharing:
        pruned_units = [u for u in pruned_units
                        if u["id"] not in promoted_by_sharing]
        for unit in units:
            if unit["id"] not in promoted_by_sharing:
                continue
            kept_units.append(unit)
            referenced_gens.update(unit["set"]["generations"])
            att = unit["set"].get("attachments")
            if att:
                name = os.path.basename(str(att.get("inventory") or ""))
                kept_inventories.append(
                    os.path.join(root, ATTACH_DIR, name))
        refusals.append("sets sharing a generation are retained together: "
                        + ", ".join(sorted(promoted_by_sharing)))

    # --- dry run: report the plan, verify nothing destructively -----------
    if dry_run:
        # No deletion can follow, so no destructive admission is performed.
        # The report says so explicitly instead of implying the selected units
        # already passed a deep current check.
        candidates = []
        for unit in pruned_units:
            if unit["kind"] == "set":
                candidates.extend(unit["set"]["generations"])
            else:
                candidates.append(unit["generation"]["id"])
        # Truthful ceiling receipt (XIII §5): the planned counts describe
        # THIS plan. ``ceiling_pruned`` names planned victims; only Stage 3
        # admission may retire them, so the final pass reconciles the list
        # with what actually retired.
        ceiling_report["planned_retired"] = [u["id"] for u in pruned_units]
        ceiling_report["verified_kept_planned"] = \
            ceiling_report["verified_kept_total"]
        return {"kept": sorted(referenced_gens), "pruned": candidates,
                "refusals": refusals, "dry_run": True,
                "would_retire": [unit["id"] for unit in pruned_units],
                "candidates_verified": False,
                "retention_ceiling": ceiling_report,
                "chronology": {
                    "conflicted_seqs": list(_chron["conflicted_seqs"]),
                    "conflicted_seq_owners": list(_chron["conflicted_owners"]),
                    "ambiguous_units": sorted(
                        u["id"] for u in units if u.get("ambiguous"))},
                "evidence_stats": dict(evidence_stats)}

    # --- Stage 3: admit every complete deletion unit before mutating ------
    deletion_plan: list[dict] = []
    for unit in pruned_units:
        if unit["kind"] == "set":
            # Current destructive admission: a fresh evidence scope per unit
            # so no verdict computed earlier in this process can authorize a
            # deletion.
            verdict = _set_verdict(root, unit["set"]["id"],
                                   _fresh_evidence())
            admitted = {}
            for generation in verdict.get("generations") or []:
                if generation.get("state") == VERIFIED and generation.get("sha256"):
                    admitted[generation["generation"]] = generation["sha256"]
            if admitted:
                unit["admitted_hashes"] = admitted
            # A complete package is retired on its full verdict. An honest
            # database-only package is a different, real unit: its databases
            # must be current-verified and every non-attachment mandatory item
            # present, but its missing attachment tree is what it always was,
            # not something this deletion creates.
            if verdict["state"] != VERIFIED and not (
                    verdict.get("database_ready")
                    and unit["set"]["manifest"].get("scope")
                    == SCOPE_DATABASE):
                refusals.append(
                    f"{unit['id']} failed complete verification; kept: "
                    + "; ".join(verdict["problems"][:3]))
                continue
        else:
            verdict = _generation_verdict(
                unit["generation"]["path"], _fresh_evidence(),
                unit["generation"].get("manifest_sha256"))
            if verdict.get("sha256"):
                unit["admitted_hashes"] = {
                    unit["generation"]["id"]: verdict["sha256"]}
            if verdict["state"] != VERIFIED:
                refusals.append(
                    f"{unit['id']} failed deep verification; kept as suspect")
                continue
        deletion_plan.append(unit)

    removed: list[str] = []
    retired_units: list[str] = []
    if deletion_plan:
        outcome = _retire_units(root, deletion_plan)
        refusals.extend(outcome["refusals"])
        if outcome["committed"]:
            removed = outcome["retired_generations"]
            retired_units = outcome["retired_units"]
            # A set that was kept because admission FAILED still owns its
            # inventory and every blob it references. Reachability is every
            # readable set manifest that remains on disk after retirement --
            # not only the units the plan happened to keep.
            live_inventories = list(kept_inventories)
            seen_inventories = {os.path.normcase(os.path.abspath(path))
                                for path in live_inventories}
            for set_path in _set_paths(root):
                manifest, _why = _read_set(set_path)
                if manifest is None:
                    continue
                att = manifest.get("attachments")
                if not att:
                    continue
                inv_path = os.path.join(
                    root, ATTACH_DIR,
                    os.path.basename(str(att.get("inventory") or "")))
                key = os.path.normcase(os.path.abspath(inv_path))
                if key not in seen_inventories:
                    seen_inventories.add(key)
                    live_inventories.append(inv_path)
            blob_result = prune_attachment_blobs(
                root, keep_inventories=live_inventories)
            if blob_result.get("skipped"):
                refusals.append("blob deletion refused: "
                                + str(blob_result["skipped"]))

    if not owned and not removed:
        refusals.append("pruning would leave no generation; refused")
    # Truthful terminal classification (XII §4): exit code 0 that hides
    # refusals masqueraded as reclaimed space in the old driver. A pass
    # that refused units is COMPLETED_WITH_REFUSALS; a pass whose
    # retirement transaction rolled back is FAILED. Callers must not read
    # either as success.
    if deletion_plan and not retired_units and \
            any(u["id"] not in promoted_sets for u in deletion_plan):
        terminal = "FAILED"
    elif refusals:
        terminal = "COMPLETED_WITH_REFUSALS"
    else:
        terminal = "COMPLETED"
    selected = [u["id"] for u in pruned_units]
    # Reconcile the ceiling receipt with Stage-3 outcomes (XIII §5): a
    # ceiling victim refused at deep-verification admission was NOT pruned
    # by the ceiling, and the final verified-kept count counts only sets
    # still on disk after this pass.
    _planned_ceiling = list(ceiling_report.get("ceiling_pruned") or [])
    _actually_retired = set(retired_units)
    ceiling_report["ceiling_planned"] = _planned_ceiling
    ceiling_report["ceiling_pruned"] = [
        uid for uid in _planned_ceiling if uid in _actually_retired]
    ceiling_report["ceiling_refused"] = [
        uid for uid in _planned_ceiling if uid not in _actually_retired]
    ceiling_report["verified_kept_final"] = sum(
        1 for u in units
        if u["kind"] == "set"
        and (u["set"].get("state") or "") == VERIFIED
        and (u["id"] in _actually_retired) is False)
    ceiling_report["shared_promoted"] = sorted(
        set(ceiling_report["extras"].get("shared_promoted") or [])
        | {uid for uid in promoted_sets if uid in _planned_ceiling})
    return {"kept": sorted(referenced_gens), "pruned": removed,
            "refusals": refusals, "retired_units": retired_units,
            "retention_ceiling": ceiling_report,
            "chronology": {
                "conflicted_seqs": list(_chron["conflicted_seqs"]),
                "conflicted_seq_owners": list(_chron["conflicted_owners"]),
                "ambiguous_units": sorted(
                    u["id"] for u in units if u.get("ambiguous"))},
            "maintenance_state": terminal,
            "selected_units": selected,
            "deletion_plan_units": [u["id"] for u in deletion_plan],
            "evidence_stats": dict(evidence_stats)}


def _prune_attachment_inventories(root: str, cfg: BackupConfig,
                                  now: float,
                                  keep: list[str] | None = None) -> list[str]:
    """Refuse (XIII/T-1608): inventories retire ONLY whole with their set.

    This legacy age-based deleter removed inventory files by age alone,
    leaving their owning generation/set manifests pointing at vanished
    inventories -- one half of the orphan shape found in the live root
    (bodies gone, metadata surviving). An inventory is a component of
    its owning set, never an independent retention unit: :func:`prune`
    retires it inside the whole-set transaction, and this function now
    refuses every deletion so no caller can reintroduce the split.
    """
    return []


def total_size(root: str) -> int:
    return sum(g["size"] for g in list_generations(root))


def free_space(path: str) -> int | None:
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def latest_good(root: str, verify_each: bool = False) -> dict | None:
    """Newest generation that carries a VALID manifest, optionally re-verified.

    CONTRACT (XIV §9): with ``verify_each=False`` (the default) this is
    the newest STRUCTURALLY OWNED generation -- producer identity
    proven, content NOT currently verified. Safe for status display
    and protective marking (never deletes anything); it must never be
    quoted as a currently verified recovery point. Destructive
    admission and restore claims use ``verify_each=True`` or the prune
    anchors, which deep-verify independently.
    ``verify_each=True`` demands the recorded content hash AND SQLite
    integrity: a manifest-bearing file whose bytes changed is not good.
    """
    for gen in list_generations(root):
        if not gen["owned"]:
            continue
        if verify_each:
            ok, _detail = verify(gen["path"])
            if not ok:
                continue
            if gen.get("manifest_sha256") and \
                    sha256_file(gen["path"]) != gen["manifest_sha256"]:
                continue
        return gen
    return None


def latest_good_by_profile(root: str) -> dict[str, dict]:
    """Newest STRUCTURALLY OWNED generation per profile (XIV §9 contract:
    same caveat as latest_good -- ownership proven, content not currently
    verified; status/protection use only, never destructive admission)."""
    out: dict[str, dict] = {}
    for gen in list_generations(root):
        if not gen["owned"]:
            continue
        key = _scope_key(gen)
        current = out.get(key)
        if current is None or _generation_order_key(gen) > _generation_order_key(current):
            out[key] = gen
    return out


# --- restore transaction --------------------------------------------------


class RestoreBusy(RuntimeError):
    """Another restore already owns the live database."""

    def __init__(self, message: str, owner: str = ""):
        super().__init__(message)
        self.owner = owner


def _lock_owner_stamp(path: str) -> str:
    """Best-effort owner stamp of a contended lock file (diagnostics only).

    The holder writes the stamp into the sibling ``.owner`` file before
    taking the byte lock: on Windows the locked file itself refuses
    reads (PermissionError), so the uncontended sibling is the only
    channel a contender can use to name the holder. Reading it never
    weakens exclusion — it only names who holds the package.
    """
    owner_path = path[:-len(".lock")] + ".owner" if path.endswith(".lock") \
        else path + ".owner"
    for candidate in (owner_path, path):
        try:
            with open(candidate, encoding="utf-8",
                      errors="replace") as f:
                stamp = f.readline().strip()[:200]
            if stamp:
                return stamp
        except OSError:
            continue
    return ""


def _write_lock_owner(path: str) -> None:
    owner_path = path[:-len(".lock")] + ".owner" if path.endswith(".lock") \
        else path + ".owner"
    try:
        with open(owner_path, "w", encoding="utf-8") as f:
            f.write(f"pid={os.getpid()} {_utc_stamp()}\n")
    except OSError:
        pass


@contextmanager
def maintenance(db_path: str, stale_after: float = 6 * 3600.0):
    """One cross-process maintenance owner for a live database.

    Ownership is an OS byte-range lock, not a marker file's existence: a
    crash releases the lock with the process, and two contenders cannot both
    "clean up a stale marker" and then both enter. ``stale_after`` is accepted
    for callers that document a policy; the lock itself needs no timeout.
    """
    del stale_after
    lock_path = db_path + ".maintenance"
    _admit(lock_path, "maintenance marker")
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR)
    try:
        _os_lock(fd)
    except OSError:
        os.close(fd)
        raise RestoreBusy(
            f"the live database already has a maintenance owner: {lock_path}")
    try:
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            os.truncate(fd, 0)
            os.write(fd, f"pid={os.getpid()} started={_utc_stamp()}\n".encode())
            os.fsync(fd)
        except OSError:
            pass
        yield lock_path
    finally:
        _os_unlock(fd)
        os.close(fd)


def restore_generation(gen_path: str, live_db: str,
                       cfg: BackupConfig | None = None,
                       quiesce=None, keep_checkpoint: bool = True) -> dict:
    """One authoritative full-store restore transaction.

    Sequence: candidate identity -> protected checkpoint -> maintenance
    ownership -> writer quiesce -> canonical atomic restore -> verification.
    The caller supplies ``quiesce`` to close its live writer (the GUI's state
    connection and background publishers) inside the maintenance window.
    """
    cfg = cfg or BackupConfig()
    manifest = admit_generation(gen_path)
    _admit(live_db, "live database")
    if os.path.abspath(gen_path) == os.path.abspath(live_db):
        raise BackupRefused("same_file",
                            "the candidate IS the live database")

    checkpoint_info = publish(live_db, cfg, protected=True,
                              reason="pre-restore")
    with maintenance(live_db):
        # Re-admit INSIDE the maintenance window: a same-size, valid-SQLite
        # replacement of the candidate between the first admission and the lock
        # must not be restorable.
        manifest = admit_generation(gen_path)
        if quiesce is not None:
            quiesce()
        from fastprompter.core.state import restore_database

        restore_database(gen_path, live_db)
        ok, detail = verify(live_db)
        if not ok:
            raise RuntimeError(f"restored database does not verify: {detail}")
        restored = {"target": live_db, "generation": manifest.get("generation"),
                    "sha256": manifest.get("sha256"), "verify": detail,
                    "silo_count": count_notes(live_db),
                    "checkpoint": checkpoint_info.get("path"),
                    "checkpoint_id": checkpoint_info.get("id"),
                    "keep_checkpoint": bool(keep_checkpoint),
                    "scope": "database-only"}
    return restored


def package_status(root: str, deep: bool = False, cancel=None) -> dict:
    """Truthful health of one destination, for the Backup Center.

    ``deep=False`` is the lightweight refresh: it trusts only a recorded deep
    verdict that no component has outlived. It never claims deep verification
    happened. ``deep=True`` runs the canonical verifier and may be expensive;
    callers on the GUI thread must move it to a worker.
    """
    gens = list_generations(root)
    owned = [g for g in gens if g["owned"]]
    sets = list_sets(root)
    unreadable_sets = max(0, len(_set_paths(root)) - len(sets))
    problems = _package_health(root)
    verdicts: list[dict] = []
    current_problems: list[str] = []
    state = STRUCTURAL_OK
    if deep:
        if unreadable_sets:
            current_problems.append(
                f"{unreadable_sets} unreadable set manifest(s) in the package")
            if state != CORRUPT:
                state = CORRUPT
        for entry in sets:
            if cancel is not None and cancel():
                raise VerificationCancelled("deep verification cancelled")
            verdict = verify_set(root, entry["id"], deep=True, cancel=cancel)
            verdicts.append({"set_id": entry["id"], "state": verdict["state"],
                             "problems": verdict["problems"]})
            problems.extend(verdict["problems"])
            if verdict["state"] != VERIFIED:
                current_problems.extend(verdict["problems"] or [
                    f"set {entry['id']} is {verdict['state']}"])
            if verdict["state"] == CORRUPT:
                state = CORRUPT
            elif verdict["state"] == PARTIAL and state != CORRUPT:
                state = PARTIAL
            elif verdict["state"] == VERIFIED and state == STRUCTURAL_OK:
                state = VERIFIED
        if not sets:
            state = CORRUPT
            current_problems.append("no readable set manifest in the package")
    latest_verified = ""
    last_verified_set = None
    for entry in sets:
        stamp = entry["manifest"].get("verified_at_utc") or ""
        if entry["manifest"].get("deep_verified") and stamp > latest_verified:
            latest_verified = stamp
            last_verified_set = entry["id"]
        if last_verified_set is None:
            verified_at = _parse_utc(entry["manifest"].get("verified_at_utc"))
            if entry["manifest"].get("deep_verified") and verified_at is not None                     and not _components_changed_after(root, entry["manifest"],
                                                      verified_at):
                last_verified_set = entry["id"]
    protected_checkpoints = sum(
        1 for entry in sets
        if entry["manifest"].get("protected")
        and isinstance(entry["manifest"].get("checkpoint"), dict))
    protected_checkpoints += sum(
        1 for gen in gens
        if gen["protected"] and gen.get("reason") in CHECKPOINT_REASONS)
    newest_coverage = None
    if sets:
        manifest = sets[0]["manifest"]
        coverage = manifest.get("coverage")
        if isinstance(coverage, dict):
            newest_coverage = {
                "set_id": sets[0]["id"],
                "complete": bool(coverage.get("complete")),
                "scope": manifest.get("scope"),
                "mandatory_missing": list(
                    coverage.get("mandatory_missing") or []),
                "derived_from": coverage.get("derived_from"),
            }
    return {
        "root": root,
        "generation_count": len(gens),
        "owned_count": len(owned),
        "latest_good": (latest_good(root) or {}).get("id"),
        "latest_by_profile": {k: v["id"] for k, v
                              in latest_good_by_profile(root).items()},
        "set_count": len(sets),
        "latest_set": sets[0]["id"] if sets else None,
        "protected": [g["id"] for g in gens if g["protected"]],
        "problems": problems,
        # Only a run that actually hashed the payload may call a destination
        # healthy. The structural answer and the historical record are
        # reported separately, so a green light always names its basis.
        "healthy": bool(deep and owned and sets and not current_problems),
        "structurally_healthy": bool(owned and sets and not problems),
        "deep": bool(deep),
        "verification_basis": "current" if deep else "structural",
        "deep_verified": bool(sets) and all(
            bool(e["manifest"].get("deep_verified"))
            and (lambda ts: ts is not None and not _components_changed_after(
                root, e["manifest"], ts))(
                    _parse_utc(e["manifest"].get("verified_at_utc")))
            for e in sets),
        "state": state if deep else (
            STRUCTURAL_OK if not problems else
            STALE if any("STALE" in p for p in problems) else
            PARTIAL if any(("coverage" in p or " is PARTIAL" in p)
                           for p in problems) else CORRUPT),
        "verdicts": verdicts,
        "last_deep_verification": latest_verified,
        "last_verified_set": last_verified_set,
        "protected_checkpoints": protected_checkpoints,
        "recovery_coverage": newest_coverage,
        "disk_usage": total_size(root),
        "free_space": free_space(root),
        "maintenance": _maintenance_diagnostics(root, gens, sets,
                                                unreadable_sets),
    }


def _maintenance_diagnostics(root: str, gens: list[dict],
                             sets: list[dict],
                             unreadable_sets: int) -> dict:
    """Bounded growth diagnostics for the Backup Center (XI §3).

    Names WHY a root grew without guessing: sets by recorded state
    (VERIFIED vs PARTIAL — partial sets are honest captures, never
    silently treated as verified), manifests whose generations no
    longer exist on disk (orphan candidates — reported, never
    deleted here), generation bodies present, inventory count, and
    the last retention outcome from the status file.
    """
    from fastprompter.utils.backup_config import load_status

    live_gens = {g["id"] for g in gens}
    by_state: dict[str, int] = {}
    orphan_candidates = 0
    for entry in sets:
        state = str(entry.get("state") or "PUBLISHED").upper()
        by_state[state] = by_state.get(state, 0) + 1
        if entry["generations"] and not (
                set(entry["generations"]) & live_gens):
            orphan_candidates += 1
    status = {}
    try:
        status = load_status()
    except Exception:  # noqa: BLE001 - diagnostics must never raise
        status = {}
    return {
        "set_count": len(sets),
        "sets_by_state": by_state,
        "unreadable_manifests": unreadable_sets,
        "orphan_candidates": orphan_candidates,
        "generation_bodies": len(gens),
        "owned_bodies": sum(1 for g in gens if g.get("owned")),
        "protected_bodies": sum(1 for g in gens if g.get("protected")),
        "inventories": len(_list_inventories(root)),
        "last_retention_utc": status.get("last_retention_utc"),
        "last_retention_refusals": status.get("last_retention_refusals"),
        "last_set_id": status.get("last_set_id"),
        "lock_owner": _lock_owner_stamp(
            os.path.join(root, ".fp-package.lock")),
    }


# --- scheduled publication -------------------------------------------------

_SCHEDULE_LOCK = threading.Lock()
_SCHEDULED_INFLIGHT = False

#: XV §7: beyond this distance past `now`, a ``next_retry_utc`` stamp
#: cannot be a legitimate backoff (the cap is 3600 s by construction);
#: ``is_due`` ignores it instead of suppressing retries indefinitely.
_RETRY_HORIZON_SECONDS = 7 * 86400.0

#: XVI §5: the same horizon discipline applies to EVERY persisted
#: scheduling timestamp, not only ``next_retry_utc``. A corrupt future
#: ``last_success_utc`` (year 2286) made ``now - last_success`` hugely
#: negative, suppressing recovery until the corrupt clock caught up.
#: Stamps more than a generous horizon beyond ``now`` are damage and
#: are treated as absent for scheduling; stamps inside the horizon
#: (ordinary clock corrections, e.g. a few minutes of skew) still gate
#: normally. Scheduling validity never erases the recovery point
#: itself -- ``last_success_utc`` is only READ here, never rewritten.
_TIMESTAMP_HORIZON_SECONDS = 7 * 86400.0


def _valid_schedule_stamp(value, now: float) -> float:
    """A persisted scheduling timestamp, or 0.0 when it is corrupt.

    Corrupt = non-numeric, negative, non-finite, or absurdly in the
    future (beyond the horizon). Ordinary clock corrections inside
    the horizon are returned unchanged.
    """
    try:
        stamp = float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0
    if stamp != stamp or stamp in (float("inf"), float("-inf")) or stamp < 0:
        return 0.0
    if stamp > now + _TIMESTAMP_HORIZON_SECONDS:
        return 0.0
    return stamp

#: Test harnesses set this to drive the scheduler explicitly instead of having
#: background threads publish while hundreds of unrelated tests run. It is NOT
#: a production switch: nothing in the application sets it.
ENV_DISABLE_AUTO = "FASTPROMPTER_DISABLE_SCHEDULED_BACKUP"


def auto_disabled() -> bool:
    value = os.environ.get(ENV_DISABLE_AUTO)
    return value is not None and value.strip().lower() not in ("", "0", "false",
                                                               "no", "off")


def is_due(cfg: BackupConfig, now: float | None = None) -> bool:
    """True when an automatic generation is owed under the operator's policy.

    Two gates (XIV §6): the ordinary success interval, AND the retry
    backoff left by consecutive failures. ``last_success_utc`` alone
    made every autosave re-attempt a persistently failing capture the
    moment the previous worker exited -- unbounded PARTIAL accumulation
    under continuous editing. Failures never advance last_success (that
    would fake a recovery point); they arm ``next_retry_utc`` instead.
    """
    if not cfg.enabled:
        return False
    now = time.time() if now is None else now
    # XVI §5: validate ALL persisted scheduling stamps. A corrupt
    # next_retry beyond the horizon is already ignored below; a corrupt
    # future last_success must likewise not suppress recovery forever.
    next_retry = _valid_schedule_stamp(getattr(cfg, "next_retry_utc", 0.0), now)
    last_success = _valid_schedule_stamp(cfg.last_success_utc, now)
    # XV §7 clock discipline: a next_retry absurdly far in the future
    # (corrupt status, or a clock that jumped forward and came back)
    # must not suppress retries until the year 2286. Backoff is capped
    # at 3600 s by construction (note_failure), so any stamp more than
    # a generous horizon beyond `now` is not a backoff -- it is damage.
    # The ordinary success interval still gates, so this cannot turn
    # into a retry storm: it only restores the normal cadence.
    if now < next_retry <= now + _RETRY_HORIZON_SECONDS:
        return False
    interval = max(60, int(cfg.interval_seconds))
    return (now - last_success) >= interval


def publish_scheduled(db_path: str, cfg: BackupConfig | None = None,
                      now: float | None = None) -> dict | None:
    """Publish one automatic generation set if one is due. Synchronous.

    Returns the publish result, or None when nothing was owed. Never raises:
    a backup failure must not fail the save that triggered it, but it is
    recorded so the Center can show it. Only a VERIFIED set advances the
    throttle and authorizes pruning.
    """
    cfg = cfg or load_config()
    if not is_due(cfg, now=now):
        return None
    from fastprompter.utils import backup_config
    backup_config.note_attempt(status=CAPTURING)
    try:
        info = publish_set(db_path, cfg, protected=False, reason="scheduled")
        if info["state"] != VERIFIED:
            # A failure must stay visible and must NOT advance the throttle:
            # stamping last_success for a set that produced nothing would
            # suppress the retry for a whole interval and report a backup that
            # does not exist.
            error = "; ".join(
                f"profile {f['profile_id']}: {f['error']}"
                for f in info["failures"]) or \
                "the backup set did not verify (" + info["state"] + ")"
            backup_config.note_failure(status=info["state"], error=error,
                                       interval_seconds=cfg.interval_seconds)
            # XVI STREAM A (T-1613): a persistently failing capture must
            # still be storage-bounded through the REAL scheduled path.
            # Gated on the operator policy keep_incomplete_max (>0);
            # default 0 keeps this entirely off (T-1600 boundary: no
            # silent destructive historical retirement). Maintenance
            # failure here never masks the publication failure above.
            incomplete_maintenance = ""
            try:
                fresh_now = load_config()
                if int(getattr(fresh_now, "keep_incomplete_max", 0) or 0) > 0:
                    outcome = prune_incomplete_sets(root_for(fresh_now),
                                                    fresh_now)
                    if outcome.get("maintenance_state") not in (
                            "COMPLETED", "DRY_RUN"):
                        incomplete_maintenance = (
                            "incomplete-set maintenance "
                            f"{outcome.get('maintenance_state')}")
            except Exception as exc:                        # noqa: BLE001
                incomplete_maintenance = f"{type(exc).__name__}: {exc}"
            result = {"error": error, "state": info["state"],
                      "failures": info["failures"]}
            if incomplete_maintenance:
                result["incomplete_maintenance_error"] = \
                    incomplete_maintenance
            return result
        if not info.get("manifest_data", {}).get("deep_verified"):
            # verify_after_write=False can publish without a set-level deep
            # run. A success stamp and the retention authorization must not
            # advance on publication alone.
            verdict = verify_set(root_for(cfg), info["set_id"], deep=True)
            if verdict["state"] != VERIFIED:
                error = ("the published set has no current deep verification "
                         f"({verdict['state']})")
                backup_config.note_failure(status=PARTIAL, error=error,
                                           interval_seconds=cfg.interval_seconds)
                return {"error": error, "state": PARTIAL,
                        "failures": info.get("failures") or []}
            info["manifest_data"]["deep_verified"] = True
        # Retention runs with the CURRENT operator policy: a worker that
        # captured a tighter policy before the operator loosened it must not
        # delete history under the obsolete destructive snapshot.
        fresh = load_config()
        maintenance_error = ""
        try:
            retention = prune(root_for(cfg), fresh)
            backup_config.update_status(
                last_retention_refusals=len(retention.get("refusals") or ()),
                last_retention_utc=time.time())
        except Exception as exc:                            # noqa: BLE001
            # XV §7: publication success and maintenance failure are
            # SEPARATE facts. A VERIFIED recovery point now exists;
            # a retention pass that explodes must not be misreported
            # as "no backup was created" (the old shape funnelled
            # this into the FAILED branch below). The set is real,
            # note_success stands, and the maintenance error rides
            # along on the result for the Center to show.
            maintenance_error = f"{type(exc).__name__}: {exc}"
        # XVI STREAM A (T-1613): bound incomplete storage on the
        # VERIFIED path too, under the same opt-in policy gate. A
        # failure here rides along as maintenance_error and must not
        # unpublish the verified recovery point.
        try:
            if int(getattr(fresh, "keep_incomplete_max", 0) or 0) > 0:
                outcome = prune_incomplete_sets(root_for(fresh), fresh)
                if outcome.get("maintenance_state") not in (
                        "COMPLETED", "DRY_RUN") and not maintenance_error:
                    maintenance_error = (
                        "incomplete-set maintenance "
                        f"{outcome.get('maintenance_state')}")
        except Exception as exc:                            # noqa: BLE001
            if not maintenance_error:
                maintenance_error = (
                    f"incomplete-set maintenance: {type(exc).__name__}: {exc}")
        try:
            backup_config.note_success(set_id=info["set_id"])
        except Exception as exc:                            # noqa: BLE001
            if not maintenance_error:
                maintenance_error = f"status write failed: {exc}"
        if maintenance_error:
            info["maintenance_error"] = maintenance_error
            try:
                backup_config.update_status(
                    last_error=maintenance_error,
                    last_status=info["state"])
            except Exception:                               # noqa: BLE001
                pass
        return info
    except Exception as e:                                # noqa: BLE001
        from fastprompter.utils import backup_config
        backup_config.note_failure(status=FAILED, error=str(e),
                                   interval_seconds=cfg.interval_seconds)
        return {"error": str(e), "state": FAILED}


def maybe_publish_scheduled(db_path: str) -> None:
    """Schedule an automatic generation without blocking the caller.

    Called from the commit path, so it must return immediately and must never
    touch the live database on the calling (GUI) thread: a 70 MB backup takes
    about a second and the window must stay responsive.
    """
    global _SCHEDULED_INFLIGHT
    if auto_disabled():
        return
    cfg = load_config()
    if not is_due(cfg):
        return
    with _SCHEDULE_LOCK:
        if _SCHEDULED_INFLIGHT:
            return
        _SCHEDULED_INFLIGHT = True

    def worker():
        global _SCHEDULED_INFLIGHT
        try:
            # XV §7: re-read policy at execution time. The snapshot
            # captured before thread startup may predate an operator
            # change (disabled backups, looser interval); the worker
            # must honour the CURRENT policy, and publish_scheduled
            # re-checks is_due against it.
            publish_scheduled(db_path, load_config())
        finally:
            with _SCHEDULE_LOCK:
                _SCHEDULED_INFLIGHT = False

    threading.Thread(target=worker, name="fp-db-backup", daemon=True).start()


def load_config() -> BackupConfig:
    from fastprompter.utils.backup_config import load
    return load()


def _save_config(cfg: BackupConfig) -> None:
    """Persist POLICY only. Runtime outcome belongs in backup_status.json."""
    from fastprompter.utils.backup_config import save
    try:
        save(cfg)
    except OSError:
        pass


# Operations that must not run without a recovery point behind them.
CHECKPOINT_REASONS = frozenset({
    "migration", "upgrade", "restore", "import",
    "mass-delete", "mass-replace", "profile-remove",
})

#: Coverage a checkpoint must PROVE before it may authorize an operation.
#: A migration rewrites the database and its policy; a mass deletion can also
#: destroy the files the notes point at, so a database-only checkpoint cannot
#: authorize it. Callers with a genuinely database-only operation pass an
#: explicit ``scope`` instead of inheriting a weaker default.
CHECKPOINT_COVERAGE = {
    "migration": frozenset({"profile_databases", "backup_configuration"}),
    "upgrade": frozenset({"profile_databases", "backup_configuration"}),
    "restore": frozenset({"profile_databases"}),
    "import": frozenset({"profile_databases", "backup_configuration",
                         "profile_registry"}),
    "mass-delete": frozenset({"profile_databases", "backup_configuration",
                              "profile_registry", "attachments",
                              "local_files"}),
    "mass-replace": frozenset({"profile_databases", "backup_configuration",
                               "profile_registry", "attachments",
                               "local_files"}),
    "profile-remove": frozenset({"profile_databases", "backup_configuration",
                                 "profile_registry", "attachments",
                                 "local_files"}),
}


class CheckpointCoverage(RuntimeError):
    """A checkpoint exists but does not cover the operation it must protect."""

    def __init__(self, reason: str, missing: list[str], message: str):
        super().__init__(message)
        self.reason = reason
        self.missing = list(missing)


def checkpoint(db_path: str, reason: str,
               cfg: BackupConfig | None = None,
               scope=None) -> dict:
    """Publish a protected pre-operation checkpoint, or raise.

    High-risk operations call this and refuse to proceed when it fails: a
    migration, an import or a mass deletion that destroys data with no
    recoverable generation behind it is exactly the shape of the incident this
    module exists to prevent.

    The safety floor comes from the typed operation policy and an explicit
    ``scope`` may only STRENGTHEN it. The published package must then be
    re-verified from its actual bytes now, whatever ``verify_after_write``
    says: a recorded status is not a current destructive authorization. The
    returned generation is protected, and the set manifest records the exact
    operation, source database, profile set and storage root it was taken for.
    """
    if reason not in CHECKPOINT_REASONS:
        raise ValueError(
            f"unknown checkpoint reason {reason!r}; expected one of "
            f"{sorted(CHECKPOINT_REASONS)}")
    cfg = cfg or load_config()
    floor = set(CHECKPOINT_COVERAGE[reason])
    explicit = set(scope) if scope is not None else set()
    canonical = {key for key, _mandatory, _description in COVERAGE_ITEMS}
    unknown = sorted((floor | explicit) - canonical)
    if unknown:
        raise ValueError(
            f"unknown checkpoint coverage item(s): {', '.join(unknown)}")
    required = floor | explicit
    complete_required = bool(required & {"attachments", "local_files"})

    root = root_for(cfg)
    data_dir = os.path.dirname(os.path.abspath(db_path))
    profiles = discover_profile_databases(data_dir) or [(1, db_path)]
    profile_ids = [pid for pid, _path in profiles]
    binding = {
        "schema": 1,
        "operation": reason,
        "source_db": os.path.abspath(db_path),
        "profile_ids": profile_ids,
        "expected_profile_count": len(profiles),
        "storage_root": os.path.abspath(root),
        "sandboxed": bool(_ctx().sandboxed),
        "required_items": sorted(required),
        "explicit_items": sorted(explicit),
        "created_utc": _utc_stamp(),
    }
    info = publish_set(db_path, cfg, protected=True, reason=reason,
                       checkpoint_binding=binding)
    if info["failures"] or info["state"] == FAILED:
        ids = ", ".join(f"profile {f['profile_id']}"
                        for f in info["failures"]) or "every profile"
        raise RuntimeError(
            f"checkpoint for {reason} could not be published for: {ids}")

    verdict = verify_set(root, info["set_id"], deep=True)
    consistency = (info.get("manifest_data") or {}).get(
        "capture_consistency") or {}
    if consistency.get("consistent") is not True:
        # A checkpoint is the pre-operation floor. A snapshot captured across
        # a changing source cannot authorize destruction even when its
        # database-only subset is individually readable.
        raise RuntimeError(
            f"checkpoint for {reason} was captured across a changing source "
            f"({consistency.get('window')!r}); the destructive operation must "
            f"not proceed")
    derived = verdict.get("coverage") or info.get("coverage") or {}
    included = {item["item"] for item in derived.get("items") or []
                if item.get("included")}
    missing = sorted(required - included)
    if missing:
        raise CheckpointCoverage(
            reason, missing,
            f"checkpoint for {reason} does not cover: {', '.join(missing)}; "
            "the destructive operation must not proceed")
    if complete_required:
        if verdict["state"] != VERIFIED:
            raise RuntimeError(
                f"checkpoint for {reason} did not verify from its actual "
                f"bytes ({verdict['state']}); the destructive operation must "
                f"not proceed: " + "; ".join(verdict["problems"][:3]))
    elif not verdict.get("database_ready"):
        raise RuntimeError(
            f"checkpoint for {reason} does not admit a database-only "
            f"recovery; the destructive operation must not proceed: "
            + "; ".join(verdict["problems"][:3]))
    info["checkpoint"] = binding
    info["scope"] = verdict.get("scope") or info["manifest_data"].get("scope")
    return info
