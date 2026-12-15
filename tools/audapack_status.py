"""Record the AUDAPACK protocol status as a machine fact (SAIHANDOFF XX Wave G).

The archive manifest already carries the honest protocol verdict, but a release
receipt must not read it from prose or from a caller-supplied label. This tool
extracts ``_AUDAPACK_MANIFEST.json`` from the audit archive, validates its
shape, and writes one compact status record:

* the protocol verdict and its authority flags;
* the omitted-required-path classes, counted from the producer's own list;
* whether every ``generated_output`` omission actually exists on disk and is a
  member of the project's canonical export -- the defect where required
  evidence disappears merely because of a file extension;
* the manifest's contradictory dirty fields, recorded verbatim with an
  explicit intended semantics so the producer can be aligned.

It never edits the archive, never reconstructs absent evidence and never
upgrades ``PROTOCOL_INCOMPLETE``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import sys
import time
import zipfile
from collections import Counter

TOOLS = pathlib.Path(__file__).resolve().parent
PROJECT_ROOT = TOOLS.parent
DEFAULT_OUT = "build/evidence/release/audapack-status.json"

#: Producer side of the manifest, as observed. The record states which project
#: it describes so a FastPrompter receipt can never consume another project's
#: verdict.
EXPECTED_PROJECT = "FastPrompter"


def _sha256(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _zip_sha256(path: pathlib.Path) -> str:
    return _sha256(path)


def read_manifest(archive: pathlib.Path) -> dict:
    """Read and validate the AUDAPACK manifest without extracting the archive."""
    with zipfile.ZipFile(archive) as bundle:
        try:
            payload = json.loads(bundle.read("_AUDAPACK_MANIFEST.json"))
        except KeyError as exc:
            raise ValueError("archive has no _AUDAPACK_MANIFEST.json") from exc
    if not isinstance(payload, dict):
        raise ValueError("AUDAPACK manifest is not an object")
    if payload.get("schema_version") != 3:
        raise ValueError(
            f"AUDAPACK manifest schema {payload.get('schema_version')!r} is not 3")
    if payload.get("project") != EXPECTED_PROJECT:
        raise ValueError(
            f"archive describes {payload.get('project')!r}, not {EXPECTED_PROJECT!r}")
    snapshot = payload.get("saipen_snapshot")
    if not isinstance(snapshot, dict):
        raise ValueError("AUDAPACK manifest carries no saipen_snapshot")
    return payload


def _omitted(snapshot: dict) -> list[dict]:
    rows = []
    for row in snapshot.get("omitted_required") or []:
        if isinstance(row, dict) and isinstance(row.get("path"), str):
            rows.append({
                "path": row["path"],
                "reason": str(row.get("reason") or "unknown"),
                "tier": str(row.get("tier") or ""),
            })
    return rows


def _generated_output_evidence(root: pathlib.Path, rows: list[dict],
                               export: pathlib.Path | None) -> dict:
    generated = [row["path"] for row in rows if row["reason"] == "generated_output"]
    on_disk = [rel for rel in generated if (root / rel).is_file()]
    in_export: list[str] = []
    missing_export: list[str] = []
    export_note = None
    if export is not None:
        if not export.is_file():
            export_note = "export file is absent"
        else:
            try:
                with zipfile.ZipFile(export) as bundle:
                    names = set(bundle.namelist())
            except (OSError, zipfile.BadZipFile) as exc:
                export_note = f"export cannot be read: {type(exc).__name__}"
            else:
                for rel in generated:
                    (in_export if rel in names else missing_export).append(rel)
    return {
        "omitted_by_generated_extension": len(generated),
        "present_on_disk": len(on_disk),
        "absent_on_disk": len(generated) - len(on_disk),
        "present_on_disk_paths": on_disk,
        "export_checked": export is not None,
        "export_path": str(export) if export else None,
        "export_sha256": _zip_sha256(export) if export and export.is_file() else None,
        "in_export": len(in_export),
        "not_in_export": missing_export,
        "export_note": export_note,
        "defect": ("a generic generated-file extension must not exclude a path "
                   "the required-evidence contract names; the canonical "
                   "project export includes these files"),
    }


def build_status(archive: pathlib.Path, *, root: pathlib.Path = PROJECT_ROOT,
                 export: pathlib.Path | None = None) -> dict:
    manifest = read_manifest(archive)
    snapshot = manifest["saipen_snapshot"]
    rows = _omitted(snapshot)
    reasons = Counter(row["reason"] for row in rows)
    declared_missing = snapshot.get("missing_required") or []
    if not isinstance(declared_missing, list):
        raise ValueError("saipen_snapshot.missing_required is not a list")
    if len(declared_missing) != len(rows):
        raise ValueError(
            "manifest accounting disagrees with itself: "
            f"{len(declared_missing)} missing_required versus {len(rows)} omitted")
    git_block = manifest.get("git") if isinstance(manifest.get("git"), dict) else {}
    return {
        "schema_version": 1,
        "kind": "fastprompter-audapack-status",
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "project": manifest.get("project"),
        "status": snapshot.get("status"),
        "authoritative_state": snapshot.get("authoritative_state"),
        "evidence_complete": snapshot.get("evidence_complete"),
        "protocol_version": snapshot.get("protocol_version"),
        "contract_version": snapshot.get("contract_version"),
        "manifest_generated_at": snapshot.get("manifest_generated_at"),
        "source_archive": str(archive),
        "source_archive_sha256": _zip_sha256(archive),
        "source_archive_bytes": archive.stat().st_size,
        "producer": manifest.get("producer"),
        "required_evidence_omitted": bool(
            snapshot.get("required_evidence_omitted")),
        "missing_required_paths": len(declared_missing),
        "classes": dict(sorted(reasons.items())),
        "omitted_required": rows,
        "generated_output_probe": _generated_output_evidence(root, rows, export),
        "git_dirty_semantics": {
            "manifest_git_dirty": manifest.get("git_dirty"),
            "manifest_git_dot_dirty": git_block.get("dirty"),
            "manifest_git_changed_files": git_block.get("changed_files"),
            "observed_contradiction": (
                manifest.get("git_dirty") is False
                and git_block.get("dirty") is True),
            "intended": {
                "git_dirty": ("worktree differs from HEAD in TRACKED content "
                              "(tracked modifications and deletions)"),
                "git.dirty": ("the archive inventory is not a clean checkout: "
                              "tracked changes OR untracked inventory exists"),
            },
            "note": ("the two fields answer different questions and may "
                      "legitimately differ; a producer that emits them as "
                      "synonyms must be aligned with this contract"),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=pathlib.Path, required=True)
    parser.add_argument("--export", type=pathlib.Path)
    parser.add_argument("--root", type=pathlib.Path, default=PROJECT_ROOT)
    parser.add_argument("--out", type=pathlib.Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        status = build_status(args.archive, root=args.root, export=args.export)
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        print(f"AUDAPACK_STATUS_UNREADABLE: {exc}", file=sys.stderr)
        return 2
    out = args.out or (args.root / DEFAULT_OUT)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(status, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    if args.json:
        print(json.dumps(status, indent=2, sort_keys=True))
    else:
        print(f"status : {status['status']}")
        print(f"missing: {status['missing_required_paths']} "
              f"({status['classes']})")
        print(f"record : {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
