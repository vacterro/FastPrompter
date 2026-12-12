"""Word-wrap regression oracles for the multi-pane Silo workspace.

These tests measure real QTextLayout output. Asserting only that
``lineWrapMode() == WidgetWidth`` would miss the defect: a shared
QTextDocument has one document layout, so whichever view last changed size
owns the effective text width for every view attached to that document.
"""

from __future__ import annotations

import hashlib

import pytest
from PyQt6.QtGui import QTextDocument, QTextOption
from PyQt6.QtWidgets import QTextEdit

SAMPLE = (
    "Привет мир, это длинный абзац без принудительных переводов строк. "
    "English words and eesti tekst and 日本語のテキスト mixed together. "
    "The layout must use the full width available to the editor viewport."
) * 4


def _visual_lines(doc: QTextDocument) -> int:
    total = 0
    block = doc.begin()
    while block.isValid():
        total += block.layout().lineCount()
        block = block.next()
    return total


def _wrap_editor(doc: QTextDocument) -> QTextEdit:
    editor = QTextEdit()
    editor.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    editor.setDocument(doc)
    editor.show()
    return editor


def test_shared_document_gives_both_views_one_stale_width(qapp):
    """Known-bad oracle: two widths, one QTextDocument, one layout width."""
    doc = QTextDocument()
    doc.setPlainText(SAMPLE)
    wide = _wrap_editor(doc)
    narrow = _wrap_editor(doc)

    wide.resize(900, 300)
    narrow.resize(350, 300)
    qapp.processEvents()

    shared_lines = _visual_lines(doc)
    assert wide.viewport().width() > narrow.viewport().width() * 2
    # The narrow view's width wins: the wide view renders at the stale width.
    assert doc.textWidth() == pytest.approx(narrow.viewport().width())
    assert shared_lines > 5

    narrow.setDocument(QTextDocument())
    qapp.processEvents()
    wide.resize(901, 300)
    qapp.processEvents()
    assert _visual_lines(doc) < shared_lines


def test_independent_documents_wrap_each_view_by_its_own_width(qapp):
    """Known-good control: same content/font/wrap, separate documents."""
    wide_doc = QTextDocument()
    narrow_doc = QTextDocument()
    wide_doc.setPlainText(SAMPLE)
    narrow_doc.setPlainText(SAMPLE)

    wide = _wrap_editor(wide_doc)
    narrow = _wrap_editor(narrow_doc)
    wide.resize(900, 300)
    narrow.resize(350, 300)
    qapp.processEvents()

    assert wide_doc.textWidth() == pytest.approx(wide.viewport().width())
    assert narrow_doc.textWidth() == pytest.approx(narrow.viewport().width())
    assert _visual_lines(wide_doc) < _visual_lines(narrow_doc)
    assert wide_doc.toPlainText() == narrow_doc.toPlainText()
    assert hashlib.sha256(SAMPLE.encode()).hexdigest() == hashlib.sha256(
        wide_doc.toPlainText().encode()
    ).hexdigest()


@pytest.mark.xfail(
    reason="T-1471 remaining P0: one QTextDocument has one layout width; "
    "independent per-pane wrapping requires view-local presentation docs",
    strict=True,
)
def test_same_silo_two_panes_wrap_independently(qapp):
    """W05/W06: both widths must be correct at the same time."""
    doc = QTextDocument()
    doc.setPlainText(SAMPLE)
    wide = _wrap_editor(doc)
    narrow = _wrap_editor(doc)
    wide.resize(900, 300)
    narrow.resize(350, 300)
    qapp.processEvents()
    reference = QTextDocument()
    reference.setPlainText(SAMPLE)
    reference_editor = _wrap_editor(reference)
    reference_editor.resize(900, 300)
    qapp.processEvents()
    expected_wide = _visual_lines(reference)

    narrow.setDocument(QTextDocument())
    qapp.processEvents()
    assert _visual_lines(doc) == expected_wide  # narrow was stealing the width
