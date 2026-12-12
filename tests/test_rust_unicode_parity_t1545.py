"""T-1545 Wave C1 — full Unicode parity for the hashtags pilot.

Python's `re.UNICODE` `\\w` and `str.lower()` are the contract. Rust 1.97
carries Unicode 16 tables: it classifies 11,171 combining marks as word
characters and remaps code points CPython 3.12 (Unicode 15.0) leaves alone.
These controls compare the native port against the ACTIVE interpreter over the
whole scalar space, not a sample.

The native extension is validated at load time against
``unicodedata.unidata_version``; a mismatch disables it rather than reporting
false parity.
"""

from __future__ import annotations

import random
import re
import unicodedata

import pytest

from fastprompter.core import hashtags, native_backend

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="native extension unavailable or incompatible")

WORD_RE = re.compile(r"\w")

# Marks Python excludes from `\w` but Rust's `char::is_alphanumeric` accepts
# (Other_Alphabetic / spacing combining marks).
PY_EXCLUDED_MARKS = [
    0x0345, 0x0363, 0x05B0, 0x0610, 0x093E, 0x0483, 0x1AB0, 0x3099,
]

# Scalars whose lowercase mapping changed between Unicode 15.0 and 16.0.
VERSION_SENSITIVE_LOWER = [0x1C89, 0xA7CB, 0xA7CC, 0xA7D2, 0x10D50, 0x0130]


@requires_native
def test_extension_unicode_version_matches_interpreter():
    assert NATIVE.UNICODE_DATA_VERSION == unicodedata.unidata_version


@requires_native
def test_full_scalar_word_membership_matches_python():
    python = {code for code in range(0x110000)
              if not 0xD800 <= code <= 0xDFFF
              and WORD_RE.match(chr(code))}
    native = set(NATIVE.word_codepoints())
    assert native == python, (
        f"missing={sorted(python - native)[:10]} "
        f"extra={sorted(native - python)[:10]}")


@requires_native
def test_full_lowercase_mapping_matches_python():
    codes = [code for code in range(0x110000)
             if not 0xD800 <= code <= 0xDFFF
             and chr(code).lower() != chr(code)]
    text = "".join(chr(code) for code in codes)
    expected = "".join(chr(code).lower() for code in codes)
    assert NATIVE.lower_text(text) == expected


@requires_native
@pytest.mark.parametrize("mark", PY_EXCLUDED_MARKS)
def test_python_excluded_marks_are_not_word_characters(mark):
    ch = chr(mark)
    assert NATIVE.is_word_codepoint(mark) is False
    assert NATIVE.tags_in_line("#cafe" + ch + " #tag") == \
        hashtags._py_tags_in_line("#cafe" + ch + " #tag")
    # A mark before the hash must not hide the tag (Python lookbehind).
    assert NATIVE.tags_in_line(ch + "#tag") == \
        hashtags._py_tags_in_line(ch + "#tag")


@requires_native
@pytest.mark.parametrize("code", VERSION_SENSITIVE_LOWER)
def test_version_sensitive_lowercase_matches_python(code):
    ch = chr(code)
    assert NATIVE.lower_text(ch) == ch.lower()
    line = "#pre" + ch
    assert NATIVE.tags_in_line(line) == hashtags._py_tags_in_line(line)


@requires_native
def test_random_unicode_strings_lowercase_match():
    rng = random.Random(1545)
    alphabet = [chr(code) for code in range(0x100, 0x3000)
                if not 0xD800 <= code <= 0xDFFF]
    for _ in range(200):
        text = "".join(rng.choice(alphabet)
                       for _ in range(rng.randint(0, 80)))
        assert NATIVE.lower_text(text) == text.lower()


@requires_native
def test_random_deep_unicode_tag_corpus_matches():
    rng = random.Random(1546)
    pieces = list(" \t\n\r#-_abcXYZ019") + [
        chr(code) for code in
        (0x0301, 0x0345, 0x05B0, 0x0610, 0x093E, 0x0483, 0x1AB0, 0x3099,
         0x0410, 0x0434, 0x4E2D, 0x65E5, 0x0130, 0x1E9E, 0x1C89, 0x1F600,
         0x2028, 0x2029, 0x0085, 0x1C)
    ]
    for _ in range(1500):
        text = "".join(rng.choice(pieces)
                       for _ in range(rng.randint(0, 80)))
        assert NATIVE.tags_in_line(text) == hashtags._py_tags_in_line(text)
        assert NATIVE.extract_tags(text) == hashtags._py_extract_tags(text)
        assert NATIVE.collect_all([text]) == hashtags._py_collect_all([text])
