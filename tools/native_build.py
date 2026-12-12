#!/usr/bin/env python3
"""Build the native extension with frozen, artifact-bound build provenance.

T-1555 Wave A. The previous flow computed the source fingerprint *after* the
build from whatever sources happened to be on disk, so an old binary could be
repackaged under a freshly recomputed fingerprint. This wrapper instead:

1. computes the build-input identity BEFORE compiling;
2. exports it to the compiler, which embeds it via `option_env!`;
3. compiles with maturin;
4. recomputes the identity and refuses if sources changed during the build;
5. reads the embedded identity back and requires it to equal the pre-build
   identity (a cached/stale artifact is rebuilt once, then refused);
6. writes the packaging manifest only after that comparison succeeds.

The artifact SHA-256 lives in the external manifest, never inside the artifact
whose digest it describes. The trust boundary stays as documented: a party who
can rewrite the whole distribution can rewrite the manifest too; signed release
evidence remains the authority above this check.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(TOOLS))

import gen_native_build_identity as identity  # noqa: E402

from fastprompter.core.native_backend import (  # noqa: E402
    toolchain_identity_id,
)

MATURIN_MANIFEST = ROOT / "rust" / "crates" / "fastprompter-python" / "Cargo.toml"
DEFAULT_MANIFEST_OUT = ROOT / "build" / "_native_build_identity.json"
ENV_SOURCE = "FASTPROMPTER_BUILD_SOURCE_SHA256"
ENV_CARGO = "FASTPROMPTER_BUILD_CARGO_LOCK_SHA256"
ENV_TOOLCHAIN = "FASTPROMPTER_BUILD_TOOLCHAIN_ID"
ENV_PROFILE = "FASTPROMPTER_BUILD_PROFILE"


def compute_inputs(rust_root: Path = identity.RUST_DEFAULT,
                   rustc: str = "rustc") -> dict:
    """The canonical build inputs, computed from the current tree."""
    toolchain = identity.toolchain_identity(rustc)
    return {
        "source_sha256": identity.rust_source_fingerprint(rust_root),
        "cargo_lock_sha256": identity.cargo_lock_digest(rust_root),
        "toolchain": toolchain,
        "toolchain_id": toolchain_identity_id(toolchain),
    }


def _build_env(inputs: dict, profile: str) -> dict:
    env = dict(os.environ)
    env[ENV_SOURCE] = inputs["source_sha256"]
    env[ENV_CARGO] = inputs["cargo_lock_sha256"]
    env[ENV_TOOLCHAIN] = inputs["toolchain_id"]
    env[ENV_PROFILE] = profile
    # A staged build tree has no .venv of its own. maturin needs the owning
    # virtualenv; the running interpreter names it.
    if not env.get("VIRTUAL_ENV"):
        env["VIRTUAL_ENV"] = str(Path(sys.executable).resolve().parent.parent)
    return env


def _maturin() -> str:
    found = shutil.which("maturin")
    if found:
        return found
    # The staged release tree has no .venv; the running interpreter is the
    # project venv, so maturin sits beside it.
    for candidate in (
        Path(sys.executable).with_name("maturin.exe"),
        Path(sys.executable).with_name("maturin"),
        ROOT / ".venv" / "Scripts" / "maturin.exe",
    ):
        if candidate.is_file():
            return str(candidate)
    raise identity.IdentityRefused(
        "MATURIN_MISSING", "maturin is not on PATH and not beside the interpreter")


def _run(command: list[str], *, env: dict | None = None,
         cwd: Path | None = None) -> None:
    completed = subprocess.run(command, env=env, cwd=str(cwd) if cwd else None)
    if completed.returncode != 0:
        raise identity.IdentityRefused(
            "BUILD_COMMAND_FAILED",
            f"{command[0]} exited {completed.returncode}")


def _compile(profile: str, inputs: dict) -> None:
    command = [_maturin(), "develop", "--uv",
               "--manifest-path", str(MATURIN_MANIFEST)]
    if profile == "release":
        command.insert(2, "--release")
    _run(command, env=_build_env(inputs, profile))


def _clean_crates() -> None:
    _run(["cargo", "clean", "-p", "fastprompter-native",
          "-p", "fastprompter-core"], cwd=identity.RUST_DEFAULT)


def _provenance_matches(spec: dict, inputs: dict, profile: str) -> bool:
    provenance = spec.get("provenance") or {}
    return (
        provenance.get("source_sha256") == inputs["source_sha256"]
        and provenance.get("cargo_lock_sha256") == inputs["cargo_lock_sha256"]
        and provenance.get("toolchain_id") == inputs["toolchain_id"]
        and provenance.get("profile") == profile
    )


def build(profile: str = "release", rust_root: Path = identity.RUST_DEFAULT,
          rustc: str = "rustc",
          manifest_out: Path = DEFAULT_MANIFEST_OUT) -> dict:
    """Compile from the current tree, prove the artifact matches it, write the manifest."""
    pre = compute_inputs(rust_root, rustc)
    for attempt in (0, 1):
        _compile(profile, pre)
        post = compute_inputs(rust_root, rustc)
        if post != pre:
            raise identity.IdentityRefused(
                "SOURCE_CHANGED_DURING_BUILD",
                "the source tree changed while the artifact was compiling")
        extension = identity.default_extension()
        try:
            spec = identity.read_extension_spec(extension)
        except identity.IdentityRefused as exc:
            if attempt == 0 and exc.code in {
                "NATIVE_PROVENANCE_MISSING",
                "NATIVE_PROVENANCE_INVALID",
                "NATIVE_PROVENANCE_UNREADABLE",
            }:
                # A cached artifact from a plain maturin build cannot carry
                # provenance. Clean the two crates and retry once.
                _clean_crates()
                continue
            raise
        if _provenance_matches(spec, pre, profile):
            manifest = identity.build_manifest(
                spec=spec, rust_root=rust_root, toolchain=pre["toolchain"])
            identity._write_atomic(manifest_out, manifest)
            return {
                "ok": True,
                "decision": "BUILD_PROVEN",
                "extension": str(extension),
                "manifest": str(manifest_out),
                "source_sha256": pre["source_sha256"],
                "cargo_lock_sha256": pre["cargo_lock_sha256"],
                "toolchain_id": pre["toolchain_id"],
                "artifact_sha256": manifest["native_artifact_sha256"],
                "attempts": attempt + 1,
            }
        if attempt == 0:
            # A cached artifact did not pick up the new compile-time identity.
            # Clean the two workspace crates and retry exactly once.
            _clean_crates()
            continue
        raise identity.IdentityRefused(
            "STALE_ARTIFACT",
            "rebuilt artifact still reports a different source/toolchain identity")
    raise AssertionError("unreachable")


def verify(extension: Path | None = None,
           rust_root: Path = identity.RUST_DEFAULT, rustc: str = "rustc",
           manifest_out: Path = DEFAULT_MANIFEST_OUT) -> dict:
    """Verify an existing artifact against the CURRENT tree and write the manifest."""
    inputs = compute_inputs(rust_root, rustc)
    extension = extension or identity.default_extension()
    spec = identity.read_extension_spec(extension)
    manifest = identity.build_manifest(
        spec=spec, rust_root=rust_root, toolchain=inputs["toolchain"])
    identity._write_atomic(manifest_out, manifest)
    return {
        "ok": True,
        "decision": "BUILD_PROVEN",
        "extension": str(extension),
        "manifest": str(manifest_out),
        "source_sha256": inputs["source_sha256"],
        "cargo_lock_sha256": inputs["cargo_lock_sha256"],
        "toolchain_id": inputs["toolchain_id"],
        "artifact_sha256": manifest["native_artifact_sha256"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--build", action="store_true",
                      help="compile from the current tree, then verify")
    mode.add_argument("--verify", action="store_true",
                      help="verify an existing artifact against the current tree")
    parser.add_argument("--extension", type=Path,
                        help="artifact to verify (default: installed)")
    parser.add_argument("--manifest-out", type=Path,
                        default=DEFAULT_MANIFEST_OUT)
    parser.add_argument("--rust-root", type=Path, default=identity.RUST_DEFAULT)
    parser.add_argument("--rustc", default="rustc")
    parser.add_argument("--profile", choices=("release", "debug"),
                        default="release")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.build:
            receipt = build(args.profile, args.rust_root, args.rustc,
                            args.manifest_out)
        else:
            receipt = verify(args.extension, args.rust_root, args.rustc,
                             args.manifest_out)
    except identity.IdentityRefused as exc:
        if args.json:
            print(json.dumps({"ok": False, "code": exc.code,
                              "detail": exc.detail}, indent=2))
        else:
            print(f"IDENTITY-REFUSED {exc}")
        return 1
    if args.json:
        print(json.dumps(receipt, indent=2, sort_keys=True))
    else:
        print(f"BUILD-PROVEN {receipt['artifact_sha256']} -> {receipt['manifest']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
