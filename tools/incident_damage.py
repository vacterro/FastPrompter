"""Damage analysis: compare the live store against the last rich generation and
report, per category, what is missing and how much of it is recoverable.

Read-only. Produces a JSON picture plus a human-readable Markdown report.

Usage:
    python tools/incident_damage.py --live LIVE.db --baseline BASE.db --out DIR
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict

FIXTURE_Y = re.compile(r"^other \d+ y{40}$")
FIXTURE_X = re.compile(r"^line \d+ x{40}$")


def classify(text):
    if text is None or not text.strip():
        return "empty"
    lines = text.split("\n")
    ne = sum(1 for ln in lines if ln.strip())
    y = sum(1 for ln in lines if FIXTURE_Y.match(ln))
    x = sum(1 for ln in lines if FIXTURE_X.match(ln))
    if ne and (y + x) == ne and (y + x) >= 20:
        return "fixture"
    return "legitimate"


def open_ro(p):
    con = sqlite3.connect(pathlib.Path(p).resolve().as_uri() + "?mode=ro",
                          uri=True, timeout=30.0)
    con.execute("PRAGMA query_only=ON")
    return con


def load(p):
    con = open_ro(p)
    try:
        ident = {}
        for cat, arch, slot, sid in con.execute(
                "SELECT category,is_archive,slot,silo_id FROM silo_identity_v1"):
            ident[sid] = (cat, int(arch), int(slot))
        slots = {}
        for table, arch in (("temp_presets_v2", 0), ("archive_temp_presets_v2", 1)):
            for cat, slot, content in con.execute(
                    f'SELECT category,slot,content FROM "{table}"'):
                slots[(cat, arch, int(slot))] = content or ""
        return ident, slots
    finally:
        con.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", required=True)
    ap.add_argument("--baseline", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    live_ident, live_slots = load(args.live)
    base_ident, base_slots = load(args.baseline)

    live_by_id = {}
    for key, text in live_slots.items():
        sid = live_ident.get(key)
        if sid:
            live_by_id[sid] = (key, text)

    missing = []
    for sid, (cat, arch, slot) in base_ident.items():
        text = base_slots.get((cat, arch, slot), "")
        cls = classify(text)
        if cls != "legitimate":
            continue
        if sid in live_by_id:
            lkey, ltext = live_by_id[sid]
            if classify(ltext) == "legitimate":
                continue
            missing.append({
                "status": "emptied", "silo_id": sid, "category": cat,
                "is_archive": bool(arch), "slot": slot,
                "chars": len(text), "live_chars": len(ltext or ""),
            })
        else:
            missing.append({
                "status": "identity_missing", "silo_id": sid, "category": cat,
                "is_archive": bool(arch), "slot": slot, "chars": len(text),
                "live_chars": None,
            })

    by_cat = defaultdict(lambda: {"emptied": 0, "identity_missing": 0,
                                  "chars": 0})
    for m in missing:
        e = by_cat[m["category"]]
        e[m["status"]] += 1
        e["chars"] += m["chars"]

    # free slots per (category, archive) in live for safe re-import
    used = defaultdict(set)
    for cat, arch, slot in live_slots:
        used[(cat, arch)].add(slot)
    for sid, (cat, arch, slot) in live_ident.items():
        used[(cat, arch)].add(slot)

    report = {
        "schema": 1,
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "live": args.live,
        "baseline": args.baseline,
        "live_identities": len(live_ident),
        "baseline_identities": len(base_ident),
        "missing_total": len(missing),
        "missing_chars": sum(m["chars"] for m in missing),
        "by_category": dict(by_cat),
        "by_status": dict(Counter(m["status"] for m in missing)),
        "missing": sorted(missing, key=lambda m: -m["chars"]),
    }

    os.makedirs(args.out, exist_ok=True)
    with open(os.path.join(args.out, "damage-report.json"), "w",
              encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)

    lines = [
        "# FastPrompter incident damage report",
        "",
        f"Generated {report['created_utc']}",
        "",
        f"- Live stable identities: **{len(live_ident)}**",
        f"- Baseline stable identities: **{len(base_ident)}**",
        f"- Notes present in baseline but absent/emptied live: **{len(missing)}**",
        f"- Total characters at stake: **{sum(m['chars'] for m in missing):,}**",
        "",
        "## By category",
        "",
        "| Category | Emptied | Identity lost | Characters |",
        "|---|---:|---:|---:|",
    ]
    for cat, e in sorted(by_cat.items(), key=lambda kv: -kv[1]["chars"]):
        lines.append(f"| {cat} | {e['emptied']} | {e['identity_missing']} | "
                     f"{e['chars']:,} |")
    lines += ["", "## Largest affected notes", "",
              "| Category | Status | Chars | Silo id |", "|---|---|---:|---|"]
    for m in report["missing"][:25]:
        lines.append(f"| {m['category']} | {m['status']} | {m['chars']:,} | "
                     f"`{m['silo_id'][:16]}` |")
    lines += ["", "_Note contents are deliberately excluded from this report._", ""]

    md_path = os.path.join(args.out, "damage-report.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))

    print(json.dumps({k: v for k, v in report.items()
                      if k not in ("missing",)}, indent=2, ensure_ascii=False))
    print(f"\nreport: {md_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
