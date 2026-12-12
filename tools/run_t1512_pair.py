"""T-1512 RED/GREEN pair against the preserved pre-fix subject.

The canonical ``saipen work regression`` route is refused on this project by a
known historical carrier defect (see LOG E-5754 / E-5883): it demands
``.saipen/evidence/regression/regression-execution-ec7750edb6b64a93889fde919d1668e3.json``,
which never existed on this tree. Nothing is fabricated here. Instead the same
subject/oracle pair is executed directly:

1. hash the oracle and the post-fix subject;
2. swap the preserved pre-fix subject bytes in, run the oracle, expect FAIL;
3. restore the exact post-fix bytes (hash-verified), run the oracle, expect PASS.

Usage: .venv/Scripts/python.exe tools/run_t1512_pair.py
"""

import hashlib
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
PRE = ROOT / ".saipen" / "evidence" / "pre" / "t1512"
ORACLE = ROOT / "tests" / "test_codex_cli_missing_t1512.py"
SUBJECT = {
    ROOT / "src" / "fastprompter" / "core" / "usage_limits" / "providers" / "_codex_probe.py":
        PRE / "_codex_probe.py",
    ROOT / "src" / "fastprompter" / "core" / "usage_limits" / "providers" / "codex.py":
        PRE / "codex.py",
}


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def run() -> tuple[int, str]:
    proc = subprocess.run(
        [str(ROOT / ".venv" / "Scripts" / "python.exe"), "-m", "pytest",
         "tests/test_codex_cli_missing_t1512.py", "-q", "-p", "no:randomly"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=300,
    )
    tail = [line for line in (proc.stdout or "").strip().splitlines() if line.strip()]
    return proc.returncode, (tail[-1] if tail else "")


def main() -> int:
    current = {path: path.read_bytes() for path in SUBJECT}
    oracle_hash = sha(ORACLE.read_bytes())
    post_hash = sha(b"".join(current[path] for path in SUBJECT))
    pre_bytes = {path: PRE.joinpath(PRE_NAME).read_bytes()
                 for path, PRE_NAME in
                 ((p, pre.name) for p, pre in SUBJECT.items())}
    pre_hash = sha(b"".join(pre_bytes[path] for path in SUBJECT))

    print(f"verifier {oracle_hash}")
    print(f"subject PRE  {pre_hash}")
    print(f"subject POST {post_hash}")

    try:
        for path, data in pre_bytes.items():
            path.write_bytes(data)
        before_code, before_tail = run()
        print(f"BEFORE exit={before_code} :: {before_tail}")
    finally:
        for path, data in current.items():
            path.write_bytes(data)
        restored = all(sha(path.read_bytes()) == sha(current[path]) for path in SUBJECT)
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
