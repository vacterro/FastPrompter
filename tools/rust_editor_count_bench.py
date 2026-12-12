"""Time the word-count paths separately from full Qt insertion and layout.

Run with the project venv and release extension. The corpus is synthetic.
"""

import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

os.environ["QT_QPA_PLATFORM"] = "offscreen"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PyQt6.QtGui import QTextCursor, QTextDocument  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402


def median_ms(fn, repeats=15):
    fn()
    samples = []
    for _ in range(repeats):
        start = time.perf_counter_ns()
        fn()
        samples.append((time.perf_counter_ns() - start) / 1e6)
    return round(statistics.median(samples), 5)


def benchmark():
    from fastprompter.core import native_backend
    from fastprompter.ui.editor import VaultTextEdit

    app = QApplication.instance() or QApplication([])
    host = SimpleNamespace(data={"token_mode": "words", "show_token_count": "True"})
    editor = VaultTextEdit(host)
    editor.setLineWrapMode(editor.LineWrapMode.NoWrap)
    result = {}

    def recount():
        editor.invalidate_word_count()
        return editor.document_word_count()

    for label, text in [("many_blocks", "abc def ghi jkl\n" * 12000),
                        ("single_block", "abc " * 50000)]:
        doc = QTextDocument(text)
        editor.set_active_document(doc)
        expected = len(text.split())
        stats = {}
        for mode in ("python", "strict_rust"):
            native_backend.set_mode(mode)
            native_backend.reset_diagnostics()
            assert recount() == expected
            stats[mode] = median_ms(recount)
            if mode == "strict_rust":
                assert native_backend.native_execution_count("text_stats.word_count") >= 16
        result[label] = stats
    cursor = QTextCursor(doc)
    cursor.setPosition(1)
    result["single_block"]["old_block_split"] = median_ms(lambda: len(doc.begin().text().split()))
    result["single_block"]["local_delta"] = median_ms(
        lambda: editor._inserted_word_delta(doc, 1, 1))
    result["single_block"]["qt_insert_including_layout"] = median_ms(
        lambda: cursor.insertText("x"))
    assert editor.word_count_if_known() == expected
    editor.close()
    app.processEvents()
    return result


if __name__ == "__main__":
    os.environ["FASTPROMPTER_TEST_MODE"] = "1"
    os.environ["FASTPROMPTER_DISABLE_SCHEDULED_BACKUP"] = "1"
    from fastprompter.utils.storage_context import create_sandbox, install

    with tempfile.TemporaryDirectory() as base:
        install(create_sandbox("word-bench", base_dir=base))
        print(json.dumps({"median_ms": benchmark()}, indent=2))
