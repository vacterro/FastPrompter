"""Silo-index text-helper parity (Python canon vs native).

Exact ``extract_plain_text`` / ``extract_priority`` /
``contains_absolute_local_path`` results over explicit markdown cases and
a generated corpus, in python/shadow/rust/strict. Unrepresentable inputs
(lone surrogates, non-str text) are classified, never counted as native
coverage.
"""

from __future__ import annotations

import random

import pytest

from fastprompter.core import native_backend
from fastprompter.core import silo_index as si

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")

TEXTS = [
    "",
    "plain prose with no markdown at all",
    "- **Bold** and [a link](https://example.com/x) plus `code`",
    "1. ![img](a.png) done",
    "- [ ] task item with [P1] marker",
    "- [x] done item",
    "* bullet star\n+ bullet plus\n• bullet dot\n⁃ dash bullet",
    "10) numbered paren\n10000. too many digits stays\n9999. four digits",
    "no bullet 1. stays inside",
    "_em_ and __strong__ and ***triple*** and ___under3___",
    "**unbalanced and *single\nstill **also unbalanced",
    "`inline` and ``double`` and ```triple``` code",
    "[label](dest \"title\") trailing",
    "[empty]() and ![alt]() both",
    "nested [a [b] c](x) link",
    "a [link](x(1)) paren dest",
    "P0 at start\nand [P1] bracket\np2 lower\n(P3) paren\n**P2** bold",
    "xP1 glued\nXP2 glued too\n P3 spaced",
    "P4 not a priority\nP10 also not",
    "see C:\\Users\\x\\file.txt or D:/data/y",
    "unc path \\\\server\\share\\f leaked",
    "file:///etc/passwd and FILE:///C:/x",
    "https://example.com/C:/masked and http://a.b/D:\\e",
    "relative/path/file.md and ./local",
    "a:b not a drive\nab:/ not either\na:/ one letter drive",
    "1C:\\users not leak (digit before letter)",
    "text\x85with\xa0nbsp\nnext\u2028line\u2029sep",
    "tabs\tand   spaces\r\ncrlf lines\rvia cr",
    "•⁃‣ mixed bullets",
    "**P0**: colon after",
    "multi\n\nblank\nlines\n\n\nbetween",
    "[P2] **P1** (P3) all present",
    "escaped \\*not bold\\* literal",
    "![alt text](img.png \"T\") after image",
    "****four stars****",
    "x" * 5000,
    "\n".join(f"- item {i} with **bold** and [l](https://x/{i}) #tag"
             for i in range(50)),
]

FRAGMENTS = [
    "- ", "* ", "• ", "1. ", "12) ", "[ ] ", "[x] ", "**bold**", "*it*",
    "__b__", "_i_", "`code`", "``d``", "[lab](dst)", "![alt](img.png)",
    "[P0]", "p1", "(P2)", "**P3**", "plain words", "\n", "  ", "\t",
    "C:\\x\\y", "\\\\srv\\sh\\f", "file:///z", "https://a.b/c", "a:/b",
    "\x85", "\u2028", "éß\U0001f600", "]]", "((", "**", "*", "`",
    "[unclosed", "![x](", "P4", "x",
]


def _fuzz_texts() -> list[str]:
    rng = random.Random(20261211)
    out = []
    for _ in range(300):
        out.append("".join(rng.choice(FRAGMENTS)
                           for _ in range(rng.randint(0, 14))))
    return out


TEXT_CORPUS = TEXTS + _fuzz_texts()

FUNCS = (
    ("extract_plain_text", si._py_extract_plain_text),
    ("extract_priority", si._py_extract_priority),
    ("contains_absolute_local_path", si._py_contains_absolute_local_path),
)

PUBLIC = {
    "extract_plain_text": si.extract_plain_text,
    "extract_priority": si.extract_priority,
    "contains_absolute_local_path": si.contains_absolute_local_path,
}


@pytest.fixture(autouse=True)
def _clean_diagnostics():
    native_backend.reset_diagnostics()
    yield
    native_backend.reset_diagnostics()


def _assert_parity(monkeypatch, mode: str) -> None:
    expected = {name: [ref(t) for t in TEXT_CORPUS] for name, ref in FUNCS}
    monkeypatch.setenv(native_backend.ENV, mode)
    for name, _ref in FUNCS:
        public = PUBLIC[name]
        for text, reference in zip(TEXT_CORPUS, expected[name]):
            # XI §4: the <4096 size gate is python-intentional routing —
            # strict answers the canon there (>=4096 executes natively).
            assert public(text) == reference, (name, repr(text)[:80])
    if mode in ("shadow", "rust", "strict_rust"):
        assert native_backend.status()["mismatches"] == []


@requires_native
def test_python_mode_matches_the_canonical_helpers(monkeypatch):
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
def test_unrepresentable_inputs_are_classified(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "rust")

    def reasons():
        return [f["reason"] for f in native_backend.status()["fallbacks"]
                if "reason" in f]

    assert si.extract_plain_text("a\ud800b") == si._py_extract_plain_text("a\ud800b")
    assert "silo_index.lone_surrogate" in reasons()

    native_backend.reset_diagnostics()
    # Wrong-type inputs keep their historical Python outcome: the canon
    # raises the same exception on the python route (classified first).
    with pytest.raises(TypeError):
        si.extract_priority(123)  # type: ignore[arg-type]
    assert "silo_index.text" in reasons()

    native_backend.reset_diagnostics()
    assert si.contains_absolute_local_path(None) == \
        si._py_contains_absolute_local_path(None)
    assert "silo_index.text" in reasons()


@requires_native
def test_strict_rust_refuses_unrepresentable_input(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported) as caught:
        si.extract_plain_text("x\ud800")
    assert caught.value.reason == "silo_index.lone_surrogate"
    with pytest.raises(native_backend.NativeInputUnsupported) as caught:
        si.extract_priority(123)
    assert caught.value.reason == "silo_index.text"


@requires_native
def test_native_receipts_are_real(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    native_backend.reset_diagnostics()
    si.extract_plain_text("- **a**")
    # T-1598/XI §4: short text is python-intentional (canon answer,
    # honesty kept by the receipt); >=4096 chars executes natively.
    assert si.extract_priority("P1 x") == si._py_extract_priority("P1 x")
    assert native_backend.status()["receipts"][
        "silo_index.extract_priority"].get("python_intentional") == 1
    si.extract_priority("x " * 3000)
    si.contains_absolute_local_path("C:\\x")
    receipts = native_backend.status()["receipts"]
    assert receipts["silo_index.extract_plain_text"].get("native") == 1
    assert receipts["silo_index.extract_priority"].get("native") == 1
    assert receipts["silo_index.contains_absolute_local_path"].get(
        "native") == 1
