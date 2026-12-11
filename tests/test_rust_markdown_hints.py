"""Compare Live Preview with an unfiltered pass through the original rules."""

import random

import pytest
from PyQt6.QtGui import QTextDocument

from fastprompter.core import link_tokens, markdown_hints, native_backend
from fastprompter.ui import markdown_highlighter as highlighter


def _lines():
    cases = [
        "", "   ", "just prose.", "＊no＊ ［link］", " --- ", "___", "  + row",
        "  • row", " - item", "  ٣. item", ">", "> quote", "# Heading",
        "## **title**", "### _Title_", "#тег", "[ ] task", "[X] task",
        "x **bold** *em* __under__ _em_ ~~del~~ `code`",
        "![alt](img.png)", "[a](relative)", "[url=ftp://e.test]label[/url]",
        "WwW.example.org", "MAILTO:a@example.org", "file:///tmp/x",
        "😀 HTTP://example.org/猫", "plain: text", "~~", "`www.example.org`",
        "```rust", "let x = 1;", "```python", "x", "```", "after",
    ]
    rng = random.Random(1583)
    parts = ["x", "猫", "😀", " ", "\t", "#", "!", "[", "]", "*", "_", "~",
             "`", "WwW.", "(a)", ">", "+", ":", "1.", "http://e.test"]
    cases += ["".join(rng.choices(parts, k=15)) for _ in range(120)]
    return cases + ["plain " * 60 + line for line in cases]


def _layout(lines, mode):
    doc = QTextDocument("\n".join(lines))
    hl = highlighter.MarkdownHighlighter(doc)
    hl.set_conceal(mode == "conceal")
    hl.set_degraded(mode == "degraded")
    hl.set_huge(mode == "huge")
    hl.rehighlight()
    result = []
    block = doc.begin()
    while block.isValid():
        spans = [(f.start, f.length, f.format.properties()) for f in block.layout().formats()]
        result.append((block.userState(), spans))
        block = block.next()
    return result


@pytest.mark.parametrize("backend", ["python", "strict_rust"])
@pytest.mark.parametrize("mode", ["full", "conceal", "degraded", "huge"])
def test_layout_matches_unfiltered_rules(qapp, monkeypatch, backend, mode):
    if backend != "python" and native_backend.load_native() is None:
        pytest.skip("optional extension unavailable")
    lines = _lines()
    monkeypatch.setenv(native_backend.ENV, "python")
    with monkeypatch.context() as unfiltered:
        unfiltered.setattr(markdown_hints, "inline_mask", lambda text: 255)
        unfiltered.setattr(link_tokens, "has_bare_marker", lambda text: True)
        expected = _layout(lines, mode)
    monkeypatch.setenv(native_backend.ENV, backend)
    native_backend.reset_diagnostics()
    assert _layout(lines, mode) == expected
    if backend == "strict_rust" and mode != "huge":
        assert native_backend.native_execution_count("markdown_hints.inline_mask") > 0


def test_plain_paragraph_does_not_invoke_link_scanner(qapp, monkeypatch):
    monkeypatch.setattr(highlighter, "tokenize_block",
                        lambda text: pytest.fail("unnecessary link tokenization"))
    assert _layout(["hello world. " * 1000, " • text", "## Title", "x **bold**"], "full")


def test_native_mask_matches_python_for_every_sample():
    native = native_backend.load_native()
    if native is None:
        pytest.skip("optional extension unavailable")
    for line in _lines():
        assert native.markdown_inline_mask(line) == markdown_hints._py_inline_mask(line)
