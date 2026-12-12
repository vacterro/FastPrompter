"""P0 recovery: build a FastPrompter recovery candidate from preserved stores.

Damage model established by forensic analysis of this incident: a test fixture
replaced the whole Code Silo list (``win.data["temp_presets"][:] = [...]``) and
the whole Code archive list (``archive_temp_presets[:] = [LONG, LONG2]``), which
truncated both lists and destroyed every note beyond them.

Recovery policy (conservative, evidence-anchored):

* live text that is legitimate is NEVER touched -- a backup can never win
  against newer legitimate content;
* a live slot holding the known synthetic fixture is replaced by the newest
  legitimate revision for that same slot;
* a live slot that is empty is restored from, in order of confidence:
    1. the exact text this store's own history recorded immediately before an
       emptying of that Silo (HIGH),
    2. legitimate content at the same (category, archive, slot) from the
       newest preserved generation (HIGH when the stable Silo identity at that
       slot still matches, MEDIUM when only the coordinates match);
* if the chosen text already exists live, the note was relocated, not lost,
  and nothing is written;
* every decision records source, timestamp, source hash, candidate hash and
  confidence; competing legitimate revisions are listed, never discarded.

Nothing is written to the live store. Sources are opened read-only; a store
needing hot-journal/WAL recovery is replayed on a scratch copy.

Usage:
    python tools/incident_recover.py --live SNAPSHOT.db \
        --source LABEL=PATH:RANK [--source ...] --out-dir DIR
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import shutil
import sqlite3
import sys
import time

FIXTURE_Y = re.compile(r"^other \d+ y{40}$")
FIXTURE_X = re.compile(r"^line \d+ x{40}$")

EMPTY = "empty"
ABSENT = "absent"
FIXTURE = "fixture"
LEGIT = "legitimate"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def classify(text) -> str:
    if text is None:
        return ABSENT
    if not text.strip():
        return EMPTY
    lines = text.split("\n")
    non_empty = sum(1 for ln in lines if ln.strip())
    y = sum(1 for ln in lines if FIXTURE_Y.match(ln))
    x = sum(1 for ln in lines if FIXTURE_X.match(ln))
    if non_empty and (y + x) == non_empty and (y + x) >= 20:
        return FIXTURE
    return LEGIT


def materialize(path: str, scratch: str, label: str) -> tuple[str, str]:
    """Return (readable_path, mode). Hot journals/WAL are replayed on a copy."""
    p = pathlib.Path(path)
    sidecars = [s for s in ("-journal", "-wal", "-shm")
                if os.path.exists(str(p) + s)]
    if not sidecars:
        return path, "direct"
    os.makedirs(scratch, exist_ok=True)
    dest = os.path.join(scratch, label + ".db")
    shutil.copy2(path, dest)
    for s in sidecars:
        shutil.copy2(str(p) + s, dest + s)
    con = sqlite3.connect(dest, timeout=30.0)
    try:
        con.execute("PRAGMA journal_mode = DELETE")
        con.execute("SELECT COUNT(*) FROM sqlite_master").fetchone()
    finally:
        con.close()
    for s in ("-journal", "-wal", "-shm"):
        try:
            os.remove(dest + s)
        except OSError:
            pass
    return dest, "replayed:" + ",".join(s.lstrip("-") for s in sidecars)


def open_ro(path: str) -> sqlite3.Connection:
    con = sqlite3.connect(pathlib.Path(path).resolve().as_uri() + "?mode=ro",
                          uri=True, timeout=30.0)
    con.execute("PRAGMA query_only = ON")
    return con


def load_store(path: str) -> dict:
    con = open_ro(path)
    try:
        tables = {r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        ident = {}
        if "silo_identity_v1" in tables:
            for cat, arch, slot, sid in con.execute(
                    "SELECT category, is_archive, slot, silo_id "
                    "FROM silo_identity_v1"):
                ident[(cat, int(arch), int(slot))] = sid
        slots = {}
        for table, arch in (("temp_presets_v2", 0), ("archive_temp_presets_v2", 1)):
            if table not in tables:
                continue
            for cat, slot, content in con.execute(
                    f'SELECT category, slot, content FROM "{table}"'):
                slots[(cat, arch, int(slot))] = content or ""
        # empty_transition[silo_id] = exact text present immediately before the
        # store recorded that Silo becoming empty
        empty_transition: dict[str, dict] = {}
        if "silo_text_history_v1" in tables:
            for sid, before, after, ts in con.execute(
                    "SELECT silo_id, before_content, after_content, timestamp "
                    "FROM silo_text_history_v1"):
                if classify(after) in (EMPTY, ABSENT) and \
                        classify(before) == LEGIT:
                    ts = float(ts or 0.0)
                    if sid not in empty_transition or \
                            ts > empty_transition[sid]["ts"]:
                        empty_transition[sid] = {"text": before, "ts": ts}
        return {"identity": ident, "slots": slots,
                "empty_transition": empty_transition}
    finally:
        con.close()


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", required=True)
    ap.add_argument("--source", action="append", default=[],
                    metavar="LABEL=PATH:RANK")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--scratch", default=None)
    ap.add_argument(
        "--operator-cutoff", default=None,
        help="epoch seconds; a note emptied after this moment is treated as a "
             "deliberate operator edit and is NOT restored (default: midnight "
             "UTC of today)")
    args = ap.parse_args()

    cutoff = args.operator_cutoff
    if cutoff is None:
        now = time.gmtime()
        cutoff = time.mktime(time.strptime(
            f"{now.tm_year}-{now.tm_mon:02d}-{now.tm_mday:02d}", "%Y-%m-%d"))
    cutoff = float(cutoff)
    print(f"operator-edit cutoff: {time.strftime('%Y-%m-%d %H:%M', time.localtime(cutoff))}")

    out_dir = args.out_dir
    os.makedirs(out_dir, exist_ok=True)
    scratch = args.scratch or os.path.join(out_dir, "_scratch")

    live = load_store(args.live)
    print(f"live: {len(live['slots'])} slots, "
          f"{len(live['empty_transition'])} emptying records")

    sources = []
    for spec in args.source:
        label, _, rest = spec.partition("=")
        sep = rest.rfind(":")
        path = rest[:sep] if sep > 2 else rest
        rank = rest[sep + 1:] if sep > 2 else "100"
        if not os.path.exists(path):
            print(f"  SKIP {label}: absent")
            continue
        try:
            usable, mode = materialize(path, scratch, label)
            store = load_store(usable)
        except Exception as e:                              # noqa: BLE001
            print(f"  ERROR {label}: {e}")
            continue
        store.update(label=label, path=path, rank=int(rank),
                     mtime=os.path.getmtime(path), mode=mode)
        sources.append(store)
        print(f"  {label}: {len(store['slots'])} slots, "
              f"{len(store['empty_transition'])} emptying records ({mode})")
    sources.sort(key=lambda s: s["rank"])

    live_hashes = {}
    for key, text in live["slots"].items():
        if classify(text) == LEGIT:
            live_hashes.setdefault(sha256_text(text), []).append(key)

    # ---- reference generation -------------------------------------------
    # The last known-good generation is the richest preserved store, not the
    # newest one: the daily/rolling backups copy the live database, so after an
    # incident they already carry the damage.
    def nonempty_counts(store):
        out = {}
        for key, text in store["slots"].items():
            if classify(text) == LEGIT:
                out[(key[0], key[1])] = out.get((key[0], key[1]), 0) + 1
        return out

    live_counts = nonempty_counts(live)
    reference = None
    for src in sources:
        src["_counts"] = nonempty_counts(src)
        src["_total"] = sum(src["_counts"].values())
        if reference is None or src["_total"] > reference["_total"] or (
                src["_total"] == reference["_total"]
                and src["mtime"] > reference["mtime"]):
            reference = src
    # a category may only be repaired where the reference generation is
    # genuinely richer: no net loss means nothing vanished there
    gated = set()
    if reference is not None:
        for key, n in reference["_counts"].items():
            if n > live_counts.get(key, 0):
                gated.add(key)
        print(f"reference generation: {reference['label']} "
              f"({reference['_total']} notes, mtime={reference['mtime']:.0f})")
        print(f"categories with a net loss: {sorted(gated)}")

    decisions = []
    to_write = []
    for key in sorted(live["slots"], key=lambda k: (k[0], k[1], k[2])):
        cat, is_arch, slot = key
        live_text = live["slots"][key]
        live_cls = classify(live_text)
        sid = live["identity"].get(key)
        entry = {"category": cat, "is_archive": bool(is_arch), "slot": slot,
                 "silo_id": sid, "live_class": live_cls,
                 "live_chars": len(live_text or "")}

        if live_cls == LEGIT:
            entry["decision"] = "keep_live"
            decisions.append(entry)
            continue

        if (cat, is_arch) not in gated:
            entry["decision"] = ("unrecoverable" if live_cls == FIXTURE
                                 else "leave_empty")
            entry["reason"] = ("this category is not net poorer than the "
                              "reference generation; nothing is auto-restored")
            decisions.append(entry)
            continue

        evidence = []

        # tier 1: this store's own record of the exact text that was there
        # immediately before the Silo became empty
        trans = live["empty_transition"].get(sid) if sid else None
        if trans and trans["ts"] >= cutoff:
            # The operator emptied this note TODAY, while working. Restoring
            # backup content here would silently undo a deliberate edit --
            # exactly what "do not replace newer legitimate content with older
            # backup content" forbids. It stays recoverable from the history
            # and the preview, just not automatic.
            entry["decision"] = "recently_cleared_skipped"
            entry["reason"] = (
                "emptied after the recovery cutoff; treated as a deliberate "
                "operator edit")
            entry["cleared_at"] = trans["ts"]
            decisions.append(entry)
            continue
        if trans:
            evidence.append({
                "text": trans["text"], "ts": trans["ts"], "source": "LIVE",
                "origin": "empty_transition", "confidence": "high",
            })

        # tier 2: legitimate content at the same coordinates in a preserved
        # generation, newest generation first
        for src in sources:
            text = src["slots"].get(key)
            if classify(text) != LEGIT:
                continue
            same_identity = src["identity"].get(key) == sid and sid is not None
            evidence.append({
                "text": text,
                "ts": max(src["mtime"], trans["ts"] if trans else 0.0),
                "source": src["label"], "origin": "slot",
                "confidence": "high" if same_identity else "medium",
            })

        # prefer the newest evidence, high confidence before medium
        evidence.sort(key=lambda e: (e["confidence"] == "high", e["ts"]),
                      reverse=True)
        chosen = evidence[0] if evidence else None

        if chosen is None:
            entry["decision"] = ("unrecoverable" if live_cls == FIXTURE
                                 else "leave_empty")
            entry["reason"] = "no legitimate revision in any preserved store"
            decisions.append(entry)
            continue

        digest = sha256_text(chosen["text"])
        if digest in live_hashes:
            entry.update({
                "decision": "already_present",
                "reason": "content exists live at another slot (relocated)",
                "live_at": [list(k) for k in live_hashes[digest]],
                "chosen_sha256": digest,
            })
            decisions.append(entry)
            continue

        variants = {}
        for e in evidence:
            variants.setdefault(sha256_text(e["text"]), e)

        entry.update({
            "decision": ("replace_fixture" if live_cls == FIXTURE
                         else "restore_emptied"),
            "chosen_source": chosen["source"],
            "chosen_origin": chosen["origin"],
            "confidence": chosen["confidence"],
            "chosen_ts": chosen["ts"],
            "chosen_chars": len(chosen["text"]),
            "chosen_sha256": digest,
            "competing_revisions": len(variants),
            "candidates": [
                {"source": e["source"], "origin": e["origin"],
                 "confidence": e["confidence"], "ts": e["ts"],
                 "chars": len(e["text"]), "sha256": sha256_text(e["text"])}
                for e in evidence[:6]
            ],
        })
        decisions.append(entry)
        table = "archive_temp_presets_v2" if is_arch else "temp_presets_v2"
        to_write.append({"table": table, "category": cat, "slot": slot,
                         "text": chosen["text"], "silo_id": sid,
                         "sha256": digest, "confidence": chosen["confidence"]})

    # ---- write candidate -------------------------------------------------
    cand_path = os.path.join(out_dir, "recovery_candidate.db")
    if os.path.exists(cand_path):
        os.remove(cand_path)
    shutil.copy2(args.live, cand_path)

    con = sqlite3.connect(cand_path)
    try:
        for w in to_write:
            con.execute(
                f'INSERT OR REPLACE INTO "{w["table"]}" '
                "(category, slot, content) VALUES (?,?,?)",
                (w["category"], w["slot"], w["text"]))
        # journal the restoration so the recovery is visible in-app history
        now = time.time()
        for w in to_write:
            con.execute(
                "INSERT INTO silo_text_history_v1 (silo_id, before_content, "
                "after_content, before_hash, after_hash, timestamp, reason) "
                "VALUES (?,?,?,?,?,?,?)",
                (w["silo_id"] or "unknown", "", w["text"], "", w["sha256"],
                 now, "incident-recovery-candidate"))
        con.commit()
        integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
        qcheck = con.execute("PRAGMA quick_check").fetchone()[0]
        norm = con.execute(
            "SELECT COUNT(*) FROM temp_presets_v2 WHERE TRIM(content)<>''"
        ).fetchone()[0]
        arch = con.execute(
            "SELECT COUNT(*) FROM archive_temp_presets_v2 WHERE TRIM(content)<>''"
        ).fetchone()[0]
        per_cat = {}
        for table, label in (("temp_presets_v2", "normal"),
                             ("archive_temp_presets_v2", "archive")):
            for cat, n in con.execute(
                    f'SELECT category, COUNT(*) FROM "{table}" '
                    "WHERE TRIM(content)<>'' GROUP BY category"):
                per_cat[f"{cat}/{label}"] = n
    finally:
        con.close()

    counts: dict[str, int] = {}
    for d in decisions:
        counts[d["decision"]] = counts.get(d["decision"], 0) + 1

    report = {
        "schema": 3,
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "live_snapshot": args.live,
        "live_snapshot_sha256": sha256_file(args.live),
        "candidate": cand_path,
        "candidate_sha256": sha256_file(cand_path),
        "candidate_integrity_check": integrity,
        "candidate_quick_check": qcheck,
        "candidate_nonempty_normal": norm,
        "candidate_nonempty_archive": arch,
        "candidate_nonempty_by_category": per_cat,
        "applied_recoveries": len(to_write),
        "counts": counts,
        "sources": [
            {"label": s["label"], "path": s["path"], "rank": s["rank"],
             "mtime": s["mtime"], "mode": s["mode"],
             "slots": len(s["slots"]),
             "emptying_records": len(s["empty_transition"])}
            for s in sources
        ],
        "decisions": decisions,
    }
    rep_path = os.path.join(out_dir, "recovery-report.json")
    with open(rep_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)

    print(f"\ncandidate: {cand_path}")
    print(f"integrity={integrity} quick={qcheck} applied={len(to_write)}")
    print(f"non-empty notes: normal={norm} archive={arch}")
    print(f"by category: {per_cat}")
    print(f"counts: {counts}")
    print(f"report: {rep_path}")
    return 0 if integrity == "ok" and qcheck == "ok" else 2


if __name__ == "__main__":
    sys.exit(main())
