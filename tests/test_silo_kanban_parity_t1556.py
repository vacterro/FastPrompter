"""T-1556 / T-1559 — SiloKanban reference port and the adoption reversal.

The Rust parser started as pilot-7 (adopted when Python parsed each card line
three times). T-1559 reduced the Python parser to ONE regex match per card
line; the native public path then measured 0.733x, so the dispatch was
withdrawn. The Rust port stays as a reference-only parity control and is
tested directly against the canonical Python parser.

No production data is read.
"""

from __future__ import annotations

import random

import pytest

from fastprompter.core import native_backend
from fastprompter.ui import silo_kanban as sk

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")

EXPLICIT = [
    [],
    ["no columns"],
    ["##"],
    ["#### four"],
    ["## A"],
    ["## A", "- c"],
    ["## A", "- [x] c"],
    ["## A", "- [X] c"],
    ["## A", "- [ ]"],
    ["## A", "- [y] c"],
    ["## A", "* c", "+ d"],
    ["## A", "-  c"],
    ["## A", "\t- c"],
    ["## A", " - c"],
    ["## A", "- c", "", "  cont", "", "- d"],
    ["## A", "- c", "text"],
    ["## A", "## B"],
    ["## A", "- [ ] x", "  cont", "## B", "- [x] y"],
    ["### Three", "- card"],
    ["## Список", "- [ ] задача 😀", "  продолжение"],
    ["##  spaced  ", "- card"],
    ["## A\r", "- card\r"],
    ["## A\nName"],
    ["## A", "- \n body"],
    ["", "## A", ""],
]


def _fuzz_corpus() -> list[list[str]]:
    rng = random.Random(20261208)
    fragments = [
        "## To Do", "## Doing", "### Done", "##  ", "#### no",
        "- [ ] card", "- [x] done", "- [X] shout", "- [y] odd",
        "* star", "+ plus", "-  wide", "\t- tab", " - indent",
        "  continuation", "continuation", "", "   ", "text",
        "## Список", "- [ ] задача 😀", "\r", "## A\r",
    ]
    corpus = []
    for _ in range(300):
        corpus.append([rng.choice(fragments)
                       for _ in range(rng.randint(0, 14))])
    return corpus


CORPUS = EXPLICIT + _fuzz_corpus()


def _python_reference(lines):
    return sk._py_parse(lines)


@requires_native
def test_native_reference_matches_the_canonical_parser():
    for lines in CORPUS:
        assert sk._board_from_native(
            NATIVE.silo_kanban_parse(lines)) == _python_reference(lines), \
            repr(lines[:5])


@requires_native
def test_public_parser_stays_python_in_every_mode(monkeypatch):
    for mode in ("python", "shadow", "rust", "strict_rust"):
        monkeypatch.setenv(native_backend.ENV, mode)
        native_backend.reset_diagnostics()
        for lines in CORPUS:
            assert sk.parse(lines) == _python_reference(lines), repr(lines[:5])
        assert native_backend.status()["mismatches"] == []
        assert native_backend.status()["receipts"].get(
            "silo_kanban.parse") is None


@requires_native
def test_one_match_python_parser_keeps_every_card_field():
    lines = ["## A", "- [x] done", "  continuation", "- [ ] open",
             "## B", "* [X] shout"]
    board = sk.parse(lines)
    assert [c.name for c in board.columns] == ["A", "B"]
    assert [(c.first, c.last, c.text, c.done) for c in board.columns[0].cards] \
        == [(1, 2, "done", True), (3, 3, "open", False)]
    assert board.columns[1].cards[0].done is True


def test_public_parser_does_not_require_a_native_module(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "python")
    assert sk.parse(["## A", "- x"]) == _python_reference(["## A", "- x"])
    with pytest.raises(TypeError):
        sk.parse(["## A", 42])
