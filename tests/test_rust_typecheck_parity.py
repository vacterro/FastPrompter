"""Typecheck parity (Python canon vs native).

Exact ``find_unknown`` hits (word + char offsets) over explicit
tokenizer/dictionary cases and a generated corpus, in
python/shadow/rust/strict. Unrepresentable inputs (lone surrogates,
non-int limits, non-str text) are classified, never counted as native
coverage. No production data is read; dictionaries are synthetic.
"""

from __future__ import annotations

import random

import pytest

from fastprompter.core import native_backend
from fastprompter.core import typecheck as tc

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")

LATIN = 3000  # >= _MIN_SCRIPT_WORDS coverage on the synthetic pool
POOL = [
    "the", "world", "is", "hello", "plain", "text", "see", "now", "don",
    "don't", "cant", "you're", "you", "re", "run", "file", "a", "ab",
    "word", "words", "isn't", "isnt",
]


def _dict(words=POOL, latin=LATIN):
    d = tc.Dictionary(set(words))
    d._script_counts = {}
    if latin:
        d._script_counts["latin"] = latin
    return d


TEXTS = [
    "",
    "hello world",
    "the wrold is wrold",
    "Hello Wrold HELLO WORLD",
    "don't you're isn't cant wont",
    "don\u2019t you\u2019re",
    "run `wrold` now and ``wrold`` too",
    "```python\nhello wrold\nthere\n```\nplain text wrold",
    "```\nwrold\n`````\nwrold after",
    "`unclosed inline wrold",
    "``x` wrold `` y wrold",
    "see https://example.com/wrold or www.example.com/wrold now",
    "visit http://a.b/c wrold ftp://x.y/z wrold",
    "www. wrold",
    "HTTPS://EXAMPLE.COM/X wrold",
    "mail wrold@example.com now",
    "a@b.c- wrold and x@y.zz- wrold",
    "wrold@x.y.z wrold",
    "a@b wrold",
    "foo.bar snake_case myVar path/to #tag @user C:\\wrold",
    "word: next /path word:word word:/x",
    "a ab abc ABCD Abcd abCd iPhone eBay NASA API v2",
    "well-known state-of-the-art wrold",
    "caf\u00e9 na\u00efve \u043f\u0440\u0438\u0432\u0435\u0442 \u043c\u0438\u0440",
    "\u039f\u03a3 \u0391\u03a3\u0391 \u01c5abc \u01c4abc \u2160\u2161",
    "x@y.z" * 5 + " wrold",
    "word\u2019word it's o'clock 'quoted' wrold'",
    "https://x.y",
    "a" * 300 + "@" + "b" * 300 + " wrold",
    "contact first.last+tag@sub.example-domain.com wrold",
    "trailing `code` wrold```fence\nwrold\n```",
]

LIMITS = [2000, 1, 0, -3, 7]

FRAGMENTS = [
    "word", "wrold", "Hello", "NASA", "don't", "word.word", "a_b",
    "https://x.y/z", "www.x", "a@b.co", "a@b.c-", "`code`", "```\n",
    " ", "\n", "C:\\path", "#tag", "@m", "x@y.z", "it's", "\u2019",
    "\u043f\u0440\u0438\u0432\u0435\u0442", "v2", "``", "`", ":", "/",
    "\u039f\u03a3", "AbcDef", "e-mail", ".", "-", "HTTP://X.Y",
    "ſſſ", "K\u212aK", "a@b.c.d.e", "x" * 40 + "@" + "y" * 40,
]


def _fuzz_texts() -> list[str]:
    rng = random.Random(20261211)
    out = []
    for _ in range(300):
        out.append(" ".join(rng.choice(FRAGMENTS)
                            for _ in range(rng.randint(0, 14))))
    return out


TEXT_CORPUS = TEXTS + _fuzz_texts()


@pytest.fixture(autouse=True)
def _clean_diagnostics():
    native_backend.reset_diagnostics()
    yield
    native_backend.reset_diagnostics()


def _ref(text, dictionary, limit):
    return tc._py_find_unknown(text, dictionary, limit)


def _assert_parity(monkeypatch, mode: str) -> None:
    cases = [(t, _dict(), lim) for t in TEXT_CORPUS for lim in LIMITS[:2]]
    cases += [(t, _dict(), lim) for t in TEXTS for lim in LIMITS[2:]]
    cases += [
        ("wrold", _dict([], 0), 2000),
        ("wrold", _dict([], 1999), 2000),
        ("wrold", _dict([], 2000), 2000),
        ("dont", _dict(["dont"]), 2000),
        ("can't", _dict(["cant"]), 2000),
        ("cantt", _dict(["cant"]), 2000),
    ]
    expected = [_ref(t, d, lim) for t, d, lim in cases]
    monkeypatch.setenv(native_backend.ENV, mode)
    for (text, d, lim), reference in zip(cases, expected):
        assert tc.find_unknown(text, d, lim) == reference, (repr(text), lim)
    if mode in ("shadow", "rust", "strict_rust"):
        assert native_backend.status()["mismatches"] == []


@requires_native
def test_python_mode_matches_the_canonical_scan(monkeypatch):
    _assert_parity(monkeypatch, "python")


@requires_native
def test_shadow_mode_matches(monkeypatch):
    _assert_parity(monkeypatch, "shadow")


@requires_native
def test_rust_mode_matches(monkeypatch):
    _assert_parity(monkeypatch, "rust")


@requires_native
def test_strict_rust_matches(monkeypatch):
    _assert_parity(monkeypatch, "strict_rust")


@requires_native
def test_lone_surrogates_and_wrong_types_are_classified(monkeypatch):
    dictionary = _dict()
    monkeypatch.setenv(native_backend.ENV, "rust")
    expected = _ref("wrold \ud800", dictionary, 2000)
    assert tc.find_unknown("wrold \ud800", dictionary) == expected
    reasons = [f["reason"] for f in native_backend.status()["fallbacks"]
               if "reason" in f]
    assert "typecheck.lone_surrogate" in reasons

    native_backend.reset_diagnostics()
    assert tc.find_unknown("wrold", dictionary, 1.5) == \
        _ref("wrold", dictionary, 1.5)
    reasons = [f["reason"] for f in native_backend.status()["fallbacks"]
               if "reason" in f]
    assert "typecheck.limit" in reasons
    # The canon's iter_tokens() early-returns on falsy text, so a None
    # document scans as empty on the python route (classified for native,
    # never counted as native coverage).
    assert tc.find_unknown(None, dictionary) == _ref(None, dictionary, 2000)


@requires_native
def test_strict_rust_refuses_unrepresentable_input(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported) as caught:
        tc.find_unknown("wrold \ud800", _dict())
    assert caught.value.reason == "typecheck.lone_surrogate"


@requires_native
def test_native_receipts_are_real(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    native_backend.reset_diagnostics()
    tc.find_unknown("the wrold", _dict())
    receipts = native_backend.status()["receipts"]
    assert receipts["typecheck.find_unknown"].get("native") == 1
