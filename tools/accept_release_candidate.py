"""Release-candidate acceptance runner (T-1537 Wave L).

ONE question, answered from artifact bytes and never from prose: does the
packaged candidate carry exactly the allowlisted, byte-identical audio its
build input names, or does it leak private/unlisted material? Runtime GUI
acceptance is a separate, environment-bounded question and is reported as
such -- this tool never claims readiness.

The positive-allowlist staging contract is the packaging boundary: the build
input is a staged tree whose sound folder holds exactly the WAVs named in
``sounds-redistributable.manifest``. The packaged payload audit reads the
finished artifact and holds it to that input; the allowlist gate asks the same
question of the source side. Both must pass.

Usage:
    python tools/accept_release_candidate.py --stage <staging-root> \
        --exe <candidate.exe> [--record acceptance.json]
    python tools/accept_release_candidate.py --stage <fixture-root> \
        --payload-file <payload.bin>

Exit codes: 0 = payload audit + allowlist PASS; 1 = rejected (a named
finding); 2 = tool failure / unreadable or absent input. A runtime acceptance
claim is NEVER made here.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
PROJECT_ROOT = TOOLS.parent

RUNTIME_BOUNDARY = (
    "packaged GUI acceptance needs a clean disposable Windows user/session/VM "
    "and a free writer mutex; the operator's live instance must not be "
    "terminated"
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _run(command: list[str]) -> tuple[int, str]:
    proc = subprocess.run(command, cwd=PROJECT_ROOT, capture_output=True, text=True)
    output = (proc.stdout or proc.stderr or "").strip()
    return proc.returncode, output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", required=True, help="staging tree the candidate was built from")
    parser.add_argument("--exe", help="built candidate EXE to audit")
    parser.add_argument("--payload-file", help="raw Nuitka payload fixture (red controls)")
    parser.add_argument("--record", help="write the acceptance record to this path")
    args = parser.parse_args(argv)

    stage = Path(args.stage).resolve()
    audit_tool = TOOLS / "audit_release_artifact.py"
    allowlist_tool = TOOLS / "verify_sound_allowlist.py"

    if bool(args.exe) == bool(args.payload_file):
        print("FAIL candidate acceptance: choose exactly one of --exe/--payload-file")
        return 2
    if not stage.is_dir():
        print(f"BOUNDARY candidate acceptance: staging tree is absent: {stage}")
        return 2

    audit_command = [sys.executable, str(audit_tool), "--root", str(stage)]
    candidate: dict = {}
    if args.exe:
        exe = Path(args.exe).resolve()
        if not exe.is_file():
            print(f"BOUNDARY candidate acceptance: artifact is absent: {exe} -- no readiness claim")
            return 2
        audit_command += ["--exe", str(exe)]
        candidate = {
            "path": str(exe),
            "sha256": _sha256_file(exe),
            "size": exe.stat().st_size,
            "version": (stage / "VERSION").read_text(encoding="utf-8").strip()
            if (stage / "VERSION").is_file()
            else None,
        }
    else:
        payload_file = Path(args.payload_file).resolve()
        if not payload_file.is_file():
            print(f"FAIL candidate acceptance: payload fixture is absent: {payload_file}")
            return 2
        audit_command += ["--payload-file", str(payload_file)]
        candidate = {"payload_file": str(payload_file)}

    audit_code, audit_output = _run(audit_command)
    allowlist_code, allowlist_output = _run(
        [sys.executable, str(allowlist_tool), "--root", str(stage)]
    )

    ok = audit_code == 0 and allowlist_code == 0
    record = {
        "schema_version": 1,
        "operation": "release_candidate_acceptance",
        "candidate": candidate,
        "staging_tree": str(stage),
        "payload_audit": {"exit": audit_code, "output": audit_output},
        "allowlist_gate": {"exit": allowlist_code, "output": allowlist_output},
        "runtime_acceptance": {"status": "NOT_ATTEMPTED", "boundary": RUNTIME_BOUNDARY},
        "readiness_claim": "NONE",
        "ok": ok,
    }
    if args.record:
        Path(args.record).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")

    if ok:
        print(f"PASS candidate acceptance: {audit_output} | {allowlist_output}")
        return 0
    print(f"FAIL candidate acceptance: audit_exit={audit_code} allowlist_exit={allowlist_code}")
    for line in (audit_output or allowlist_output).splitlines()[:12]:
        print("  " + line)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
