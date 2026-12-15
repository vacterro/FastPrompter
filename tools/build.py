"""Build the portable FastPrompter.exe with an explicit, recorded toolchain.

Usage:
    python tools/build.py [--upx on|off] [--expected-nuitka VERSION] [--allow-any-toolchain]

Determinism contract (0.8.68 release hardening):

- Nuitka is NEVER auto-installed; install the locked build environment with
  ``uv sync --group dev --extra build`` and re-run.
- The Nuitka version must equal the accepted pin (default 4.2.1); a different
  compiler refuses unless ``--allow-any-toolchain`` is passed and the override
  is recorded in the build report.
- UPX is OFF by default and only used when explicitly requested with
  ``--upx on`` (or FASTPROMPTER_UPX=on) AND present; the presence of an
  unrelated PATH executable never changes the release binary silently.

After a successful build, build/build_report.json records Python, Nuitka,
PyQt6, UPX policy/version, platform, and the EXE identity for the receipt.

The gate is two-sided. ``tools/verify_sound_allowlist.py`` runs before Nuitka
and answers "what would a push publish?"; ``tools/audit_release_artifact.py``
runs after and answers "what is actually inside this EXE?". A build whose
payload cannot be read, or whose audio differs from the vetted source tree,
exits non-zero and writes no passing report.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import platform
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_NUITKA_PIN = "4.2.1"
PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPORT_PATH = PROJECT_ROOT / "build" / "build_report.json"


def _version(package: str) -> str:
    try:
        return importlib.metadata.version(package)
    except importlib.metadata.PackageNotFoundError:
        return ""


def _require_nuitka(pin: str, allow_any: bool) -> str:
    if importlib.util.find_spec("nuitka") is None:
        raise SystemExit(
            "Nuitka is not installed in this environment. The build toolchain is "
            "explicit: run `uv sync --group dev --extra build` (Nuitka "
            f"{pin}) and re-run tools/build.py. Auto-install is disabled."
        )
    installed = _version("nuitka")
    if installed != pin and not allow_any:
        raise SystemExit(
            f"Nuitka {installed or 'unknown'} != accepted pin {pin}. "
            "Use the locked environment, or pass --allow-any-toolchain to "
            "override (recorded in the build report)."
        )
    return installed


def _upx_settings(mode: str) -> tuple[str, str]:
    if mode not in ("on", "off"):
        raise SystemExit(f"invalid UPX policy {mode!r}; expected on|off")
    if mode == "off":
        return "off", ""
    upx_bin = shutil.which("upx")
    if not upx_bin:
        raise SystemExit("UPX policy is ON but no upx executable was found in PATH")
    try:
        out = subprocess.run([upx_bin, "--version"], capture_output=True, text=True, timeout=20)
        first_line = (out.stdout or out.stderr).splitlines()[0] if (out.stdout or out.stderr) else "upx"
    except (OSError, subprocess.SubprocessError):
        first_line = "upx (version unreadable)"
    return "on", first_line


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_report(payload: dict) -> None:
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = REPORT_PATH.with_name(REPORT_PATH.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, REPORT_PATH)



def _require_artifact_reader() -> None:
    """Fail before the compile, not after it, when the gate cannot read a payload."""
    if importlib.util.find_spec("zstandard") is None:
        raise SystemExit(
            "zstandard is not installed in this environment, so the post-build "
            "artifact gate could not inspect the EXE it produces. Install the "
            "build extra (`uv sync --group dev --extra build`) and re-run."
        )


def _audit_artifact(exe: Path) -> bool:
    """Run the artifact gate on the built EXE; False means the build is rejected."""
    sys.path.insert(0, str(PROJECT_ROOT / "tools"))
    from audit_release_artifact import (
        UnreadableArtifact,
        audit_payload,
        payload_from_exe,
        sha256_file,
    )

    try:
        report = audit_payload(payload_from_exe(exe), PROJECT_ROOT)
    except UnreadableArtifact as exc:
        print(f"\n[ERROR] artifact gate could not read the payload: {exc}")
        return False
    if not report["ok"]:
        print(f"\n[ERROR] artifact gate rejected the build: {len(report['findings'])} finding(s)")
        for finding in report["findings"][:20]:
            detail = ", ".join(f"{k}={v}" for k, v in finding.items() if k != "kind")
            print(f"  {finding['kind']}: {detail}")
        return False
    print(f"artifact gate PASS: {report['audio_entries']} audio entries match the source tree "
          f"({sha256_file(exe)[:16]}...)")
    return True


def build_with_nuitka(upx_mode: str, pin: str, allow_any: bool) -> int:
    project_root = PROJECT_ROOT
    # A release must never carry a WAV the manifest does not name; this runs
    # before Nuitka so a stray third-party file cannot reach the EXE.
    tools_dir = str(project_root / "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    from verify_sound_allowlist import verify_sound_allowlist

    verify_sound_allowlist(project_root)
    _require_artifact_reader()
    nuitka_version = _require_nuitka(pin, allow_any)
    # Wave B: freeze the production-input identity the compilation is about to
    # consume. HEAD alone is not enough: an evidence-only commit after the
    # build must not invalidate it, and a production change must.
    import subject_identity as _si
    build_inputs = _si.build_input_identity(project_root)
    verification_inputs = _si.verification_input_identity(project_root)
    env_upx = os.environ.get("FASTPROMPTER_UPX", "").strip().lower()
    if env_upx and upx_mode == "off":
        upx_mode = env_upx
    upx_policy, upx_version = _upx_settings(upx_mode)

    print(f"Toolchain: Python {platform.python_version()}, Nuitka {nuitka_version}, "
          f"PyQt6 {_version('PyQt6') or 'unknown'}, UPX {upx_policy}")
    print("Starting Nuitka build for FastPrompter...")

    cmd = [sys.executable, "-m", "nuitka",
           "--include-package-data=tzdata", "FastPrompter.pyw"]
    if upx_policy == "on":
        cmd.append("--plugin-enable=upx")
        cmd.append(f"--upx-binary={shutil.which('upx')}")

    # RUST-001: the default build stays Python-only. A native-enabled build is
    # an explicit, reversible opt-in; it must never be produced silently.
    native_mode = os.environ.get("FASTPROMPTER_RUST_NATIVE", "").strip().lower() \
        in ("1", "on", "true", "yes")
    native_info = None
    if native_mode:
        # T-1555 Wave A: the artifact must be compiled from the CURRENT tree
        # and must embed that build-input identity. The wrapper freezes the
        # fingerprint before compilation, verifies the artifact against it and
        # writes the manifest only after the comparison succeeds. An installed
        # extension is never trusted on its own.
        manifest_path = project_root / "build" / "_native_build_identity.json"
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        build_result = subprocess.run(
            [sys.executable,
             str(project_root / "tools" / "native_build.py"),
             "--build",
             "--manifest-out", str(manifest_path),
             "--json"],
            cwd=str(project_root))
        if build_result.returncode != 0:
            return build_result.returncode
        try:
            native = importlib.import_module("fastprompter_native")
        except Exception as exc:                        # noqa: BLE001
            raise SystemExit(
                "FASTPROMPTER_RUST_NATIVE is on but fastprompter_native "
                f"cannot be imported: {exc}") from exc
        if getattr(native, "BACKEND_API", None) != 1:
            raise SystemExit(
                "fastprompter_native BACKEND_API is not the verified value 1")
        # T-1547: the artifact must satisfy the SAME admission contract the
        # runtime enforces, and a shipped extension must be a release build.
        # Proving it here keeps a debug .pyd out of a release EXE.
        project_src = str(project_root / "src")
        if project_src not in sys.path:
            sys.path.insert(0, project_src)
        from fastprompter.core import native_backend as _native_backend

        verdict = _native_backend._validate_native(native)
        if verdict is not None:
            raise SystemExit(
                "fastprompter_native failed runtime admission: "
                + json.dumps(verdict, sort_keys=True))
        if getattr(native, "BUILD_PROFILE", None) != "release":
            raise SystemExit(
                "fastprompter_native is not a release build; rebuild it with "
                "maturin develop --release before packaging")
        native_file = _native_backend._extension_file(native)
        if not native_file:
            raise SystemExit(
                "fastprompter_native has no resolvable extension file")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SystemExit(
                f"build identity manifest is unreadable: {exc}") from exc
        actual_sha = _native_backend._file_digest(native_file)
        if manifest.get("native_artifact_sha256") != actual_sha:
            raise SystemExit(
                "build identity manifest does not name the installed artifact")
        provenance = _native_backend._safe_provenance(native)
        if (provenance is None
                or provenance[0] != manifest.get("rust_sources_sha256")
                or provenance[1] != manifest.get("cargo_lock_sha256")
                or provenance[2] != manifest.get("toolchain_id")):
            raise SystemExit(
                "artifact build provenance does not match its manifest")
        native_info = dict(_native_backend._admission_snapshot(native))
        native_info.update({
            "file": os.path.basename(native_file) if native_file else None,
            "sha256": actual_sha,
            "build_identity_manifest":
                "fastprompter/_native_build_identity.json",
            "source_sha256": manifest.get("rust_sources_sha256"),
            "cargo_lock_sha256": manifest.get("cargo_lock_sha256"),
            "toolchain_id": manifest.get("toolchain_id"),
        })
        cmd.extend([
            "--include-module=fastprompter.core.hashtags",
            "--include-module=fastprompter.core.native_backend",
            "--include-package=fastprompter_native",
            "--include-data-file="
            f"{manifest_path}=fastprompter/_native_build_identity.json",
        ])
    else:
        # RUST-001: an installed extension must never leak into the default
        # Python-only artifact. Nuitka resolves the literal
        # importlib.import_module("fastprompter_native") at build time, so the
        # scanner must be told explicitly not to follow it.
        cmd.append("--nofollow-import-to=fastprompter_native")

    print("Running:", " ".join(cmd))
    env = dict(os.environ)
    env["PYTHONPATH"] = str(project_root / "src") + os.pathsep + env.get("PYTHONPATH", "")

    try:
        subprocess.run(cmd, check=True, env=env, cwd=str(project_root))
    except subprocess.CalledProcessError as exc:
        print(f"\n[ERROR] Build failed with exit code {exc.returncode}")
        return exc.returncode

    # T-1613: the pre-build snapshot only binds if the inputs stayed frozen for
    # the whole compilation. A change during the build means the artifact has
    # no honest identity to record.
    after_build_inputs = _si.build_input_identity(project_root)
    after_verification_inputs = _si.verification_input_identity(project_root)
    if (after_build_inputs.get("fingerprint") != build_inputs.get("fingerprint")
            or after_verification_inputs.get("fingerprint")
            != verification_inputs.get("fingerprint")):
        print("[ERROR] production inputs changed during the build; the "
              "artifact cannot be bound to the identity it was compiled from")
        return 1

    exe = project_root / "build" / "FastPrompter.exe"
    exe_info = {}
    if exe.is_file():
        exe_info = {
            "path": "build/FastPrompter.exe",
            "size": exe.stat().st_size,
            "sha256": _sha256(exe),
        }
        print(f"\n[SUCCESS] Build complete: FastPrompter.exe "
              f"({exe_info['size'] / 1048576:.1f} MB, sha256 {exe_info['sha256'][:16]}...)")
        # The allowlist above answered a source question. This answers the
        # artifact question: read the payload back out and require every audio
        # entry to be byte-identical to the vetted source tree. A build that
        # cannot be inspected is a failure, not a pass.
        if not _audit_artifact(exe):
            return 1

    report = {
        "schema_version": 1,
        "operation": "build_report",
        "recorded_at": datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "result": "BUILD_EXIT 0",
        "toolchain": {
            "python": platform.python_version(),
            "nuitka": nuitka_version,
            "nuitka_pin": pin,
            "nuitka_pin_enforced": not allow_any,
            "pyqt6": _version("PyQt6"),
            "upx_policy": upx_policy,
            "upx_version": upx_version,
            "platform": platform.platform(),
        },
        "exe": exe_info,
        "native_backend": "included" if native_mode else "python-only",
        "native": native_info,
        # Wave B: the artifact is bound to the inputs it was compiled from,
        # not to whatever HEAD happens to be when it is inspected later.
        "source_head": build_inputs.get("head") or "",
        "build_input_fingerprint": build_inputs.get("fingerprint"),
        "build_input_files": build_inputs.get("files"),
        "verification_input_fingerprint": verification_inputs.get("fingerprint"),
    }
    _write_report(report)
    print(f"Build report: {REPORT_PATH}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--upx", choices=("on", "off"), default="off")
    parser.add_argument("--expected-nuitka", default=DEFAULT_NUITKA_PIN)
    parser.add_argument("--allow-any-toolchain", action="store_true")
    args = parser.parse_args(argv)
    return build_with_nuitka(args.upx, args.expected_nuitka, args.allow_any_toolchain)


if __name__ == "__main__":
    sys.exit(main())
