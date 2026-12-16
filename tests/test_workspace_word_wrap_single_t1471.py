"""T-1471 single-pane real-window word-wrap regression."""

from __future__ import annotations

import hashlib

import pytest
from PyQt6.QtGui import QTextOption
from PyQt6.QtWidgets import QApplication, QTextEdit

_APP = QApplication.instance() or QApplication([])


SAMPLE = (
    "Привет мир, это длинный абзац без принудительных переводов строк. "
    "English words and eesti tekst and 日本語のテキスト mixed together. "
    "The layout must use the full width available to the editor viewport."
) * 4


def _visual_lines(doc):
    total = 0
    block = doc.begin()
    while block.isValid():
        total += block.layout().lineCount()
        block = block.next()
    return total


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    import fastprompter.core.state as state_mod
    import fastprompter.utils.portable_backup as backup_mod
    from fastprompter.main import FastPrompter

    tmp = tmp_path_factory.mktemp("t1471_wrap")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(tmp / f"wrap_{profile_id}.db")
    backup_mod.run_portable_backup = lambda data, profile_id=1, **_kw: None
    originals = {
        name: getattr(FastPrompter, name)
        for name in (
            "setup_single_instance_server",
            "register_all_hotkeys",
            "unregister_all_hotkeys",
        )
    }
    FastPrompter.setup_single_instance_server = lambda self: None
    FastPrompter.register_all_hotkeys = lambda self: None
    FastPrompter.unregister_all_hotkeys = lambda self: None
    app_font = _APP.font()
    app_qss = _APP.styleSheet()
    app_palette = _APP.palette()
    window = FastPrompter()
    for _ in range(5):
        _APP.processEvents()
    window._initializing_ui = False
    window._suspend_temp_sync = False
    window._workspace_restore_from_settings()
    _APP.processEvents()
    try:
        yield window
    finally:
        for name in ("auto_save_timer", "topmost_timer", "_cache_timer"):
            timer = getattr(window, name, None)
            if timer is not None:
                timer.stop()
        window.silo_workspace.shutdown()
        service = getattr(window, "limit_service", None)
        if service is not None:
            service.shutdown()
        window._in_physical_teardown = True
        window._push_shutdown()
        if getattr(window, "state", None) is not None:
            window.state.conn = None
        window.close()
        from _qt_retire import retire

        retire(window)
        for name, original in originals.items():
            setattr(FastPrompter, name, original)
        state_mod.get_db_path = orig_db
        backup_mod.run_portable_backup = orig_backup
        # T-1639: constructing the real window changes the shared QApplication
        # typography and stylesheet; leaving them behind reflows every later
        # QTextDocument (hover geometry and the shared-document wrap controls).
        _APP.setFont(app_font)
        _APP.setStyleSheet(app_qss)
        _APP.setPalette(app_palette)


def _seed_silo(window, text):
    cats = [
        n
        for n in window.data.get("categories") or {}
        if n in (window.data.get("temp_presets_all") or {})
    ]
    category = cats[0]
    texts = window.data["temp_presets_all"].setdefault(category, [])
    while len(texts) <= 1:
        texts.append("")
    texts[1] = text
    window._switch_to_slot(1, initial=True)
    (QApplication.instance() or QApplication([])).processEvents()
    return category


def _reference_lines(window, text):
    ref = QTextEdit()
    ref.setFont(window.text_area.font())
    ref.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
    ref.setPlainText(text)
    ref.resize(window.text_area.width(), window.text_area.height())
    ref.show()
    app = QApplication.instance() or QApplication([])
    app.processEvents()
    return _visual_lines(ref.document())


def test_single_mode_long_paragraph_uses_editor_width(win, qapp):
    """W01: primary editor must render the full viewport, not a stale column."""
    category = _seed_silo(win, SAMPLE)
    doc = win._active_doc()
    expected = _reference_lines(win, SAMPLE)
    assert _visual_lines(doc) == expected
    assert doc.textWidth() == pytest.approx(win.text_area.viewport().width())
    assert category


def test_single_mode_resize_reflow_preserves_source_and_revision(win, qapp):
    """W07/W17/W18: geometry-only reflow must not mutate the source document."""
    _seed_silo(win, SAMPLE)
    doc = win._active_doc()
    before = doc.toPlainText()
    digest = hashlib.sha256(before.encode("utf-8")).hexdigest()
    revision = doc.revision()
    history_count = win._text_undo_steps()

    original = win.geometry()
    win.resize(original.width() - 40, original.height())
    qapp.processEvents()
    win.setGeometry(original)
    qapp.processEvents()

    assert doc.toPlainText() == before
    assert hashlib.sha256(doc.toPlainText().encode("utf-8")).hexdigest() == digest
    assert doc.revision() == revision
    assert win._text_undo_steps() == history_count


def test_single_duo_single_reflows_at_full_width(win, qapp):
    """W02: returning to Single must not retain the Duo wrap width."""
    category = _seed_silo(win, SAMPLE)
    doc = win._active_doc()
    expected = _reference_lines(win, SAMPLE)
    assert _visual_lines(doc) == expected

    win._workspace_set_mode("duo_h")
    win._workspace_open_slot(2, 1, is_archive=False, category=category)
    qapp.processEvents()
    win._workspace_set_mode("single")
    qapp.processEvents()

    assert _visual_lines(doc) == expected
    assert doc.textWidth() == pytest.approx(win.text_area.viewport().width())
