"""Measured oracle for T-1532 (V4 Wave F): atomic, semantic recovery.

The SAME script grades the preserved pre-Wave-F db_backup.py and the current
one. Against the pre-fix module recover_set writes profiles sequentially: a
second-profile failure leaves the first profile in the destination, and a
recovered database whose content differs from the generation is accepted.
Against the fixed module every check is green.

Usage: python tools/regress_t1532_wave_f.py src/fastprompter/utils/db_backup.py
"""

from __future__ import annotations

import os
import sqlite3
import sys


def make_db(path, category, profile_id):
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE temp_presets_v2 (category TEXT, slot INTEGER,"
                    " content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE archive_temp_presets_v2 (category TEXT,"
                    " slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        con.execute("INSERT INTO temp_presets_v2 VALUES (?,0,'note')",
                    (category,))
        con.execute("INSERT INTO archive_temp_presets_v2 VALUES (?,0,'old')",
                    (category,))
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

    ctx = install(create_sandbox("t1532-oracle"))
    base = os.path.join(ctx.root, "wave-f")
    data = os.path.join(base, "data")
    os.makedirs(os.path.join(data, "files"))
    with open(os.path.join(data, "files", "a.txt"), "wb") as handle:
        handle.write(b"attachment")
    active = os.path.join(data, "local_data_v15.db")
    make_db(active, "Code", 1)
    make_db(os.path.join(data, "local_data_v15_p2.db"), "Text", 2)
    root = os.path.join(base, "gen")
    info = db_backup.publish_set(
        active, cfg=backup_config.BackupConfig(include_attachments=True),
        root=root)

    checks = []

    def check(name, fn):
        try:
            ok, detail = fn()
        except Exception as exc:                       # noqa: BLE001
            checks.append((False, name, f"{type(exc).__name__}: {exc}"))
            return
        checks.append((bool(ok), name, detail))

    check("the two-profile package verified",
          lambda: (info["state"] == db_backup.VERIFIED,
                   f"state={info['state']!r}"))

    def later_failure_leaves_target_untouched():
        target = os.path.join(base, "failure-target", "data")
        os.makedirs(os.path.dirname(target))
        os.makedirs(target)
        real = db_backup.recover_into_clean_installation

        def failing(path, staging, profile_id=1):
            if int(profile_id) == 2:
                raise RuntimeError("simulated second-profile failure")
            return real(path, staging, profile_id=profile_id)

        db_backup.recover_into_clean_installation = failing
        try:
            try:
                db_backup.recover_set(root, info["set_id"], target)
            except Exception:
                pass
            else:
                return (False, "recover_set returned success")
        finally:
            db_backup.recover_into_clean_installation = real
        entries = os.listdir(target)
        leftovers = [name for name in os.listdir(os.path.dirname(target))
                     if ".fp-recovery-" in name
                     or name.startswith(".fp-recovery-intent-")]
        return (not entries and not leftovers,
                f"entries={entries[:3]!r} leftovers={leftovers[:3]!r}")

    check("a later-profile failure leaves the destination untouched",
          later_failure_leaves_target_untouched)

    def semantic_mismatch_refused():
        target = os.path.join(base, "semantic-target", "data")
        os.makedirs(os.path.dirname(target))
        os.makedirs(target)
        real = db_backup.database_semantics

        def tampered(path):
            out = real(path)
            # The SOURCE generation is authentic; anything outside the package
            # (the staged copy, or the pre-fix destination) reads differently.
            if os.path.abspath(str(path)).startswith(os.path.abspath(root)):
                return out
            changed = dict(out)
            changed["normal_digest"] = "0" * 64
            return changed

        db_backup.database_semantics = tampered
        try:
            try:
                db_backup.recover_set(root, info["set_id"], target)
            except db_backup.BackupRefused:
                return (True, "refused")
            except Exception as exc:                   # noqa: BLE001
                return (False, f"wrong refusal {type(exc).__name__}: {exc}")
        finally:
            db_backup.database_semantics = real
        return (False, "a semantically different installation was accepted")

    check("a semantically different installation is refused",
          semantic_mismatch_refused)

    def clean_recovery_verifies():
        target = os.path.join(base, "clean-target", "data")
        result = db_backup.recover_set(root, info["set_id"], target)
        if not result.get("installation_verified"):
            return (False, "no installation acceptance was reported")
        expected = db_backup.database_semantics(
            os.path.join(root, info["generations"][0]["generation"]))
        actual = db_backup.database_semantics(
            os.path.join(target, "local_data_v15.db"))
        differences = db_backup._semantics_equal(expected, actual)
        return (not differences,
                f"differences={differences[:3]!r}")

    check("a clean recovery preserves the semantic content",
          clean_recovery_verifies)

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
        print("usage: regress_t1532_wave_f.py <subject db_backup.py>",
              file=sys.stderr)
        return 2
    return run(sys.argv[1])


if __name__ == "__main__":
    raise SystemExit(main())
