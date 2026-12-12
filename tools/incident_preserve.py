"""P0 incident preservation: copy FastPrompter user-data stores to an immutable
incident directory and record SHA-256 identity for every artifact.

Read-only against the live tree: this script only copies. It never opens a
source database for writing, never checkpoints/VACUUMs, and never deletes.

Usage:
    python tools/incident_preserve.py [--incident-dir PATH] [--dry-run]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import time
from dataclasses import dataclass

DEFAULT_INCIDENT_DIR = r"V:\___VAC\__INCIDENTS\FP-P0-20261130T1315Z"

# (label, source path, kind) -- kind "tree" copies recursively, "file" copies one
SOURCES = [
    ("repo-data", r"V:\___VAC\__K\__CODE\_PY\_FastPrompter\data", "tree"),
    ("portable-backup", os.path.join(os.path.expanduser("~"), "Documents", ".fastprompter"), "tree"),
    ("appdata", os.path.join(os.environ.get("LOCALAPPDATA", ""), "FastPrompter"), "tree"),
    ("release-staging", r"V:\___VAC\__K\__CODE\_PY\_FastPrompter\.release-fp-08268\data", "tree"),
    # build/ is 2.2 GB of compiler artifacts; only its data/ store matters here
    ("build-data", r"V:\___VAC\__K\__CODE\_PY\_FastPrompter\build\data", "tree"),
]

HASH_CHUNK = 1024 * 1024


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(HASH_CHUNK)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


@dataclass
class Artifact:
    label: str
    source: str
    dest: str
    rel: str
    size: int
    mtime_ns: int
    sha256: str = ""
    copy_ok: bool = False
    hash_match: bool = False


def copy_tree(label: str, src_root: str, dest_root: str, artifacts: list[Artifact],
              dry_run: bool) -> None:
    if not os.path.isdir(src_root):
        print(f"  SKIP {label}: source absent ({src_root})")
        return
    for root, dirs, files in os.walk(src_root):
        for name in files:
            src = os.path.join(root, name)
            rel = os.path.relpath(src, src_root)
            dest = os.path.join(dest_root, rel)
            try:
                st = os.stat(src)
            except OSError as e:
                print(f"  WARN stat failed {src}: {e}")
                continue
            art = Artifact(label=label, source=src, dest=dest, rel=rel,
                           size=st.st_size, mtime_ns=st.st_mtime_ns)
            artifacts.append(art)
            if dry_run:
                continue
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            try:
                shutil.copy2(src, dest)
                art.copy_ok = True
            except OSError as e:
                print(f"  ERROR copy failed {src}: {e}")
                continue


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--incident-dir", default=DEFAULT_INCIDENT_DIR)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    incident_dir = args.incident_dir
    raw_dir = os.path.join(incident_dir, "raw")
    manifest_dir = os.path.join(incident_dir, "manifests")

    if not args.dry_run:
        os.makedirs(raw_dir, exist_ok=True)
        os.makedirs(manifest_dir, exist_ok=True)

    print(f"INCIDENT DIR: {incident_dir}")
    print(f"DRY RUN: {args.dry_run}")
    print()

    artifacts: list[Artifact] = []

    for label, src, kind in SOURCES:
        dest_root = os.path.join(raw_dir, label)
        print(f"[{label}] {src} -> {dest_root}")
        if kind == "tree":
            copy_tree(label, src, dest_root, artifacts, args.dry_run)

    if args.dry_run:
        total = sum(a.size for a in artifacts)
        print(f"\nWould copy {len(artifacts)} files, {total / 1e9:.2f} GB")
        return 0

    print(f"\nCopied {len(artifacts)} files. Verifying hashes...")
    t0 = time.time()
    rows = []
    for i, art in enumerate(artifacts, 1):
        if not art.copy_ok:
            continue
        try:
            src_hash = sha256_file(art.source)
            dest_hash = sha256_file(art.dest)
            art.sha256 = src_hash
            art.hash_match = src_hash == dest_hash
        except OSError as e:
            print(f"  ERROR hash failed {art.source}: {e}")
        if i % 25 == 0:
            print(f"  ... {i}/{len(artifacts)}")
        rows.append({
            "label": art.label,
            "source": art.source,
            "dest_rel": art.rel,
            "size": art.size,
            "mtime_ns": art.mtime_ns,
            "sha256": art.sha256,
            "hash_match": art.hash_match,
        })

    mismatched = [r for r in rows if not r["hash_match"]]
    manifest = {
        "schema": 1,
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "incident_dir": incident_dir,
        "file_count": len(rows),
        "total_bytes": sum(r["size"] for r in rows),
        "hash_mismatches": len(mismatched),
        "artifacts": rows,
    }
    man_path = os.path.join(manifest_dir, "preservation-manifest.json")
    with open(man_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)

    tsv_path = os.path.join(manifest_dir, "preservation-manifest.tsv")
    with open(tsv_path, "w", encoding="utf-8") as f:
        f.write("label\tsha256\tsize\tmtime_ns\tsource\n")
        for r in rows:
            f.write(f"{r['label']}\t{r['sha256']}\t{r['size']}\t{r['mtime_ns']}\t{r['source']}\n")

    print(f"\nManifest: {man_path}")
    print(f"TSV:      {tsv_path}")
    print(f"Files: {len(rows)}  Bytes: {manifest['total_bytes']}  "
          f"Mismatches: {len(mismatched)}  ({time.time() - t0:.1f}s)")
    if mismatched:
        for r in mismatched[:10]:
            print(f"  MISMATCH {r['source']}")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
