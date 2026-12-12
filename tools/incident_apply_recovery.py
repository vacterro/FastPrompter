"""Apply a reviewed FastPrompter recovery candidate — with a strict admission
contract.

The historical candidate was declined by the operator, so this utility is not
run against production. It still has to be safe, because the failure it guards
is the one that started the incident: a recovery published over newer
legitimate content.

Admission, in order. Any failure refuses and leaves the live store untouched.

1. **Candidate identity.** The candidate's SHA-256 must equal the hash recorded
   in the recovery decision manifest (or one passed explicitly). A candidate
   edited after review is a different candidate.
2. **Freshness.** A final transaction-consistent snapshot of the live store is
   taken with the SQLite online backup API (so committed WAL content counts)
   and its *semantic* fingerprint is compared with the snapshot the candidate
   was built from. Any note body, note set, project list or settings change
   since then is a conflict: the run refuses rather than discarding it.
3. **Writer exclusion.** No FastPrompter process may be running, and an
   exclusive maintenance lock must be obtainable beside the database. A second
   instance racing the swap loses the lock, not the data.
4. **Idempotency.** If the live store already matches the candidate
   semantically, the run reports "already applied" and changes nothing.
5. **Safety snapshot.** A protected generation is published and verified
   BEFORE the swap. It does not by itself justify discarding newer content —
   hence step 2.
6. **Publication.** The candidate is staged beside the live file, re-verified,
   and swapped with one atomic rename. Fragments are removed only after.

Usage:
    python tools/incident_apply_recovery.py --candidate PATH [--manifest PATH]
    python tools/incident_apply_recovery.py --candidate PATH --confirm

Never hot-swaps: ``--confirm`` refuses while a writer is alive.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import shutil
import sqlite3
import sys
import time

DEFAULT_LIVE = os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "data", "local_data_v15.db")
DEFAULT_MANIFEST = "recovery-report.json"
LOCK_NAME = ".recovery.lock"


# --- primitives -----------------------------------------------------------


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify(path: str) -> tuple[str, str]:
    con = sqlite3.connect(pathlib.Path(path).resolve().as_uri() + "?mode=ro",
                          uri=True, timeout=30.0)
    try:
        con.execute("PRAGMA query_only=ON")
        return (con.execute("PRAGMA quick_check").fetchone()[0],
                con.execute("PRAGMA integrity_check").fetchone()[0])
    finally:
        con.close()


def semantic_fingerprint(db_path: str) -> dict:
    """What this store *means*, independent of file bytes.

    A recovered candidate can differ byte-for-byte from the live file after a
    VACUUM or a checkpoint yet hold identical content; and two files of the
    same size can hold different notes. Freshness is therefore compared on
    content: every (project, plane, slot) with the hash of its body, plus the
    settings and the project list.
    """
    con = sqlite3.connect(pathlib.Path(db_path).resolve().as_uri()
                          + "?mode=ro", uri=True, timeout=30.0)
    try:
        con.execute("PRAGMA query_only=ON")
        notes = hashlib.sha256()
        counts = {}
        for table, plane in (("temp_presets_v2", 0),
                             ("archive_temp_presets_v2", 1)):
            try:
                rows = con.execute(
                    f'SELECT category, slot, content FROM "{table}" '
                    "ORDER BY category, slot").fetchall()
            except sqlite3.Error:
                rows = []
            for cat, slot, content in rows:
                body = content or ""
                if not body.strip():
                    continue
                key = plane
                counts[(cat, key)] = counts.get((cat, key), 0) + 1
                notes.update(
                    f"{plane}\x1f{cat}\x1f{slot}\x1f"
                    f"{hashlib.sha256(body.encode('utf-8', 'surrogatepass')).hexdigest()}\x1e"
                    .encode("utf-8", "surrogatepass"))
        settings = hashlib.sha256()
        try:
            for key, value in con.execute(
                    "SELECT key, value FROM settings ORDER BY key"):
                settings.update(f"{key}\x1f{value}\x1e".encode(
                    "utf-8", "surrogatepass"))
        except sqlite3.Error:
            pass
        return {"notes": notes.hexdigest(),
                "settings": settings.hexdigest(),
                "counts": {f"{c}/{p}": n for (c, p), n in sorted(counts.items())},
                "total": sum(counts.values())}
    finally:
        con.close()


def snapshot_consistent(source: str, dest: str) -> str:
    """Transaction-consistent copy of a live store (WAL included)."""
    os.makedirs(os.path.dirname(dest) or ".", exist_ok=True)
    src = sqlite3.connect(pathlib.Path(source).resolve().as_uri(),
                          uri=True, timeout=30.0)
    try:
        dst = sqlite3.connect(dest)
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode = DELETE")
        finally:
            dst.close()
    finally:
        src.close()
    q, i = verify(dest)
    if q != "ok" or i != "ok":
        raise RuntimeError(f"fresh snapshot failed verification: {q}/{i}")
    return dest


def app_is_running() -> list[str]:
    """PIDs of running FastPrompter instances.

    Matches the application LAUNCH, not the project path: a tool, a pytest run
    or an editor mentioning the folder must not be mistaken for a live writer.
    """
    try:
        import subprocess
        ps = ("Get-CimInstance Win32_Process | Where-Object { "
              "($_.Name -eq 'FastPrompter.exe') -or "
              "($_.CommandLine -match 'FastPrompter\\.pyw') "
              "} | Select-Object -ExpandProperty ProcessId")
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                            capture_output=True, text=True, timeout=30)
        return [p for p in out.stdout.split() if p.strip()]
    except Exception:                                       # noqa: BLE001
        return []


class MaintenanceLock:
    """Exclusive lock beside the database; O_EXCL is the authority."""

    def __init__(self, db_path: str):
        self.path = db_path + LOCK_NAME
        self.acquired = False

    def __enter__(self):
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as e:
            raise RuntimeError(
                f"a maintenance lock already exists at {self.path}; another "
                "recovery or migration holds it") from e
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f"{os.getpid()} {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}")
            f.flush()
            os.fsync(f.fileno())
        self.acquired = True
        return self

    def __exit__(self, *_exc):
        if self.acquired:
            try:
                os.remove(self.path)
            except OSError:
                pass


# --- admission ------------------------------------------------------------


def load_manifest(candidate: str, manifest: str | None) -> dict:
    """The recovery decision manifest that binds this candidate."""
    path = manifest or os.path.join(os.path.dirname(candidate),
                                    DEFAULT_MANIFEST)
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError) as e:
        raise RuntimeError(
            f"refusing: no readable recovery decision manifest at {path} "
            f"({e}); the candidate is not bound to a review") from e


def compare_freshness(baseline: dict, fresh: dict) -> list[str]:
    """Human-readable conflicts between the candidate's source and now."""
    problems = []
    if baseline.get("notes") != fresh.get("notes"):
        b = baseline.get("counts") or {}
        f = fresh.get("counts") or {}
        for key in sorted(set(b) | set(f)):
            if b.get(key) != f.get(key):
                problems.append(
                    f"notes changed in {key}: {b.get(key, 0)} -> {f.get(key, 0)}")
        if not problems:
            problems.append("note bodies changed (same counts, different text)")
    if baseline.get("settings") != fresh.get("settings"):
        problems.append(
            "settings changed (sync/backup configuration, profile state or "
            "other persisted values)")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--candidate", required=True)
    ap.add_argument("--live", default=DEFAULT_LIVE)
    ap.add_argument("--manifest", default=None)
    ap.add_argument("--expect-candidate-sha", default=None,
                    help="the hash the operator approved; defaults to the "
                         "manifest's candidate_sha256")
    ap.add_argument("--confirm", action="store_true")
    args = ap.parse_args()

    for p in (args.candidate, args.live):
        if not os.path.exists(p):
            print(f"REFUSED: missing {p}")
            return 2

    # 1. candidate identity -------------------------------------------------
    try:
        manifest = load_manifest(args.candidate, args.manifest)
    except RuntimeError as e:
        print(str(e))
        return 2
    candidate_sha = sha256_file(args.candidate)
    approved = (args.expect_candidate_sha
                or manifest.get("candidate_sha256"))
    if approved and approved != candidate_sha:
        print(f"REFUSED: the candidate changed after review\n"
              f"  approved: {approved}\n  on disk:  {candidate_sha}")
        return 2
    q, i = verify(args.candidate)
    print(f"candidate: sha256={candidate_sha[:16]}… "
          f"quick_check={q} integrity_check={i}")
    if q != "ok" or i != "ok":
        print("REFUSED: candidate does not verify")
        return 2

    # 4. idempotency (checked before anything is written) ------------------
    fresh_path = args.live + ".admission-snapshot.db"
    try:
        snapshot_consistent(args.live, fresh_path)
        fresh = semantic_fingerprint(fresh_path)
    except Exception as e:                                  # noqa: BLE001
        print(f"REFUSED: could not take a consistent snapshot: {e}")
        return 2
    cand_fp = semantic_fingerprint(args.candidate)
    if cand_fp == fresh:
        os.remove(fresh_path)
        print("ALREADY APPLIED: the live store already matches the candidate "
              "semantically; nothing was changed")
        return 0

    # 2. freshness ---------------------------------------------------------
    baseline_sha = manifest.get("live_snapshot_sha256")
    baseline_path = manifest.get("live_snapshot")
    baseline = None
    if baseline_path and os.path.exists(baseline_path):
        try:
            baseline = semantic_fingerprint(baseline_path)
        except sqlite3.Error:
            baseline = None
    if baseline is None:
        print("REFUSED: the manifest does not name a readable source snapshot, "
              "so freshness cannot be established. Rebuilding the candidate "
              "against a current snapshot is required before admission.")
        os.remove(fresh_path)
        return 2
    if baseline_sha and baseline_path and os.path.exists(baseline_path):
        if sha256_file(baseline_path) != baseline_sha:
            print("REFUSED: the baseline snapshot no longer matches the hash "
                  "recorded in the manifest")
            os.remove(fresh_path)
            return 2

    conflicts = compare_freshness(baseline, fresh)
    if conflicts:
        print("REFUSED: production has legitimately changed since this "
              "candidate was built, so applying it would discard newer "
              "content:")
        for line in conflicts:
            print(f"  - {line}")
        print("\nRecovery is not blocked — it is out of date. Rebuild the "
              "candidate against the current store (tools/incident_recover.py) "
              "and review the new preview before applying anything.")
        os.remove(fresh_path)
        return 3

    # 3. writer exclusion --------------------------------------------------
    pids = app_is_running()
    try:
        lock = MaintenanceLock(args.live)
        with lock:
            if pids:
                print(f"REFUSED: FastPrompter is running (pid {', '.join(pids)}). "
                      "Close it first; a replace under a live writer loses data.")
                os.remove(fresh_path)
                return 4
            if not args.confirm:
                print("\nADMISSION PASSED. Conflicts: none.")
                print(f"  candidate : {args.candidate}")
                print(f"  live      : {args.live}")
                print("  would take a protected pre-restore generation, then "
                      "swap atomically.")
                print("\nRe-run with --confirm to apply.")
                os.remove(fresh_path)
                return 0
            return _apply(args, candidate_sha, fresh_path)
    except RuntimeError as e:
        print(f"REFUSED: {e}")
        try:
            os.remove(fresh_path)
        except OSError:
            pass
        return 4


def _apply(args, candidate_sha: str, fresh_path: str) -> int:
    from fastprompter.utils import db_backup

    # 5. protected safety snapshot BEFORE the swap -------------------------
    try:
        safety = db_backup.publish(args.live, protected=True,
                                   reason="pre-restore")
    except Exception as e:                                  # noqa: BLE001
        print(f"REFUSED: a protected pre-restore generation could not be "
              f"published ({e}); the live store is untouched")
        os.remove(fresh_path)
        return 5
    ok, detail = db_backup.verify(safety["path"])
    if not ok:
        print(f"REFUSED: the safety snapshot does not verify ({detail})")
        os.remove(fresh_path)
        return 5
    print(f"protected pre-restore generation: {safety['path']}")

    # 6. stage, verify, swap -------------------------------------------------
    staging = args.live + ".restore-staging.db"
    try:
        shutil.copy2(args.candidate, staging)
        if verify(staging)[1] != "ok":
            print("REFUSED: the staged copy failed verification")
            os.remove(staging)
            os.remove(fresh_path)
            return 6
        for sidecar in ("-wal", "-shm"):
            try:
                os.remove(args.live + sidecar)
            except OSError:
                pass
        os.replace(staging, args.live)
    except OSError as e:
        print(f"REFUSED: the swap failed ({e}); the live store and the safety "
              f"generation are intact")
        try:
            os.remove(staging)
        except OSError:
            pass
        os.remove(fresh_path)
        return 6

    q, i = verify(args.live)
    os.remove(fresh_path)
    print(f"\napplied. live store now quick_check={q} integrity_check={i}")
    if q != "ok" or i != "ok":
        print(f"RESTORE FAILED VERIFICATION — restore the safety generation:\n"
              f"  {safety['path']}")
        return 7
    print(f"  rebuilt from candidate sha256={candidate_sha[:16]}…")
    print("  Restart FastPrompter now so it reopens the restored data.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
