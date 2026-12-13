"""One clipboard TSV codec for the table grid (T-1457 Stage 2).

Tab-separated values is the only interchange every spreadsheet and every
shell agrees on, but plain TSV has no way to carry a tab, a line break or a
quotation mark INSIDE a cell.  Excel and every other spreadsheet therefore
use the RFC-4180 quoting convention with a tab delimiter: a field whose text
contains a quote, a tab or a line break is wrapped in double quotes, and each
quote inside it is doubled.  ``"alpha<TAB>beta"<TAB>X`` is TWO cells, and the
first one contains a literal tab.

Both directions of the table clipboard go through this module, so a copy can
never produce something the paste reads differently.

Why the parse is not ``str.split``: a quoted field may contain the delimiter
and the row separator, so the payload is a single pass over characters with a
quoting state.  The pass is also the budget guard -- :func:`scan_shape`
counts rows and columns without allocating a single cell string, so an
oversized clipboard is refused before the grid is materialised.

The decoder is deliberately LENIENT about a leading quote that is not a
well-formed quoted field (a payload from a plain text editor whose cell text
happens to start with a quote): such a field is read literally, exactly as
the pre-T-1457 split did, so an ordinary paste is never refused and never
silently altered.  A well-formed quoted field is always decoded, and this
module's encoder always emits well-formed output, so a copy/paste round-trip
is exact.

The module also has an optional Rust backend selected by
``fastprompter.core.native_backend``; ``python`` remains the default and the
byte-for-byte authority.
"""

from __future__ import annotations

from fastprompter.core import native_backend

QUOTE = '"'
DELIMITER = "\t"


# --- Python implementation (the canonical behavior) -----------------------

def _py_encode_cell(cell) -> str:
    text = "" if cell is None else str(cell)
    if any(ch in text for ch in (QUOTE, DELIMITER, "\n", "\r")):
        return QUOTE + text.replace(QUOTE, QUOTE * 2) + QUOTE
    return text


def _py_encode_grid(rows) -> str:
    if not rows:
        return ""
    encoded_rows = []
    for row in rows:
        if len(row) == 1 and (row[0] == "" or row[0] is None):
            encoded_rows.append(QUOTE * 2)
        else:
            encoded_rows.append(DELIMITER.join(_py_encode_cell(c) for c in row))
    return "\n".join(encoded_rows)


def _quoted_end(payload: str, start: int) -> int | None:
    """Index of the closing quote of a well-formed quoted field, or None.

    ``None`` means "not a quoted field": no closing quote before the end, or
    a closing quote followed by something other than a delimiter, a line
    break or the end of the payload.  The caller then reads the field
    literally, which is what keeps a stray quote harmless.
    """
    i = start + 1
    n = len(payload)
    while i < n:
        ch = payload[i]
        if ch == QUOTE:
            if i + 1 < n and payload[i + 1] == QUOTE:
                i += 2
                continue
            nxt = payload[i + 1] if i + 1 < n else ""
            return i if nxt in ("", DELIMITER, "\r", "\n") else None
        i += 1
    return None


def _parse(payload: str, collect: bool):
    """Single pass over ``payload``.

    Returns ``(grid, n_rows, n_cols)``.  ``grid`` is None unless ``collect``
    is true; the row/column counts are produced by the SAME state machine, so
    a cheap shape check and the materialised grid can never disagree.
    """
    if not payload:
        return ([] if collect else None), 0, 0

    grid = [] if collect else None
    row: list[str] = []
    field: list[str] = []
    n_rows = 1
    n_cols = 1
    trailing_empty = 0
    fields_in_row = 0
    row_any_char = False
    field_empty = True
    i = 0
    n = len(payload)

    def end_row() -> None:
        nonlocal n_rows, n_cols, trailing_empty, fields_in_row, row_any_char, field_empty
        n_cols = max(n_cols, fields_in_row + 1)
        if collect:
            row.append("".join(field))
            grid.append(row[:])
            row.clear()
            field.clear()
        field_empty = True
        trailing_empty = trailing_empty + 1 if not row_any_char \
            and fields_in_row == 0 else 0
        fields_in_row = 0
        row_any_char = False
        n_rows += 1

    while i < n:
        ch = payload[i]
        if ch == QUOTE and field_empty:
            end = _quoted_end(payload, i)
            if end is not None:
                if collect:
                    field.append(payload[i + 1:end].replace(QUOTE * 2, QUOTE))
                row_any_char = True
                field_empty = False
                i = end + 1
                continue
        if ch == DELIMITER:
            if collect:
                row.append("".join(field))
                field.clear()
            field_empty = True
            fields_in_row += 1
            i += 1
            continue
        if ch in "\r\n":
            if ch == "\r" and i + 1 < n and payload[i + 1] == "\n":
                i += 1
            end_row()
            i += 1
            continue
        if collect:
            field.append(ch)
        row_any_char = True
        field_empty = False
        i += 1

    n_cols = max(n_cols, fields_in_row + 1)
    if collect:
        row.append("".join(field))
        grid.append(row)
    if not row_any_char and fields_in_row == 0:
        trailing_empty += 1
    else:
        trailing_empty = 0

    if collect:
        for _ in range(trailing_empty):
            if grid:
                grid.pop()
    final_rows = max(0, n_rows - trailing_empty)
    final_cols = n_cols if final_rows > 0 else 0
    return grid, final_rows, final_cols


def _py_scan_shape(payload: str) -> tuple[int, int]:
    _, rows, cols = _parse(payload, collect=False)
    return rows, cols


def _py_decode_grid(payload: str) -> list[list[str]]:
    grid, _, _ = _parse(payload, collect=True)
    return grid


def _py_has_multiline_cell(grid) -> bool:
    for row in grid:
        for cell in row:
            if "\n" in cell or "\r" in cell:
                return True
    return False


# --- native eligibility gates --------------------------------------------

def _cell_ok(value):
    # NIGHT HUNT 3/10: same lone-surrogate hole as hashtags._text_ok —
    # the Python path accepts surrogates, PyO3 cannot encode them.
    if value is None:
        return True
    if not isinstance(value, str):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _rows_ok(rows):
    if not isinstance(rows, (list, tuple)):
        return False
    for row in rows:
        if not isinstance(row, (list, tuple)):
            return False
        if not all(_cell_ok(cell) for cell in row):
            return False
    return True


def _grid_ok(grid):
    if not isinstance(grid, (list, tuple)):
        return False
    for row in grid:
        if not isinstance(row, (list, tuple)):
            return False
        if not all(_cell_ok(cell) and cell is not None for cell in row):
            return False
    return True


# --- public API -----------------------------------------------------------

def encode_cell(cell) -> str:
    """One cell as a TSV field: quoted only when quoting is required."""
    return native_backend.dispatch(
        "clipboard_tsv.encode_cell",
        lambda: _py_encode_cell(cell),
        lambda native: native.encode_cell(cell),
        unsupported_reason=None if _cell_ok(cell)
        else "cell is not str/None")


def encode_grid(rows) -> str:
    """A rectangular grid as a TSV payload, one row per line."""
    values = [[cell for cell in row] for row in rows] if _rows_ok(rows) else None
    return native_backend.dispatch(
        "clipboard_tsv.encode_grid",
        lambda: _py_encode_grid(rows),
        lambda native: native.encode_grid(values),
        unsupported_reason=None if values is not None
        else "rows is not a list/tuple of list/tuple of str/None")


def scan_shape(payload: str) -> tuple[int, int]:
    """``(rows, columns)`` of a payload, without materialising any cell."""
    return native_backend.dispatch(
        "clipboard_tsv.scan_shape",
        lambda: _py_scan_shape(payload),
        lambda native: tuple(native.scan_shape(payload)),
        unsupported_reason=None if isinstance(payload, str)
        else "payload is not str")


def decode_grid(payload: str) -> list[list[str]]:
    """The rectangular grid a payload describes.

    Raises nothing: a payload this module's encoder produced always decodes
    back to the grid it was encoded from.
    """
    return native_backend.dispatch(
        "clipboard_tsv.decode_grid",
        lambda: _py_decode_grid(payload),
        lambda native: native.decode_grid(payload),
        unsupported_reason=None if isinstance(payload, str)
        else "payload is not str")


def has_multiline_cell(grid) -> bool:
    """True when any cell holds a line break.

    The canonical markdown table format is ONE LINE PER ROW, so a cell
    containing a line break cannot be written back losslessly: the caller
    must refuse the payload instead of silently corrupting the document.
    """
    # Adoption Policy 2.0 (T-1598): the 1000x10 bench grid measured
    # 0.428x because [list(row) for row in grid] rebuilds the whole
    # grid before crossing. Size-gated: small grids stay in-process;
    # large grids dispatch with the (already-paid) copy. Threshold
    # 256 rows: below it the copy+crossing dominates any scan saving.
    rows = None
    try:
        rows = len(grid)  # type: ignore[arg-type]
    except TypeError:
        rows = None
    # Size-gating must not bypass admission: a small grid the native
    # kernel cannot represent still routes through dispatch() so strict
    # refuses it instead of silently answering in Python (T-1601/T-1605).
    if rows is not None and rows < 256 and _grid_ok(grid):
        return native_backend.dispatch_to_python(
            "clipboard_tsv.has_multiline_cell",
            lambda: _py_has_multiline_cell(grid),
            "adoption.python_intentional:has_multiline_small_0.428x")
    return native_backend.dispatch(
        "clipboard_tsv.has_multiline_cell",
        lambda: _py_has_multiline_cell(grid),
        lambda native: native.has_multiline_cell([list(row) for row in grid]),
        unsupported_reason=None if _grid_ok(grid)
        else "grid is not a list/tuple of list/tuple of str")
