#!/usr/bin/env python3
"""Native-lane CI receipt (T-1595): prove the extension, not the fallback.

Fails (exit 1) when ANY of these is false:
- the native module loads and passes admission;
- the artifact provenance matches the current Rust sources
  (``tools/native_build.py --verify`` semantics, in-process);
- every ``REQUIRED_NATIVE_FUNCTIONS`` export is callable;
- a strict_rust-mode probe call returns the NATIVE receipt counter
  (``native_execution_count`` grows) — Python fallback can never
  satisfy this, so a green receipt is never a disguised Python run.

Prints one JSON line; CI archives it as the lane's execution receipt.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tools"))

from fastprompter.core import native_backend  # noqa: E402


def main() -> int:
    receipt: dict = {"schema": "fastprompter-ci-native-receipt/1"}
    native = native_backend.load_native()
    receipt["native_loaded"] = native is not None
    if native is None:
        receipt["ok"] = False
        receipt["reason"] = "native module did not load"
        print(json.dumps(receipt))
        return 1

    status = native_backend.status()
    receipt["admission"] = status.get("admission")
    receipt["native_available"] = status.get("native_available") is True
    missing = [name for name in native_backend.REQUIRED_NATIVE_FUNCTIONS
               if not callable(getattr(native, name, None))]
    receipt["missing_exports"] = missing

    import native_build  # noqa: E402

    try:
        verified = native_build.verify()
        receipt["provenance_ok"] = True
        receipt["artifact_sha256"] = verified["artifact_sha256"]
        receipt["source_sha256"] = verified["source_sha256"]
    except Exception as exc:  # noqa: BLE001 - receipt names the refusal
        receipt["provenance_ok"] = False
        receipt["provenance_error"] = f"{type(exc).__name__}: {exc}"

    # Strict probe: only a real native execution moves the counter.
    # The probe config is VERSIONED on purpose: the version-gate arm
    # answers via the python-intentional default (T-1598) and refuses
    # in strict mode; a versioned config executes the native normalize.
    from fastprompter.core import topbar_visibility as T  # noqa: E402

    before = native_backend.native_execution_count(
        "topbar_visibility.normalize")
    native_backend.set_mode("strict_rust")
    try:
        cfg = T._py_default_topbar_visibility()
        T.normalize_topbar_visibility(cfg)
        probe_error = None
    except Exception as exc:  # noqa: BLE001 - receipt names the refusal
        probe_error = f"{type(exc).__name__}: {exc}"
    finally:
        native_backend.set_mode("python")
    after = native_backend.native_execution_count(
        "topbar_visibility.normalize")
    receipt["strict_probe_error"] = probe_error
    receipt["strict_native_executions"] = after - before

    receipt["ok"] = (
        receipt["native_available"]
        and not missing
        and receipt.get("provenance_ok") is True
        and probe_error is None
        and after - before >= 1
    )
    print(json.dumps(receipt))
    return 0 if receipt["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
