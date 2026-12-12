"""Measured oracle for T-1537 (Wave L): release-candidate acceptance runner.

The SAME script grades the pre-fix state (no runner: the packaged payload was
never held to its build input) and the current tool. It builds disposable
payload fixtures in Nuitka's flat format and requires the runner to:

  * exist and parse;
  * ACCEPT a payload that carries exactly the allowlisted, byte-identical
    audio of the staging input;
  * REJECT a payload that smuggles a ``_vault/`` sound beside it;
  * REJECT a payload whose allowlisted name carries swapped bytes;
  * report the runtime acceptance boundary instead of claiming readiness.

Usage: python tools/regress_t1537_candidate_acceptance.py tools/accept_release_candidate.py
"""

from __future__ import annotations

import ast
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

CHECKS: list[tuple[bool, str, str]] = []


def payload(entries: tuple[tuple[str, bytes], ...]) -> bytes:
    """Nuitka's flat payload: utf-16le name, u16 NUL, u64 size, data."""
    out = bytearray()
    for name, data in entries:
        out += name.encode("utf-16-le") + b"\x00\x00"
        out += struct.pack("<Q", len(data))
        out += data
    return bytes(out)


def wav(seed: int, size: int = 64) -> bytes:
    return b"RIFF" + bytes((i * 37 + seed) & 0xFF for i in range(size))


def check(name: str, function) -> None:
    try:
        ok, detail = function()
    except Exception as exc:  # noqa: BLE001 - a crash is a failed check
        ok, detail = False, f"{type(exc).__name__}: {exc}"
    CHECKS.append((bool(ok), name, str(detail)))


def run_runner(subject: Path, stage: Path, payload_file: Path) -> tuple[int, str]:
    proc = subprocess.run(
        [
            sys.executable,
            str(subject),
            "--stage",
            str(stage),
            "--payload-file",
            str(payload_file),
        ],
        capture_output=True,
        text=True,
    )
    return proc.returncode, (proc.stdout or proc.stderr or "").strip()


def main() -> int:
    subject = Path(sys.argv[1] if len(sys.argv) > 1 else "tools/accept_release_candidate.py")

    def present():
        if not subject.is_file():
            return False, "subject is absent (pre-fix state)"
        ast.parse(subject.read_text(encoding="utf-8"))
        return True, str(subject)

    check("the acceptance runner exists and parses", present)
    if not CHECKS[0][0]:
        return report()

    sandbox = Path(tempfile.mkdtemp(prefix="t1537-acceptance-"))
    stage = sandbox / "stage"
    sounds = stage / "src" / "fastprompter" / "sound"
    sounds.mkdir(parents=True)
    clean_bytes = wav(1)
    (sounds / "click.wav").write_bytes(clean_bytes)
    (stage / "sounds-redistributable.manifest").write_text("click.wav\n", encoding="utf-8")
    (stage / ".fastprompter-release-staging.json").write_text("{}\n", encoding="utf-8")

    clean = sandbox / "clean.payload"
    clean.write_bytes(payload((("sound/click.wav", clean_bytes),)))
    contaminated = sandbox / "contaminated.payload"
    contaminated.write_bytes(
        payload(
            (
                ("sound/click.wav", clean_bytes),
                ("sound/_vault/secret.wav", wav(2)),
            )
        )
    )
    swapped = sandbox / "swapped.payload"
    swapped.write_bytes(payload((("sound/click.wav", wav(3)),)))

    def accepted():
        code, out = run_runner(subject, stage, clean)
        return code == 0 and "PASS candidate acceptance" in out, f"exit={code} {out[:120]}"

    def rejected(tag: str, fixture: Path):
        def inner():
            code, out = run_runner(subject, stage, fixture)
            return (
                code == 1 and "FAIL candidate acceptance" in out,
                f"exit={code} {out[:160]}",
            )

        return inner

    def boundary():
        code, out = run_runner(subject, stage, sandbox / "absent.payload")
        return code == 2 and "absent" in out.lower(), f"exit={code} {out[:120]}"

    check("a clean allowlisted payload is ACCEPTED", accepted)
    check("a _vault sound in the payload is REJECTED", rejected("vault", contaminated))
    check("swapped bytes under an allowlisted name are REJECTED", rejected("swapped", swapped))
    check("an absent fixture fails closed with a named boundary", boundary)
    return report()


def report() -> int:
    passed = sum(1 for ok, _name, _detail in CHECKS if ok)
    failed = len(CHECKS) - passed
    for index, (ok, name, detail) in enumerate(CHECKS, 1):
        print(("ok" if ok else "not ok") + f" {index} - {name}")
        if not ok:
            print(f"# detail: {detail}")
    print(f"# tests {len(CHECKS)}")
    print(f"# pass {passed}")
    print(f"# fail {failed}")
    print("# skipped 0")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
