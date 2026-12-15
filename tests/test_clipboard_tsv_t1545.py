"""T-1545 Wave C2 — clipboard TSV allocation, admission and strict controls.

The byte-streaming `scan_shape` must match the materialising parser exactly,
must not allocate Python cell objects, and must stay linear on malformed
quoting. The strict backend controls prove the native codec really executes.
"""

from __future__ import annotations

import time
import tracemalloc

import pytest

from fastprompter.core import native_backend
from fastprompter.ui import clipboard_tsv as codec

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="native extension unavailable or incompatible")

ADVERSARIAL = [
    "\"a\"b\t" * 20_000,
    "\"" + "x" * 200_000,
    "\"\t" * 20_000,
    "\"\"\"\t\"\"\n" * 10_000,
    "a\tb\r\n\"c\td\"\r\n" * 10_000,
    "日本\t🙂\n\"кириллица\t日本語\"" * 5_000,
]


@requires_native
@pytest.mark.parametrize("index", range(len(ADVERSARIAL)))
def test_adversarial_payload_parity(index):
    payload = ADVERSARIAL[index]
    assert NATIVE.scan_shape(payload) == codec._py_scan_shape(payload)
    assert NATIVE.decode_grid(payload) == codec._py_decode_grid(payload)


@requires_native
def test_malformed_quoting_stays_linear():
    payload = "\"a\"b\t" * 100_000          # ~600k chars, no valid fields
    started = time.perf_counter()
    shape = NATIVE.scan_shape(payload)
    elapsed = time.perf_counter() - started
    assert shape == codec._py_scan_shape(payload)
    assert elapsed < 2.0, f"malformed quoting took {elapsed:.3f}s"


@requires_native
def test_scan_shape_allocates_no_python_cells():
    payload = "x" * 4_000_000              # the paste char ceiling
    tracemalloc.start()
    try:
        shape = NATIVE.scan_shape(payload)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert shape == (1, 1)
    assert peak < 200_000, f"native scan allocated {peak} tracked bytes"


@requires_native
def test_oversized_payload_shape_is_cheap():
    payload = ("cell\t" * 20 + "\n") * 100_000     # ~2.1M chars
    started = time.perf_counter()
    shape = NATIVE.scan_shape(payload)
    elapsed = time.perf_counter() - started
    assert shape[0] == 100_000
    assert elapsed < 2.0, f"scan took {elapsed:.3f}s"


@requires_native
def test_strict_tsv_wrappers_execute_native(monkeypatch):
    native_backend.reset_diagnostics()
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    grid = [["plain", "a\tb", "say \"hi\""], ["日本語", ""]]
    payload = codec.encode_grid(grid)
    assert payload == codec._py_encode_grid(grid)
    assert codec.decode_grid(payload) == codec._py_decode_grid(payload)
    assert codec.scan_shape(payload) == codec._py_scan_shape(payload)
    assert codec.encode_cell("a\tb") == codec._py_encode_cell("a\tb")
    # T-1598: has_multiline_cell on a 2-row grid is python-intentional
    # (Adoption Policy 2.0 routes it to Python in EVERY mode; strict_rust
    # refuses only functions that CLAIM native execution). On a >=256-row
    # grid the same function executes natively.
    assert codec.has_multiline_cell(grid) == \
        codec._py_has_multiline_cell(grid)
    small_receipt = native_backend.status()["receipts"][
        "clipboard_tsv.has_multiline_cell"]
    assert small_receipt.get("python_intentional", 0) >= 1
    big = [["x"] * 3 for _ in range(300)]
    assert codec.has_multiline_cell(big) == \
        codec._py_has_multiline_cell(big)
    receipts = native_backend.status()["receipts"]
    for function in (
        "clipboard_tsv.encode_grid",
        "clipboard_tsv.decode_grid",
        "clipboard_tsv.scan_shape",
        "clipboard_tsv.encode_cell",
    ):
        assert receipts[function]["native"] >= 1, function
    assert receipts["clipboard_tsv.has_multiline_cell"]["native"] >= 1
    assert native_backend.native_execution_count() >= 5
