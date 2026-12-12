"""Measured oracle for T-1527 (V4 Wave A): deep verification hashes the bytes.

The SAME script grades two subjects: the preserved pre-fix db_backup.py and the
current one. Against the pre-fix module a same-size, same-mtime, valid-SQLite
content change is reported VERIFIED (cached), so the checks go red; against the
fixed module the payload hash disagrees and every check is green.

Usage: python tools/regress_t1527_wave_a.py src/fastprompter/utils/db_backup.py

TAP is printed because the SAIPEN closed-contract runner parses an unambiguous
completed summary on stdout. Production storage is never touched: the scenario
runs inside a positively identified storage sandbox.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import sys


def sha256(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def make_db(path):
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE temp_presets_v2 (category TEXT, slot INTEGER,"
                    " content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE archive_temp_presets_v2 (category TEXT,"
                    " slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("INSERT INTO temp_presets_v2 VALUES ('Code',0,'AAAA')")
        con.execute("INSERT INTO settings VALUES ('profile_id','1')")
        con.commit()
    finally:
        con.close()


def run(subject_path):
    sys.path.insert(0, os.path.join(os.getcwd(), "src"))
    from fastprompter.utils import backup_config, db_backup
    from fastprompter.utils.storage_context import create_sandbox, install

    loaded = os.path.abspath(db_backup.__file__)
    wanted = os.path.abspath(subject_path)
    if os.path.normcase(loaded) != os.path.normcase(wanted):
        raise SystemExit(
            f"the imported module {loaded!r} is not the requested subject "
            f"{wanted!r}")

    ctx = install(create_sandbox("t1527-oracle"))
    base = os.path.join(ctx.root, "wave-a")
    data = os.path.join(base, "data")
    os.makedirs(data)
    active = os.path.join(data, "local_data_v15.db")
    make_db(active)
    root = os.path.join(base, "gen")
    info = db_backup.publish_set(
        active, cfg=backup_config.BackupConfig(include_attachments=True),
        root=root)
    path = info["generations"][0]["path"]
    stat = os.stat(path)
    before = sha256(path)

    con = sqlite3.connect(path)
    try:
        con.execute("UPDATE temp_presets_v2 SET content='BBBB' WHERE slot=0")
        con.commit()
    finally:
        con.close()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    after = sha256(path)

    checks = []

    def check(name, fn):
        try:
            ok, detail = fn()
        except Exception as exc:                       # noqa: BLE001
            checks.append((False, name, f"{type(exc).__name__}: {exc}"))
            return
        checks.append((bool(ok), name, detail))

    state = {"published": info["state"]}

    check("the same-size same-mtime witness really changed the bytes",
          lambda: (after != before
                   and os.path.getsize(path) == stat.st_size
                   and os.stat(path).st_mtime_ns == stat.st_mtime_ns,
                   "size/mtime preserved, sha changed"))

    check("a published set verifies before the alteration",
          lambda: (state["published"] == db_backup.VERIFIED,
                   f"state={state['published']!r}"))

    def generation_refused():
        verdict = db_backup.verify_generation(path, deep=True)
        return (verdict["state"] == db_backup.CORRUPT,
                f"state={verdict['state']!r} content_check="
                f"{verdict.get('content_check')!r}")

    check("deep generation verification refuses the altered payload",
          generation_refused)

    def set_refused():
        verdict = db_backup.verify_set(root, info["set_id"], deep=True)
        return (verdict["state"] == db_backup.CORRUPT,
                f"state={verdict['state']!r}")

    check("deep set verification refuses the altered generation", set_refused)

    def status_refused():
        health = db_backup.package_status(root, deep=True)
        return (health["healthy"] is False
                and health["state"] == db_backup.CORRUPT,
                f"healthy={health['healthy']!r} state={health['state']!r}")

    check("deep package status is not healthy", status_refused)

    def cached_is_historical():
        cached = db_backup.verify_generation(path, deep=True, use_cache=True)
        return (cached["state"] == getattr(
                    db_backup, "HISTORICALLY_VERIFIED", "HISTORICALLY_VERIFIED")
                and cached["state"] != db_backup.VERIFIED
                and cached.get("content_check") == "cached",
                f"state={cached['state']!r} "
                f"content_check={cached.get('content_check')!r}")

    check("a cached proof is historical and never current-verified",
          cached_is_historical)

    failed = [item for item in checks if not item[0]]
    print("TAP version 13")
    print(f"1..{len(checks)}")
    for index, (ok, name, detail) in enumerate(checks, 1):
        if ok:
            print(f"ok {index} - {name}")
        else:
            print(f"not ok {index} - {name}  # {detail}")
    print(f"# tests {len(checks)}")
    print(f"# pass {len(checks) - len(failed)}")
    print(f"# fail {len(failed)}")
    print("# skipped 0")
    print("# cancelled 0")
    return 0 if not failed else 1


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: regress_t1527_wave_a.py <subject db_backup.py>",
              file=sys.stderr)
        return 2
    return run(sys.argv[1])


if __name__ == "__main__":
    raise SystemExit(main())
