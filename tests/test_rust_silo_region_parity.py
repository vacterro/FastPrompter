"""SiloRegion parity (Python vs native).

Exact ``(first, last)`` spans for ``table_region`` / ``board_region`` over
explicit fence/separator/board cases and a generated corpus, in
python/shadow/rust/strict. Unrepresentable inputs are classified, never
counted as native coverage. No production data is read.
"""

from __future__ import annotations

import os
import random

import pytest

from fastprompter.core import native_backend
from fastprompter.ui import silo_region as sr

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")

TABLE_LINES = [
    [],
    ["no table"],
    ["| a | b |"],
    ["| a | b |", "| --- | --- |"],
    ["notes", "| a |", "| --- |", "| x |", "footer"],
    ["| a |", "| --- |", "| x |", "| y |"],
    ["| a | b |", "| --- | --- |", "", "| x | y |"],
    ["| a | b |", "| --- | --- |", "text", "| x | y |"],
    ["| --- | --- |", "| x | y |"],
    ["| a | b |", "| :: | -- |"],
    [r"| a\|b | c |", r"| --- | --- |", r"| x\|y | z |"],
    ["  | a | b |  ", "  | --- | --- |  ", "  | x | y |  "],
    ["```", "| a |", "| --- |", "```"],
    ["```", "| a |", "| --- |", "```", "| b |", "| --- |"],
    ["~~~", "| a |", "| --- |", "~~~"],
    ["```", "| a |", "| --- |", "```x", "| b |", "| --- |"],
    ["## Список", "| файл | 😀 |", "| --- | --- |", "| данные | x |"],
    ["| a | b |\r", "| --- | --- |\r", "| x | y |\r"],
    ["||", "||"],
    ["| | |", "| - | - |"],
    ["| a | b |"] * 30,
    ["| a | b |"] * 30 + ["| --- | --- |"],
    ["prose"] * 200 + ["| a |", "| --- |", "| 1 |"],
]

BOARD_LINES = [
    [],
    ["no board"],
    ["## To Do", "- [ ] write", "- [x] read"],
    ["# Sprint", "", "## To Do", "- [ ] write the thing", "", "## Done", "- [x] done"],
    ["notes", "## A", "- [ ] x", "", "## B"],
    ["## A", "## B", "## C"],
    ["## A", "- [ ] two", "  continuation", "", "   ", "prose after blanks"],
    ["## A", "- [ ] x", "", ""],
    ["### Deep", "- [ ] x"],
    ["#### not a column", "- [ ] x"],
    ["## A\r", "- [ ] x\r"],
    ["## Список", "- [ ] задача"],
    ["## A", "* bullet", "+ [X] done"],
    ["## A", " - indented not card", "- [ ] real", ""],
]


def _fuzz_corpus() -> tuple[list[list[str]], list[list[str]]]:
    rng = random.Random(20261210)
    table_frag = ["| a | b |", "| --- | --- |", "| :-- | --: |", "| x | y |",
                  "|---|", "| - |", "|", "||", "| | |", "text", "", "   ",
                  "```", "~~~", "```x", "  | a |  ", "| файл | 😀 |", "\t",
                  r"| a\|b | c |"]
    board_frag = ["## A", "## B", "### C", "# notcol", "- [ ] card",
                  "- [x] done card", "* bullet", "continuation", "  indented",
                  "", "   ", "prose", "## Список", "- [ ] задача"]
    tables = [[rng.choice(table_frag) for _ in range(rng.randint(0, 12))]
              for _ in range(300)]
    boards = [[rng.choice(board_frag) for _ in range(rng.randint(0, 12))]
              for _ in range(300)]
    return tables, boards


TABLE_FUZZ, BOARD_FUZZ = _fuzz_corpus()
TABLE_CORPUS = TABLE_LINES + TABLE_FUZZ
BOARD_CORPUS = BOARD_LINES + BOARD_FUZZ


@pytest.fixture(autouse=True)
def _clean_diagnostics():
    native_backend.reset_diagnostics()
    yield
    native_backend.reset_diagnostics()


def _ref_table(lines):
    had = native_backend.ENV in os.environ
    saved = os.environ.get(native_backend.ENV)
    native_backend.set_mode("python")
    try:
        return sr._py_table_region(lines)
    finally:
        if had:
            native_backend.set_mode(saved)
        else:
            os.environ.pop(native_backend.ENV, None)


def _ref_board(lines):
    had = native_backend.ENV in os.environ
    saved = os.environ.get(native_backend.ENV)
    native_backend.set_mode("python")
    try:
        return sr._py_board_region(lines)
    finally:
        if had:
            native_backend.set_mode(saved)
        else:
            os.environ.pop(native_backend.ENV, None)


def _assert_parity(monkeypatch, mode: str) -> None:
    expected_table = [_ref_table(lines) for lines in TABLE_CORPUS]
    expected_board = [_ref_board(lines) for lines in BOARD_CORPUS]
    monkeypatch.setenv(native_backend.ENV, mode)
    for lines, reference in zip(TABLE_CORPUS, expected_table):
        assert sr.table_region(lines) == reference, repr(lines)
    for lines, reference in zip(BOARD_CORPUS, expected_board):
        assert sr.board_region(lines) == reference, repr(lines)
    if mode in ("shadow", "rust", "strict_rust"):
        assert native_backend.status()["mismatches"] == []


def test_python_mode_matches_the_canonical_region_finder(monkeypatch):
    _assert_parity(monkeypatch, "python")


@requires_native
def test_shadow_mode_matches(monkeypatch):
    _assert_parity(monkeypatch, "shadow")


@requires_native
def test_rust_mode_matches(monkeypatch):
    _assert_parity(monkeypatch, "rust")


@requires_native
def test_strict_rust_matches(monkeypatch):
    _assert_parity(monkeypatch, "strict_rust")


@requires_native
def test_tuple_input_is_accepted(monkeypatch):
    lines = ("| a |", "| --- |", "| x |")
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    assert sr.table_region(lines) == _ref_table(list(lines))
    board = ("## A", "- [ ] x", "")
    assert sr.board_region(board) == _ref_board(list(board))


@requires_native
def test_lone_surrogates_and_non_text_are_classified(monkeypatch):
    lines = ["| a |", "| --- |", "| \ud800 |"]
    expected = _ref_table(lines)
    monkeypatch.setenv(native_backend.ENV, "rust")
    assert sr.table_region(lines) == expected
    reasons = [f["reason"] for f in native_backend.status()["fallbacks"]
               if "reason" in f]
    assert "silo_region.lone_surrogate" in reasons

    native_backend.reset_diagnostics()
    with pytest.raises(AttributeError):
        sr.table_region(["| a |", 42])
    assert native_backend.status()["fallbacks"][-1]["reason"] == \
        "silo_region.line"

    native_backend.reset_diagnostics()
    with pytest.raises(TypeError):
        sr.table_region(None)
    assert native_backend.status()["fallbacks"][-1]["reason"] == \
        "silo_region.lines"


@requires_native
def test_strict_rust_refuses_unrepresentable_input(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported) as caught:
        sr.table_region(["\ud800"])
    assert caught.value.reason == "silo_region.lone_surrogate"


@requires_native
def test_native_region_receipts_are_real(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    native_backend.reset_diagnostics()
    sr.table_region(["| a |", "| --- |"])
    # board_region is reference-only (public path 0.746x): no dispatch, so
    # no receipt; the native export is parity-checked directly instead.
    receipts = native_backend.status()["receipts"]
    assert receipts["silo_region.table_region"].get("native") == 1
    assert "silo_region.board_region" not in receipts
    board_lines = ["## A", "- [ ] x", ""]
    assert NATIVE.silo_region_board(board_lines) == _ref_board(board_lines)


@requires_native
def test_split_splice_inverse_unchanged(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    lines = ["# T", "", "| a |", "| --- |", "", "footer"]
    span = sr.table_region(lines)
    prefix, region, suffix = sr.split(lines, span)
    assert sr.splice(prefix, region, suffix) == "\n".join(lines)
    prefix, region, suffix = sr.split(lines, None)
    assert (prefix, region, suffix) == (lines, [], [])
    assert sr.splice(prefix, region, suffix) == "\n".join(lines)
