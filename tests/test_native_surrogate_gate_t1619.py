"""NIGHT HUNT 3/10: lone surrogates must classify as unsupported input.

A str containing a lone surrogate (e.g. from a truncated UTF-16 read)
is legal Python and the pure-Python paths handle it, but PyO3 cannot
encode it to UTF-8. hashtags._text_ok and clipboard_tsv._cell_ok
checked only isinstance(str), so strict_rust raised a raw
UnicodeEncodeError instead of the classified NativeInputUnsupported
every sibling module (duration, limits, timers, ...) produces via
its try-encode gate. Each test fails on the pre-fix gates.
"""

from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

SURROGATE = "x\ud800y #tag"


@pytest.fixture(autouse=True)
def _strict(monkeypatch):
    from fastprompter.core import native_backend
    monkeypatch.setenv(native_backend.ENV, "strict_rust")


def test_hashtags_lone_surrogate_is_classified_unsupported():
    from fastprompter.core import hashtags, native_backend
    with pytest.raises(native_backend.NativeInputUnsupported):
        hashtags.extract_tags(SURROGATE)


def test_hashtags_sequence_with_surrogate_is_classified_unsupported():
    from fastprompter.core import hashtags, native_backend
    with pytest.raises(native_backend.NativeInputUnsupported):
        hashtags.collect_all([SURROGATE])


def test_clipboard_tsv_lone_surrogate_is_classified_unsupported():
    from fastprompter.core import native_backend
    from fastprompter.ui import clipboard_tsv
    with pytest.raises(native_backend.NativeInputUnsupported):
        clipboard_tsv.encode_grid([[SURROGATE]])


def test_python_fallback_still_returns_the_tag(monkeypatch):
    from fastprompter.core import hashtags, native_backend
    monkeypatch.setenv(native_backend.ENV, "python")
    assert hashtags.extract_tags(SURROGATE) == ["tag"]


def test_rust_mode_falls_back_cleanly_not_raw_error(monkeypatch):
    from fastprompter.core import hashtags, native_backend
    monkeypatch.setenv(native_backend.ENV, "rust")
    native_backend.reset_diagnostics()
    assert hashtags.extract_tags(SURROGATE) == ["tag"]
    fallbacks = native_backend.status()["fallbacks"]
    assert fallbacks and fallbacks[0]["category"] == "unsupported_input"
