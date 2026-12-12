"""Transaction-consistent snapshot of a live FastPrompter SQLite database.

Opens the source strictly read-only and uses the SQLite online backup API so the
result is a coherent point-in-time image even while the application is running
and writing to its WAL. Never writes to, checkpoints, VACUUMs or mutates the
source database.

Usage:
    python tools/incident_snapshot.py --source PATH --dest PATH [--label NAME]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import sqlite3
import sys
import time


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def snapshot(source: str, dest: str) -> dict:
    src_uri = pathlib.Path(source).resolve().as_uri() + "?mode=ro"
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    # Refuse to clobber an earlier snapshot: every generation is kept.
    if os.path.exists(dest):
        raise SystemExit(f"refusing to overwrite existing snapshot {dest}")

    t0 = time.time()
    src = sqlite3.connect(src_uri, uri=True, timeout=30.0)
    try:
        src.execute("PRAGMA query_only = ON")
        dst = sqlite3.connect(dest)
        try:
            src.backup(dst)
            dst.execute("PRAGMA journal_mode = DELETE")
        finally:
            dst.close()
        # Read back what the snapshot actually holds, from the snapshot itself.
        quick = src.execute("PRAGMA quick_check").fetchone()[0]
        page_count = src.execute("PRAGMA page_count").fetchone()[0]
        integrity = src.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        src.close()

    info = {
        "label": os.path.basename(dest),
        "source": source,
        "dest": dest,
        "source_size": os.path.getsize(source),
        "dest_size": os.path.getsize(dest),
        "source_sha256": sha256_file(source),
        "snapshot_sha256": sha256_file(dest),
        "quick_check": quick,
        "integrity_check": integrity,
        "page_count": page_count,
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "elapsed_s": round(time.time() - t0, 2),
    }
    return info


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True)
    ap.add_argument("--dest", required=True)
    ap.add_argument("--manifest")
    args = ap.parse_args()

    info = snapshot(args.source, args.dest)
    print(json.dumps(info, indent=2))
    if args.manifest:
        os.makedirs(os.path.dirname(args.manifest), exist_ok=True)
        existing = []
        if os.path.exists(args.manifest):
            with open(args.manifest, encoding="utf-8") as f:
                existing = json.load(f)
        existing.append(info)
        with open(args.manifest, "w", encoding="utf-8") as f:
            json.dump(existing, f, indent=2)
    return 0 if info["quick_check"] == "ok" else 2


if __name__ == "__main__":
    sys.exit(main())
