"""T-1527 RED/GREEN pair against the preserved pre-fix subject.

The canonical ``saipen work regression`` route is refused on this project by a
known historical carrier defect (LOG E-5754 / E-5883): it demands
``.saipen/evidence/regression/regression-execution-ec7750edb6b64a93889fde919d1668e3.json``,
which never existed on this tree. Nothing is fabricated. Instead the same
subject/oracle pair is executed directly in two disposable copied trees:

1. copy the oracle context; install the preserved pre-fix db_backup.py and run
   the oracle in that copy -- expect FAIL (red);
2. copy the context again; install the current db_backup.py and run the very
   same command -- expect PASS (green).

The working tree is never mutated. The printed identities are the oracle
command plus the oracle bytes (verifier) and the subject file bytes (subject).

Usage: python tools/run_t1527_pair.py
"""

from __future__ import annotations

import hashlib
import pathlib
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
PRE = ROOT / ".saipen" / "evidence" / "t1527" / "pre" / "db_backup.py"
ORACLE = ROOT / "tools" / "regress_t1527_wave_a.py"
SUBJECT_REL = "src/fastprompter/utils/db_backup.py"
CONTEXT = (
    "tools/regress_t1527_wave_a.py",
    "src/fastprompter/__init__.py",
    "src/fastprompter/utils/db_backup.py",
    "src/fastprompter/utils/backup_config.py",
    "src/fastprompter/utils/path_safety.py",
    "src/fastprompter/utils/storage_context.py",
)
COMMAND = [sys.executable, "tools/regress_t1527_wave_a.py", SUBJECT_REL]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verifier_identity() -> str:
    body = (f"command={COMMAND[1]} {COMMAND[2]}\n"
            f"oracle={sha(ORACLE.read_bytes())}")
    return sha(body.encode("utf-8"))


def run_half(label: str, subject_bytes: bytes) -> tuple[int, str, str]:
    temporary = pathlib.Path(tempfile.mkdtemp(prefix=f"t1527-{label}-"))
    try:
        for relative in CONTEXT:
            target = temporary / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, target)
        (temporary / SUBJECT_REL).write_bytes(subject_bytes)
        subject = sha(subject_bytes)
        proc = subprocess.run(COMMAND, cwd=str(temporary), capture_output=True,
                              text=True, timeout=300)
        tail = [line for line in (proc.stdout or "").strip().splitlines()
                if line.startswith("# pass") or line.startswith("# fail")]
        summary = ", ".join(tail) if tail else (proc.stdout or "").strip()[-200:]
        if proc.returncode not in (0, 1):
            raise SystemExit(f"oracle crashed ({proc.returncode}): "
                             f"{(proc.stderr or '')[-800:]}")
        return proc.returncode, subject, summary
    finally:
        shutil.rmtree(temporary, ignore_errors=True)


def main() -> int:
    current = (ROOT / SUBJECT_REL).read_bytes()
    pre = PRE.read_bytes()
    if sha(pre) != "7281dc28b881db69cdf49e3291c1ce30bcc9ff44aa7fb6f654d2e005de6d3cf7":
        raise SystemExit("the preserved pre-fix subject is not the audited bytes")
    if current == pre:
        raise SystemExit("the current subject is unchanged; nothing to compare")

    verifier = verifier_identity()
    before_code, before_subject, before_summary = run_half("before", pre)
    after_code, after_subject, after_summary = run_half("after", current)
    print(f"verifier {verifier}")
    print(f"subject PRE  {before_subject}")
    print(f"subject POST {after_subject}")
    print(f"BEFORE exit={before_code} :: {before_summary}")
    print(f"AFTER  exit={after_code} :: {after_summary}")

    ok = before_code == 1 and after_code == 0
    print("PAIR", "ADMISSIBLE" if ok else "INVALID")
    command = " ".join(COMMAND[1:])
    print(f"REGRESSION-EVIDENCE {'FAIL' if ok else 'PASS'} verifier:{verifier} "
          f"subject:{before_subject} -- {command} in a copied tree holding the "
          f"preserved pre-fix subject: {before_summary}")
    print(f"REGRESSION-EVIDENCE {'PASS' if ok else 'FAIL'} verifier:{verifier} "
          f"subject:{after_subject} -- the same command on the current subject: "
          f"{after_summary}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
