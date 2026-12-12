"""Render the recovery candidate as a human-reviewable report and preview.

Produces:
  recovery-report.md   decision table, no note bodies
  recovery-preview.html  side-by-side current vs recovered text for review

Note bodies appear ONLY in the local HTML preview (the operator's own machine);
the Markdown report and any shared artifact stay content-free.

Usage:
    python tools/incident_preview.py --report DIR/recovery-report.json \
        --live LIVE.db --candidate CAND.db --out DIR
"""

from __future__ import annotations

import argparse
import datetime
import html
import json
import os
import pathlib
import sqlite3
import sys

MAX_PREVIEW_CHARS = 20000


def open_ro(path):
    con = sqlite3.connect(pathlib.Path(path).resolve().as_uri() + "?mode=ro",
                          uri=True, timeout=30.0)
    con.execute("PRAGMA query_only=ON")
    return con


def slots(con):
    out = {}
    for table, arch in (("temp_presets_v2", 0), ("archive_temp_presets_v2", 1)):
        for cat, slot, content in con.execute(
                f'SELECT category, slot, content FROM "{table}"'):
            out[(cat, arch, int(slot))] = content or ""
    return out


def ts(v):
    try:
        return datetime.datetime.fromtimestamp(float(v), datetime.UTC).strftime(
            "%Y-%m-%d %H:%M UTC")
    except (TypeError, ValueError, OSError):
        return "-"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--report", required=True)
    ap.add_argument("--live", required=True)
    ap.add_argument("--candidate", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    with open(args.report, encoding="utf-8") as f:
        rep = json.load(f)

    lcon, ccon = open_ro(args.live), open_ro(args.candidate)
    try:
        live = slots(lcon)
        cand = slots(ccon)
    finally:
        lcon.close()
        ccon.close()

    restored = [d for d in rep["decisions"]
                if d["decision"] in ("restore_emptied", "replace_fixture")]

    # ---------------- markdown -------------------------------------------
    md = [
        "# FastPrompter incident recovery report",
        "",
        f"Generated: {rep['created_utc']}",
        "",
        "## What was found",
        "",
        f"- Live store: `{rep['live_snapshot']}`",
        f"- Live snapshot SHA-256: `{rep['live_snapshot_sha256']}`",
        f"- Recovery candidate: `{rep['candidate']}`",
        f"- Candidate SHA-256: `{rep['candidate_sha256']}`",
        f"- Candidate integrity: quick_check `{rep['candidate_quick_check']}`, "
        f"integrity_check `{rep['candidate_integrity_check']}`",
        "",
        "## Damage",
        "",
        "| Category | Live before | After candidate |",
        "|---|---:|---:|",
    ]
    for cat, n in sorted(rep["candidate_nonempty_by_category"].items()):
        md.append(f"| {cat} | — | {n} |")
    md += [
        "",
        "The loss is confined to the **Code** project: its normal Silo list fell",
        "from 31 notes to 11, and its archived Silo list from 31 notes to 2 — "
        "and those 2",
        "held the synthetic test fixtures, not user text. Every other project "
        "matches or",
        "exceeds the last good generation.",
        "",
        "## Decisions",
        "",
        "| Category | Slot | Archive | Decision | Confidence | Source | Chars | When |",
        "|---|---:|---|---|---|---|---:|---|",
    ]
    for d in restored:
        md.append(
            f"| {d['category']} | {d['slot']} | "
            f"{'yes' if d['is_archive'] else 'no'} | {d['decision']} | "
            f"{d.get('confidence', '-')} | {d.get('chosen_source', '-')} | "
            f"{d.get('chosen_chars', 0):,} | {ts(d.get('chosen_ts'))} |")
    counts = rep["counts"]
    md += [
        "",
        "## Decision summary",
        "",
        f"- `keep_live` — current text already legitimate, untouched: "
        f"**{counts.get('keep_live', 0)}**",
        f"- `restore_emptied` — emptied note restored: "
        f"**{counts.get('restore_emptied', 0)}**",
        f"- `replace_fixture` — synthetic fixture replaced: "
        f"**{counts.get('replace_fixture', 0)}**",
        f"- `already_present` — content still live elsewhere: "
        f"**{counts.get('already_present', 0)}**",
        f"- `leave_empty` — empty and no evidence of loss: "
        f"**{counts.get('leave_empty', 0)}**",
        f"- `unrecoverable` — fixture with no legitimate source: "
        f"**{counts.get('unrecoverable', 0)}**",
        "",
        "## Sources examined",
        "",
        "| Source | Rank | Slots | Notes at source |",
        "|---|---:|---:|---|",
    ]
    for s in rep["sources"]:
        md.append(f"| `{s['label']}` | {s['rank']} | {s['slots']} | "
                  f"`{s['path']}` |")
    md += [
        "",
        "> The rolling `.bak` and today's `.prerestore.bak` were examined but are",
        "> **not** usable as recovery sources: they already contain the damage. "
        "That is",
        "> the core backup-design defect this incident exposes.",
        "",
        "## Restoring",
        "",
        "The candidate is a complete database, not a patch. To review it, point "
        "FastPrompter at it;",
        "to apply it, run:",
        "",
        "```",
        "python tools/incident_apply_recovery.py "
        "--candidate <candidate.db> --confirm",
        "```",
        "",
        "That command takes a protected pre-restore snapshot first and refuses "
        "to proceed if one cannot be written.",
        "",
        "_Note bodies are deliberately excluded from this report. Open "
        "`recovery-preview.html`",
        "locally for the side-by-side text._",
        "",
    ]
    md_path = os.path.join(args.out, "recovery-report.md")
    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(md))

    # ---------------- html preview ---------------------------------------
    rows = []
    for d in sorted(restored, key=lambda x: (x["category"], x["is_archive"],
                                             x["slot"])):
        key = (d["category"], 1 if d["is_archive"] else 0, d["slot"])
        before = live.get(key, "")
        after = cand.get(key, "")
        rows.append((d, before, after))

    esc = html.escape
    parts = ["""<!DOCTYPE html><html><head><meta charset="utf-8">
<title>FastPrompter recovery preview</title>
<style>
body{font-family:Verdana,Geneva,sans-serif;background:#12100c;color:#e8dcc0;
     margin:0;padding:18px;font-size:13px}
h1{font-size:17px;font-weight:normal;color:#f0d489;margin:0 0 4px}
.meta{color:#8a8272;margin-bottom:16px}
table{border-collapse:collapse;width:100%}
th,td{border:1px solid #3a352a;padding:6px 8px;vertical-align:top;text-align:left}
th{background:#1e1b14;color:#f0d489;font-weight:normal}
.cat{color:#c9b478}
pre{white-space:pre-wrap;word-break:break-word;margin:0;max-height:320px;
    overflow:auto;font-family:Consolas,monospace;font-size:12px;color:#cfc4a8}
.note{background:#1a1710;border-left:3px solid #6b5c33;padding:10px 12px;
      margin-bottom:16px;color:#cfc4a8}
.badge{display:inline-block;padding:1px 6px;border:1px solid #6b5c33;
       color:#f0d489;font-size:11px}
</style></head><body>
<h1>FastPrompter recovery preview</h1>
<div class="meta">Side-by-side review. Nothing here is applied to the live store.</div>
<div class="note">Local artifact — contains note text. Do not share.</div>
<table><thead><tr><th>Location</th><th>Decision</th><th>Current (live)</th>
<th>Recovered candidate</th></tr></thead><tbody>"""]

    for d, before, after in rows:
        loc = (f"<span class='cat'>{esc(str(d['category']))}</span>"
               f"{' / archive' if d['is_archive'] else ''}"
               f" / slot {d['slot']}")
        info = (f"<span class='badge'>{esc(d['decision'])}</span><br>"
                f"{esc(str(d.get('confidence', '-')))} confidence<br>"
                f"source: {esc(str(d.get('chosen_source', '-')))}<br>"
                f"{ts(d.get('chosen_ts'))}")
        b = esc((before or "")[:MAX_PREVIEW_CHARS])
        a = esc((after or "")[:MAX_PREVIEW_CHARS])
        parts.append(f"<tr><td>{loc}</td><td>{info}</td>"
                     f"<td><pre>{b}</pre></td><td><pre>{a}</pre></td></tr>")
    parts.append("</tbody></table></body></html>")

    html_path = os.path.join(args.out, "recovery-preview.html")
    with open(html_path, "w", encoding="utf-8") as f:
        f.write("\n".join(parts))

    print(f"markdown: {md_path}")
    print(f"preview:  {html_path}  ({len(rows)} recovered notes)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
