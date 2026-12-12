"""T-1511 RED/GREEN pair against the preserved pre-fix subject.

The canonical ``saipen work regression`` route is refused on this project by a
known historical-carrier defect (LOG E-5754 / E-5883): it demands
``.saipen/evidence/regression/regression-execution-ec7750edb6b64a93889fde919d1668e3.json``,
which never existed on this tree. Nothing is fabricated here. The same
subject/oracle pair is executed directly:

1. hash the oracle and the post-fix subject;
2. restore the pre-fix subject (tools/verified_baseline.py absent, pre-fix
   tools/test_impact.py and tools/audit_mechanism_ledger.py from
   ``.saipen/evidence/pre/t1511``), run the oracle, expect FAIL;
3. restore the exact post-fix bytes (hash-verified), run the oracle, expect
   PASS.

The oracle needs ``git`` on PATH: it drives a temporary repository.

Usage: .venv/Scripts/python.exe tools/run_t1511_pair.py
"""

import hashlib
import os
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
PRE = ROOT / ".saipen" / "evidence" / "pre" / "t1511"
ORACLE = ROOT / "tests" / "test_verified_baseline_t1511.py"
GIT_DIR = r"C:\Program Files\Git\cmd"

SUBJECT = {
    ROOT / "tools" / "test_impact.py": PRE / "test_impact.py",
    ROOT / "tools" / "audit_mechanism_ledger.py": PRE / "audit_mechanism_ledger.py",
    ROOT / "tools" / "verified_baseline.py": None,  # did not exist pre-fix
}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run() -> tuple[int, str]:
    env = dict(os.environ)
    env["PATH"] = GIT_DIR + os.pathsep + env.get("PATH", "")
    env.setdefault("QT_QPA_PLATFORM", "offscreen")
    proc = subprocess.run(
        [str(ROOT / ".venv" / "Scripts" / "python.exe"), "-m", "pytest",
         "tests/test_verified_baseline_t1511.py", "-q", "--tb=no",
         "-p", "no:randomly"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=900, env=env,
    )
    tail = [line for line in (proc.stdout or "").strip().splitlines() if line.strip()]
    return proc.returncode, (tail[-1] if tail else "")


def main() -> int:
    current = {path: (path.read_bytes() if path.is_file() else None) for path in SUBJECT}
    oracle_hash = sha(ORACLE.read_bytes())
    post_hash = sha(b"".join(
        current[path] if current[path] is not None else b"<absent>"
        for path in SUBJECT))
    pre_hash = sha(b"".join(
        (PRE / pre.name).read_bytes() if pre is not None else b"<absent>"
        for path, pre in SUBJECT.items()
        if pre is None or (PRE / pre.name).is_file()))

    print(f"verifier {oracle_hash}")
    print(f"subject PRE  {pre_hash}")
    print(f"subject POST {post_hash}")
    if pre_hash == post_hash:
        print("PAIR INVALID: pre-fix and post-fix subject bytes are identical")
        return 1

    try:
        for path, pre in SUBJECT.items():
            if pre is None:
                if path.exists():
                    path.unlink()
            else:
                path.write_bytes((PRE / pre.name).read_bytes())
        before_code, before_tail = run()
        print(f"BEFORE exit={before_code} :: {before_tail}")
    finally:
        for path, data in current.items():
            if data is None:
                if path.exists():
                    path.unlink()
            else:
                path.write_bytes(data)
        restored = all(
            (path.read_bytes() if path.is_file() else None) == data
            for path, data in current.items())
        print(f"restore verified: {restored}")
        if not restored:
            return 2

    after_code, after_tail = run()
    print(f"AFTER  exit={after_code} :: {after_tail}")

    ok = before_code != 0 and after_code == 0
    print("PAIR", "ADMISSIBLE" if ok else "INVALID")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
