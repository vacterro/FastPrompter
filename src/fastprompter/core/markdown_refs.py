"""T-1413 — Pure, stdlib-only Markdown reference and target codec authority.

Zero Qt dependencies.
Provides canonical destination parsing, URL-safe destination encoding,
decoding, and CommonMark reference discovery for silo bundles and indices.
"""

from __future__ import annotations

from bisect import bisect_left
from dataclasses import dataclass
from urllib.parse import quote, unquote

from fastprompter.core import native_backend

# Characters preserved without encoding in archive member Markdown destinations:
# unreserved ASCII per RFC 3986 (ALPHA / DIGIT / "-" / "." / "_" / "~") plus "/"
_URL_SAFE = "/._-~"


def encode_destination(member: str) -> str:
    """Encode an archive member into a syntactically safe Markdown URL destination."""
    return quote(member, safe=_URL_SAFE)


def decode_destination(raw: str) -> str:
    """Decode a Markdown URL destination back to its archive member or target path."""
    s = raw.strip()
    if s.startswith("<") and s.endswith(">"):
        s = s[1:-1].strip()
    # Strip optional query strings or fragment identifiers if present in archive paths
    # Note: literal '#' or '?' encoded via %23 or %3F will not match literal '?' or '#'
    s = s.split("?")[0].split("#")[0].strip()
    return unquote(s)


@dataclass(frozen=True)
class MarkdownRef:
    """One discovered Markdown link or image reference with exact character spans."""

    raw_target: str          # verbatim target substring inside the parentheses
    clean_target: str        # unquoted, decoded target (no angle brackets, no %20)
    is_image: bool           # True for ![alt](target), False for [text](target)
    link_span: tuple[int, int]    # (start, end) of whole ![alt](target) or [text](target)
    target_span: tuple[int, int]  # (start, end) of raw_target in source text
    doc_index: int           # 0-based document occurrence index


def _find_prefix(text: str, start: int) -> tuple[int, int] | None:
    """The leftmost ``(!?)\\[([^\\]\\n]*)\\]\\(`` match at or after ``start``.

    Runs between ``]``/newline boundaries share one terminator, so only the
    first ``[`` in a run can win. One forward pass finds it in O(n) time and
    O(1) memory; rescanning the suffix from every unmatched ``[`` was
    quadratic on adversarial input (T-1553 Wave D). Observable semantics --
    the leftmost match and its exact spans -- are unchanged.
    """
    length = len(text)
    candidate: int | None = None
    index = start
    while index < length:
        char = text[index]
        if char == "[":
            if candidate is None:
                candidate = index
        elif char == "]" or char == "\n":
            if (candidate is not None and char == "]"
                    and index + 1 < length and text[index + 1] == "("):
                link_start = (candidate - 1
                              if candidate > start and text[candidate - 1] == "!"
                              else candidate)
                return link_start, index + 2
            candidate = None
        index += 1
    return None



def _paren_pairs(text: str) -> dict[int, int]:
    """Escape-aware ``(`` -> ``)`` pairing, ignoring quote state.

    PERF-001: this is a FAIL-FAST FILTER, not a parser. A candidate whose
    opening ``(`` has no entry here cannot close at depth 1 in the quote-aware
    walk either (quotes only ever swallow a ``)``, so they can only make
    closing harder), which lets a hopeless candidate be refused in O(1)
    instead of rescanning the rest of the document. It is deliberately
    permissive: an entry that the walk would not have used costs one bounded
    walk, never a lost reference.
    """
    pairs: dict[int, int] = {}
    stack: list[int] = []
    index = 0
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == "(":
            stack.append(index)
        elif char == ")" and stack:
            pairs[stack.pop()] = index
        index += 1
    return pairs


def _angle_stops(text: str) -> list[int]:
    """Every UNESCAPED ``>`` or newline position, in order.

    The angle-destination walk stops at the first of these. Building the list
    once makes the candidate lookup O(log n) instead of rescanning a distant
    terminator from every ``[..](<`` prefix (T-1553 Wave D). The escape rule
    is the walk's own: a backslash consumes the next character.
    """
    stops: list[int] = []
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == ">" or char == "\n":
            stops.append(index)
        index += 1
    return stops


def _native_text_reason(text) -> str | None:
    """Classify text the native contract cannot represent, explicitly.

    PyO3 cannot pass a Python lone-surrogate string as a Rust ``str``. Putting
    that classification on the unsupported path means a failed conversion is
    never counted as native coverage (T-1553 Wave D).
    """
    if not isinstance(text, str):
        return "markdown_refs.text"
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return "markdown_refs.lone_surrogate"
    return None


def find_markdown_refs(text: str) -> list[MarkdownRef]:
    """Find all Markdown image and link references in ``text``.

    The canonical implementation is ``_py_find_markdown_refs``; the optional
    native scanner returns the same character spans in one batch and this
    wrapper rebuilds the identical records (the destination codec stays
    Python-canonical).
    """
    return native_backend.dispatch(
        "markdown_refs.find_markdown_refs",
        lambda: _py_find_markdown_refs(text),
        lambda native: _refs_from_spans(text, native.find_markdown_refs(text)),
        unsupported_probe=lambda: _native_text_reason(text),
    )


def _refs_from_spans(text: str, spans) -> list[MarkdownRef]:
    refs: list[MarkdownRef] = []
    for is_image, link_start, link_end, target_start, target_end, doc_index \
            in spans:
        raw_target = text[target_start:target_end].strip()
        refs.append(MarkdownRef(
            raw_target=raw_target,
            clean_target=decode_destination(raw_target),
            is_image=bool(is_image),
            link_span=(link_start, link_end),
            target_span=(target_start, target_end),
            doc_index=doc_index,
        ))
    return refs


def _py_find_markdown_refs(text: str) -> list[MarkdownRef]:
    """Canonical Python scanner (kept as the parity reference and rollback).

    Supports:
      - Plain destinations with or without percent-encoding
      - Angle-bracket destinations: ``<destination with spaces>``
      - Destinations with balanced parentheses
      - Optional trailing title: ``"title"``, ``'title'``, or ``(title)``
    """
    if not text:
        return []

    refs: list[MarkdownRef] = []
    doc_index = 0
    pos = 0
    text_len = len(text)

    # PERF-001: both maps are built at most once per call and only when a
    # candidate actually needs them, so link-free text pays nothing.
    _maps: dict[str, object] = {}

    def _pairs() -> dict[int, int]:
        pairs = _maps.get("pairs")
        if pairs is None:
            pairs = _paren_pairs(text)
            _maps["pairs"] = pairs
        return pairs  # type: ignore[return-value]

    def _stops() -> list[int]:
        stops = _maps.get("stops")
        if stops is None:
            stops = _angle_stops(text)
            _maps["stops"] = stops
        return stops  # type: ignore[return-value]

    while pos < text_len:
        found = _find_prefix(text, pos)
        if found is None:
            break
        link_start, dest_start = found

        is_image = text[link_start] == "!"

        # Parse destination inside parentheses starting at dest_start
        # Skip leading whitespace
        curr = dest_start
        while curr < text_len and text[curr] in " \t\r\n":
            curr += 1

        if curr >= text_len:
            pos = dest_start
            continue

        raw_target_start = curr
        raw_target_end = curr

        if text[curr] == "<":
            # Angle-bracket destination: the first unescaped '>' closes it
            # and a newline or the end refuses. The stop index makes this
            # O(log n) instead of a fresh suffix scan per candidate
            # (T-1553 Wave D).
            stops = _stops()
            position = bisect_left(stops, curr + 1)
            if position >= len(stops) or text[stops[position]] != ">":
                pos = dest_start
                continue
            curr = stops[position] + 1
            raw_target_end = curr
        else:
            # Standard destination: tolerate balanced parentheses
            # Destination ends at closing ')' or whitespace before an optional title
            # PERF-001: an opening '(' with no escape-aware closing ')' can never
            # reach depth 0 in the walk below (quote state only ever suppresses a
            # ')'), so a hopeless candidate is refused in O(1) instead of
            # rescanning an already-traversed suffix.
            if (dest_start - 1) not in _pairs():
                pos = dest_start
                continue
            paren_depth = 1
            in_quotes = None  # None, '"', "'"

            while curr < text_len:
                ch = text[curr]
                if ch == "\\":
                    curr += 2
                    continue
                if in_quotes:
                    if ch == in_quotes:
                        in_quotes = None
                    curr += 1
                    continue

                if ch in ('"', "'"):
                    # Started a title?
                    # Title must be preceded by whitespace
                    if curr > raw_target_start and text[curr - 1] in " \t":
                        raw_target_end = curr - 1
                        in_quotes = ch
                        curr += 1
                        continue

                if ch == "(":
                    paren_depth += 1
                elif ch == ")":
                    paren_depth -= 1
                    if paren_depth == 0:
                        if not raw_target_end or raw_target_end <= raw_target_start:
                            raw_target_end = curr
                        break

                curr += 1

            if paren_depth != 0:
                pos = dest_start
                continue

        # Skip any trailing title and whitespace up to closing ')'
        while curr < text_len and text[curr] != ")":
            curr += 1

        if curr >= text_len or text[curr] != ")":
            pos = dest_start
            continue

        link_end = curr + 1

        raw_target = text[raw_target_start:raw_target_end].strip()
        clean_target = decode_destination(raw_target)

        refs.append(MarkdownRef(
            raw_target=raw_target,
            clean_target=clean_target,
            is_image=is_image,
            link_span=(link_start, link_end),
            target_span=(raw_target_start, raw_target_end),
            doc_index=doc_index,
        ))
        doc_index += 1
        pos = link_end

    return refs
