"""Measured oracle for T-1531 (V4 Wave E): checkpoint admission.

The SAME script grades the preserved pre-Wave-E db_backup.py and the current
one. Against the pre-fix module an explicit scope REPLACES the operation floor
(a mass-delete checkpoint accepts a database-only package), the checkpoint
never re-verifies the published bytes, and no source/storage binding is
recorded. Against the fixed module every check is green.

Usage: python tools/regress_t1531_wave_e.py src/fastprompter/utils/db_backup.py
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

    ctx = install(create_sandbox("t1531-oracle"))
    base = os.path.join(ctx.root, "wave-e")
    data = os.path.join(base, "data")
    os.makedirs(data)
    active = os.path.join(data, "local_data_v15.db")
    make_db(active)
    os.makedirs(os.path.join(data, "files"))
    with open(os.path.join(data, "files", "a.txt"), "wb") as handle:
        handle.write(b"attachment body")

    checks = []

    def check(name, fn):
        try:
            ok, detail = fn()
        except Exception as exc:                       # noqa: BLE001
            checks.append((False, name, f"{type(exc).__name__}: {exc}"))
            return
        checks.append((bool(ok), name, detail))

    def weakened_scope_refused():
        try:
            db_backup.checkpoint(
                active, "mass-delete",
                cfg=backup_config.BackupConfig(include_attachments=False),
                scope=["profile_databases"])
        except db_backup.CheckpointCoverage as exc:
            return ({"attachments", "local_files"} <= set(exc.missing),
                    f"missing={sorted(exc.missing)!r}")
        except Exception as exc:                       # noqa: BLE001
            return (False, f"wrong refusal {type(exc).__name__}: {exc}")
        return (False, "the weakened scope was accepted")

    check("an explicit scope cannot shrink the mass-delete floor",
          weakened_scope_refused)

    def strengthening_accepted():
        info = db_backup.checkpoint(
            active, "migration",
            cfg=backup_config.BackupConfig(include_attachments=True),
            scope=["attachments", "local_files"])
        required = set((info.get("checkpoint") or {}).get("required_items")
                       or ())
        return ({"profile_databases", "backup_configuration",
                 "attachments", "local_files"} <= required,
                f"required={sorted(required)!r}")

    check("an explicit scope can strengthen the migration floor",
          strengthening_accepted)

    def binding_recorded():
        info = db_backup.checkpoint(
            active, "restore",
            cfg=backup_config.BackupConfig(include_attachments=True))
        binding = info.get("checkpoint")
        if not isinstance(binding, dict):
            return (False, "no checkpoint binding was returned")
        with open(info["manifest"], encoding="utf-8") as handle:
            manifest = json.load(handle)
        ok = (binding.get("operation") == "restore"
              and os.path.abspath(binding.get("source_db", ""))
              == os.path.abspath(active)
              and binding.get("profile_ids") == [1]
              and binding.get("storage_root")
              and manifest.get("checkpoint") == binding)
        return (ok, f"binding={binding!r}")

    check("the checkpoint binds operation, source, profile and storage",
          binding_recorded)

    def current_bytes_required():
        real = db_backup.publish_set

        def corrupting(*args, **kwargs):
            info = real(*args, **kwargs)
            victim = info["generations"][0]["path"]
            stat = os.stat(victim)
            con = sqlite3.connect(victim)
            try:
                con.execute("UPDATE temp_presets_v2 SET content='EVIL' "
                            "WHERE slot=0")
                con.commit()
            finally:
                con.close()
            os.utime(victim, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            return info

        db_backup.publish_set = corrupting
        try:
            try:
                db_backup.checkpoint(
                    active, "mass-delete",
                    cfg=backup_config.BackupConfig(include_attachments=True))
            except db_backup.CheckpointCoverage:
                return (False, "refused for coverage, not verification")
            except Exception as exc:                   # noqa: BLE001
                return ("verify" in str(exc).lower()
                        or "actual bytes" in str(exc).lower(),
                        f"refused: {type(exc).__name__}: {exc}")
            return (False, "a package whose bytes changed was authorized")
        finally:
            db_backup.publish_set = real

    check("a checkpoint verifies the actual bytes, not a recorded status",
          current_bytes_required)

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
        print("usage: regress_t1531_wave_e.py <subject db_backup.py>",
              file=sys.stderr)
        return 2
    return run(sys.argv[1])


if __name__ == "__main__":
    raise SystemExit(main())
