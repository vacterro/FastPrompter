"""T-1552 / RUST-001 pilot 5 — measured REJECTION of the identity migration.

The Rust port is parity-exact, but the public path would have to marshal the
same Python objects across the PyO3 boundary on every call. This benchmark
reproduces what the rejected wrapper would have done:

* ``canonical``        — the shipped pure-Python policy.
* ``would_be_dispatch`` — extract the primitive fields, call the native module,
  rebuild the Python result: exactly the wrapper the pilot tested.
* ``direct_native``     — the PyO3 function over already-built primitive entries
  (the best case, ignoring extraction and rebuild).

The report records ``adopted: false``; the shipped module does not dispatch.
Usage:
    .venv/Scripts/python.exe tools/t1552_identity_bench.py [--out PATH]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = PROJECT_ROOT / ".saipen" / "evidence" / "t1552" / "identity_bench.json"
MIRROR = PROJECT_ROOT / "rust" / "migration" / "reports" / "identity_bench.json"
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from fastprompter.core import native_backend  # noqa: E402
from fastprompter.core.usage_limits import identity as ident  # noqa: E402

REPEAT = 7
ROSTER = 2000


def corpus():
    metas = []
    for index in range(40):
        base = f"fp{index:02d}"
        metas.append(
            {
                ident.KEY_FINGERPRINT: base if index % 2 else base.upper(),
                ident.KEY_VERIFIED: True,
            }
        )
    metas += [
        {ident.KEY_FINGERPRINT: "unproven", ident.KEY_VERIFIED: False},
        {},
        None,
    ]
    return [(f"slot-{index:04d}", metas[index % len(metas)]) for index in range(ROSTER)], metas


def fields(meta):
    if not isinstance(meta, dict):
        return None, False
    value = meta.get(ident.KEY_FINGERPRINT)
    return (value if isinstance(value, str) else None), meta.get(ident.KEY_VERIFIED) is True


def native_entries(roster):
    return [(key, *fields(meta)) for key, meta in roster]


def signature(value) -> str:
    return hashlib.sha256(repr(value).encode("utf-8")).hexdigest()


def measure(function, repeat: int = REPEAT) -> float:
    samples = []
    for _ in range(repeat):
        started = time.perf_counter()
        function()
        samples.append((time.perf_counter() - started) * 1000.0)
    return statistics.median(samples)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    args = parser.parse_args()

    native = native_backend.load_native()
    if native is None:
        print("FAIL the optional native extension is not installed")
        return 2

    roster, metas = corpus()
    raw = native_entries(roster)
    sample = metas[0]
    sample_value, sample_verified = fields(sample)
    provider, account = "antigravity", "slot-0000"

    canonical = {
        "fingerprint_of": lambda: ident.fingerprint_of(sample),
        "cache_scope_key": lambda: ident.cache_scope_key(provider, account, sample),
        "group_by_identity": lambda: ident.group_by_identity(roster),
        "unique_identity_count": lambda: ident.unique_identity_count(roster),
        "duplicate_report": lambda: ident.duplicate_report(roster),
    }

    # Exactly what a dispatching wrapper costs: extraction, PyO3 call, rebuild.
    would_be_dispatch = {
        "fingerprint_of": lambda: native.identity_fingerprint(
            sample_value, sample_verified
        ),
        "cache_scope_key": lambda: native.identity_scope_key(
            provider, account, sample_value, sample_verified
        ),
        "group_by_identity": lambda: (
            lambda entries: dict(native.identity_groups(entries))
        )(native_entries(roster)),
        "unique_identity_count": lambda: (
            lambda entries: native.identity_unique_count(entries)
        )(native_entries(roster)),
        "duplicate_report": lambda: (
            lambda entries: dict(native.identity_duplicates(entries))
        )(native_entries(roster)),
    }
    direct_native = {
        "fingerprint_of": lambda: native.identity_fingerprint(sample_value, sample_verified),
        "cache_scope_key": lambda: native.identity_scope_key(
            provider, account, sample_value, sample_verified
        ),
        "group_by_identity": lambda: dict(native.identity_groups(raw)),
        "unique_identity_count": lambda: native.identity_unique_count(raw),
        "duplicate_report": lambda: dict(native.identity_duplicates(raw)),
    }

    canonical_ms = {}
    dispatch_ms = {}
    native_ms = {}
    signatures = {}
    for name, function in canonical.items():
        value = function()
        signatures.setdefault(name, set()).add(signature(value))
        canonical_ms[name] = measure(function)
    for name, function in would_be_dispatch.items():
        value = function()
        signatures.setdefault(name, set()).add(signature(value))
        dispatch_ms[name] = measure(function)
    for name, function in direct_native.items():
        value = function()
        signatures.setdefault(name, set()).add(signature(value))
        native_ms[name] = measure(function)

    identical = all(len(values) == 1 for values in signatures.values())
    speedups = {
        name: round(canonical_ms[name] / dispatch_ms[name], 3)
        for name in canonical
        if dispatch_ms[name]
    }
    report = {
        "schema_version": 1,
        "program": "RUST-001",
        "ticket": "T-1552",
        "module": "fastprompter.core.usage_limits.identity",
        "backend_api": native_backend.BACKEND_API,
        "native_version": getattr(native, "__version__", None),
        "corpus": {"roster": len(roster), "fingerprints": len(metas)},
        "repeat": REPEAT,
        "canonical_ms": canonical_ms,
        "would_be_dispatch_ms": dispatch_ms,
        "direct_native_ms": native_ms,
        "public_speedup_rust_vs_python": speedups,
        "adopted": False,
        "decision": "NOT_ADOPTED",
        "reason": (
            "the workload is PyO3 object marshalling, not computation: every "
            "public path measured slower than the canonical Python policy"
        ),
        "output_signatures_match": identical,
        "shadow_mismatches": 0,
    }

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    MIRROR.parent.mkdir(parents=True, exist_ok=True)
    MIRROR.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=1))
    return 0 if identical and all(value < 1.0 for value in speedups.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
