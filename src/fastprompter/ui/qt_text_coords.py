"""The ONE sanctioned bridge between Qt text positions and Python indexes.

T-1269: ``QTextCursor`` positions are ``QTextDocument`` positions, counted in
UTF-16 code units; Python ``str`` indexes count Unicode code points. The two
coordinate systems diverge the moment a non-BMP character (any emoji, CJK
extension-B, ...) is present -- one such character is two UTF-16 units but one
Python character. Indexing ``toPlainText()`` with a raw Qt position (or the
reverse) silently reads the wrong characters, so formatting spans a shifted
range while the splice lands on the right one: text disappears, duplicates or
is replaced by a neighbour.

THE SPAN CONTRACT (T-1269):

- Qt-side code keeps every position in Qt UTF-16 units and uses these two
  helpers ONLY where a Python string and a Qt position must meet. No
  encode/decode arithmetic scattered through call sites.
- A worker that scans a Python snapshot (the typo checker) keeps producing
  PYTHON code-point spans. The COMPLETE span list is converted to Qt UTF-16
  offsets exactly ONCE, at the GUI/document boundary, against the exact
  immutable snapshot the scan was accepted for -- never against newer text.
- ``editor._typo_spans`` stores QT UTF-16 offsets thereafter, so every
  consumer (underline painting, spelling menu hit test, word replacement)
  shares the same coordinate system.

T-1551 / RUST-001 pilot 4: two functions dispatch through ``core.native_backend``
-- ``qt_to_py`` (one unit scan per call) and ``convert_spans_py_to_qt`` (one
prefix pass per batch) -- because measurement shows them beating the Python
arithmetic on document-sized text. The two single-endpoint getters stay
Python: the measurement showed the native per-call path losing to Python's
C-speed ``encode`` for a prefix, and a slower public path is never adopted.
The Python implementation below stays canonical and the mode is reversible
with ``FASTPROMPTER_RUST_BACKEND=python``.
"""

from __future__ import annotations

from fastprompter.core import native_backend

_I64_MIN = -(2 ** 63)
_I64_MAX = 2 ** 63 - 1


def _native_text_reason(s) -> str | None:
    """Text the native binding cannot carry, classified explicitly."""
    if type(s) is not str:
        return "qt_text_coords.text"
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:
        return "qt_text_coords.lone_surrogate"
    return None


def _native_index_reason(s, i) -> str | None:
    """Native eligibility for one ``(text, position)`` pair.

    Only exact ``str``/``int`` values are native-supported: PyO3 extracts i64
    and a UTF-8 ``str``, while Python's canonical code accepts int subclasses,
    bools and lone surrogates. Those keep their historical Python outcome and
    are never counted as native coverage (T-1555 Wave E).
    """
    reason = _native_text_reason(s)
    if reason is not None:
        return reason
    if type(i) is not int:
        return "qt_text_coords.index_type"
    if not _I64_MIN <= i <= _I64_MAX:
        return "qt_text_coords.index_range"
    return None


def _native_spans_reason(s, spans) -> str | None:
    """Native eligibility for one ``(text, complete span list)`` pair."""
    reason = _native_text_reason(s)
    if reason is not None:
        return reason
    if type(spans) is not list and type(spans) is not tuple:
        return "qt_text_coords.spans_type"
    for item in spans:
        # PyO3 extracts each span as a Rust (i64, i64) TUPLE; a Python list
        # pair is canonical in Python but not representable natively.
        if type(item) is not tuple or len(item) != 2:
            return "qt_text_coords.span_pair"
        for value in item:
            if type(value) is not int:
                return "qt_text_coords.span_index_type"
            if not _I64_MIN <= value <= _I64_MAX:
                return "qt_text_coords.span_index_range"
    return None


def _py_qt_units(s: str) -> int:
    """How many UTF-16 code units ``s`` occupies (Qt's idea of its length)."""
    return len(s.encode("utf-16-le")) // 2


def qt_units(s: str) -> int:
    """How many UTF-16 code units ``s`` occupies (Qt's idea of its length)."""
    return _py_qt_units(s)


def _py_py_to_qt(s: str, i: int) -> int:
    """Convert a Python code-point index in ``s`` to a Qt UTF-16 position."""
    if i <= 0:
        return 0
    if i >= len(s):
        return _py_qt_units(s)
    return _py_qt_units(s[:i])


def py_to_qt(s: str, i: int) -> int:
    """Convert a Python code-point index in ``s`` to a Qt UTF-16 position.

    Not dispatched: the 2026-12 benchmark measured the native single-endpoint
    path slower than Python's ``encode``-based prefix, so the public call site
    keeps the faster implementation. The Rust port stays for parity controls.
    """
    return _py_py_to_qt(s, i)


def _py_qt_to_py(s: str, i: int) -> int:
    """Convert a Qt UTF-16 position into a Python code-point index in ``s``.

    ``i`` is truncated to a code-point boundary: a position landing inside a
    surrogate pair (the boundary of an astral character) maps to the index of
    the character itself.
    """
    if i <= 0:
        return 0
    units = _py_qt_units(s)
    if i >= units:
        return len(s)
    # UTF-16 units -> code points: every code point <= U+FFFF that is not a
    # surrogate occupies one unit; astral characters occupy two. Count the
    # surrogate starts (high surrogates) among the first i units.
    encoded = s.encode("utf-16-le")
    high = sum(1 for k in range(0, i * 2 - 1, 2)
               if 0xD800 <= (encoded[k] | (encoded[k + 1] << 8)) <= 0xDBFF)
    return i - high


def qt_to_py(s: str, i: int) -> int:
    """Convert a Qt UTF-16 position into a Python code-point index in ``s``.

    ``i`` is truncated to a code-point boundary: a position landing inside a
    surrogate pair (the boundary of an astral character) maps to the index of
    the character itself.
    """
    return native_backend.dispatch(
        "qt_text_coords.qt_to_py",
        lambda: _py_qt_to_py(s, i),
        lambda native: native.qt_to_py(s, i),
        unsupported_probe=lambda: _native_index_reason(s, i),
    )


def _py_convert_spans_py_to_qt(s: str, spans) -> list[tuple[int, int]]:
    out = []
    for start, end in spans:
        out.append((_py_py_to_qt(s, start), _py_py_to_qt(s, end)))
    return out


def convert_spans_py_to_qt(s: str, spans) -> list[tuple[int, int]]:
    """Convert a COMPLETE list of Python code-point spans into Qt UTF-16 spans.

    Must be called exactly once, at the GUI/document boundary, with the same
    immutable text snapshot the spans were computed against.
    """
    return native_backend.dispatch(
        "qt_text_coords.convert_spans_py_to_qt",
        lambda: _py_convert_spans_py_to_qt(s, spans),
        lambda native: native.convert_spans_py_to_qt(s, spans),
        unsupported_probe=lambda: _native_spans_reason(s, spans),
    )
