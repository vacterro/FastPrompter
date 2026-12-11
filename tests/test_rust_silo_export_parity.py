"""Silo-export stem parity (Python canon vs Rust stage, T-1586).

Exact title/stem results in python/shadow/rust/strict_rust modes. The
timestamp formatting and the scratch-file writes stay Python by design;
what is proven here is the pure text slice feeding the drag filename.
Lone-surrogate text is classified unsupported, never counted as native
coverage.
"""

from __future__ import annotations

import datetime
import random

import pytest

from fastprompter.core import native_backend
from fastprompter.core import silo_export as E

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")

WHEN = datetime.datetime(2026, 8, 5, 17, 30)

CASES = [
    "# Fix the parser\n\nbody", "alpha beta gamma delta epsilon",
    "- [ ] buy milk today please", "\u2022 one two three four",
    "# a/b\\c:d*e?f\"g<h>i|j", "", "\n\n   \n", "> > quoted words here now",
    "## **bold** title words", "[x] done task words here",
    "  [X]  spaced task", "* item one two three", "- - - dashes words",
    "#[tag] rest words here", "\tTabbed lead words here",
    "#\ttab after hash", "normal", "##no space title",
    "#\u00a0nbsp after hash", "\u00a0\u2003lead ws words here",
    "a\rb c d e", "a\u2028b c d e", "a\u0085b c d e", "a\x0bb c d e",
    "a\x1fb c d e", "[x] \u732bax\u00e9>", "x " * 80, "_._ leading dots",
    "trailing...>><<", "[ ][x] double boxes here", ">[x]a after markers",
]


@pytest.fixture(params=["python", "shadow", "rust", "strict_rust"])
def backend(request, monkeypatch):
    monkeypatch.setenv(native_backend.ENV, request.param)
    if request.param != "python" and native_backend.load_native() is None:
        pytest.skip("optional extension not installed")
    native_backend.reset_diagnostics()
    yield request.param
    native_backend.reset_diagnostics()


@requires_native
def test_title_and_stem_match_canon_on_samples(backend):
    for text in CASES:
        assert E._title_from(text) == E._py_title_from(text), (backend, text)
        assert E._drag_stem(text) == E._py_drag_stem(text), (backend, text)
        assert E.drag_filename(text, WHEN) == (
            f"{E._py_drag_stem(text)}_20260805_1730.md"), (backend, text)
    if backend == "strict_rust":
        # _drag_stem and drag_filename (via _drag_stem) each dispatch once
        # per case.
        assert native_backend.receipts()["silo_export.drag_stem"]["native"] \
            >= len(CASES)


@requires_native
def test_hostile_fuzz_matches_canon(backend):
    rng = random.Random(1586)
    alphabet = list("ab #*>-\u2022[]xX\t") + [
        "[ ]", "[x]", "[X]", "##", "> ", "- ", "\u00a0", "\u2003",
        "\n", "\r\n", "\u2028", "\u0085", "\u00e9", "\u732b",
        "\U0001f3af", "_", ".", "/",
    ]
    for _ in range(6000):
        text = "".join(rng.choices(alphabet, k=rng.randint(0, 18)))
        assert E._title_from(text) == E._py_title_from(text), text
        assert E._drag_stem(text) == E._py_drag_stem(text), text


def test_surrogate_is_unsupported_not_native(backend):
    if backend == "strict_rust":
        with pytest.raises(native_backend.NativeInputUnsupported):
            E._drag_stem("x\ud800y")
    else:
        assert E._drag_stem("x\ud800y") == E._py_drag_stem("x\ud800y")
