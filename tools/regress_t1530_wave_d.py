"""Measured oracle for T-1530 (V4 Wave D): retention retires whole sets.

The SAME script grades the preserved pre-Wave-D db_backup.py and the current
one. Against the pre-fix module an expired two-profile set loses ONE database,
its sibling survives because the set now fails verification, yet the set
manifest and inventory are retired anyway -- leaving an orphan generation.
Against the fixed module every check is green.

Usage: python tools/regress_t1530_wave_d.py src/fastprompter/utils/db_backup.py
"""

from __future__ import annotations

import hashlib
import json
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
        con.execute("INSERT INTO temp_presets_v2 VALUES ('Code',0,?)",
                    (f"note {profile_id}",))
        con.execute("INSERT INTO settings VALUES ('profile_id',?)",
                    (str(profile_id),))
        con.commit()
    finally:
        con.close()


def sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def set_manifests(root):
    return sorted(name for name in os.listdir(root)
                  if name.startswith("db_set.") and name.endswith(".json"))


def read_manifest(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def orphan_generations(root, db_backup):
    claimed = set()
    for name in set_manifests(root):
        for entry in read_manifest(os.path.join(root, name))["generations"]:
            claimed.add(entry["generation"])
    return sorted(entry["id"] for entry in db_backup.list_generations(root)
                  if entry["id"] not in claimed)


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

    ctx = install(create_sandbox("t1530-oracle"))
    base = os.path.join(ctx.root, "wave-d")
    data = os.path.join(base, "data")
    os.makedirs(data)
    active = os.path.join(data, "local_data_v15.db")
    make_db(active, 1)
    make_db(os.path.join(data, "local_data_v15_p2.db"), 2)
    root = os.path.join(base, "gen")
    config = backup_config.BackupConfig(include_attachments=True,
                                        include_audio=False)
    sets = []
    for _index in range(4):
        sets.append(db_backup.publish_set(active, cfg=config, root=root))
        time.sleep(1.05)

    # Dry-run purity control before any destructive pass.
    def snapshot():
        state = {}
        for walk_base, _dirs, names in os.walk(root):
            for name in names:
                if name == ".fp-package.lock":
                    continue
                path = os.path.join(walk_base, name)
                state[os.path.relpath(path, root)] = sha(path)
        return state

    before = snapshot()
    dry = db_backup.prune(root, backup_config.BackupConfig(**TIGHT),
                          now=time.time() + 400 * 86400, dry_run=True)
    dry_pure = snapshot() == before and dry.get("dry_run") is True

    result = db_backup.prune(root, backup_config.BackupConfig(**TIGHT),
                             now=time.time() + 400 * 86400)
    surviving = set_manifests(root)
    retired = [info for info in sets
               if f"db_set.{info['set_id']}.json" not in surviving]

    checks = []

    def check(name, fn):
        try:
            ok, detail = fn()
        except Exception as exc:                       # noqa: BLE001
            checks.append((False, name, f"{type(exc).__name__}: {exc}"))
            return
        checks.append((bool(ok), name, detail))

    check("four complete two-profile sets were published",
          lambda: (all(info["state"] == db_backup.VERIFIED for info in sets),
                   f"states={[info['state'] for info in sets]!r}"))

    check("the dry run mutated nothing", lambda: (dry_pure, "files intact"))

    check("expiry retired at least one whole set",
          lambda: (bool(retired) and bool(surviving),
                   f"retired={len(retired)} surviving={len(surviving)}"))

    def no_orphans():
        orphans = orphan_generations(root, db_backup)
        return (orphans == [], f"orphans={orphans!r}")

    check("no generation is left without a readable owning set", no_orphans)

    def retired_sets_are_whole():
        problems = []
        for info in retired:
            for generation in info["generations"]:
                if os.path.exists(generation["path"]):
                    problems.append(generation["generation"])
            if os.path.exists(info["attachments"]["inventory"]):
                problems.append(os.path.basename(
                    info["attachments"]["inventory"]))
        return (not problems, f"left behind={problems[:3]!r}")

    check("every retired set retired every component it owned",
          retired_sets_are_whole)

    def survivors_verify():
        bad = []
        for name in surviving:
            set_id = name[len("db_set."):-len(".json")]
            verdict = db_backup.verify_set(root, set_id, deep=True)
            if verdict["state"] != db_backup.VERIFIED:
                bad.append((set_id, verdict["state"]))
        return (not bad, f"bad={bad!r}")

    check("every surviving set still verifies", survivors_verify)

    def no_false_success():
        # A generation reported as pruned must actually be gone, and its set
        # must not still claim it.
        problems = []
        for generation in result.get("pruned") or []:
            path = os.path.join(root, generation)
            if os.path.exists(path):
                problems.append(generation)
        return (not problems, f"pruned-but-present={problems[:3]!r}")

    check("no pruned generation is still present", no_false_success)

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
        print("usage: regress_t1530_wave_d.py <subject db_backup.py>",
              file=sys.stderr)
        return 2
    return run(sys.argv[1])


if __name__ == "__main__":
    raise SystemExit(main())
