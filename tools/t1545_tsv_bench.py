"""T-1545 Wave C2 — clipboard TSV benchmark.

Compares, for `encode_grid`, `decode_grid` and `scan_shape`, on a small and a
large corpus:

* ``python_direct``   — the canonical Python implementation, called directly
* ``public_python``   — the public wrapper with FASTPROMPTER_RUST_BACKEND=python
* ``public_rust``     — the public wrapper with FASTPROMPTER_RUST_BACKEND=rust
* ``direct_native``   — the PyO3 function, bypassing Python dispatch

Bridge overhead is ``public_rust - direct_native``. Peak working set is
measured in a fresh child process per (op, variant, corpus) so one test cannot
pollute the next. Every variant must return the same signature, otherwise the
report fails.

Usage:
    .venv/Scripts/python.exe tools/t1545_tsv_bench.py \
        [--out PATH] [--mirror PATH]
"""

from __future__ import annotations

import argparse
import ctypes
import ctypes.wintypes
import hashlib
import json
import statistics
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT = PROJECT_ROOT / ".saipen" / "evidence" / "t1545" / "tsv_bench.json"
DEFAULT_MIRROR = (PROJECT_ROOT / "rust" / "migration" / "reports"
                  / "clipboard_tsv_bench.json")
sys.path.insert(0, str(PROJECT_ROOT / "src"))

OPS = ("encode_grid", "decode_grid", "scan_shape")
VARIANTS = ("python_direct", "public_python", "public_rust", "direct_native")
TOKENS = ["plain", "a\tb", "say \"hi\"", "日本語", "", "emoji 🙂",
          "line\nbreak", "\"quoted\"", "кириллица", "x"]


def corpus(kind: str):
    if kind == "small":
        rows, cols = 4, 5
    else:
        rows, cols = 4000, 20
    grid = [[TOKENS[(row * cols + col) % len(TOKENS)]
             for col in range(cols)] for row in range(rows)]
    from fastprompter.ui import clipboard_tsv
    return grid, clipboard_tsv._py_encode_grid(grid)


def configure(variant: str) -> None:
    import os

    from fastprompter.core import native_backend
    if variant == "public_python":
        os.environ[native_backend.ENV] = "python"
    elif variant in ("public_rust", "direct_native"):
        os.environ[native_backend.ENV] = "rust"
    else:
        os.environ.pop(native_backend.ENV, None)


def operation(op: str, variant: str, kind: str):
    from fastprompter.core import native_backend
    from fastprompter.ui import clipboard_tsv
    grid, payload = corpus(kind)
    native = native_backend.load_native()
    if variant == "python_direct":
        return {
            "encode_grid": lambda: clipboard_tsv._py_encode_grid(grid),
            "decode_grid": lambda: clipboard_tsv._py_decode_grid(payload),
            "scan_shape": lambda: clipboard_tsv._py_scan_shape(payload),
        }[op]
    if variant in ("public_python", "public_rust"):
        return {
            "encode_grid": lambda: clipboard_tsv.encode_grid(grid),
            "decode_grid": lambda: clipboard_tsv.decode_grid(payload),
            "scan_shape": lambda: clipboard_tsv.scan_shape(payload),
        }[op]
    if native is None:
        raise SystemExit("native extension unavailable")
    values = [[cell for cell in row] for row in grid]
    return {
        "encode_grid": lambda: native.encode_grid(values),
        "decode_grid": lambda: native.decode_grid(payload),
        "scan_shape": lambda: native.scan_shape(payload),
    }[op]


def signature(value) -> str:
    if isinstance(value, tuple):
        text = repr(value)
    elif isinstance(value, str):
        text = value
    else:
        text = json.dumps(value, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", ctypes.wintypes.DWORD),
        ("PageFaultCount", ctypes.wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def peak_working_set() -> int:
    counters = PROCESS_MEMORY_COUNTERS()
    counters.cb = ctypes.sizeof(counters)
    psapi = ctypes.WinDLL("psapi")
    call = psapi.GetProcessMemoryInfo
    call.argtypes = [ctypes.wintypes.HANDLE,
                     ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
                     ctypes.wintypes.DWORD]
    call.restype = ctypes.wintypes.BOOL
    handle = ctypes.windll.kernel32.GetCurrentProcess()
    if not call(handle, ctypes.byref(counters), counters.cb):
        raise OSError(ctypes.get_last_error(), "GetProcessMemoryInfo failed")
    return int(counters.PeakWorkingSetSize)


def child(op: str, variant: str, kind: str) -> int:
    configure(variant)
    call = operation(op, variant, kind)
    started = time.perf_counter()
    result = call()
    elapsed = time.perf_counter() - started
    print(json.dumps({
        "elapsed_ms": round(elapsed * 1000, 3),
        "peak_working_set": peak_working_set(),
        "signature": signature(result),
    }))
    return 0


def timed(call, repeats: int) -> dict:
    for _ in range(2):
        call()
    samples = []
    for _ in range(repeats):
        started = time.perf_counter()
        call()
        samples.append((time.perf_counter() - started) * 1000)
    return {
        "median_ms": round(statistics.median(samples), 3),
        "min_ms": round(min(samples), 3),
        "max_ms": round(max(samples), 3),
        "samples_ms": [round(value, 3) for value in samples],
    }


def identity() -> dict:
    import fastprompter_native

    from fastprompter.core import native_backend
    paths = [
        PROJECT_ROOT / "rust" / "Cargo.lock",
        PROJECT_ROOT / "src" / "fastprompter" / "core" / "native_backend.py",
        PROJECT_ROOT / "src" / "fastprompter" / "ui" / "clipboard_tsv.py",
        PROJECT_ROOT / "src" / "fastprompter" / "core" / "hashtags.py",
        PROJECT_ROOT / "rust" / "crates" / "fastprompter-core" / "src"
        / "clipboard_tsv.rs",
        PROJECT_ROOT / "rust" / "crates" / "fastprompter-core" / "src"
        / "unicode_compat.rs",
        PROJECT_ROOT / "rust" / "crates" / "fastprompter-python" / "src"
        / "lib.rs",
    ]
    native_file = Path(fastprompter_native.__file__).parent
    pyd = sorted(native_file.glob("*.pyd"))
    if pyd:
        paths.append(pyd[0])
    hashes = {}
    for path in paths:
        hashes[str(path.relative_to(PROJECT_ROOT))] = hashlib.sha256(
            path.read_bytes()).hexdigest()
    return {
        "python_version": sys.version.split()[0],
        "unicode_version": unicodedata.unidata_version,
        "native_version": fastprompter_native.__version__,
        "backend_api": native_backend.BACKEND_API,
        "extension_unicode": fastprompter_native.UNICODE_DATA_VERSION,
        "sha256": hashes,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--child", nargs=3, metavar=("OP", "VARIANT", "KIND"))
    parser.add_argument("--out", default=str(DEFAULT_OUT))
    parser.add_argument("--mirror", default=str(DEFAULT_MIRROR))
    args = parser.parse_args()
    if args.child:
        return child(*args.child)

    from fastprompter.core import native_backend
    from fastprompter.ui import clipboard_tsv  # noqa: F401
    if native_backend.load_native() is None:
        raise SystemExit("native extension unavailable or incompatible")

    report: dict = {
        "schema_version": 1,
        "ticket": "T-1545",
        "wave": "C2-clipboard-tsv",
        "program": "RUST-001",
        "tool": "tools/t1545_tsv_bench.py",
        "identity": identity(),
        "corpus": {},
        "timings": {},
        "peak_working_set": {},
        "derived": {},
    }
    for kind in ("small", "large"):
        grid, payload = corpus(kind)
        report["corpus"][kind] = {
            "rows": len(grid),
            "columns": len(grid[0]),
            "cells": sum(len(row) for row in grid),
            "payload_chars": len(payload),
        }

    signatures: dict[str, dict[str, str]] = {}
    repeats = {"small": 9, "large": 5}
    for kind in ("small", "large"):
        for op in OPS:
            for variant in VARIANTS:
                configure(variant)
                call = operation(op, variant, kind)
                report["timings"][f"{kind}:{op}:{variant}"] = timed(
                    call, repeats[kind])
                signatures.setdefault(f"{kind}:{op}", {})[variant] = \
                    signature(call())
                completed = subprocess.run(
                    [sys.executable, str(Path(__file__).resolve()),
                     "--child", op, variant, kind],
                    cwd=PROJECT_ROOT, capture_output=True, text=True,
                    encoding="utf-8", check=True)
                peak = json.loads(completed.stdout)
                report["peak_working_set"][
                    f"{kind}:{op}:{variant}"] = {
                    "peak_bytes": peak["peak_working_set"],
                    "elapsed_ms": peak["elapsed_ms"],
                    "signature": peak["signature"],
                }

    parity: dict[str, bool] = {}
    for label, values in signatures.items():
        parity[label] = len(set(values.values())) == 1
    report["signatures"] = signatures
    report["parity_signatures_match"] = all(parity.values())
    report["parity"] = parity

    for kind in ("small", "large"):
        for op in OPS:
            direct = report["timings"][f"{kind}:{op}:direct_native"]["median_ms"]
            public = report["timings"][f"{kind}:{op}:public_rust"]["median_ms"]
            python = report["timings"][f"{kind}:{op}:python_direct"]["median_ms"]
            report["derived"][f"{kind}:{op}"] = {
                "bridge_overhead_ms": round(public - direct, 3),
                "public_rust_speedup_vs_python": round(python / public, 3)
                if public else None,
                "python_dispatch_overhead_ms": round(
                    report["timings"][f"{kind}:{op}:public_python"]["median_ms"]
                    - python, 3),
            }

    outputs = [Path(args.out)]
    if args.mirror:
        outputs.append(Path(args.mirror))
    report["output_signatures_match"] = report["parity_signatures_match"]
    report["public_speedup_rust_vs_python"] = {
        op: report["derived"][f"large:{op}"]["public_rust_speedup_vs_python"]
        for op in OPS
    }
    text = json.dumps(report, indent=2) + "\n"
    for output in outputs:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8")
        print(f"WROTE {output}")
    print(json.dumps(report["derived"], indent=2, sort_keys=True))
    return 0 if report["parity_signatures_match"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
