"""T-1551 / RUST-001 pilot 4 — Qt/Python coordinate parity (Python vs native).

The Python bridge in `fastprompter.ui.qt_text_coords` is canonical. These
controls:

* compare every public function against the `_py_` canonical implementation
  over explicit astral/BMP edge cases and a deterministic fuzz corpus;
* compare EVERY Python index and EVERY Qt UTF-16 position, including negative
  and out-of-range values and the mid-surrogate position;
* prove SHADOW returns Python and records no mismatch;
* prove RUST and STRICT_RUST return the same results as Python;
* prove STRICT_RUST refuses inputs the native contract cannot represent
  instead of silently running Python, and relaxed modes preserve the Python
  behavior for them;
* prove a native receipt exists for every migrated function.

No production data is read or written.
"""

from __future__ import annotations

import random

import pytest

from fastprompter.core import native_backend
from fastprompter.ui import qt_text_coords as q

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed"
)

ALPHABET = list("ab \t[]()_-#.abcXYZ019" "õäöüß абвгд 日本語 😀🎉👨‍👩‍👧‍👦")

EXPLICIT = [
    "",
    "a",
    "abc",
    "😀",
    "😀😀",
    "A😀B",
    "😀A",
    "A😀",
    "日本語",
    "áéí",
    "👨‍👩‍👧‍👦",
    "A👨‍👩‍👧‍👦B",
    "start 😀 middle 日 end",
    "line\n😀\r\nnext",
    "# Заголовок [файл](данные/тест😀.md) хвост",
    "a" * 64 + "😀" + "b" * 64,
]


def _fuzz_corpus() -> list[str]:
    rng = random.Random(20261207)
    corpus = []
    for _ in range(120):
        length = rng.randint(0, 40)
        corpus.append("".join(rng.choice(ALPHABET) for _ in range(length)))
    return corpus


CORPUS = EXPLICIT + _fuzz_corpus()


@pytest.fixture(autouse=True)
def _clean_diagnostics():
    native_backend.reset_diagnostics()
    yield
    native_backend.reset_diagnostics()


def _positions(length: int) -> list[int]:
    return list(range(-3, length + 4)) + [length + 100, -100]


def _assert_text_parity(text: str) -> None:
    units = q._py_qt_units(text)
    assert q.qt_units(text) == units, repr(text)
    for index in _positions(len(text)):
        assert q.py_to_qt(text, index) == q._py_py_to_qt(text, index), (repr(text), index)
    for position in _positions(units):
        assert q.qt_to_py(text, position) == q._py_qt_to_py(text, position), (
            repr(text),
            position,
        )


def _assert_span_parity(text: str) -> None:
    length = len(text)
    spans = [
        (0, 0),
        (-5, 0),
        (0, 99),
        (1, 2),
        (length, length),
        (length + 10, length + 20),
        tuple(sorted((length // 2, length - 1 if length else 0))),
    ]
    assert q.convert_spans_py_to_qt(text, spans) == q._py_convert_spans_py_to_qt(
        text, spans
    ), repr(text)


def _assert_mode_parity(monkeypatch, mode: str) -> None:
    monkeypatch.setenv(native_backend.ENV, mode)
    for text in CORPUS:
        _assert_text_parity(text)
        _assert_span_parity(text)
    if mode in ("shadow", "rust", "strict_rust"):
        assert native_backend.status()["mismatches"] == []


def test_python_mode_matches_the_canonical_bridge(monkeypatch):
    _assert_mode_parity(monkeypatch, "python")


@requires_native
def test_shadow_mode_matches_the_canonical_bridge(monkeypatch):
    _assert_mode_parity(monkeypatch, "shadow")


@requires_native
def test_rust_mode_matches_the_canonical_bridge(monkeypatch):
    _assert_mode_parity(monkeypatch, "rust")


@requires_native
def test_strict_rust_matches_the_canonical_bridge(monkeypatch):
    _assert_mode_parity(monkeypatch, "strict_rust")


@requires_native
def test_native_receipts_cover_every_migrated_function(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    q.qt_units("A😀B")
    q.py_to_qt("A😀B", 2)
    q.qt_to_py("A😀B", 2)
    q.convert_spans_py_to_qt("A😀B", [(0, 3)])
    receipts = native_backend.receipts()
    for name in (
        "qt_text_coords.qt_to_py",
        "qt_text_coords.convert_spans_py_to_qt",
    ):
        assert receipts.get(name, {}).get("native", 0) >= 1, (name, receipts)


@requires_native
def test_strict_rust_refuses_what_the_native_contract_cannot_represent(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported):
        q.qt_to_py("abc", "1")
    with pytest.raises(native_backend.NativeInputUnsupported):
        q.convert_spans_py_to_qt("abc", (pair for pair in [(0, 1)]))


def test_the_per_call_getters_never_dispatch():
    """Measured regression: the single-endpoint native path was slower."""
    with pytest.raises(AttributeError):
        q.qt_units(None)
    with pytest.raises(TypeError):
        q.py_to_qt("abc", 1.5)


def test_relaxed_modes_preserve_python_behavior_for_unsupported_input(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "rust")
    assert q.py_to_qt(None, 0) == 0
    assert q.qt_to_py(None, 0) == 0
    assert q.convert_spans_py_to_qt("abc", ((0, 1), (1, 2))) == [(0, 1), (1, 2)]
    fallbacks = native_backend.status()["fallbacks"]
    assert fallbacks
    assert {item["category"] for item in fallbacks} == {"unsupported_input"}


def test_coordinate_system_boundary_is_pinned(monkeypatch):
    """The exact T-1269 contract: one astral char is two Qt units, one Python char."""
    monkeypatch.setenv(native_backend.ENV, "python")
    text = "A😀B"
    assert q.qt_units(text) == 4
    assert q.py_to_qt(text, 2) == 3
    assert q.qt_to_py(text, 2) == 1  # mid-pair maps to the character itself
    assert q.qt_to_py(text, 3) == 2
    assert q.convert_spans_py_to_qt(text, [(1, 2)]) == [(1, 3)]
