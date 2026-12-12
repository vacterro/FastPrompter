"""Which PART of a silo a visual widget owns.

A Table or Kanban silo is still a markdown silo: it can carry a title, notes
above the board, a footer below it. The visual widgets serialise themselves
back over the silo, so unless they know where they begin and end they take
the rest of the text with them.

Measured before this existed:

    silo:  "# Weekly report / Notes... / | Name | Qty | / ... / And a
            paragraph AFTER the table."
    after one edit in the table widget:  "| # Weekly report |\\n| --- |"

— the heading was parsed as the header row, the blank line ended the table,
and the serialise wrote two lines over the whole silo. The board was less
dramatic and equally wrong: title, goal line and footer all gone.

So the widgets ask here for their region, keep the lines around it, and
splice. The spans come from the same parsers the plain-text editing path
uses (`silo_table`, `silo_kanban`), which is what keeps the two paths from
drifting into disagreeing about what a table is.
"""

from __future__ import annotations

from fastprompter.core import native_backend
from fastprompter.ui import silo_kanban as sk
from fastprompter.ui import silo_table as st


def _native_region_reason(lines) -> str | None:
    """Native eligibility for one region call, classified explicitly.

    The native finder can carry a list/tuple of UTF-8 strings. Everything
    else keeps its historical Python outcome and is never counted as native
    coverage (same contract as ``silo_table`` parse).
    """
    if type(lines) is not list and type(lines) is not tuple:
        return "silo_region.lines"
    for line in lines:
        if type(line) is not str:
            return "silo_region.line"
        try:
            line.encode("utf-8")
        except UnicodeEncodeError:
            return "silo_region.lone_surrogate"
    return None


def table_region(lines: list[str]) -> tuple[int, int] | None:
    """(first, last) of the first markdown table, or None if there is none.

    Lines inside a code fence never qualify: a fenced pipe run is the user's
    sample text, and claiming it would hand it to the table widget to rewrite.

    The Python scan is canonical; the optional native finder computes the
    fence mask and every candidate in one batch, so a document of pipe rows
    without a separator no longer re-marshals per candidate.
    """
    return native_backend.dispatch(
        "silo_region.table_region",
        lambda: _py_table_region(lines),
        lambda native: native.silo_region_table(list(lines)),
        unsupported_probe=lambda: _native_region_reason(lines),
    )


def _py_table_region(lines: list[str]) -> tuple[int, int] | None:
    mask = st.fenced_mask(lines)
    for i, line in enumerate(lines):
        if mask[i]:
            continue
        # Re-parse each hit with its OWN mask: the run may have started inside a
        # fence that a different candidate line escaped, and a region must
        # never span one (a fence opener/closer is a bare ```, mask included).
        if st.is_table_row(line):
            table = st.parse(lines, i, mask)
            if table is not None:
                return table.first_block, table.last_block
    return None


def board_region(lines: list[str]) -> tuple[int, int] | None:
    """(first, last) of the kanban board, or None if there is none.

    Python is the public backend. The Rust ``silo_region_board`` port
    remains a reference-only parity control: the public path measured
    0.746x on a 1000-card board (see
    ``rust/migration/reports/silo_region_bench.json``), so dispatching to
    it would make the public call slower. ``table_region`` above does
    dispatch, since its public path measured 2.5x and it removes the
    quadratic separator-less pipe-run scan.
    """
    return _py_board_region(lines)


def _py_board_region(lines: list[str]) -> tuple[int, int] | None:
    return sk.board_span(lines)


def split(lines: list[str], span: tuple[int, int] | None):
    """(prefix, region, suffix) for a span. No span -> everything is prefix.

    A None span deliberately puts the whole silo in the PREFIX rather than in
    the region: text that was not recognised as a table or a board is text
    the widget must not claim, and appending after it is the only safe move.
    """
    if span is None:
        return list(lines), [], []
    first, last = span
    first = max(0, min(first, len(lines)))
    last = max(first - 1, min(last, len(lines) - 1))
    return lines[:first], lines[first:last + 1], lines[last + 1:]


def splice(prefix: list[str], region: list[str], suffix: list[str]) -> str:
    """Rebuild the silo text. Exact inverse of `split`: no line is added,
    removed or re-padded.

    The old version trimmed blank lines at the seams and injected exactly one
    back, so `splice(split(x)) != x`: a silo reopened and saved grew or lost
    blank lines it never had, and the drift compounded on every save.
    """
    return "\n".join(list(prefix) + list(region) + list(suffix))
