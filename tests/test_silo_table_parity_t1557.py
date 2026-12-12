"""T-1557 — SiloTable parity (Python vs native).

Exact Table records (block span, rows, aligns, header flag) over explicit
escape/fence/separator cases and a generated line corpus, in
python/shadow/rust/strict. Unrepresentable inputs are classified, never
counted as native coverage.

No production data is read.
"""

from __future__ import annotations

import os
import random

import pytest

from fastprompter.core import native_backend
from fastprompter.ui import silo_table as st

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")

SAMPLE = [
    "notes above",
    "| Name | Qty | Price |",
    "| :--- | ---: | :---: |",
    "| apple | 3 | 1.50 |",
    "| pear | 12 | 0.90 |",
    "after",
]

EXPLICIT_LINES = [
    [],
    ["no table"],
    ["| a | b |"],
    ["| a | b |", "| --- | --- |"],
    ["| a | b |", "| --- | --- |", "| x | y |"],
    ["| a |", "| --- |", "| x |"],
    ["| a |", "| --- |", "| x |", "| y |"],
    ["| a | b |", "| --- | --- |", "| x |"],
    ["| a | b | c |", "| --- | --- | --- |", "| x |"],
    ["| a | b |", "| --- | --- |", "| --- | --- |", "| x | y |"],
    ["| a | b |", "| --- | --- |", "", "| x | y |"],
    ["| a | b |", "| --- | --- |", "  ", "| x | y |"],
    ["| a | b |", "| --- | --- |", "text", "| x | y |"],
    ["| --- | --- |", "| x | y |"],
    ["| a | b |", "|---|---|"],
    ["| a | b |", "| :: | -- |"],
    ["| a | b |", "| :--- | ---: |", "| x | y |"],
    ["| a | b |", "| ---: | :--- |", "| x | y |"],
    [r"| a\|b | c |", r"| --- | --- |", r"| x\|y | z |"],
    [r"| a\\ | b |", r"| --- | --- |", r"| x\\ | y |"],
    [r"| a | b\|", r"| --- | --- |", r"| x | y\|"],
    ["| a | b |", "| --- | --- |", "| x | y |   "],
    ["  | a | b |  ", "  | --- | --- |  ", "  | x | y |  "],
    ["```", "| a |", "| --- |", "```"],
    ["```", "| a |", "| --- |", "```", "| b |", "| --- |"],
    ["~~~", "| a |", "| --- |", "~~~"],
    ["```", "| a |", "| --- |", "```x", "| b |", "| --- |"],
    ["## Список", "| файл | 😀 |", "| --- | --- |", "| данные | x |"],
    ["| a | b |\r", "| --- | --- |\r", "| x | y |\r"],
    ["||", "||"],
    ["| | |", "| - | - |"],
]


def _fuzz_corpus() -> list[list[str]]:
    rng = random.Random(20261209)
    fragments = [
        "| a | b |", "| --- | --- |", "| :-- | --: |", "| x | y |",
        "| a\\|b | c |", "| a\\\\ | b |", "|---|", "| - |", "|",
        "||", "| | |", "text", "", "   ", "```", "~~~", "```x",
        "  | a |  ", "| файл | 😀 |", "| --- |\r", "\t",
    ]
    corpus = []
    for _ in range(300):
        corpus.append([rng.choice(fragments)
                       for _ in range(rng.randint(0, 12))])
    return corpus


CORPUS = EXPLICIT_LINES + _fuzz_corpus()


@pytest.fixture(autouse=True)
def _clean_diagnostics():
    native_backend.reset_diagnostics()
    yield
    native_backend.reset_diagnostics()


def _python_reference(lines, index, mask=None):
    had = native_backend.ENV in os.environ
    saved = os.environ.get(native_backend.ENV)
    native_backend.set_mode("python")
    try:
        return st._py_parse(lines, index, mask)
    finally:
        if had:
            native_backend.set_mode(saved)
        else:
            os.environ.pop(native_backend.ENV, None)


def _assert_mode_parity(monkeypatch, mode: str) -> None:
    expected = []
    for lines in CORPUS:
        for index in range(-1, len(lines) + 1):
            expected.append((lines, index,
                             _python_reference(lines, index)))
    monkeypatch.setenv(native_backend.ENV, mode)
    for lines, index, reference in expected:
        assert st.parse(lines, index) == reference, (repr(lines), index)
    if mode in ("shadow", "rust", "strict_rust"):
        assert native_backend.status()["mismatches"] == []


def test_python_mode_matches_the_canonical_parser(monkeypatch):
    _assert_mode_parity(monkeypatch, "python")


@requires_native
def test_shadow_mode_matches_the_canonical_parser(monkeypatch):
    _assert_mode_parity(monkeypatch, "shadow")


@requires_native
def test_rust_mode_matches_the_canonical_parser(monkeypatch):
    _assert_mode_parity(monkeypatch, "rust")


@requires_native
def test_strict_rust_matches_the_canonical_parser(monkeypatch):
    _assert_mode_parity(monkeypatch, "strict_rust")


@requires_native
def test_a_supplied_mask_is_honoured(monkeypatch):
    lines = ["| a | b |", "| --- | --- |", "| x | y |"]
    mask = [True, False, False]
    expected = _python_reference(lines, 0, mask)
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    assert st.parse(lines, 0, mask) == expected
    assert st.parse(tuple(lines), 1, tuple(mask)) == \
        _python_reference(lines, 1, mask)


@requires_native
def test_unicode_table_cells_are_exact(monkeypatch):
    lines = ["| файл | 😀 |", "| --- | --- |", "| данные | x |"]
    expected = _python_reference(lines, 0)
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    assert st.parse(lines, 0) == expected
    assert lines[expected.first_block].startswith("|")


@requires_native
def test_bad_mask_falls_back_to_python(monkeypatch):
    lines = ["| a |", "| --- |"]
    monkeypatch.setenv(native_backend.ENV, "rust")
    short = [True]
    assert st.parse(lines, 0, short) == _python_reference(lines, 0, short)
    assert native_backend.status()["fallbacks"][-1]["reason"] == \
        "silo_table.mask_length"

    native_backend.reset_diagnostics()
    mixed = [False, "x"]
    assert st.parse(lines, 1, mixed) == _python_reference(lines, 1, mixed)
    assert native_backend.status()["fallbacks"][-1]["reason"] == \
        "silo_table.mask_value"


@requires_native
def test_lone_surrogates_and_non_text_are_classified(monkeypatch):
    lines = ["| a |", "| --- |", "| \ud800 |"]
    expected = _python_reference(lines, 0)
    monkeypatch.setenv(native_backend.ENV, "rust")
    assert st.parse(lines, 0) == expected
    assert native_backend.status()["fallbacks"][-1]["reason"] == \
        "silo_table.lone_surrogate"

    native_backend.reset_diagnostics()
    with pytest.raises(AttributeError):
        st.parse(["| a |", 42], 0)
    assert native_backend.status()["fallbacks"][-1]["reason"] == \
        "silo_table.line"

    native_backend.reset_diagnostics()
    with pytest.raises(TypeError):
        st.parse(None, 0)
    assert native_backend.status()["fallbacks"][-1]["reason"] == \
        "silo_table.lines"


@requires_native
def test_strict_rust_refuses_unrepresentable_input(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported) as caught:
        st.parse(["| a |", "| --- |"], True)
    assert caught.value.reason == "silo_table.index_type"


@requires_native
def test_native_parse_receipt_is_real(monkeypatch):
    lines = ["| a | b |", "| --- | --- |", "| x | y |"]
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    native_backend.reset_diagnostics()
    st.parse(lines, 0)
    receipts = native_backend.status()["receipts"]["silo_table.parse"]
    assert receipts.get("native") == 1
