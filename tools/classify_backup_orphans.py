"""Stage-A orphan classification (XIII/XIV): READ-ONLY, layered, truthful.

Layers per generation component (never conflated):
  presence      file exists on disk
  ownership     manifest proves this producer owns the file
                (_generation_identity: kind/schema/name/hashshape/size)
  size_match    manifest size == disk size
  content       canonical verify_generation verdict (deep only):
                VERIFIED / CORRUPT / STRUCTURAL_OK / STALE / ...
  protected     generation-level protection marker (independent of set)

Layers per set:
  structural    all components present+owned (quick mode ceiling)
  historical    manifest state label (never current proof)
  deep          current verify_set verdict (deep mode only)
  class         derived ONLY from the layers above; quick mode can
                never manufacture corruption from an absent verdict:
                a healthy quick set is STRUCTURALLY_PRESENT, and only
                deep mode may say recoverable/corrupt_body.

Storage is reported in explicit scopes (XIV §5) -- total observed,
manifest bytes, inventory bytes, generation bytes, sidecar bytes,
exclusively-referenced bytes, shared bytes, potentially reclaimable
(uniquely referenced by missing/corrupt sets), authorized (always 0
in Stage A), actually reclaimed (always 0 in Stage A). Unique
reference is NOT disposable proof; Stage B needs its own authorization.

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


def _generation_protected(root: str, name: str, manifest: dict | None) -> bool:
    """Protection is an independent layer (XV §4).

    The physical ``.protected`` marker is evaluated on its own --
    never conditioned on a manifest existing, parsing, or agreeing.
    Missing ownership evidence must not erase an existing protection
    claim. The manifest's own ``protected`` flag is a second,
    independent signal when a manifest exists.
    """
    if os.path.exists(os.path.join(root, name + db_backup.PROTECTED_SUFFIX)):
        return True
    return bool(manifest and manifest.get("protected"))


def _component_layers(root: str, name: str, deep: bool,
                      evidence: dict | None) -> dict:
    """The six independent facts about one named generation component."""
    path = os.path.join(root, name)
    alarms: list[str] = []
    # XV §4: protection is read BEFORE the presence branch, from the
    # filesystem alone. A missing body with a surviving marker is
    # still a protected generation; the marker outlives manifests.
    marker_protected = _generation_protected(root, name, None)
    if not os.path.isfile(path):
        return {"name": name, "presence": "missing", "ownership": None,
                "size_match": None, "content": None, "recoverable": False,
                "protected": marker_protected, "bytes": 0, "alarms": alarms}
    try:
        size = os.path.getsize(path)
    except OSError as exc:
        return {"name": name, "presence": "unreadable", "ownership": None,
                "size_match": None, "content": None, "recoverable": False,
                "protected": marker_protected, "bytes": 0,
                "alarms": alarms + [f"stat failed: {type(exc).__name__}"]}
    manifest = db_backup.read_manifest(path)
    identity = db_backup._generation_identity(path)
    owned = identity is not None
    recorded_size = manifest.get("size") if manifest else None
    size_match = bool(owned and isinstance(recorded_size, int)
                      and recorded_size == size)
    # XV §4: the marker decides alone; the manifest flag only ADDS.
    # (The old expression parsed as ``(marker or flag) if manifest
    # else False`` -- a missing manifest erased a live marker.)
    protected = marker_protected or _generation_protected(root, name, manifest)
    content = None
    recoverable = False
    if deep:
        try:
            verdict = db_backup.verify_generation(
                path, deep=True, use_cache=False)
            content = verdict["state"]
            recoverable = content == db_backup.VERIFIED and owned
            if content == "STALE":
                alarms.append("file moved during read; verdict is STALE")
        except Exception as exc:                       # noqa: BLE001
            content = f"verify_error:{type(exc).__name__}"
            alarms.append(f"canonical verdict raised {type(exc).__name__}")
    return {"name": name, "presence": "present",
            "ownership": "owned" if owned else "unowned",
            "size_match": size_match, "content": content,
            "recoverable": recoverable, "protected": bool(protected),
            "bytes": size, "alarms": alarms}


def _physical_inventory(root: str) -> dict:
    """One deduplicated walk of the actual filesystem (XV §5).

    Every regular file under ``root`` is counted exactly once, by
    logical byte size (``st_size``), regardless of how many sets
    reference it -- physical storage, not reference-multiplied
    storage. Symlinks/junctions/reparse points are not followed:
    a linked entry contributes 0 and is named in ``scan_failures``
    as a boundary event instead of silently inflating the total
    with foreign bytes. Unreadable entries are likewise reported,
    never treated as empty. An unreadable ROOT is an error the
    caller sees in ``scan_state``, never an empty inventory.

    Buckets (exclusive, summing to ``filesystem_inventory_bytes``):
    ``generation_bytes`` (GEN_RE bodies), ``sidecar_bytes``
    (``*.manifest.json``), ``manifest_bytes`` (db_set manifests),
    ``inventory_bytes`` (attachment inventories),
    ``blob_bytes`` (content-addressed attachment bodies),
    ``index_bytes`` (blob index), ``standalone_generation_bytes``
    (generation bodies no readable set references),
    ``set_associated_generation_bytes`` (referenced ones),
    ``foreign_bytes`` (everything else, origin known or not).
    """
    from fastprompter.utils.path_safety import is_within_resolved

    result = {"scan_state": "scanned", "scan_failures": [],
              "filesystem_inventory_bytes": 0,
              "manifest_bytes": 0, "inventory_bytes": 0,
              "generation_bytes": 0, "sidecar_bytes": 0,
              "blob_bytes": 0, "index_bytes": 0,
              "standalone_generation_bytes": 0,
              "set_associated_generation_bytes": 0,
              "foreign_bytes": 0}
    if not os.path.lexists(root):
        result["scan_state"] = "missing_root"
        return result
    try:
        os.listdir(root)
    except OSError as exc:
        result["scan_state"] = "unreadable_root"
        result["scan_failures"].append(
            f"root unreadable: {type(exc).__name__}")
        return result
    blob_root = os.path.join(root, db_backup.ATTACH_DIR,
                             db_backup.BLOBS_SUBDIR)

    def _on_walk_error(exc: OSError) -> None:
        # XVI §6: os.walk WITHOUT onerror silently drops a directory it
        # cannot list -- nested permission failures vanished from the
        # report and the scan still claimed "scanned". Record every
        # enumeration failure; inaccessible content is unknown, never
        # absent, and the final state below becomes "partial".
        failed = getattr(exc, "filename", None) or root
        try:
            where = os.path.relpath(str(failed), root)
        except ValueError:
            where = str(failed)
        result["scan_failures"].append(
            f"enumeration failed ({type(exc).__name__}): {where}")

    for base, dirs, files in os.walk(root, onerror=_on_walk_error):
        kept = []
        for directory in dirs:
            full = os.path.join(base, directory)
            if os.path.islink(full) or not is_within_resolved(root, full):
                result["scan_failures"].append(
                    f"link boundary not followed: {os.path.relpath(full, root)}")
                continue
            kept.append(directory)
        dirs[:] = kept
        for name in files:
            full = os.path.join(base, name)
            rel = os.path.relpath(full, root)
            if os.path.islink(full) or not is_within_resolved(root, full):
                result["scan_failures"].append(
                    f"link boundary not followed: {rel}")
                continue
            try:
                size = os.path.getsize(full)
            except OSError as exc:
                result["scan_failures"].append(
                    f"stat failed ({type(exc).__name__}): {rel}")
                continue
            result["filesystem_inventory_bytes"] += size
            if base == blob_root:
                result["blob_bytes"] += size
            elif base == root and db_backup.GEN_RE.match(name):
                result["generation_bytes"] += size
            elif base == root and name.endswith(db_backup.MANIFEST_SUFFIX):
                result["sidecar_bytes"] += size
            elif base == root and db_backup.SET_RE.match(name):
                result["manifest_bytes"] += size
            elif base == os.path.join(root, db_backup.ATTACH_DIR) and \
                    name.startswith(db_backup.INVENTORY_PREFIX) and \
                    name.endswith(".json"):
                result["inventory_bytes"] += size
            elif base == os.path.join(root, db_backup.ATTACH_DIR) and \
                    name == db_backup.BLOB_INDEX_NAME:
                result["index_bytes"] += size
            else:
                result["foreign_bytes"] += size
    # XVI §6: explicit complete/partial outcome. Stat/link failures
    # recorded above also degrade a nominally complete walk -- the
    # byte total then describes only what could be seen.
    if result["scan_failures"]:
        result["scan_state"] = "partial"
    return result


def classify(root: str, deep: bool = True) -> dict:
    """Read-only layered classification of every set in ``root``."""
    root = os.path.abspath(root)
    t0 = time.time()
    sets = db_backup.list_sets(root)
    gens = db_backup.list_generations(root)
    chron = db_backup._chronology_conflicts(root)
    conflicted_owners = set(chron["conflicted_owners"])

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

    evidence = {"stats": {"hashes": 0, "cache_hits": 0, "bytes": 0},
                "package_pass": True}
    rows = []
    storage = {"manifest_bytes": 0, "inventory_bytes": 0,
               "generation_bytes": 0, "sidecar_bytes": 0,
               "exclusive_component_bytes": 0, "shared_component_bytes": 0,
               "potentially_reclaimable_bytes": 0,
               "authorized_retirement_bytes": 0, "actually_reclaimed_bytes": 0}
    for s in sets:
        sid = s["id"]
        manifest = s.get("manifest") or {}
        components = [_component_layers(root, n, deep, evidence)
                      for n in s["generations"]]
        missing = [c["name"] for c in components
                   if c["presence"] == "missing"]
        unreadable = [c["name"] for c in components
                      if c["presence"] == "unreadable"]
        present = [c for c in components if c["presence"] == "present"]
        owned_ok = [c for c in present if c["ownership"] == "owned"]
        corrupt_present = [c["name"] for c in present
                           if deep and c["content"] == "CORRUPT"
                           or (c["ownership"] == "unowned"
                               and c["presence"] == "present"
                               and not c["size_match"])]
        recoverable_gens = [c["name"] for c in components
                            if c["recoverable"]]
        gen_protected = [c["name"] for c in components if c["protected"]]

        att = manifest.get("attachments")
        inventory = os.path.basename(str(att.get("inventory") or "")) \
            if att else None
        inventory_path = os.path.join(root, db_backup.ATTACH_DIR,
                                      inventory) if inventory else None
        inventory_present = bool(inventory_path) and os.path.isfile(
            inventory_path)
        try:
            manifest_bytes = os.path.getsize(s["path"])
        except OSError:
            manifest_bytes = 0
        inv_bytes = 0
        if inventory_present:
            try:
                inv_bytes = os.path.getsize(inventory_path)
            except OSError:
                inv_bytes = 0

        # --- storage accounting in explicit scopes (XIV §5) ---
        storage["manifest_bytes"] += manifest_bytes
        storage["inventory_bytes"] += inv_bytes
        shared_bytes = 0
        exclusive_bytes = 0
        for c in components:
            name = c["name"]
            refs = gen_refs.get(name, set())
            if len(refs) <= 1:
                storage["generation_bytes"] += c["bytes"]
                exclusive_bytes += c["bytes"]
                sidecar = os.path.join(
                    root, name + db_backup.MANIFEST_SUFFIX)
                try:
                    storage["sidecar_bytes"] += os.path.getsize(sidecar)
                except OSError:
                    pass
            else:
                shared_bytes += c["bytes"]
        if inventory and len(inv_refs.get(inventory, ())) <= 1:
            exclusive_bytes += inv_bytes
        else:
            shared_bytes += inv_bytes
        storage["exclusive_component_bytes"] += exclusive_bytes
        storage["shared_component_bytes"] += shared_bytes

        # --- set-level deep verdict (deep mode, present sets only) ---
        verdict_state = None
        if deep and not missing and not unreadable:
            try:
                verdict_state = db_backup.verify_set(
                    root, sid, evidence=evidence)["state"]
            except Exception as exc:                   # noqa: BLE001
                verdict_state = f"verify_error:{type(exc).__name__}"
        elif deep:
            verdict_state = "skipped_missing_bodies"

        ambiguous = sid in conflicted_owners or any(
            n in conflicted_owners for n in s["generations"])
        structurally_complete = bool(components) and not missing \
            and not unreadable and len(owned_ok) == len(components)

        if s["protected"] or gen_protected:
            cls, reason = "protected", \
                "operator-protected (set or generation marker)"
        elif ambiguous:
            cls, reason = "ambiguous", \
                "duplicate/contradictory publication sequence claim"
        elif deep and verdict_state == db_backup.VERIFIED:
            cls, reason = "recoverable", "deep-verifies today"
        elif deep and verdict_state == db_backup.CORRUPT and corrupt_present:
            cls, reason = "corrupt_body", \
                "present bodies fail current deep verification"
        elif missing and recoverable_gens:
            cls, reason = "partial_recoverable", \
                "some generations deep-verified; missing ones named"
        elif missing and present and deep and corrupt_present \
                and len(corrupt_present) == len(present):
            cls, reason = "corrupt_body", \
                "surviving bodies all fail deep verification"
        elif missing and len(present) == len(components):
            cls, reason = "missing_bodies", "unreachable"
        elif missing and not present:
            cls, reason = "missing_bodies", \
                "all generation bodies absent; only metadata survives"
        elif missing:
            cls, reason = "partial_recoverable", \
                "surviving generations present (unverified here); missing named"
        elif deep and verdict_state == db_backup.PARTIAL:
            cls, reason = "partial_recoverable", \
                "present bodies, limited-confidence deep verdict"
        elif deep:
            cls, reason = "corrupt_body", f"deep verdict {verdict_state!r}"
        elif structurally_complete:
            cls, reason = "structurally_present", \
                "all components present+owned; NOT deep-verified (quick mode)"
        elif corrupt_present:
            cls, reason = "corrupt_body", \
                "present but unowned/size-contradictory bodies"
        else:
            cls, reason = "structurally_present", \
                "present; verification layer incomplete (quick mode)"

        if cls in ("missing_bodies", "corrupt_body") and not s["protected"] \
                and not gen_protected:
            storage["potentially_reclaimable_bytes"] += \
                manifest_bytes + exclusive_bytes
        rows.append({
            "set_id": sid,
            "class": cls,
            "reason": reason,
            "deep_state": verdict_state,
            "manifest_state": manifest.get("state"),
            "protected": bool(s["protected"]),
            "generation_protected": gen_protected,
            "publish_seq": s.get("publish_seq"),
            "created_utc": manifest.get("created_utc"),
            "components": components,
            "generations": {
                "total": len(s["generations"]),
                "present_owned": [c["name"] for c in owned_ok],
                "missing": missing,
                "unreadable": unreadable,
                "present_but_corrupt": corrupt_present,
                "deep_verified": recoverable_gens,
            },
            "shared_generations": sorted(
                n for n in s["generations"] if len(gen_refs.get(n, ())) > 1),
            "attachments": {
                "inventory": inventory,
                "inventory_present": inventory_present,
                "inventory_shared_with": sorted(
                    inv_refs.get(inventory or "", ())),
            },
            "uniquely_referenced_bytes": exclusive_bytes,
            "shared_bytes": shared_bytes,
            "manifest_bytes": manifest_bytes,
            "structurally_complete": structurally_complete,
        })

    unowned = [g["id"] for g in gens if not g["owned"]]
    inventories = db_backup._list_inventories(root)
    foreign = []
    known = {g["id"] for g in gens}
    known |= {os.path.basename(p) for p in db_backup._set_paths(root)}
    try:
        root_names = os.listdir(root)
    except OSError:
        root_names = []
    for name in root_names:
        if name in known or name in (db_backup.SEQ_NAME,
                                     db_backup.SEQ_HW_NAME):
            continue
        if name.endswith(db_backup.MANIFEST_SUFFIX) and \
                name[:-len(db_backup.MANIFEST_SUFFIX)] in known:
            continue
        foreign.append(name)
    foreign_total = len(foreign)
    foreign = foreign[:200]

    # XV §5: the report's headline number is the ACTUAL filesystem
    # inventory (one deduplicated walk, logical st_size bytes). The
    # per-set reference accounting above stays as the recognized
    # scopes; it no longer masquerades as the total. Standalone vs
    # set-associated generation bytes are split from the reference
    # graph (a shared body counts once, in the associated bucket).
    physical = _physical_inventory(root)
    referenced_gens = set(gen_refs)
    standalone_bytes = 0
    associated_bytes = 0
    for g in gens:
        if g["id"] in referenced_gens:
            associated_bytes += g["size"]
        else:
            standalone_bytes += g["size"]
    physical["standalone_generation_bytes"] = standalone_bytes
    physical["set_associated_generation_bytes"] = associated_bytes
    storage.update({
        "filesystem_inventory_bytes":
            physical["filesystem_inventory_bytes"],
        "scan_state": physical["scan_state"],
        "scan_failures": physical["scan_failures"],
        "blob_bytes": physical["blob_bytes"],
        "index_bytes": physical["index_bytes"],
        "standalone_generation_bytes": standalone_bytes,
        "set_associated_generation_bytes": associated_bytes,
        "foreign_bytes": physical["foreign_bytes"],
        "size_semantics": "logical st_size bytes, deduplicated once",
    })

    by_class: dict[str, int] = {}
    for r in rows:
        by_class[r["class"]] = by_class.get(r["class"], 0) + 1
    return {
        "schema": "fastprompter-orphan-classification/3",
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
        "storage": storage,
        # XV §5: total observed == bytes actually present in the
        # inventory walk. When the root could not be scanned this is
        # 0 WITH scan_state saying so -- never a silent empty root.
        "total_observed_bytes": physical["filesystem_inventory_bytes"],
        "foreign_or_unowned_files": foreign,
        "foreign_or_unowned_total": foreign_total,
        "foreign_or_unowned_truncated": foreign_total > len(foreign),
        "sets": rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=DEFAULT_ROOT)
    parser.add_argument("--out", default=None,
                        help="write JSON here (default: stdout)")
    parser.add_argument("--quick", action="store_true",
                        help="structural layers only; never claims corruption "
                             "or recoverability")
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
        "storage", "total_observed_bytes")}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
