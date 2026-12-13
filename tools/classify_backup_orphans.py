"""Stage-A orphan classification (XIII §4): READ-ONLY, non-destructive.

The archived T-1600 verdict left 866 set manifests against 20 database
bodies and 859 refusals with zero bytes reclaimed. Before anyone may
authorize destroying unverifiable history, every orphan must be
positively classified. This tool only ever reads: it proves no ownership
to delete anything, it plans no retirement, it moves nothing.

For every set manifest it reports: missing vs present-but-corrupt
generation bodies, deep-verification state, protection, shared-component
references, attachment inventory presence, uniquely reclaimable bytes
(bytes no other surviving set references), and a reasoned class:

  recoverable        deep-verifies today -- a live recovery point
  partial_recoverable some generations verify; exportable survivors exist
  corrupt_body       bodies present but fail deep verification
  missing_bodies     generation bodies absent (which ones, exactly)
  protected          operator-protected (never a retirement candidate)
  ambiguous          chronology/content claims conflict; preserved whole

Plus the foreign/unowned file census. Stage B (authorized retirement)
is a separate, operator-approved operation; this handoff is not that
permission.

Usage:
    uv run python tools/classify_backup_orphans.py [--root PATH]
        [--out PATH] [--quick]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from fastprompter.utils import db_backup  # noqa: E402

DEFAULT_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "data", "backups", "db"))


def _gen_presence(root: str, name: str) -> tuple[str, int]:
    path = os.path.join(root, name)
    if not os.path.isfile(path):
        return "missing", 0
    try:
        size = os.path.getsize(path)
    except OSError:
        return "missing", 0
    if db_backup._generation_identity(path) is None:
        return "corrupt", size
    return "present", size


def classify(root: str, deep: bool = True) -> dict:
    """Read-only classification of every set in ``root``."""
    root = os.path.abspath(root)
    t0 = time.time()
    sets = db_backup.list_sets(root)
    gens = db_backup.list_generations(root)
    chron = db_backup._chronology_conflicts(root)
    conflicted_owners = set(chron["conflicted_owners"])

    # Reference counts: which generations/inventories other sets share.
    gen_refs: dict[str, set[str]] = {}
    inv_refs: dict[str, set[str]] = {}
    for s in sets:
        for name in s["generations"]:
            gen_refs.setdefault(name, set()).add(s["id"])
        att = (s.get("manifest") or {}).get("attachments")
        if att:
            inv = os.path.basename(str(att.get("inventory") or ""))
            if inv:
                inv_refs.setdefault(inv, set()).add(s["id"])

    rows = []
    reclaimable_metadata = 0
    # Stage-A optimization (XIII §6): sets with NO owned body present can
    # never deep-verify -- _set_verdict refuses on missing components
    # before reading any bytes. Skipping the deep call there changes no
    # classification (missing_bodies either way) and turns ~860 doomed
    # inventory re-reads into one structural pass. Sets WITH bodies still
    # get the full deep verdict.
    evidence = {"stats": {"hashes": 0, "cache_hits": 0, "bytes": 0},
                "package_pass": True}
    for s in sets:
        sid = s["id"]
        manifest = s.get("manifest") or {}
        verdict_state = None
        if deep:
            _states = [_gen_presence(root, n)[0] for n in s["generations"]]
            if "missing" in _states:
                verdict_state = "skipped_missing_bodies"
            else:
                try:
                    verdict_state = db_backup.verify_set(
                        root, sid, evidence=evidence)["state"]
                except Exception as exc:                   # noqa: BLE001
                    verdict_state = f"verify_error:{type(exc).__name__}"
        missing, corrupt, present_ok = [], [], []
        unique_bytes = 0
        for name in s["generations"]:
            state, size = _gen_presence(root, name)
            if state == "missing":
                missing.append(name)
            elif state == "corrupt":
                corrupt.append(name)
            else:
                present_ok.append(name)
            if len(gen_refs.get(name, ())) <= 1:
                unique_bytes += size
        att = manifest.get("attachments")
        inventory = os.path.basename(str(att.get("inventory") or "")) \
            if att else None
        inventory_present = bool(inventory) and os.path.isfile(
            os.path.join(root, db_backup.ATTACH_DIR, inventory))
        if inventory and not inventory_present:
            pass
        elif inventory_present and len(inv_refs.get(inventory, ())) <= 1:
            try:
                unique_bytes += os.path.getsize(
                    os.path.join(root, db_backup.ATTACH_DIR, inventory))
            except OSError:
                pass
        try:
            manifest_bytes = os.path.getsize(s["path"])
        except OSError:
            manifest_bytes = 0
        ambiguous = sid in conflicted_owners or any(
            n in conflicted_owners for n in s["generations"])
        if s["protected"]:
            cls, reason = "protected", "operator-protected set"
        elif ambiguous:
            cls, reason = "ambiguous", \
                "duplicate/contradictory publication sequence claim"
        elif verdict_state == db_backup.VERIFIED:
            cls, reason = "recoverable", "deep-verifies today"
        elif verdict_state == db_backup.PARTIAL and not corrupt:
            # PARTIAL is a limited-confidence verdict over PRESENT bodies
            # (e.g. incoherent databases-then-attachments snapshot): the
            # data survives, the proof is weaker. Not corruption.
            cls, reason = "partial_recoverable", \
                "present bodies, limited-confidence deep verdict"
        elif verdict_state == db_backup.CORRUPT and not missing and corrupt:
            cls, reason = "corrupt_body", \
                "bodies present but identity/deep verification fails"
        elif missing and present_ok:
            cls, reason = "partial_recoverable", \
                "surviving generations present; missing ones named"
        elif missing:
            cls, reason = "missing_bodies", \
                "all generation bodies absent; only metadata survives"
        elif verdict_state == db_backup.PARTIAL:
            cls, reason = "partial_recoverable", \
                "structurally sound, limited-confidence evidence"
        else:
            cls, reason = "corrupt_body", \
                f"deep verdict {verdict_state!r}"
        if cls in ("missing_bodies", "corrupt_body") and not s["protected"]:
            # Metadata-only reclaim estimate: set manifest + exclusively
            # owned inventory. Bodies already absent reclaim nothing.
            reclaimable_metadata += manifest_bytes + (
                unique_bytes if cls == "corrupt_body" else 0)
        rows.append({
            "set_id": sid,
            "class": cls,
            "reason": reason,
            "deep_state": verdict_state,
            "manifest_state": manifest.get("state"),
            "protected": bool(s["protected"]),
            "publish_seq": s.get("publish_seq"),
            "created_utc": manifest.get("created_utc"),
            "generations": {
                "total": len(s["generations"]),
                "present_owned": present_ok,
                "missing": missing,
                "present_but_corrupt": corrupt,
            },
            "shared_generations": sorted(
                n for n in s["generations"] if len(gen_refs.get(n, ())) > 1),
            "attachments": {
                "inventory": inventory,
                "inventory_present": inventory_present,
                "inventory_shared_with": sorted(
                    inv_refs.get(inventory or "", ())),
            },
            "uniquely_reclaimable_bytes_estimate": unique_bytes,
            "manifest_bytes": manifest_bytes,
        })

    unowned = [g["id"] for g in gens if not g["owned"]]
    inventories = db_backup._list_inventories(root)
    foreign = []
    known = {g["id"] for g in gens}
    known |= {os.path.basename(p) for p in db_backup._set_paths(root)}
    try:
        for name in os.listdir(root):
            if name in known or name in (db_backup.SEQ_NAME,
                                         db_backup.SEQ_HW_NAME):
                continue
            if name.endswith(db_backup.MANIFEST_SUFFIX) and \
                    name[:-len(db_backup.MANIFEST_SUFFIX)] in known:
                continue
            foreign.append(name)
    except OSError:
        pass

    by_class: dict[str, int] = {}
    for r in rows:
        by_class[r["class"]] = by_class.get(r["class"], 0) + 1
    return {
        "schema": "fastprompter-orphan-classification/1",
        "ts_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "root": root,
        "deep": deep,
        "elapsed_s": round(time.time() - t0, 2),
        "sets_total": len(sets),
        "by_class": by_class,
        "generations_total": len(gens),
        "generations_unowned": len(unowned),
        "inventories_total": len(inventories),
        "inventories_referenced": len(inv_refs),
        "chronology_conflicts": chron,
        "reclaimable_metadata_estimate_bytes": reclaimable_metadata,
        "foreign_or_unowned_files": foreign[:200],
        "sets": rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=DEFAULT_ROOT)
    parser.add_argument("--out", default=None,
                        help="write JSON here (default: stdout)")
    parser.add_argument("--quick", action="store_true",
                        help="skip deep verification (structural only)")
    args = parser.parse_args(argv)
    report = classify(args.root, deep=not args.quick)
    text = json.dumps(report, indent=1, ensure_ascii=False)
    if args.out:
        parent = os.path.dirname(os.path.abspath(args.out))
        os.makedirs(parent, exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text + "\n")
    print(json.dumps({k: report[k] for k in (
        "schema", "ts_utc", "root", "deep", "elapsed_s", "sets_total",
        "by_class", "generations_total", "generations_unowned",
        "inventories_total", "inventories_referenced",
        "reclaimable_metadata_estimate_bytes")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
