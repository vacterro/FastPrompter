"""Measured oracle for T-1533 (V4 Wave G): capture states are truthful.

The SAME script grades the preserved pre-Wave-G db_backup.py and the current
one. Against the pre-fix module a source whose ``files`` path exists as a
non-directory (and a source that changed during attachment capture) still
produces a VERIFIED package that claims complete attachment coverage.
Against the fixed module every check is green.

Usage: python tools/regress_t1533_wave_g.py src/fastprompter/utils/db_backup.py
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

    ctx = install(create_sandbox("t1533-oracle"))
    base = os.path.join(ctx.root, "wave-g")
    data = os.path.join(base, "data")
    os.makedirs(data)
    active = os.path.join(data, "local_data_v15.db")
    make_db(active)
    with open(os.path.join(data, "files"), "w", encoding="utf-8") as handle:
        handle.write("not a directory")
    root = os.path.join(base, "gen")
    config = backup_config.BackupConfig(include_attachments=True,
                                        include_audio=False)
    info = db_backup.publish_set(active, cfg=config, root=root)
    with open(info["attachments"]["inventory"], encoding="utf-8") as handle:
        inventory = json.load(handle)

    checks = []

    def check(name, fn):
        try:
            ok, detail = fn()
        except Exception as exc:                       # noqa: BLE001
            checks.append((False, name, f"{type(exc).__name__}: {exc}"))
            return
        checks.append((bool(ok), name, detail))

    check("a non-directory files path is not a complete package",
          lambda: (info["state"] == db_backup.PARTIAL,
                   f"state={info['state']!r}"))

    check("the inventory records the failed scan",
          lambda: (inventory.get("capture_scope", {}).get("files_scan")
                   == "missing",
                   f"scope={inventory.get('capture_scope')!r}"))

    def coverage_is_not_claimed():
        item = next((value for value in info["coverage"]["items"]
                     if value["item"] == "attachments"), {})
        return (item.get("included") is False,
                f"attachments included={item.get('included')!r}")

    check("attachment coverage is not claimed without a capture",
          coverage_is_not_claimed)

    def mutation_detected():
        second_data = os.path.join(base, "data2")
        os.makedirs(os.path.join(second_data, "files"))
        second_active = os.path.join(second_data, "local_data_v15.db")
        make_db(second_active)
        real = db_backup.store_attachments

        def mutating(*args, **kwargs):
            result = real(*args, **kwargs)
            con = sqlite3.connect(second_active)
            try:
                con.execute("UPDATE temp_presets_v2 SET content='CHANGED' "
                            "WHERE slot=0")
                con.commit()
            finally:
                con.close()
            return result

        db_backup.store_attachments = mutating
        try:
            second_root = os.path.join(base, "gen2")
            second = db_backup.publish_set(second_active, cfg=config,
                                           root=second_root)
        finally:
            db_backup.store_attachments = real
        consistency = second["manifest_data"].get("capture_consistency") or {}
        return (second["state"] == db_backup.PARTIAL
                and consistency.get("consistent") is False,
                f"state={second['state']!r} consistency={consistency!r}")

    check("a source change during attachment capture is detected",
          mutation_detected)

    def coherent_still_verified():
        third_data = os.path.join(base, "data3")
        os.makedirs(os.path.join(third_data, "files"))
        with open(os.path.join(third_data, "files", "a.txt"), "wb") as handle:
            handle.write(b"body")
        third_active = os.path.join(third_data, "local_data_v15.db")
        make_db(third_active)
        third = db_backup.publish_set(third_active, cfg=config,
                                      root=os.path.join(base, "gen3"))
        consistency = third["manifest_data"].get("capture_consistency") or {}
        return (third["state"] == db_backup.VERIFIED
                and consistency.get("consistent") is True,
                f"state={third['state']!r} consistency={consistency!r}")

    check("a coherent capture is still complete", coherent_still_verified)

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
        print("usage: regress_t1533_wave_g.py <subject db_backup.py>",
              file=sys.stderr)
        return 2
    return run(sys.argv[1])


if __name__ == "__main__":
    raise SystemExit(main())
