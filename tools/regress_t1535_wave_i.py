"""Measured oracle for T-1535 (V4 Wave I): redundant verification is removed.

The SAME script grades the preserved pre-Wave-I db_backup.py and the current
one. Against the pre-fix module every prune re-hashes the same generations and
blobs and reports no evidence counters; against the fixed module one
transaction hashes each unique body once, reports its counters, and a second
transaction hashes again (no persistent stat trust cache).

Usage: python tools/regress_t1535_wave_i.py src/fastprompter/utils/db_backup.py
"""

from __future__ import annotations

import os
import sqlite3
import sys
import time

TIGHT = dict(keep_five_min_hours=0.0001, keep_hourly_hours=0.0001,
             keep_daily_days=0.0001, keep_weekly_weeks=0.0001,
             keep_monthly_months=0.0001)


def make_db(path, profile_id):
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE temp_presets_v2 (category TEXT, slot INTEGER,"
                    " content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE archive_temp_presets_v2 (category TEXT,"
                    " slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        for slot in range(20):
            con.execute("INSERT INTO temp_presets_v2 VALUES ('Code',?,?)",
                        (slot, "note " * 40))
        con.execute("INSERT INTO settings VALUES ('profile_id',?)",
                    (str(profile_id),))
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

    ctx = install(create_sandbox("t1535-oracle"))
    base = os.path.join(ctx.root, "wave-i")
    data = os.path.join(base, "data")
    os.makedirs(os.path.join(data, "files"))
    for index in range(60):
        with open(os.path.join(data, "files", f"f{index}.bin"), "wb") as handle:
            handle.write((f"body {index % 10} " * 20).encode())
    active = os.path.join(data, "local_data_v15.db")
    make_db(active, 1)
    make_db(os.path.join(data, "local_data_v15_p2.db"), 2)
    root = os.path.join(base, "gen")
    config = backup_config.BackupConfig(include_attachments=True,
                                        include_audio=False)
    sets = []
    for _index in range(3):
        sets.append(db_backup.publish_set(active, cfg=config, root=root))
        time.sleep(1.05)

    checks = []

    def check(name, fn):
        try:
            ok, detail = fn()
        except Exception as exc:                       # noqa: BLE001
            checks.append((False, name, f"{type(exc).__name__}: {exc}"))
            return
        checks.append((bool(ok), name, detail))

    def transaction_counters():
        result = db_backup.prune(
            root, backup_config.BackupConfig(**TIGHT),
            now=time.time() + 400 * 86400, dry_run=True)
        stats = result.get("evidence_stats") or {}
        return (stats.get("hashes", 0) > 0
                and stats.get("cache_hits", 0) > 0
                and stats.get("bytes", 0) > 0,
                f"stats={stats!r}")

    check("one transaction hashes each unique body once and reports it",
          transaction_counters)

    def no_persistent_trust():
        first = db_backup.prune(
            root, backup_config.BackupConfig(**TIGHT),
            now=time.time() + 400 * 86400, dry_run=True)
        second = db_backup.prune(
            root, backup_config.BackupConfig(**TIGHT),
            now=time.time() + 400 * 86400, dry_run=True)
        first_stats = first.get("evidence_stats") or {}
        second_stats = second.get("evidence_stats") or {}
        return (second_stats.get("hashes", 0) > 0
                and first_stats.get("bytes", 0) > 0
                and second_stats.get("bytes", 0) > 0,
                f"first={first_stats!r} second={second_stats!r}")

    check("a second transaction verifies again (no persistent cache)",
          no_persistent_trust)

    def corruption_still_detected():
        newest = sets[-1]["generations"][0]["path"]
        stat = os.stat(newest)
        con = sqlite3.connect(newest)
        try:
            con.execute("UPDATE temp_presets_v2 SET content='EVIL' WHERE slot=0")
            con.commit()
        finally:
            con.close()
        os.utime(newest, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        result = db_backup.prune(
            root, backup_config.BackupConfig(**TIGHT),
            now=time.time() + 400 * 86400)
        healthy = sets[0]["generations"][0]["path"]
        return (os.path.isfile(healthy)
                and any("verification" in refusal
                        for refusal in result["refusals"]),
                f"pruned={result.get('pruned')!r} "
                f"refusals={result['refusals'][:2]!r}")

    check("the optimization does not weaken corruption detection",
          corruption_still_detected)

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
        print("usage: regress_t1535_wave_i.py <subject db_backup.py>",
              file=sys.stderr)
        return 2
    return run(sys.argv[1])


if __name__ == "__main__":
    raise SystemExit(main())
