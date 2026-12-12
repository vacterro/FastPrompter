"""T-1555 Wave E — explicit Qt-coordinate native eligibility.

The native binding can carry only UTF-8 Python strings and i64 positions. These
controls prove that ordinary modes keep the canonical Python outcome for
everything else while STRICT_RUST refuses truthfully, and that the python-only
route never pays for the eligibility scan.

Synthetic data only.
"""

from __future__ import annotations

import os

import pytest

from fastprompter.core import native_backend
from fastprompter.ui import qt_text_coords

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")

HUGE = 2 ** 63


@pytest.fixture(autouse=True)
def _clean_diagnostics():
    native_backend.reset_diagnostics()
    yield
    native_backend.reset_diagnostics()


def _python(mode_call, *args, **kwargs):
    had = native_backend.ENV in os.environ
    saved = os.environ.get(native_backend.ENV)
    native_backend.set_mode("python")
    try:
        return mode_call(*args, **kwargs)
    finally:
        if had:
            native_backend.set_mode(saved)
        else:
            os.environ.pop(native_backend.ENV, None)


@requires_native
@pytest.mark.parametrize("text,index", [
    ("😀x", 0),
    ("😀x", 1),
    ("😀x", 2),
    ("😀x", 3),
    ("😀x", 10),
    ("😀x", -5),
])
def test_supported_qt_positions_match_python(monkeypatch, text, index):
    expected = _python(qt_text_coords.qt_to_py, text, index)
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    assert qt_text_coords.qt_to_py(text, index) == expected
    receipts = native_backend.status()["receipts"]["qt_text_coords.qt_to_py"]
    assert receipts.get("native") == 1


@requires_native
@pytest.mark.parametrize("text,index,reason", [
    ("😀x", HUGE, "qt_text_coords.index_range"),
    ("😀x", -HUGE - 1, "qt_text_coords.index_range"),
    ("😀x", True, "qt_text_coords.index_type"),
    (None, 0, "qt_text_coords.text"),
    ("\ud800", 0, "qt_text_coords.lone_surrogate"),
])
def test_unrepresentable_positions_fall_back_and_are_classified(
        monkeypatch, text, index, reason):
    expected = _python(qt_text_coords.qt_to_py, text, index)
    monkeypatch.setenv(native_backend.ENV, "rust")
    assert qt_text_coords.qt_to_py(text, index) == expected
    fallback = native_backend.status()["fallbacks"][-1]
    assert fallback["category"] == "unsupported_input"
    assert fallback["reason"] == reason
    receipts = native_backend.status()["receipts"]["qt_text_coords.qt_to_py"]
    assert receipts.get("native", 0) == 0


@requires_native
def test_int_and_str_subclasses_keep_the_python_outcome(monkeypatch):
    class MyInt(int):
        pass

    class MyStr(str):
        pass

    expected_index = _python(qt_text_coords.qt_to_py, MyStr("😀x"), MyInt(1))
    monkeypatch.setenv(native_backend.ENV, "rust")
    assert qt_text_coords.qt_to_py(MyStr("😀x"), MyInt(1)) == expected_index
    fallback = native_backend.status()["fallbacks"][-1]
    assert fallback["reason"] == "qt_text_coords.text"
    native_backend.reset_diagnostics()
    expected_text = _python(qt_text_coords.qt_to_py, "😀x", MyInt(1))
    assert qt_text_coords.qt_to_py("😀x", MyInt(1)) == expected_text
    fallback = native_backend.status()["fallbacks"][-1]
    assert fallback["reason"] == "qt_text_coords.index_type"


@requires_native
def test_strict_rust_refuses_unrepresentable_positions(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported) as caught:
        qt_text_coords.qt_to_py("😀x", HUGE)
    assert caught.value.reason == "qt_text_coords.index_range"


@requires_native
def test_supported_spans_execute_natively(monkeypatch):
    text = "😀a😀b"
    spans = [(0, 1), (1, 3), (3, 5)]
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    native_backend.reset_diagnostics()
    assert qt_text_coords.convert_spans_py_to_qt(text, spans) == \
        _python(qt_text_coords.convert_spans_py_to_qt, text, spans)
    receipts = native_backend.status()["receipts"][
        "qt_text_coords.convert_spans_py_to_qt"]
    assert receipts.get("native") == 1


@requires_native
def test_empty_span_list_executes_natively(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    native_backend.reset_diagnostics()
    assert qt_text_coords.convert_spans_py_to_qt("😀", []) == []
    receipts = native_backend.status()["receipts"][
        "qt_text_coords.convert_spans_py_to_qt"]
    assert receipts.get("native") == 1


@requires_native
def test_generator_spans_fall_back_and_keep_the_python_result(monkeypatch):
    text = "😀ab"
    pairs = [(0, 1), (1, 3)]
    expected = _python(qt_text_coords.convert_spans_py_to_qt, text, pairs)
    monkeypatch.setenv(native_backend.ENV, "rust")
    result = qt_text_coords.convert_spans_py_to_qt(
        text, (pair for pair in pairs))
    assert result == expected
    fallback = native_backend.status()["fallbacks"][-1]
    assert fallback["reason"] == "qt_text_coords.spans_type"


@requires_native
def test_invalid_span_shapes_keep_the_python_behavior(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "rust")
    with pytest.raises(TypeError):
        qt_text_coords.convert_spans_py_to_qt("abc", [(0, 1), None])
    assert native_backend.status()["fallbacks"][-1]["reason"] == \
        "qt_text_coords.span_pair"

    native_backend.reset_diagnostics()
    with pytest.raises(ValueError):
        qt_text_coords.convert_spans_py_to_qt("abc", [(0, 1), (1, 2, 3)])
    assert native_backend.status()["fallbacks"][-1]["reason"] == \
        "qt_text_coords.span_pair"


@requires_native
def test_representable_span_values_keep_the_python_result(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "rust")
    text = "😀ab"
    for spans, reason in (
        ([(0, True)], "qt_text_coords.span_index_type"),
        ([(HUGE, 2)], "qt_text_coords.span_index_range"),
    ):
        native_backend.reset_diagnostics()
        expected = _python(qt_text_coords.convert_spans_py_to_qt, text, spans)
        assert qt_text_coords.convert_spans_py_to_qt(text, spans) == expected
        assert native_backend.status()["fallbacks"][-1]["reason"] == reason


@requires_native
def test_non_text_and_surrogate_spans_keep_python_failures(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "rust")
    with pytest.raises(TypeError):
        qt_text_coords.convert_spans_py_to_qt(None, [(0, 1)])
    assert native_backend.status()["fallbacks"][-1]["reason"] == \
        "qt_text_coords.text"

    native_backend.reset_diagnostics()
    with pytest.raises(UnicodeEncodeError):
        qt_text_coords.convert_spans_py_to_qt("\ud800", [(0, 1)])
    assert native_backend.status()["fallbacks"][-1]["reason"] == \
        "qt_text_coords.lone_surrogate"


@requires_native
def test_strict_rust_refuses_unrepresentable_spans(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported) as caught:
        qt_text_coords.convert_spans_py_to_qt("abc", [(0, True)])
    assert caught.value.reason == "qt_text_coords.span_index_type"


@requires_native
def test_tuple_of_tuple_spans_executes_natively(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    native_backend.reset_diagnostics()
    assert qt_text_coords.convert_spans_py_to_qt(
        "😀x", ((0, 1),)) == [(0, 2)]
    receipts = native_backend.status()["receipts"][
        "qt_text_coords.convert_spans_py_to_qt"]
    assert receipts.get("native") == 1


@requires_native
def test_list_pair_spans_are_classified_unsupported(monkeypatch):
    # A list-of-lists is valid canonical Python but PyO3 needs Rust tuples.
    spans = [[0, 1]]
    expected = _python(qt_text_coords.convert_spans_py_to_qt, "😀x", spans)
    monkeypatch.setenv(native_backend.ENV, "rust")
    assert qt_text_coords.convert_spans_py_to_qt("😀x", spans) == expected
    fallback = native_backend.status()["fallbacks"][-1]
    assert fallback["reason"] == "qt_text_coords.span_pair"
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported) as caught:
        qt_text_coords.convert_spans_py_to_qt("😀x", spans)
    assert caught.value.reason == "qt_text_coords.span_pair"


def test_python_mode_never_evaluates_the_eligibility_probes(monkeypatch):
    def explode(*_args):
        raise AssertionError("python mode must not run native eligibility")

    monkeypatch.setattr(qt_text_coords, "_native_index_reason", explode)
    monkeypatch.setattr(qt_text_coords, "_native_spans_reason", explode)
    monkeypatch.setenv(native_backend.ENV, "python")
    # Qt position 1 lands inside the surrogate pair and truncates to index 0.
    assert qt_text_coords.qt_to_py("😀x", 1) == 0
    assert qt_text_coords.convert_spans_py_to_qt("😀x", [(0, 1)]) == [(0, 2)]
