"""Counts over plain Unicode snapshots, shared by the editor and token estimates."""

from fastprompter.core import native_backend


def _python_word_count(text):
    # Bound temporary split lists on large documents, joining words which
    # straddle a chunk boundary exactly once.
    size = 65536
    if len(text) <= size:
        return len(text.split())
    count = 0
    for pos in range(0, len(text), size):
        if pos and not text[pos - 1].isspace() and not text[pos].isspace():
            count -= 1
        count += len(text[pos:pos + size].split())
    return count


def _unsupported(text):
    if type(text) is not str:
        return "text_stats.text"
    if not text.isascii():
        try:
            text.encode("utf-8")
        except UnicodeEncodeError:
            return "text_stats.surrogate"
    return None


def word_count(text: str) -> int:
    """Count runs of non-whitespace characters, matching len(text.split())."""
    return native_backend.dispatch(
        "text_stats.word_count",
        lambda: _python_word_count(text),
        lambda native: native.text_word_count(text),
        unsupported_probe=lambda: _unsupported(text))
