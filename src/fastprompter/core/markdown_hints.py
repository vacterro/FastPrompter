"""Cheap necessary conditions for inline Markdown. The full rules still decide."""

import re

from fastprompter.core import native_backend

# Shared with fastprompter-core/src/markdown_hints.rs.
STAR, UNDERSCORE, STRIKE, TAG, CODE, IMAGE, BRACKET, BARE = (1, 2, 4, 8, 16, 32, 64, 128)
LINK = BRACKET | BARE
_WWW = re.compile(r"[wW]{3}\.")


def has_bare_marker(text):
    """All supported bare prefixes contain ://, end in o: or start with www."""
    return ((":" in text and ("://" in text or "o:" in text or "O:" in text))
            or (("w." in text or "W." in text) and _WWW.search(text) is not None))


def _py_inline_mask(text):
    mask = 0
    if "*" in text:
        mask |= STAR
    if "_" in text:
        mask |= UNDERSCORE
    if "~~" in text:
        mask |= STRIKE
    if "#" in text:
        mask |= TAG
    if "`" in text:
        mask |= CODE
    if "![" in text:
        mask |= IMAGE
    if "[" in text:
        mask |= BRACKET
    if has_bare_marker(text):
        mask |= BARE
    return mask


def _unsupported(text):
    if not text.isascii():
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            return "markdown_hints.surrogate"
    return None


def inline_mask(text):
    # Short editor blocks are cheaper to probe with CPython's string search
    # than to dispatch individually across the Python/Rust boundary.
    if len(text) < 256:
        return _py_inline_mask(text)
    return native_backend.dispatch(
        "markdown_hints.inline_mask",
        lambda: _py_inline_mask(text),
        lambda native: native.markdown_inline_mask(text),
        unsupported_probe=lambda: _unsupported(text))
