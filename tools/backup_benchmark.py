"""Backup subsystem benchmark: establish real numbers before optimizing.

The handoff requires measurement instead of claims. Every number printed here
is measured on this machine against an isolated temporary workspace, so it can
be re-run and compared.

Measures:
  * generation publish (cold) for N profiles and N notes
  * unchanged-content overhead (publish again with nothing changed)
  * multi-profile set publish
  * integrity verification
  * retention scan / prune planning
  * attachment archiving (cold, unchanged, one added, one same-stat changed)
  * a large individual attachment body
  * full clean-install restore of the newest verified set
  * deep-verification cancellation latency
  * generation footprint on disk, snapshot re-hash bytes, process CPU/RSS
  * single-note recovery latency (count + verify of one generation)

Usage:
    python tools/backup_benchmark.py [--profiles 3] [--notes 200] [--files 200]
                                    [--large-file-mb 0]
"""

from __future__ import annotations

import argparse
import ctypes
import os
import shutil
import socket
import sqlite3
import statistics
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))), "src"))

from fastprompter.utils import backup_config, db_backup  # noqa: E402


def process_memory() -> tuple[int | None, int | None]:
    """(working set, peak working set) in bytes, or (None, None)."""
    if os.name != "nt":
        return None, None
    try:
        class _Counters(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong), ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = _Counters()
        counters.cb = ctypes.sizeof(counters)
        kernel32 = ctypes.windll.kernel32
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        psapi = ctypes.windll.psapi
        psapi.GetProcessMemoryInfo.restype = ctypes.c_int
        psapi.GetProcessMemoryInfo.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(_Counters), ctypes.c_ulong]
        ok = psapi.GetProcessMemoryInfo(
            kernel32.GetCurrentProcess(), ctypes.byref(counters),
            counters.cb)
        if ok:
            return int(counters.WorkingSetSize), int(
                counters.PeakWorkingSetSize)
    except Exception:                                    # noqa: BLE001
        pass
    return None, None


def build_workspace(root: str, profiles: int, notes: int, files: int,
                    note_chars: int = 800,
                    large_file_mb: int = 0) -> str:
    """A realistic isolated install: several profiles and an attachment tree."""
    data = os.path.join(root, "data")
    os.makedirs(os.path.join(data, "files", "code", "audapack"), exist_ok=True)
    for pid in range(1, profiles + 1):
        name = ("local_data_v15.db" if pid == 1
                else f"local_data_v15_p{pid}.db")
        con = sqlite3.connect(os.path.join(data, name))
        try:
            con.execute("CREATE TABLE temp_presets_v2 (category TEXT,"
                        " slot INTEGER, content TEXT,"
                        " PRIMARY KEY (category, slot))")
            con.execute("CREATE TABLE archive_temp_presets_v2 (category TEXT,"
                        " slot INTEGER, content TEXT,"
                        " PRIMARY KEY (category, slot))")
            con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY,"
                        " value TEXT)")
            con.execute("CREATE TABLE silo_identity_v1 (category TEXT,"
                        " is_archive INTEGER, slot INTEGER, silo_id TEXT,"
                        " PRIMARY KEY (category, is_archive, slot))")
            con.execute("CREATE TABLE silo_text_history_v1 (seq INTEGER"
                        " PRIMARY KEY AUTOINCREMENT, silo_id TEXT,"
                        " before_content TEXT, after_content TEXT,"
                        " timestamp REAL)")
            body = ("line of a realistic note with some words in it\n" * 20)[
                :note_chars]
            for cat in ("Code", "SAIPEN", "PERSONAl"):
                for slot in range(max(1, notes // 3)):
                    con.execute(
                        "INSERT INTO temp_presets_v2 VALUES (?,?,?)",
                        (cat, slot, f"{body} note {cat}/{slot}"))
                    con.execute(
                        "INSERT INTO silo_identity_v1 VALUES (?,?,?,?)",
                        (cat, 0, slot, f"{pid}{cat}{slot:04d}"))
            for i in range(notes):
                con.execute(
                    "INSERT INTO silo_text_history_v1 (silo_id, before_content,"
                    " after_content, timestamp) VALUES (?,?,?,?)",
                    (f"h{pid}{i}", "", body, time.time()))
            con.execute("INSERT INTO settings VALUES ('profile_id',?)",
                        (str(pid),))
            con.commit()
        finally:
            con.close()
    for i in range(files):
        p = os.path.join(data, "files", "code", "audapack", f"shot{i:04d}.bin")
        with open(p, "wb") as f:
            f.write(os.urandom(4096))
    if large_file_mb > 0:
        large = os.path.join(data, "files", "code", "audapack",
                             "large_000.bin")
        chunk = os.urandom(1 << 20)
        with open(large, "wb") as handle:
            for _index in range(large_file_mb):
                handle.write(chunk)
    return data


def timed(label: str, fn, repeat: int = 3) -> float:
    samples = []
    cpu_samples = []
    for _ in range(repeat):
        t0 = time.perf_counter()
        c0 = time.process_time()
        fn()
        cpu_samples.append((time.process_time() - c0) * 1000.0)
        samples.append((time.perf_counter() - t0) * 1000.0)
    best = min(samples)
    med = statistics.median(samples)
    cpu = statistics.median(cpu_samples)
    print(f"  {label:<46} best {best:8.1f} ms   median {med:8.1f} ms"
          f"   cpu {cpu:8.1f} ms")
    return best


def dir_size(path: str) -> int:
    total = 0
    for base, _dirs, names in os.walk(path):
        for name in names:
            try:
                total += os.path.getsize(os.path.join(base, name))
            except OSError:
                pass
    return total


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--profiles", type=int, default=3)
    ap.add_argument("--notes", type=int, default=200)
    ap.add_argument("--files", type=int, default=200)
    ap.add_argument("--large-file-mb", type=int, default=0)
    args = ap.parse_args()

    root = tempfile.mkdtemp(prefix="fp-bench-")
    print(f"workspace: {root}")
    print(f"machine:   {socket.gethostname()}")
    print(f"profiles={args.profiles} notes/profile={args.notes} "
          f"attachment files={args.files} large={args.large_file_mb}MB\n")

    try:
        data = build_workspace(root, args.profiles, args.notes, args.files,
                               large_file_mb=args.large_file_mb)
        live = os.path.join(data, "local_data_v15.db")
        gen_root = os.path.join(root, "generations")
        cfg = backup_config.BackupConfig(enabled=False, include_attachments=False)

        print("database generations")
        timed("single profile publish (cold)",
              lambda: db_backup.publish(live, cfg, root=gen_root))

        no_attach = backup_config.BackupConfig(enabled=False,
                                              include_attachments=False)
        timed("multi-profile set publish (no attachments)",
              lambda: db_backup.publish_set(live, no_attach, root=gen_root))

        with_attach = backup_config.BackupConfig(enabled=False,
                                                 include_attachments=True)
        timed("set publish, attachments COLD (every body stored)",
              lambda: db_backup.publish_set(live, with_attach, root=gen_root),
              repeat=1)
        timed("set publish, attachments UNCHANGED (every body reused)",
              lambda: db_backup.publish_set(live, with_attach, root=gen_root),
              repeat=3)
        with open(os.path.join(data, "files", "code", "audapack", "late.bin"),
                  "wb") as f:
            f.write(os.urandom(4096))
        timed("set publish, ONE attachment added",
              lambda: db_backup.publish_set(live, with_attach, root=gen_root),
              repeat=1)
        changed = os.path.join(data, "files", "code", "audapack",
                               "shot0000.bin")
        before = os.stat(changed)
        original = open(changed, "rb").read()
        with open(changed, "wb") as handle:
            handle.write(bytes(value ^ 0xFF for value in original))
            handle.flush()
            os.fsync(handle.fileno())
        os.utime(changed, ns=(before.st_atime_ns, before.st_mtime_ns))
        timed("set publish, ONE attachment changed (same size)",
              lambda: db_backup.publish_set(live, with_attach, root=gen_root),
              repeat=1)

        print("\nrestore and cancellation")
        sets = db_backup.list_sets(gen_root)
        verified = [entry for entry in sets
                    if (entry.get("manifest") or {}).get("state")
                    == db_backup.VERIFIED]
        if verified:
            restore_target = os.path.join(root, "restore-full")
            timed("full clean-install restore (newest verified set)",
                  lambda: db_backup.recover_set(
                      gen_root, verified[0]["id"], restore_target),
                  repeat=1)
        cancel_event = threading.Event()
        timer = threading.Timer(0.005, cancel_event.set)
        started = time.perf_counter()
        timer.start()
        outcome = "completed"
        try:
            db_backup.package_status(gen_root, deep=True,
                                     cancel=cancel_event.is_set)
        except db_backup.VerificationCancelled:
            outcome = "cancelled"
        finally:
            timer.cancel()
        print(f"  {'deep verification cancellation':<46} "
              f"{outcome} in {(time.perf_counter() - started) * 1000:8.1f} ms")

        gens = db_backup.list_generations(gen_root)
        newest = gens[0]
        timed("verify one generation",
              lambda: db_backup.verify(newest["path"]))
        timed(f"list generations ({len(gens)})",
              lambda: db_backup.list_generations(gen_root))
        timed("retention planning (dry run)",
              lambda: db_backup.prune(gen_root, cfg, dry_run=True))
        timed("single-note recovery read (count_notes)",
              lambda: db_backup.count_notes(newest["path"]))
        timed("clean-install recovery of one profile",
              lambda: db_backup.recover_into_clean_installation(
                  newest["path"], os.path.join(root, "restore-target"),
                  profile_id=1),
              repeat=1)

        print("\nfootprint")
        print(f"  generations (db + manifests): "
              f"{sum(g['size'] for g in gens) / 1e6:.1f} MB over {len(gens)} "
              f"generation file(s)")
        blobs_root = db_backup._blob_root(gen_root)
        blob_bytes = dir_size(blobs_root) if os.path.isdir(blobs_root) else 0
        blob_count = (len(os.listdir(blobs_root))
                      if os.path.isdir(blobs_root) else 0)
        att_dir = db_backup._attachments_dir(gen_root)
        inv_bytes = 0
        if os.path.isdir(att_dir):
            for n in os.listdir(att_dir):
                if n.startswith(db_backup.INVENTORY_PREFIX):
                    inv_bytes += os.path.getsize(os.path.join(att_dir, n))
        print(f"  attachment blobs: {blob_bytes / 1e6:.2f} MB over "
              f"{blob_count} unique body(ies)")
        print(f"  attachment inventories: {inv_bytes / 1e3:.1f} KB")
        live_files = dir_size(os.path.join(data, "files")) \
            if os.path.isdir(os.path.join(data, "files")) else 0
        print(f"  live attachment tree: {live_files / 1e6:.2f} MB")
        if live_files and blob_bytes:
            print(f"  attachment replication factor: "
                  f"{blob_bytes / live_files:.2f}x of the live tree")
        print(f"  live data directory: {dir_size(data) / 1e6:.1f} MB")
        snapshot_bytes = 0
        if sets:
            att = (sets[0].get("manifest") or {}).get("attachments") or {}
            inv_path = att.get("inventory") or ""
            if inv_path and os.path.isfile(inv_path):
                inventory = db_backup._read_json(inv_path)
                snapshot_bytes = int(
                    (inventory.get("source_snapshot") or {}).get(
                        "bytes_hashed") or 0)
        print(f"  snapshot content re-read (newest capture): "
              f"{snapshot_bytes / 1e6:.2f} MB")
        if live_files and snapshot_bytes:
            print(f"  snapshot re-read factor: "
                  f"{snapshot_bytes / live_files:.2f}x of the live tree")
        rss, peak = process_memory()
        cpu_total = time.process_time() * 1000.0
        if rss is not None:
            print(f"  process cpu: {cpu_total:.0f} ms; working set: "
                  f"{rss / 1e6:.1f} MB; peak: {(peak or rss) / 1e6:.1f} MB")
        else:
            print(f"  process cpu: {cpu_total:.0f} ms; working set: unknown")
        return 0
    finally:
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
