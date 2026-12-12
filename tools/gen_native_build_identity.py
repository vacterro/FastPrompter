#!/usr/bin/env python3
"""Generate or check the packaged native build identity manifest.

T-1553 Wave B2. ``BUILD_IDENTITY`` is a nominal string: every build of one
product version shares it. This manifest adds the facts a packaged runtime
cannot invent -- the Rust source and Cargo.lock identity the artifact was
built from, the reviewed toolchain and PyO3 binding, and the artifact's own
SHA-256. The trusted build pipeline runs this tool after ``maturin build`` and
ships the JSON beside the ``fastprompter`` package; ``native_backend`` then
verifies the chain before importing the extension.

The manifest is authentication, not a signature: a party able to rewrite the
whole distribution can rewrite the manifest too. Signed release evidence and
the published EXE digest remain the authority above it.

Usage:
    python tools/gen_native_build_identity.py --extension PATH
    python tools/gen_native_build_identity.py --extension PATH --check

``--check`` recomputes the manifest from the current artifact and sources and
exits 1 when the existing output no longer matches (a stale source
fingerprint, a rebuilt artifact, a changed toolchain).
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import platform
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fastprompter.core.native_backend import (  # noqa: E402
    toolchain_identity_id,
)

RUST_DEFAULT = ROOT / "rust"
OUTPUT_DEFAULT = ROOT / "src" / "fastprompter" / "_native_build_identity.json"
VERSION_FILE = ROOT / "VERSION"
SKIP_DIRS = frozenset({"target", "reports", "__pycache__", ".mypy_cache"})
SOURCE_SUFFIXES = frozenset({".rs", ".toml", ".lock"})
HEX64_RE = re.compile(r"\A[0-9a-f]{64}\Z")
VERSION_RE = re.compile(r"\A(\d+)\.(\d+)\.(\d+)\Z")
SCHEMA_VERSION = 1


class IdentityRefused(RuntimeError):
    """A stable refusal: the artifact is not proven against these sources."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def _require(condition: bool, code: str, detail: str) -> None:
    if not condition:
        raise IdentityRefused(code, detail)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _hash_files(root: Path, files: list[Path]) -> str:
    digest = hashlib.sha256()
    for path in sorted(files):
        relative = path.relative_to(root).as_posix()
        data = path.read_bytes()
        digest.update(relative.encode("utf-8") + b"\0")
        digest.update(str(len(data)).encode("ascii") + b"\0")
        digest.update(data + b"\0")
    return digest.hexdigest()


def rust_source_fingerprint(rust_root: Path) -> str:
    """SHA-256 over every Rust source/build file, path- and content-bound."""
    files: list[Path] = []
    for directory, dirnames, filenames in os.walk(rust_root):
        dirnames[:] = sorted(name for name in dirnames
                             if name not in SKIP_DIRS)
        for name in filenames:
            path = Path(directory) / name
            if name == "Cargo.lock" or path.suffix in SOURCE_SUFFIXES:
                files.append(path)
    if not files:
        raise SystemExit(f"no Rust sources under {rust_root}")
    return _hash_files(rust_root, files)


def cargo_lock_digest(rust_root: Path) -> str:
    path = Path(rust_root) / "Cargo.lock"
    if not path.is_file():
        raise SystemExit(f"Cargo.lock missing at {path}")
    return _sha256_file(path)


def toolchain_identity(rustc: str = "rustc") -> dict:
    try:
        completed = subprocess.run(
            [rustc, "-vV"], capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"rustc -vV failed: {exc}") from exc
    fields: dict[str, str] = {}
    for line in completed.stdout.splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip()
    release = fields.get("release", "")
    if "nightly" in release:
        channel = "nightly"
    elif "beta" in release:
        channel = "beta"
    else:
        channel = "stable"
    return {
        "rustc": release or "unknown",
        "commit": fields.get("commit-hash", "unknown"),
        "host": fields.get("host", "unknown"),
        "channel": channel,
    }


def python_binding_identity(rust_root: Path, abi: str) -> dict:
    lock = (Path(rust_root) / "Cargo.lock").read_text(encoding="utf-8")
    match = re.search(
        r'\[\[package\]\]\nname = "pyo3"\nversion = "([^"]+)"', lock)
    return {
        "name": "pyo3",
        "version": match.group(1) if match else "unknown",
        "abi": abi,
        "python": platform.python_version(),
    }


def build_manifest(*, spec: dict, rust_root: Path,
                   toolchain: dict | None = None) -> dict:
    """The complete manifest for one built extension and one source tree.

    Refuses when the artifact's compile-time provenance does not match the
    sources CURRENTLY on disk: a stale binary cannot be repackaged under a
    freshly recomputed fingerprint (T-1555 Wave A).
    """
    provenance = spec.get("provenance") or {}
    toolchain = toolchain if toolchain is not None else toolchain_identity()
    toolchain_id = toolchain_identity_id(toolchain)
    source_sha = rust_source_fingerprint(rust_root)
    cargo_lock_sha = cargo_lock_digest(rust_root)
    _require(
        bool(provenance.get("source_sha256")),
        "NATIVE_PROVENANCE_MISSING",
        "the artifact carries no source fingerprint; build it with "
        "tools/native_build.py",
    )
    _require(
        provenance.get("cargo_lock_sha256") == cargo_lock_sha,
        "STALE_CARGO_LOCK",
        "artifact's Cargo.lock identity does not match the current Cargo.lock",
    )
    _require(
        provenance.get("source_sha256") == source_sha,
        "STALE_ARTIFACT",
        f"artifact reports {provenance.get('source_sha256')!r} but current "
        f"sources hash {source_sha}",
    )
    _require(
        provenance.get("toolchain_id") == toolchain_id,
        "TOOLCHAIN_MISMATCH",
        "artifact's toolchain identity does not match the current toolchain",
    )
    _require(
        provenance.get("profile") == spec["build_profile"],
        "PROFILE_MISMATCH",
        "artifact profile does not match the requested profile",
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_by": "tools/gen_native_build_identity.py",
        "build_provenance": "artifact_reported",
        "product_version": spec["product_version"],
        "native_version": spec["native_version"],
        "backend_api": spec["backend_api"],
        "unicode_data_version": spec["unicode_data_version"],
        "native_abi": spec["native_abi"],
        "target_arch": spec["target_arch"],
        "target_os": spec["target_os"],
        "build_profile": spec["build_profile"],
        "native_module": spec["native_module"],
        "native_artifact_sha256": spec["native_artifact_sha256"],
        "rust_sources_sha256": source_sha,
        "cargo_lock_sha256": cargo_lock_sha,
        "toolchain": toolchain,
        "toolchain_id": toolchain_id,
        "python_binding": python_binding_identity(
            rust_root, spec["native_abi"]),
    }


def read_extension_spec(path: Path) -> dict:
    """Read the built artifact's self-description. Trusted build step only."""
    name = "fastprompter_native"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise SystemExit(f"not an importable extension: {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    product_version = VERSION_FILE.read_text(encoding="utf-8").strip()
    if not VERSION_RE.fullmatch(product_version):
        raise SystemExit(f"VERSION is not x.y.z: {product_version!r}")
    native_version = getattr(module, "__version__", None)
    if not isinstance(native_version, str) or not native_version.strip():
        raise SystemExit("extension does not advertise __version__")
    if native_version != product_version:
        raise SystemExit(
            "extension version does not match VERSION: "
            f"{native_version!r} != {product_version!r}")
    profile = getattr(module, "BUILD_PROFILE", None)
    get_provenance = getattr(module, "native_build_provenance", None)
    _require(
        callable(get_provenance),
        "NATIVE_PROVENANCE_MISSING",
        "extension has no native_build_provenance export",
    )
    try:
        provenance = get_provenance()
    except Exception as exc:                             # noqa: BLE001
        raise IdentityRefused(
            "NATIVE_PROVENANCE_UNREADABLE", type(exc).__name__) from exc
    _require(
        isinstance(provenance, (tuple, list)) and len(provenance) == 4
        and all(isinstance(part, str) for part in provenance),
        "NATIVE_PROVENANCE_INVALID",
        "embedded provenance is malformed",
    )
    source_sha, cargo_lock_sha, toolchain_id, embedded_profile = provenance
    _require(
        bool(source_sha) and bool(cargo_lock_sha) and bool(toolchain_id)
        and bool(embedded_profile),
        "NATIVE_PROVENANCE_MISSING",
        "extension was built without frozen build inputs; build it with "
        "tools/native_build.py",
    )
    _require(
        HEX64_RE.fullmatch(source_sha) is not None
        and HEX64_RE.fullmatch(cargo_lock_sha) is not None,
        "NATIVE_PROVENANCE_INVALID",
        "embedded digests are not sha256 hex",
    )
    _require(
        embedded_profile == profile,
        "NATIVE_PROVENANCE_INVALID",
        "embedded profile disagrees with BUILD_PROFILE",
    )
    return {
        "product_version": product_version,
        "native_version": native_version,
        "backend_api": getattr(module, "BACKEND_API", None),
        "unicode_data_version": getattr(
            module, "UNICODE_DATA_VERSION", None),
        "native_abi": getattr(module, "NATIVE_ABI", None),
        "target_arch": getattr(module, "TARGET_ARCH", None),
        "target_os": getattr(module, "TARGET_OS", None),
        "build_profile": profile,
        "native_module": name,
        "native_artifact_sha256": _sha256_file(path),
        "provenance": {
            "source_sha256": source_sha,
            "cargo_lock_sha256": cargo_lock_sha,
            "toolchain_id": toolchain_id,
            "profile": embedded_profile,
        },
    }


def default_extension() -> Path:
    import importlib.machinery

    spec = importlib.util.find_spec("fastprompter_native")
    if spec is None:
        raise SystemExit(
            "fastprompter_native is not installed; pass --extension PATH")
    origin = spec.origin
    suffixes = tuple(importlib.machinery.EXTENSION_SUFFIXES) + (
        ".pyd", ".so", ".dylib")
    if origin and str(origin).endswith(suffixes):
        return Path(origin)
    for location in spec.submodule_search_locations or ():
        directory = Path(location)
        for suffix in importlib.machinery.EXTENSION_SUFFIXES:
            candidate = directory / f"fastprompter_native{suffix}"
            if candidate.is_file():
                return candidate
    raise SystemExit("cannot locate the native extension binary")


def _write_atomic(path: Path, manifest: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
    os.replace(temporary, path)


def _differences(expected: dict, actual: dict) -> list[str]:
    keys = sorted(set(expected) | set(actual))
    return [key for key in keys if expected.get(key) != actual.get(key)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extension", type=Path,
                        help="built extension binary (default: installed)")
    parser.add_argument("--rust-root", type=Path, default=RUST_DEFAULT)
    parser.add_argument("--output", type=Path, default=OUTPUT_DEFAULT)
    parser.add_argument("--rustc", default="rustc")
    parser.add_argument("--check", action="store_true",
                        help="compare with the existing manifest; exit 1 on drift")
    args = parser.parse_args(argv)

    extension = args.extension or default_extension()
    try:
        spec = read_extension_spec(extension)
        manifest = build_manifest(
            spec=spec, rust_root=args.rust_root,
            toolchain=toolchain_identity(args.rustc))
    except IdentityRefused as exc:
        print(f"IDENTITY-REFUSED {exc}")
        return 1
    if args.check:
        try:
            existing = json.loads(args.output.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            print(f"IDENTITY-CHECK FAIL: cannot read {args.output}: {exc}")
            return 1
        differing = _differences(manifest, existing)
        if differing:
            print("IDENTITY-CHECK FAIL: stale fields: " + ", ".join(differing))
            return 1
        print(f"IDENTITY-CHECK PASS: {args.output}")
        return 0
    _write_atomic(args.output, manifest)
    print(f"wrote {args.output}")
    print("native_artifact_sha256: " + manifest["native_artifact_sha256"])
    print("rust_sources_sha256: " + manifest["rust_sources_sha256"])
    print("cargo_lock_sha256: " + manifest["cargo_lock_sha256"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
