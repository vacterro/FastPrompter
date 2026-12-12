"""Measured oracle for T-1529 (V4 Wave C): the inventory is bound to the commit.

The SAME script grades the preserved pre-Wave-C db_backup.py and the current
one. Against the pre-fix module a member can be removed from the inventory
(and the declared count rewritten) while the set still verifies and recovers
as a complete installation; against the fixed module every check is green.

Usage: python tools/regress_t1529_wave_c.py src/fastprompter/utils/db_backup.py
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys


def make_db(path):
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE temp_presets_v2 (category TEXT, slot INTEGER,"
                    " content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE archive_temp_presets_v2 (category TEXT,"
                    " slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("INSERT INTO temp_presets_v2 VALUES ('Code',0,'note')")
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

    ctx = install(create_sandbox("t1529-oracle"))
    base = os.path.join(ctx.root, "wave-c")
    data = os.path.join(base, "data")
    os.makedirs(os.path.join(data, "files"))
    active = os.path.join(data, "local_data_v15.db")
    make_db(active)
    with open(os.path.join(data, "files", "a.txt"), "wb") as handle:
        handle.write(b"attachment body")
    root = os.path.join(base, "gen")
    info = db_backup.publish_set(
        active, cfg=backup_config.BackupConfig(include_attachments=True),
        root=root)

    inv_path = info["attachments"]["inventory"]
    with open(inv_path, encoding="utf-8") as handle:
        inv = json.load(handle)
    inv["files"].pop("files/a.txt")
    inv["file_count"] = len(inv["files"])
    with open(inv_path, "w", encoding="utf-8") as handle:
        json.dump(inv, handle, indent=2)
    with open(info["manifest"], encoding="utf-8") as handle:
        manifest = json.load(handle)
    manifest["attachments"]["file_count"] = len(inv["files"])
    with open(info["manifest"], "w", encoding="utf-8") as handle:
        json.dump(manifest, handle, indent=2)

    checks = []

    def check(name, fn):
        try:
            ok, detail = fn()
        except Exception as exc:                       # noqa: BLE001
            checks.append((False, name, f"{type(exc).__name__}: {exc}"))
            return
        checks.append((bool(ok), name, detail))

    check("the published package verified before the member was removed",
          lambda: (info["state"] == db_backup.VERIFIED,
                   f"state={info['state']!r}"))

    def not_verified():
        verdict = db_backup.verify_set(root, info["set_id"], deep=True)
        return (verdict["state"] != db_backup.VERIFIED
                and verdict.get("database_ready") is False,
                f"state={verdict['state']!r} "
                f"database_ready={verdict.get('database_ready')!r}")

    check("a silently removed member invalidates the set", not_verified)

    def names_the_binding():
        verdict = db_backup.verify_set(root, info["set_id"], deep=True)
        return (any("binding" in p or "member digest" in p or "members" in p
                    for p in verdict["problems"]),
                f"problems={verdict['problems'][:3]!r}")

    check("the verdict names the violated identity", names_the_binding)

    def recovery_refused():
        target = os.path.join(base, "clean", "data")
        try:
            db_backup.recover_set(root, info["set_id"], target)
        except db_backup.BackupRefused as exc:
            return (True, f"refused: {exc.code}")
        except Exception as exc:                       # noqa: BLE001
            return (True, f"refused: {type(exc).__name__}")
        return (False, "recover_set returned a success verdict")

    check("the incomplete set cannot be recovered as an installation",
          recovery_refused)

    def absent_after_refusal():
        target = os.path.join(base, "clean", "data")
        exists = os.path.isfile(os.path.join(target, "files", "a.txt"))
        entries = os.listdir(target) if os.path.isdir(target) else []
        return (not exists and not entries,
                f"a.txt={exists!r} entries={entries[:3]!r}")

    check("the refused recovery leaves the target untouched", absent_after_refusal)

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
        print("usage: regress_t1529_wave_c.py <subject db_backup.py>",
              file=sys.stderr)
        return 2
    return run(sys.argv[1])


if __name__ == "__main__":
    raise SystemExit(main())
