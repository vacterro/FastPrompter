"""Measured oracle for T-1536 (V4 Wave K): privacy membership validation.

The SAME script grades the pre-Wave-K stand-in (no validator) and the current
tool. It builds disposable classification/evidence fixtures, then asks the
subject to refuse an unclassified private payload, refuse an archive that
carries one, refuse a receipt path missing from the archive, and accept a
correctly classified and excluded tree.

Usage: python tools/regress_t1536_wave_k.py tools/audit_privacy_membership.py
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import zipfile


def write_rules(root, entries, patterns):
    saipen = os.path.join(root, ".saipen")
    os.makedirs(os.path.join(saipen, "evidence"), exist_ok=True)
    with open(os.path.join(saipen, "PRIVACY_CLASSIFICATION.json"), "w",
              encoding="utf-8") as handle:
        json.dump({"schema": 1, "kind": "test", "entries": entries}, handle)
    with open(os.path.join(saipen, "AUDAPACK_EXCLUDE.txt"), "w",
              encoding="utf-8") as handle:
        handle.write("\n".join(patterns) + "\n")


def run_tool(subject, root, *extra):
    command = [sys.executable, subject, "--root", root, *extra]
    proc = subprocess.run(command, cwd=root, capture_output=True, text=True)
    return proc.returncode, proc.stdout, proc.stderr


def run(subject):
    sandbox = os.getcwd()
    checks = []

    def check(name, fn):
        try:
            ok, detail = fn()
        except Exception as exc:                       # noqa: BLE001
            checks.append((False, name, f"{type(exc).__name__}: {exc}"))
            return
        checks.append((bool(ok), name, detail))

    def unclassified_refused():
        write_rules(sandbox, [], [])
        with open(os.path.join(sandbox, ".saipen", "evidence", "leak.db"),
                  "wb") as handle:
            handle.write(b"private")
        code, _out, _err = run_tool(subject, sandbox)
        return (code == 1, f"exit={code}")

    check("an unclassified private payload is refused", unclassified_refused)

    def classifying_makes_it_clean():
        path = ".saipen/evidence/leak.db"
        write_rules(sandbox, [{
            "path": path, "exclude_from_audit_export": True,
            "preserve": True}], [".saipen/evidence/**"])
        code, _out, _err = run_tool(subject, sandbox)
        return (code == 0, f"exit={code}")

    check("a classified and excluded tree passes", classifying_makes_it_clean)

    def archive_leak_refused():
        archive = os.path.join(sandbox, "leak.zip")
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr(".saipen/evidence/leak.db", b"private")
        code, _out, _err = run_tool(subject, sandbox, "--archive", archive,
                                    "--receipt",
                                    os.path.join(sandbox, "receipt.json"))
        return (code == 1, f"exit={code}")

    check("an archive carrying a private member is refused",
          archive_leak_refused)

    def receipt_gap_refused():
        archive = os.path.join(sandbox, "clean.zip")
        with zipfile.ZipFile(archive, "w") as bundle:
            bundle.writestr("docs/testing/Test-Cost-Report.md", b"report")
        receipt = os.path.join(sandbox, "receipt.json")
        with open(receipt, "w", encoding="utf-8") as handle:
            json.dump({"items": [
                {"path": "docs/testing/Test-Cost-Report.md"},
                {"path": "docs/testing/Test-Tiers-and-Cost-Policy.md"}]},
                handle)
        code, _out, _err = run_tool(subject, sandbox, "--archive", archive,
                                    "--receipt", receipt)
        return (code == 1, f"exit={code}")

    check("a receipt path missing from the archive is refused",
          receipt_gap_refused)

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
        print("usage: regress_t1536_wave_k.py <subject validator>",
              file=sys.stderr)
        return 2
    return run(sys.argv[1])


if __name__ == "__main__":
    raise SystemExit(main())
