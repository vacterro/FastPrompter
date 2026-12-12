"""T-1554 Wave E — link-token parity (Python vs native).

The Python tokenizer is canonical. These controls compare full `LinkToken`
records (kind, label, verbatim destination, exact character spans, action,
normalized target) over explicit regex-edge cases and a generated corpus, prove
SHADOW records no mismatch, prove RUST/STRICT_RUST return the same records,
and prove unrepresentable input is classified as unsupported rather than
counted as native coverage.

Native-direct controls skip when the extension is not installed. No production
data is read.
"""

from __future__ import annotations

import os
import random

import pytest

from fastprompter.core import link_tokens, native_backend

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")

EXPLICIT = [
    "",
    "   ",
    "no links here",
    "https://example.com",
    "See https://example.com/a/b?x=1&y=2 now",
    "a https://one.example b www.two.example c mailto:x@y.example",
    "[My Project](https://example.com?a=1&b=2)",
    "[Wiki](https://en.wikipedia.org/wiki/Foo_(bar))",
    "[x](https://example.com/a%20b?q=%2Fpath)",
    "[Screenshot](file:///M:/Screenshots/example.png)",
    "https://example.org/a_(b)_c",
    "Go to https://example.com.",
    "Go to https://example.com, then stop",
    "(see https://example.com)",
    "https://example.com",
    "`https://example.com`",
    "[label](https://example.com)",
    "![alt](https://example.com/a.png)",
    "- item https://example.com",
    "> quoted https://example.com",
    "[url=https://example.com]Example[/url]",
    "[url]https://example.com[/url]",
    "HTTPS://Example.COM/Path",
    "https://exämple.test/pfad",
    "[x](https://example.com/page#section-2)",
    "lead [label](https://example.com) tail",
    "````",
    "```abc``",
    "``a`b``",
    "`a\nb`",
    "`a` `b`",
    "``x```",
    "```x```",
    "`\n`",
    "``\n``",
    "[URL=HTTPS://X.TEST]Y[/URL]",
    "[url=  https://x.test  ] spaced [/url]",
    "[url]mailto:a@b[/url]",
    "[url][/url]",
    "[url=\n]x[/url]",
    "[url]x\ny[/url]",
    "[URL]a[/URL]",
    "https://x.test]",
    "https://x.test]]",
    "www.x.test,",
    "HTTP://X.TEST",
    "mailto:a@b.c",
    "file:///C:/x.png",
    "ftp://f/x",
    "xhttps://y",
    "https://x.test\u001cy",
    "https://x.test\u001f",
    "https://x.test\u00a0z",
    "javascript:alert(1)",
    "data:text/html,x",
    "[a](<b c>)",
    "[a](b(c)d)",
    "[a](b(c)",
    "[a](b 't')",
    "[a](b \"t\")",
    "[a](b (t))",
    "[a](  b  )",
    "[a\nb](c)",
    "[a](b\nc)",
    r"[a](a\)b)",
    r"[a](a\\b)",
    r"[a](<b\>c>)",
    "x [a](b) y ![c](d) z",
    "[a](b)[c](d)",
    "[[a]](b)",
    "[a][b](c)",
    "[a](b)(c)",
    "😀 https://x.test/😀 [ф](https://д.р/ф) хвост",
]

FRAGMENTS = [
    "[a](https://x.test/p) ",
    "![i](<m/x y.png>) ",
    "`code` ",
    "``a`b`` ",
    "https://x.test/a_(b) ",
    "www.y.test. ",
    "[url=ftp://f/x]L[/url] ",
    "[url]mailto:a@b[/url] ",
    "[url=  sp  ] Lab [/url] ",
    "[x](u \"t\") ",
    "[y](a(b)c) ",
    "mailto:a@b ",
    "file:///C:/a b ",
    "HTTPS://X.TEST ",
    "plain text ",
    "\n",
    "😀",
    "\\",
    "\"",
    "'",
    "(",
    ")",
    "[",
    "]",
    "`",
    " ",
    "\t",
    "\u001c",
    "\u00a0",
]


def _fuzz_corpus() -> list[str]:
    rng = random.Random(20261207)
    corpus = []
    for _ in range(300):
        parts = [rng.choice(FRAGMENTS)
                 for _ in range(rng.randint(1, 12))]
        corpus.append("".join(parts))
    return corpus


CORPUS = EXPLICIT + _fuzz_corpus()


@pytest.fixture(autouse=True)
def _clean_diagnostics():
    native_backend.reset_diagnostics()
    yield
    native_backend.reset_diagnostics()


def _python_reference(text, *, in_code=False):
    had_value = native_backend.ENV in os.environ
    saved = os.environ.get(native_backend.ENV)
    native_backend.set_mode("python")
    try:
        return link_tokens._py_tokenize_block(text, in_code=in_code)
    finally:
        if had_value:
            native_backend.set_mode(saved)
        else:
            os.environ.pop(native_backend.ENV, None)


def _assert_mode_parity(monkeypatch, mode: str) -> None:
    expected = [_python_reference(text) for text in CORPUS]
    monkeypatch.setenv(native_backend.ENV, mode)
    for text, reference in zip(CORPUS, expected):
        assert link_tokens.tokenize_block(text) == reference, repr(text)
    if mode in ("shadow", "rust", "strict_rust"):
        assert native_backend.status()["mismatches"] == []


def test_python_mode_matches_the_canonical_tokenizer(monkeypatch):
    _assert_mode_parity(monkeypatch, "python")


@requires_native
def test_shadow_mode_matches_the_canonical_tokenizer(monkeypatch):
    _assert_mode_parity(monkeypatch, "shadow")


@requires_native
def test_rust_mode_matches_the_canonical_tokenizer(monkeypatch):
    _assert_mode_parity(monkeypatch, "rust")


@requires_native
def test_strict_rust_matches_the_canonical_tokenizer(monkeypatch):
    _assert_mode_parity(monkeypatch, "strict_rust")


@requires_native
def test_spans_are_character_indices_and_slice_the_source(monkeypatch):
    text = "😀 [файл](https://д.р/ф) and www.example.test"
    monkeypatch.setenv(native_backend.ENV, "python")
    reference = link_tokens._py_tokenize_block(text)
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    native = link_tokens.tokenize_block(text)
    assert native == reference
    for token in native:
        start, end = token.span
        assert 0 <= start < end <= len(text)
        target_start, target_end = token.target_span
        assert start <= target_start <= target_end <= end
        assert text[start:end]
        assert text[target_start:target_end] in text[start:end]


@requires_native
def test_in_code_true_yields_nothing_in_every_mode(monkeypatch):
    for mode in ("python", "shadow", "rust", "strict_rust"):
        monkeypatch.setenv(native_backend.ENV, mode)
        assert link_tokens.tokenize_block("https://example.com",
                                          in_code=True) == []


@requires_native
def test_non_bmp_text_executes_natively(monkeypatch):
    text = "😀 https://x.test/😀 [ф](<м/ф>)"
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    native_backend.reset_diagnostics()
    assert link_tokens.tokenize_block(text) == _python_reference(text)
    receipts = native_backend.status()["receipts"][
        "link_tokens.tokenize_block"]
    assert receipts.get("native") == 1


@requires_native
def test_lone_surrogates_are_classified_not_counted_as_native(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "rust")
    for text in ("[\ud800](x)", "\ud83d\ude00 https://x.test", "ok \udfff"):
        native_backend.reset_diagnostics()
        assert link_tokens.tokenize_block(text) == _python_reference(text)
        report = native_backend.status()
        reasons = [entry.get("reason") for entry in report["fallbacks"]]
        assert "link_tokens.lone_surrogate" in reasons
        receipts = report["receipts"]["link_tokens.tokenize_block"]
        assert receipts.get("native", 0) == 0
        assert receipts.get("unsupported_python") == 1


@requires_native
def test_strict_rust_refuses_a_lone_surrogate(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported) as caught:
        link_tokens.tokenize_block("[\ud800](x)")
    assert caught.value.reason == "link_tokens.lone_surrogate"


@requires_native
def test_non_bool_in_code_is_classified_unsupported(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "rust")
    assert link_tokens.tokenize_block("https://x.test", in_code=1) == []
    fallback = native_backend.status()["fallbacks"][-1]
    assert fallback["category"] == "unsupported_input"
    assert fallback["reason"] == "link_tokens.in_code"
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported) as caught:
        link_tokens.tokenize_block("https://x.test", in_code=1)
    assert caught.value.reason == "link_tokens.in_code"


@requires_native
def test_non_text_input_keeps_relaxed_compatibility(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "python")
    assert link_tokens.tokenize_block(None) == []
    monkeypatch.setenv(native_backend.ENV, "rust")
    assert link_tokens.tokenize_block(None) == []
    fallback = native_backend.status()["fallbacks"][-1]
    assert fallback["category"] == "unsupported_input"
    assert fallback["reason"] == "link_tokens.text"
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported):
        link_tokens.tokenize_block(None)
