"""Hashtags — tags that live inside the text, not beside it.

Deliberately small. There is no tag store, no rename, no tag manager: a tag
exists exactly because it is written somewhere, so nothing can fall out of
sync and nothing has to be cleaned up. Silos already give hierarchy; this
covers the other axis — marking a line and finding it again across silos.

Qt-free so the matching rules can be tested directly. The module also has an
optional Rust backend selected by ``fastprompter.core.native_backend``;
``python`` remains the default and the byte-for-byte authority.
"""

from __future__ import annotations

import re

from fastprompter.core import native_backend

# `#` followed immediately by a letter or digit. The space is what keeps
# this off markdown headers: "# Title" is a header, "#title" is a tag.
# Unicode letters are in, so Russian tags work; `-` and `_` may appear
# inside a tag but never start or end it.
TAG_RE = re.compile(r"(?<![\w#])#(\w[\w-]*)", re.UNICODE)

# A run of hashes IS a header (or a "###" divider), never a tag.
_HEADER_RE = re.compile(r"^\s*#{1,6}\s")


def _is_header(line):
    return bool(_HEADER_RE.match(line))


# --- Python implementation (the canonical behavior) -----------------------

def _py_extract_tags(text):
    seen = {}
    for line in (text or "").splitlines():
        if _is_header(line):
            continue
        for match in TAG_RE.finditer(line):
            tag = match.group(1).lower()
            seen.setdefault(tag, True)
    return list(seen)


def _py_tags_in_line(line):
    if _is_header(line or ""):
        return []
    return [(m.group(1).lower(), m.start(), m.end())
            for m in TAG_RE.finditer(line or "")]


def _py_tag_at(line, column):
    for tag, start, end in _py_tags_in_line(line):
        if start <= column <= end:
            return tag
    return None


def _py_find_occurrences(tag, silos, names=None):
    tag = (tag or "").lstrip("#").lower()
    if not tag:
        return []
    hits = []
    for idx, body in enumerate(silos or []):
        if not isinstance(body, str) or not body:
            continue
        name = ""
        if names and idx < len(names):
            name = (names[idx] or "").strip()
        for n, line in enumerate(body.splitlines(), start=1):
            if tag in (t for t, _s, _e in _py_tags_in_line(line)):
                hits.append({
                    "silo": idx,
                    "name": name or f"Silo {idx + 1}",
                    "line": n,
                    "text": line.strip(),
                })
    return hits


def _py_collect_all(silos):
    counts = {}
    for body in silos or []:
        if not isinstance(body, str):
            continue
        for line in body.splitlines():
            for tag in {t for t, _s, _e in _py_tags_in_line(line)}:
                counts[tag] = counts.get(tag, 0) + 1
    return counts


# --- native eligibility gates --------------------------------------------
# The native binding takes typed values. A call whose Python argument would
# have raised (or whose type the binding cannot accept) stays on the Python
# path so the original exception/behavior is preserved exactly.

def _text_ok(value):
    # NIGHT HUNT 3/10: a lone surrogate (\ud800) is a str the Python
    # path handles fine, but PyO3 cannot encode it to UTF-8 — strict
    # mode then raised a raw UnicodeEncodeError instead of the
    # classified NativeInputUnsupported every sibling module produces.
    # Mirror their _native_text_ok gate (try-encode) here.
    if value is None:
        return True
    if not isinstance(value, str):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _sequence_ok(value):
    if value is None:
        return True
    if not isinstance(value, (list, tuple)):
        return False
    return all(item is None or _text_ok(item) for item in value)


def _column_ok(value):
    return type(value) is int and -(2 ** 63) <= value < 2 ** 63


# --- public API -----------------------------------------------------------

def extract_tags(text):
    """Every distinct tag in `text`, lowercased, in first-seen order.

    Case-insensitive because #Todo and #todo are obviously the same thing to
    the person typing them, and being strict here would just create
    duplicates nobody asked for.
    """
    return native_backend.dispatch(
        "hashtags.extract_tags",
        lambda: _py_extract_tags(text),
        lambda native: native.extract_tags(text),
        unsupported_reason=None if _text_ok(text)
        else "text is not str/None")


def tags_in_line(line):
    """The tags on one line, with their positions: [(tag, start, end)]."""
    return native_backend.dispatch(
        "hashtags.tags_in_line",
        lambda: _py_tags_in_line(line),
        lambda native: native.tags_in_line(line),
        unsupported_reason=None if _text_ok(line)
        else "line is not str/None")


def tag_at(line, column):
    """The tag under a cursor column, or None.

    Used for Ctrl+click, so it must accept a click anywhere on the tag
    including on the leading '#'.
    """
    reason = None
    if not _text_ok(line):
        reason = "line is not str/None"
    elif not _column_ok(column):
        reason = "column is not an int within the i64 range"
    return native_backend.dispatch(
        "hashtags.tag_at",
        lambda: _py_tag_at(line, column),
        lambda native: native.tag_at(line, column),
        unsupported_reason=reason)


def find_occurrences(tag, silos, names=None):
    """Every line carrying `tag`, as dicts across all silos.

    `silos` is the list of silo texts; `names` an optional matching list of
    labels. Returns [{silo, name, line, text}], line numbers 1-based so they
    match what the gutter shows.
    """
    reason = None
    if not _text_ok(tag):
        reason = "tag is not str/None"
    elif not _sequence_ok(silos):
        reason = "silos is not a list/tuple of str/None"
    elif not _sequence_ok(names):
        reason = "names is not a list/tuple of str/None"
    silo_values = list(silos) if silos is not None else []
    name_values = list(names) if names is not None else None
    return native_backend.dispatch(
        "hashtags.find_occurrences",
        lambda: _py_find_occurrences(tag, silos, names),
        lambda native: native.find_occurrences(tag, silo_values, name_values),
        unsupported_reason=reason)


def collect_all(silos):
    """{tag: number of lines carrying it} across every silo."""
    silo_values = list(silos) if silos is not None else []
    return native_backend.dispatch(
        "hashtags.collect_all",
        lambda: _py_collect_all(silos),
        lambda native: native.collect_all(silo_values),
        unsupported_reason=None if _sequence_ok(silos)
        else "silos is not a list/tuple of str/None")
