"""Unicode counting and Qt edit-path parity with the original per-block count."""

import random
from types import SimpleNamespace

import pytest
from PyQt6.QtGui import QTextCursor, QTextDocument

from fastprompter.core import native_backend
from fastprompter.core.text_stats import word_count
from fastprompter.ui.editor import VaultTextEdit


@pytest.fixture(params=["python", "shadow", "rust", "strict_rust"])
def backend(request, monkeypatch):
    monkeypatch.setenv(native_backend.ENV, request.param)
    if request.param != "python" and native_backend.load_native() is None:
        pytest.skip("optional extension not installed")
    native_backend.reset_diagnostics()
    yield request.param
    native_backend.reset_diagnostics()


def test_count_unicode_and_chunk_boundaries(backend):
    spaces = [chr(i) for i in range(0x3100) if chr(i).isspace()]
    samples = ["", "  ", "🐍\u200b🦀", "abc\0xyz", "猫  ёж\t!",
               "x" * 200000, "a " * 65536, "a" * 65535 + "𐐀\u3000a" * 50000]
    samples.extend("foo" + sep + "bar" for sep in spaces)
    for text in samples:
        assert word_count(text) == len(text.split())
    if backend == "strict_rust":
        assert native_backend.receipts()["text_stats.word_count"]["native"] == len(samples)


def test_unpaired_surrogate_is_unsupported(backend):
    if backend == "strict_rust":
        with pytest.raises(native_backend.NativeInputUnsupported):
            word_count("x \ud800y")
    else:
        assert word_count("x \ud800y") == 2


def _editor(doc):
    host = SimpleNamespace(data={"token_mode": "words", "show_token_count": "True"})
    editor = VaultTextEdit(host)
    editor.set_active_document(doc)
    return editor


def test_rich_document_counts_without_creating_block_metadata(qapp, backend):
    doc = QTextDocument()
    doc.setHtml("<p>hi<br>there</p><table><tr><td>cat</td><td>dog</td></tr></table>"
                "<p>A&nbsp;B<img src='x'>C</p>")
    ed = _editor(doc)
    blocks = []
    b = doc.begin()
    while b.isValid():
        blocks.append(b)
        b = b.next()
    before = [b.userData() for b in blocks]
    assert ed.document_word_count() == sum(len(b.text().split()) for b in blocks)
    assert [b.userData() for b in blocks] == before


def test_local_insertions_keep_exact_count_without_snapshot(qapp, backend, monkeypatch):
    doc = QTextDocument("a😀b c\u00a0d\n🐍 x")
    ed = _editor(doc)
    snapshot = doc.toPlainText
    assert ed.document_word_count() == len(snapshot().split())
    monkeypatch.setattr(doc, "toPlainText", lambda: pytest.fail("whole document read"))
    rng = random.Random(1583)
    for _ in range(160):
        cursor = QTextCursor(doc)
        # Generate positions on scalar boundaries, not in surrogate pairs.
        pos = rng.randrange(doc.characterCount())
        if "\udc00" <= doc.characterAt(pos) <= "\udfff":
            pos -= 1
        cursor.setPosition(pos)
        cursor.insertText(rng.choice([" ", "😀", "x", "a b", "\t", "🐍 z ", "\u2028"]))
        assert ed.word_count_if_known() == len(snapshot().split())


def test_hidden_count_deferred_until_word_mode(qapp):
    doc = QTextDocument("one two")
    ed = _editor(doc)
    ed.document_word_count()
    ed.main_win.data["token_mode"] = "chars"
    QTextCursor(doc).insertText("three\n")
    assert not ed._word_count_settle_timer.isActive()
    ed.main_win.data["token_mode"] = "words"
    assert ed.word_count_if_known() is None
    assert ed._word_count_settle_timer.isActive()
    ed._settle_word_count()
    assert ed.word_count_if_known() == 3


def test_primary_count_reuses_revision_snapshot_only_for_its_own_editor(qapp, monkeypatch):
    from fastprompter.main import FastPrompter

    doc = QTextDocument("a b")
    ed = _editor(doc)
    win = ed.main_win
    win.text_area = ed
    win._editor_text_snapshot = FastPrompter._editor_text_snapshot.__get__(win)
    assert win._editor_text_snapshot() == "a b"
    with monkeypatch.context() as patch:
        patch.setattr(doc, "toPlainText", lambda: pytest.fail("redundant document read"))
        patch.setattr(ed, "toPlainText", lambda: pytest.fail("redundant editor read"))
        assert ed.document_word_count() == 2
    QTextCursor(doc).insertText("new\n")
    assert ed.document_word_count() == 3
    other = VaultTextEdit(win)
    other.setPlainText("elsewhere")
    assert other.document_word_count() == 1


def test_fence_change_still_invalidates_when_both_gutter_flags_known(qapp):
    doc = QTextDocument("[ ] box\n```text\nhello\n```")
    ed = _editor(doc)
    assert ed._doc_has_checkbox and ed._doc_has_code
    marker = ed._opener_cache = object()
    cursor = QTextCursor(doc.findBlockByNumber(2))
    cursor.insertText("x")
    assert ed._opener_cache is marker
    cursor.setPosition(doc.findBlockByNumber(1).position() + 3)
    cursor.insertText("y")
    assert ed._opener_cache is None
