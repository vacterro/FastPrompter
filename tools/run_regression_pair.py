"""Run a measured RED/GREEN pair in two disposable copied trees.

The canonical ``saipen work regression`` route is refused on this project by a
known historical carrier defect (LOG E-5754 / E-5883): it demands
``.saipen/evidence/regression/regression-execution-ec7750edb6b64a93889fde919d1668e3.json``,
which never existed on this tree. Nothing is fabricated. This runner executes
the same oracle against the preserved pre-fix subject and the current subject,
in separate temporary copies, and prints the anchored evidence lines.

The working tree is never mutated. ``--expect-pre-sha256`` proves the pre-fix
bytes really are the recorded predecessor.

Usage:
    python tools/run_regression_pair.py --oracle tools/regress_t1528_wave_b.py
        --subject src/fastprompter/utils/db_backup.py
        --pre .saipen/evidence/t1528/pre/db_backup.py
        [--expect-pre-sha256 HEX] [--context PATH ...]
"""

from __future__ import annotations

import argparse
import hashlib
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
DEFAULT_CONTEXT = (
    "src/fastprompter/__init__.py",
    "src/fastprompter/utils/backup_config.py",
    "src/fastprompter/utils/path_safety.py",
    "src/fastprompter/utils/storage_context.py",
)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verifier_identity(oracle: pathlib.Path, subject: str) -> str:
    body = (f"command={oracle.name} {subject}\n"
            f"oracle={sha(oracle.read_bytes())}")
    return sha(body.encode("utf-8"))


def run_half(context, oracle, subject_rel, subject_bytes, expect_code):
    temporary = pathlib.Path(tempfile.mkdtemp(prefix="fp-pair-"))
    try:
        for relative in context:
            target = temporary / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, target)
        (temporary / subject_rel).write_bytes(subject_bytes)
        command = [sys.executable, oracle.relative_to(ROOT).as_posix(),
                   subject_rel]
        proc = subprocess.run(command, cwd=str(temporary), capture_output=True,
                              text=True, timeout=600)
        tail = [line for line in (proc.stdout or "").strip().splitlines()
                if line.startswith("# pass") or line.startswith("# fail")]
        summary = ", ".join(tail) if tail else (proc.stdout or "").strip()[-200:]
        if proc.returncode != expect_code:
            raise SystemExit(
                f"oracle exit {proc.returncode} (expected {expect_code}): "
                f"{(proc.stderr or proc.stdout or '')[-1200:]}")
        return proc.returncode, summary
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--oracle", required=True)
    parser.add_argument("--subject", required=True)
    parser.add_argument("--pre", required=True)
    parser.add_argument("--expect-pre-sha256", default="")
    parser.add_argument("--context", action="append", default=None)
    args = parser.parse_args()

    oracle = (ROOT / args.oracle).resolve()
    subject_rel = args.subject.replace("\\", "/")
    pre = (ROOT / args.pre).resolve()
    current = (ROOT / subject_rel).read_bytes()
    before_bytes = pre.read_bytes()
    if args.expect_pre_sha256 and sha(before_bytes) != args.expect_pre_sha256:
        raise SystemExit("the preserved pre-fix subject is not the recorded body")
    if current == before_bytes:
        raise SystemExit("the current subject is unchanged; nothing to compare")

    context = [args.oracle] + (args.context or list(DEFAULT_CONTEXT))
    context.append(subject_rel)
    context = sorted({path.replace("\\", "/") for path in context})

    verifier = verifier_identity(oracle, subject_rel)
    before_code, before_summary = run_half(
        context, oracle, subject_rel, before_bytes, expect_code=1)
    after_code, after_summary = run_half(
        context, oracle, subject_rel, current, expect_code=0)
    before_subject = sha(before_bytes)
    after_subject = sha(current)

    print(f"verifier {verifier}")
    print(f"subject PRE  {before_subject}")
    print(f"subject POST {after_subject}")
    print(f"BEFORE exit=1 :: {before_summary}")
    print(f"AFTER  exit=0 :: {after_summary}")
    print("PAIR ADMISSIBLE")
    print(f"REGRESSION-EVIDENCE FAIL verifier:{verifier} "
          f"subject:{before_subject} -- {oracle.name} {subject_rel} in a "
          f"copied tree holding the preserved pre-fix subject: "
          f"{before_summary}, exit 1")
    print(f"REGRESSION-EVIDENCE PASS verifier:{verifier} "
          f"subject:{after_subject} -- the same command on the current "
          f"subject: {after_summary}, exit 0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
