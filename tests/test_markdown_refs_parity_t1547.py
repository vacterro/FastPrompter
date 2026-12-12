"""T-1547 Wave E — Markdown-reference scanner parity (Python vs native).

The Python scanner is canonical. These controls:

* compare explicit CommonMark edge cases and a deterministic fuzz corpus;
* compare character spans (not bytes or UTF-16 units) exactly;
* prove SHADOW returns Python and records no mismatch;
* prove RUST and STRICT_RUST return the same records as Python;
* prove STRICT_RUST refuses non-text input instead of silently running Python.

Native-direct controls skip when the extension is not installed; the Python
suite still runs everywhere. No production data is read or written.
"""

from __future__ import annotations

import json
import random

import pytest

from fastprompter.core import markdown_refs, native_backend

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")

ALPHABET = list(
    "[]()!<>\\\"' \t\r\n%abcXYZ019/_-#?.~"
    "õäöüß абвгд 日本語 😀"
)

EXPLICIT = [
    "",
    "no links here",
    "[a](b)",
    "![a](b)",
    "[]()",
    "![]()",
    "[a](<b c>)",
    "[a](b(c)d)",
    "[a](b(c)",
    "[a](b 't')",
    '[a](b "t")',
    "[a](b (t))",
    "[a](  b  )",
    "[a\nb](c)",
    "[a](b\nc)",
    r"[a](a\)b)",
    r"[a](a\\b)",
    r"[a](<b\>c>)",
    "[a](b%20c)",
    "[a](<b%20c>)",
    "x [a](b) y ![c](d) z",
    "[a](b)[c](d)",
    "![a](b)[c](d)",
    "[[a]](b)",
    "[a][b](c)",
    "[a](b)(c)",
    "[a](<b>) [c](d(e)f) ![g](<h i>)",
    "# Заголовок [файл](данные/тест.md) хвост",
    "[a](b?x#y)",
    "[a](<b?x#y>)",
    "[a](%E4%B8%AD%E6%96%87.md)",
    "[a](b) [",
    "[](",
    "](",
    "![",
    "[a](<b",
    "[a](<b\nc>)",
    "![alt [nested]](path(1).md)",
]


def _fuzz_corpus() -> list[str]:
    rng = random.Random(20261206)
    corpus = []
    for _ in range(400):
        length = rng.randint(0, 160)
        corpus.append("".join(rng.choice(ALPHABET) for _ in range(length)))
    return corpus


FRAGMENTS = [
    "see [doc](a/b.md) ",
    "and ![pic](media/x.png) ",
    "[angle](<x y.md>) ",
    "[paren](dir/(one).md) ",
    "[title](url \"t\") ",
    r"[escaped](a\)b) ",
    "[[nested]](path(1).md) ",
    "[near](unclosed ",
    "![broken](<angle ",
    "[nested open [inner](d) ",
    "](no opener) ",
    "[x](y\nz) ",
    "[файл](данные/тест.md) ",
    "![😀](медиа/x%20y.png) ",
    "[a](b)[c](d)![e](f) ",
    "[t](path/with_(parens)_1.md \"title\") ",
    "[q](a%20b.md#frag) ",
    "text `[code](notalink)` ",
    "\\[escaped](nope) ",
    "[multi](a(b)c(d)e) ",
]


def _reference_heavy_corpus() -> list[str]:
    """Generated documents that actually carry valid and near-valid refs.

    The original random corpus was mostly link-free, so it could not measure
    parser output coverage. This one builds documents from reference-bearing
    fragments: valid links/images, angle and balanced-paren destinations,
    titles, escapes, nested and unclosed brackets (T-1553 Wave D).
    """
    rng = random.Random(20261207)
    corpus = []
    for _ in range(250):
        parts = [rng.choice(FRAGMENTS)
                 for _ in range(rng.randint(4, 18))]
        corpus.append("".join(parts))
    return corpus


REFERENCE_CORPUS = _reference_heavy_corpus()
SURROGATES = ["[\ud800](x)", "\ud83d\ude00 [a](b)", "[a](b) \udfff tail"]

CORPUS = EXPLICIT + _fuzz_corpus() + REFERENCE_CORPUS


@pytest.fixture(autouse=True)
def _clean_diagnostics():
    native_backend.reset_diagnostics()
    yield
    native_backend.reset_diagnostics()


def _assert_mode_parity(monkeypatch, mode: str) -> None:
    monkeypatch.setenv(native_backend.ENV, mode)
    for text in CORPUS:
        expected = markdown_refs._py_find_markdown_refs(text)
        assert markdown_refs.find_markdown_refs(text) == expected, repr(text)
    if mode in ("shadow", "rust", "strict_rust"):
        assert native_backend.status()["mismatches"] == []


def test_python_mode_matches_the_canonical_scanner(monkeypatch):
    _assert_mode_parity(monkeypatch, "python")


@requires_native
def test_shadow_mode_matches_the_canonical_scanner(monkeypatch):
    _assert_mode_parity(monkeypatch, "shadow")


@requires_native
def test_rust_mode_matches_the_canonical_scanner(monkeypatch):
    _assert_mode_parity(monkeypatch, "rust")


@requires_native
def test_strict_rust_matches_the_canonical_scanner(monkeypatch):
    _assert_mode_parity(monkeypatch, "strict_rust")


@requires_native
def test_native_spans_are_character_indices(monkeypatch):
    text = "# Заголовок [файл](данные/тест.md) и ![кар](<медиа/кар тинка.png>)"
    spans = NATIVE.find_markdown_refs(text)
    expected = markdown_refs._py_find_markdown_refs(text)
    assert len(spans) == len(expected) == 2
    for span, ref in zip(spans, expected):
        is_image, link_start, link_end, target_start, target_end, doc_index = span
        assert bool(is_image) is ref.is_image
        assert (link_start, link_end) == ref.link_span
        assert (target_start, target_end) == ref.target_span
        assert doc_index == ref.doc_index
        # A character index, never a UTF-8 byte offset.
        assert text[target_start:target_end].strip() == ref.raw_target


@requires_native
def test_strict_rust_refuses_non_text_input(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported):
        markdown_refs.find_markdown_refs(None)


def test_relaxed_modes_keep_python_compatibility_for_non_text(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "python")
    assert markdown_refs.find_markdown_refs(None) == []
    monkeypatch.setenv(native_backend.ENV, "rust")
    assert markdown_refs.find_markdown_refs(None) == []
    fallbacks = native_backend.status()["fallbacks"]
    assert fallbacks and fallbacks[0]["category"] == "unsupported_input"


def test_public_records_stay_a_real_public_api(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "python")
    ref = markdown_refs.find_markdown_refs("see [doc](a%20b.md)")[0]
    assert ref.raw_target == "a%20b.md"
    assert ref.clean_target == "a b.md"
    assert ref.is_image is False
    assert ref.doc_index == 0
    # The record is still hashable and frozen.
    assert isinstance(hash(ref), int)
    json.dumps({"raw": ref.raw_target, "clean": ref.clean_target})


def test_generated_corpus_exercises_real_references():
    combined = "".join(REFERENCE_CORPUS)
    refs = markdown_refs._py_find_markdown_refs(combined)
    images = [ref for ref in refs if ref.is_image]
    documents_with_refs = sum(
        1 for document in REFERENCE_CORPUS
        if markdown_refs._py_find_markdown_refs(document))
    assert len(refs) >= 500, len(refs)
    assert len(images) >= 100, len(images)
    assert documents_with_refs >= int(len(REFERENCE_CORPUS) * 0.8)


def test_python_mode_never_evaluates_the_native_probe(monkeypatch):
    def explode(_text):
        raise AssertionError("python mode must not classify native inputs")

    monkeypatch.setattr(markdown_refs, "_native_text_reason", explode)
    monkeypatch.setenv(native_backend.ENV, "python")
    assert markdown_refs.find_markdown_refs("[a](b)")


@requires_native
def test_non_bmp_text_executes_natively(monkeypatch):
    text = "😀 [файл](данные/😀.md) хвост"
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    native_backend.reset_diagnostics()
    assert markdown_refs.find_markdown_refs(text) == \
        markdown_refs._py_find_markdown_refs(text)
    receipts = native_backend.status()["receipts"][
        "markdown_refs.find_markdown_refs"]
    assert receipts.get("native") == 1


@requires_native
def test_lone_surrogates_are_classified_not_counted_as_native(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "rust")
    for text in SURROGATES:
        native_backend.reset_diagnostics()
        assert markdown_refs.find_markdown_refs(text) == \
            markdown_refs._py_find_markdown_refs(text)
        report = native_backend.status()
        fallbacks = report["fallbacks"]
        assert fallbacks and fallbacks[-1]["category"] == "unsupported_input"
        assert fallbacks[-1]["reason"] == "markdown_refs.lone_surrogate"
        receipts = report["receipts"]["markdown_refs.find_markdown_refs"]
        assert receipts.get("native", 0) == 0
        assert receipts.get("unsupported_python") == 1


@requires_native
def test_strict_rust_refuses_a_lone_surrogate(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    for text in SURROGATES:
        with pytest.raises(native_backend.NativeInputUnsupported) as caught:
            markdown_refs.find_markdown_refs(text)
        assert caught.value.reason == "markdown_refs.lone_surrogate"
