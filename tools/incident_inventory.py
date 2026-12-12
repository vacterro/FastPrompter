"""Read-only forensic inventory of a FastPrompter SQLite store.

Reports, per database, what the store actually holds: schema, tables, row counts,
profiles, categories and Silo slots -- plus detection of the known synthetic
fixture fingerprint.

Detection is fingerprint-based on the exact generator shape
(``other <int> <40 x 'y'>``), never on the presence of common words. Nothing is
written to the inspected database: the connection is opened mode=ro.

Usage:
    python tools/incident_inventory.py PATH [PATH ...] [--json OUT]
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sqlite3
import sys

# The exact fixture generator in tests/test_silo_home.py:
#   LONG2 = "\n".join("other %d %s" % (i, "y" * 40) for i in range(200))
FIXTURE_LINE = re.compile(r"^other \d+ y{40}$")
FIXTURE_LINE2 = re.compile(r"^line \d+ x{40}$")  # the LONG sibling fixture shape

SILO_TABLES = (
    "temp_presets_v2",
    "archive_temp_presets_v2",
    "silo_identity_v1",
    "silo_text_history_v1",
    "presets",
    "settings",
)


def open_ro(path: str) -> sqlite3.Connection:
    uri = pathlib.Path(path).resolve().as_uri() + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=30.0)
    con.execute("PRAGMA query_only = ON")
    return con


def table_names(con: sqlite3.Connection) -> list[str]:
    return [r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]


def count(con: sqlite3.Connection, table: str) -> int | None:
    try:
        return con.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
    except sqlite3.Error:
        return None


def fixture_stats(text: str | None) -> dict:
    """Classify one note body against the known synthetic generator shapes."""
    if not text:
        return {"lines": 0, "fixture_lines": 0, "fixture_lines_x": 0,
                "all_fixture": False, "sample": ""}
    lines = text.split("\n")
    y = sum(1 for ln in lines if FIXTURE_LINE.match(ln))
    x = sum(1 for ln in lines if FIXTURE_LINE2.match(ln))
    non_empty = sum(1 for ln in lines if ln.strip())
    return {
        "lines": len(lines),
        "non_empty": non_empty,
        "fixture_lines": y,
        "fixture_lines_x": x,
        "all_fixture": non_empty > 0 and (y + x) == non_empty,
        "sample": lines[0][:60] if lines else "",
    }


def inventory(path: str) -> dict:
    out: dict = {"path": path, "ok": False}
    try:
        out["size"] = pathlib.Path(path).stat().st_size
    except OSError as e:
        out["error"] = f"stat: {e}"
        return out
    try:
        con = open_ro(path)
    except sqlite3.Error as e:
        out["error"] = f"open: {e}"
        return out
    try:
        out["quick_check"] = con.execute("PRAGMA quick_check").fetchone()[0]
        tables = table_names(con)
        out["tables"] = tables
        out["row_counts"] = {t: count(con, t) for t in tables}

        # --- profiles -----------------------------------------------------
        profiles = []
        for t in tables:
            if t in ("profiles", "profile_registry"):
                try:
                    cols = [c[1] for c in con.execute(f'PRAGMA table_info("{t}")')]
                    profiles = [dict(zip(cols, r)) for r in
                                con.execute(f'SELECT * FROM "{t}"').fetchall()]
                except sqlite3.Error:
                    pass
        out["profiles"] = profiles

        # --- categories ---------------------------------------------------
        cats = []
        for t in tables:
            if "cat" in t.lower() and "order" in [c[1] for c in con.execute(
                    f'PRAGMA table_info("{t}")')]:
                try:
                    cols = [c[1] for c in con.execute(f'PRAGMA table_info("{t}")')]
                    cats = [dict(zip(cols, r)) for r in
                            con.execute(f'SELECT * FROM "{t}"').fetchall()]
                except sqlite3.Error:
                    pass
                break
        out["categories"] = cats

        # --- silo slots ---------------------------------------------------
        silo_report = {}
        for table in ("temp_presets_v2", "archive_temp_presets_v2",
                      "temp_presets", "archive_temp_presets"):
            if table not in tables:
                continue
            cols = [c[1] for c in con.execute(f'PRAGMA table_info("{table}")')]
            text_col = next((c for c in ("content", "text", "body") if c in cols), None)
            if not text_col:
                continue
            rows = con.execute(f'SELECT * FROM "{table}"').fetchall()
            entries = []
            contaminated = []
            for r in rows:
                d = dict(zip(cols, r))
                body = d.get(text_col)
                st = fixture_stats(body if isinstance(body, str) else None)
                entries.append({
                    "slot": d.get("slot", d.get("idx")),
                    "profile_id": d.get("profile_id"),
                    "cat": d.get("cat", d.get("category")),
                    "chars": len(body) if isinstance(body, str) else 0,
                    "fixture": st,
                })
                if st["fixture_lines"] or st["fixture_lines_x"]:
                    contaminated.append({"slot": d.get("slot", d.get("idx")),
                                         "profile_id": d.get("profile_id"),
                                         "fixture": st})
            silo_report[table] = {
                "rows": len(rows),
                "non_empty": sum(1 for e in entries if e["chars"] > 0),
                "contaminated": contaminated,
                "slots": entries,
            }
        out["silo_tables"] = silo_report

        # --- text history -------------------------------------------------
        hist = {}
        if "silo_text_history_v1" in tables:
            cols = [c[1] for c in con.execute('PRAGMA table_info("silo_text_history_v1")')]
            hist["columns"] = cols
            hist["rows"] = count(con, "silo_text_history_v1")
            hits = 0
            samples = []
            for r in con.execute("SELECT * FROM silo_text_history_v1").fetchall():
                d = dict(zip(cols, r))
                for key in ("after_content", "before_content", "content", "text"):
                    v = d.get(key)
                    if isinstance(v, str):
                        st = fixture_stats(v)
                        if st["fixture_lines"] or st["fixture_lines_x"]:
                            hits += 1
                            if len(samples) < 5:
                                samples.append({
                                    "silo_id": d.get("silo_id"),
                                    "rev": d.get("revision", d.get("rev")),
                                    "created": d.get("created_at", d.get("ts")),
                                    "fixture": st,
                                })
                            break
            hist["fixture_rows"] = hits
            hist["fixture_samples"] = samples
        out["text_history"] = hist

        out["ok"] = out.get("quick_check") == "ok"
    except sqlite3.Error as e:
        out["error"] = f"query: {e}"
    finally:
        con.close()
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--json")
    args = ap.parse_args()

    results = [inventory(p) for p in args.paths]
    for r in results:
        print(f"\n=== {r['path']}")
        print(f"    size={r.get('size')} quick_check={r.get('quick_check')} "
              f"ok={r['ok']}")
        if "error" in r:
            print(f"    ERROR {r['error']}")
            continue
        print(f"    profiles={len(r.get('profiles') or [])} "
              f"categories={len(r.get('categories') or [])}")
        for t, info in (r.get("silo_tables") or {}).items():
            print(f"    {t}: rows={info['rows']} non_empty={info['non_empty']} "
                  f"contaminated={len(info['contaminated'])}")
        th = r.get("text_history") or {}
        if th:
            print(f"    history rows={th.get('rows')} fixture_rows={th.get('fixture_rows')}")

    if args.json:
        with open(args.json, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=2)
        print(f"\nJSON: {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
