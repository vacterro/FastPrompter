"""RUST-001 Wave E — clipboard TSV parity between Python and the native port.

The Python codec is canonical. Controls compare every public function on the
T-1457 cases plus randomized grids/payloads, and re-prove the dispatch rules.
Native-direct tests skip when the installed extension predates the TSV export;
the Python codec suite still runs everywhere. No production data is read.
"""

from __future__ import annotations

import random

import pytest

from fastprompter.core import native_backend
from fastprompter.ui import clipboard_tsv as codec

NATIVE = native_backend.load_native()
HAS_TSV = NATIVE is not None and hasattr(NATIVE, "decode_grid")
requires_native = pytest.mark.skipif(
    not HAS_TSV, reason="optional native extension without clipboard TSV export")

PAYLOADS = [
    "",
    "a\tb",
    "a\tb\nc\td",
    "a\tb\n",
    "a\tb\n\n",
    "a\n\nb",
    '"alpha\tbeta"\tX',
    '"a\nb"\tX',
    '"unterminated\tX',
    '"a"b\tX',
    "a\tb\t",
    "\ta",
    "single",
    '"q"\t"r"\n"s"\t"t"',
    "a\tb\r\nc\td\r\n",
    "x\\\\|y\tz",
    "Ünïcødé\t日本語",
    "emoji 🙂\tкириллица",
]

GRIDS = [
    [["plain"]],
    [[""]],
    [[None]],
    [["a", "b"]],
    [["a\tb", "c"]],
    [["a\nb", "c"]],
    [['"q"', "d"]],
    [["", ""]],
    [["a", "", ""], ["", "b", ""]],
    [["x"], [""]],
    [["x"], [""], [""]],
    [["tab\there", "nl\nhere", 'quote"here', "plain"]],
    [["Ünïcødé", "日本語"], ["emoji 🙂", "кириллица"]],
]


@requires_native
@pytest.mark.parametrize("payload", PAYLOADS)
def test_decode_and_shape_match(payload):
    assert NATIVE.decode_grid(payload) == codec._py_decode_grid(payload)
    assert NATIVE.scan_shape(payload) == codec._py_scan_shape(payload)


@requires_native
@pytest.mark.parametrize("grid", GRIDS)
def test_encode_and_multiline_match(grid):
    native_encoded = NATIVE.encode_grid(
        [[cell for cell in row] for row in grid])
    assert native_encoded == codec._py_encode_grid(grid)
    assert NATIVE.decode_grid(native_encoded) == codec._py_decode_grid(
        native_encoded)
    if all(isinstance(cell, str) for row in grid for cell in row):
        assert NATIVE.has_multiline_cell(grid) == \
            codec._py_has_multiline_cell(grid)


@requires_native
@pytest.mark.parametrize("cell", ["", "plain", "a\tb", "a\nb", 'say "hi"', None])
def test_encode_cell_matches(cell):
    assert NATIVE.encode_cell(cell) == codec._py_encode_cell(cell)


@requires_native
def test_randomized_grid_roundtrip_matches():
    rng = random.Random(1457)
    tokens = ["", " ", "  ", "x", "hello", 'quote"in"cell', '"', '""',
              "tab\there", "\t", "pipe|here", "\\", "\\\\", "日本語", "emoji🙂"]
    for _ in range(5000):
        rows = rng.randint(1, 8)
        cols = rng.randint(1, 5)
        grid = [[rng.choice(tokens) for _ in range(cols)]
                for _ in range(rows)]
        encoded = NATIVE.encode_grid(grid)
        assert encoded == codec._py_encode_grid(grid)
        assert NATIVE.decode_grid(encoded) == codec._py_decode_grid(encoded) \
            == grid
        assert NATIVE.scan_shape(encoded) == codec._py_scan_shape(encoded)
        assert NATIVE.has_multiline_cell(grid) == \
            codec._py_has_multiline_cell(grid)


@requires_native
def test_shadow_mode_with_real_native_records_no_mismatch(monkeypatch):
    native_backend.reset_diagnostics()
    monkeypatch.setenv(native_backend.ENV, "shadow")
    for payload in PAYLOADS:
        assert codec.decode_grid(payload) == codec._py_decode_grid(payload)
        assert codec.scan_shape(payload) == codec._py_scan_shape(payload)
    for grid in GRIDS:
        assert codec.encode_grid(grid) == codec._py_encode_grid(grid)
        if all(isinstance(cell, str) for row in grid for cell in row):
            assert codec.has_multiline_cell(grid) == \
                codec._py_has_multiline_cell(grid)
        else:
            # Both backends refuse a non-str cell identically.
            with pytest.raises(TypeError):
                codec.has_multiline_cell(grid)
            with pytest.raises(TypeError):
                codec._py_has_multiline_cell(grid)
    assert native_backend.status()["mismatches"] == []


# --- dispatch controls (no real native module needed) ---------------------

@pytest.fixture()
def isolated_backend(monkeypatch):
    monkeypatch.delenv(native_backend.ENV, raising=False)
    native_backend.reset_diagnostics()
    saved = (native_backend._NATIVE, native_backend._LOAD_STATE,
             native_backend._LOAD_ERROR, native_backend._LOADING_THREAD)
    native_backend.reload_native()
    yield monkeypatch
    (native_backend._NATIVE, native_backend._LOAD_STATE,
     native_backend._LOAD_ERROR, native_backend._LOADING_THREAD) = saved
    native_backend.reset_diagnostics()


def _fake_native(monkeypatch, functions):
    class Fake:
        BACKEND_API = native_backend.BACKEND_API
        __version__ = "test"
    for name, function in functions.items():
        setattr(Fake, name, staticmethod(function))
    monkeypatch.setattr(native_backend, "_NATIVE", Fake)
    monkeypatch.setattr(native_backend, "_LOAD_STATE", native_backend.LOADED)
    monkeypatch.setattr(native_backend, "_LOAD_ERROR", None)
    return Fake


def test_shadow_returns_python_and_records_a_tsv_mismatch(isolated_backend):
    monkeypatch = isolated_backend
    _fake_native(monkeypatch, {"decode_grid": lambda payload: [["WRONG"]]})
    monkeypatch.setenv(native_backend.ENV, "shadow")
    assert codec.decode_grid("a\tb") == [["a", "b"]]
    mismatches = native_backend.status()["mismatches"]
    assert mismatches and mismatches[0]["function"] == \
        "clipboard_tsv.decode_grid"


def test_rust_native_error_falls_back_with_reason(isolated_backend):
    monkeypatch = isolated_backend
    def boom(_payload):
        raise RuntimeError("native tsv exploded")
    _fake_native(monkeypatch, {"decode_grid": boom})
    monkeypatch.setenv(native_backend.ENV, "rust")
    assert codec.decode_grid("a\tb") == [["a", "b"]]
    fallbacks = native_backend.status()["fallbacks"]
    assert fallbacks and fallbacks[0]["category"] == "native_error"
    assert fallbacks[0]["exception"] == "RuntimeError"
    assert "native tsv exploded" not in str(fallbacks)


def test_strict_rust_refuses_a_missing_tsv_module(isolated_backend):
    monkeypatch = isolated_backend
    monkeypatch.setattr(native_backend, "_NATIVE", None)
    monkeypatch.setattr(native_backend, "_LOAD_STATE", native_backend.FAILED)
    monkeypatch.setattr(native_backend, "_LOAD_ERROR",
                        {"category": "unavailable"})
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeBackendUnavailable):
        codec.decode_grid("a\tb")
