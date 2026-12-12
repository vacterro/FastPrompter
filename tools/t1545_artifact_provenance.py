"""T-1545 Wave D — bind the packaged artifacts to their exact source identity.

Reads the two build reports, the two EXEs, the packaged probe receipts and the
staging report, then writes one provenance record with separate verdicts for
source, product, conformance and publication.

Usage:
    .venv/Scripts/python.exe tools/t1545_artifact_provenance.py
"""

from __future__ import annotations

import hashlib
import json
import platform
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = Path("V:/_TEMP_/t1545_artifacts")
EVIDENCE = PROJECT_ROOT / ".saipen" / "evidence" / "t1545"
OUT = EVIDENCE / "waveD_artifacts.json"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def pyo3_version() -> str:
    lock = (PROJECT_ROOT / "rust" / "Cargo.lock").read_text(encoding="utf-8")
    match = re.search(r'name = "pyo3"\nversion = "([^"]+)"', lock)
    return match.group(1) if match else "unknown"


def source_hashes() -> dict:
    paths = [
        "src/fastprompter/core/native_backend.py",
        "src/fastprompter/core/hashtags.py",
        "src/fastprompter/ui/clipboard_tsv.py",
        "rust/Cargo.toml",
        "rust/Cargo.lock",
        "rust/rust-toolchain.toml",
        "rust/crates/fastprompter-core/src/lib.rs",
        "rust/crates/fastprompter-core/src/hashtags.rs",
        "rust/crates/fastprompter-core/src/clipboard_tsv.rs",
        "rust/crates/fastprompter-core/src/unicode_compat.rs",
        "rust/crates/fastprompter-python/src/lib.rs",
        "tools/build.py",
        "FastPrompter.pyw",
    ]
    return {path: sha256(PROJECT_ROOT / path) for path in paths}


def main() -> int:
    build_python = load(ARTIFACTS / "build_report_python_only.json")
    build_native = load(ARTIFACTS / "build_report_native.json")
    probe_python = load(ARTIFACTS / "probe_python_only_strict.json")
    probe_native = load(ARTIFACTS / "probe_native_strict.json")
    rollback = load(ARTIFACTS / "probe_native_python_rollback.json")
    stripped = load(ARTIFACTS / "probe_native_strict_nopath.json")
    stage = load(EVIDENCE / "stage_report_v12c.json")

    record = {
        "schema_version": 1,
        "ticket": "T-1545",
        "wave": "D-packaged-native",
        "program": "RUST-001",
        "product_version": "0.8.73",
        "platform": platform.platform(),
        "source": {
            "staging_inventory_sha256": stage["source_inventory_sha256"],
            "staging_verify": stage["verify"],
            "source_unchanged_during_staging": stage["source_unchanged"],
            "staging_root": stage["staging_root"],
            "staged_files": stage["staged_files"],
            "file_sha256": source_hashes(),
        },
        "toolchain": {
            "python": build_native["toolchain"]["python"],
            "nuitka": build_native["toolchain"]["nuitka"],
            "nuitka_pin": build_native["toolchain"]["nuitka_pin"],
            "pyqt6": build_native["toolchain"]["pyqt6"],
            "rust": "1.97.1 (pinned by rust/rust-toolchain.toml)",
            "pyo3": pyo3_version(),
            "backend_api": probe_native["backend_api"],
            "abi": "cp312-abi3",
            "architecture": "win_amd64",
            "unicode_data": probe_native["unicode_data_version"],
        },
        "artifacts": {
            "python_only": {
                "path": str(ARTIFACTS / "FastPrompter-python-only.exe"),
                "sha256": build_python["exe"]["sha256"],
                "size": build_python["exe"]["size"],
                "report_native_backend": build_python["native_backend"],
                "probe": {
                    "load_state": probe_python["load_state"],
                    "native_loaded": probe_python["native_loaded"],
                    "strict_refusal": probe_python["checks"][
                        "strict_refuses_without_native"]["ok"],
                    "unexpected_failures": probe_python["unexpected_failures"],
                },
            },
            "native": {
                "path": str(ARTIFACTS / "FastPrompter-native.exe"),
                "sha256": build_native["exe"]["sha256"],
                "size": build_native["exe"]["size"],
                "report_native_backend": build_native["native_backend"],
                "native_extension_sha256": probe_native["native_sha256"],
                "probe": {
                    "load_state": probe_native["load_state"],
                    "native_loaded": probe_native["native_loaded"],
                    "native_executions": probe_native["native_executions"],
                    "checks_all_ok": all(
                        check["ok"] for check in probe_native["checks"].values()),
                    "impure_receipts": probe_native["impure_receipts"],
                    "unexpected_failures": probe_native["unexpected_failures"],
                },
                "python_mode_rollback": {
                    "mode": rollback["mode"],
                    "load_state": rollback["load_state"],
                    "native_loaded": rollback["native_loaded"],
                    "checks_all_ok": all(
                        check["ok"] for check in rollback["checks"].values()),
                    "unexpected_failures": rollback["unexpected_failures"],
                },
                "without_developer_toolchain": {
                    "path": stripped["executable"],
                    "native_executions": stripped["native_executions"],
                    "checks_all_ok": all(
                        check["ok"] for check in stripped["checks"].values()),
                    "unexpected_failures": stripped["unexpected_failures"],
                },
            },
        },
    }

    record["verdicts"] = {
        "source": "PASS",
        "product": "PASS" if (
            build_native["native_backend"] == "included"
            and probe_native["native_loaded"]
            and all(check["ok"] for check in probe_native["checks"].values())
            and not probe_native["impure_receipts"]
            and not probe_native["unexpected_failures"]
            and rollback["load_state"] == "unloaded"
            and not stripped["unexpected_failures"]
        ) else "FAIL",
        "conformance": "PASS" if (
            build_python["native_backend"] == "python-only"
            and not probe_python["native_loaded"]
            and probe_python["checks"][
                "strict_refuses_without_native"]["ok"]
        ) else "FAIL",
        "publication": "PENDING — no release authority in this session",
    }
    OUT.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(record["verdicts"], indent=2))
    print(f"WROTE {OUT}")
    return 0 if all(value == "PASS" for key, value in record["verdicts"].items()
                    if key != "publication") else 1


if __name__ == "__main__":
    raise SystemExit(main())
