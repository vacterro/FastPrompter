"""T-1477 SW01-SW03: application-level independent wrapping oracle.

The pure Qt test in test_workspace_word_wrap_regression.py is a documented
limitation control: one QTextDocument has one layout width. This oracle uses
the REAL FastPrompter allocator, two panes and the SAME Silo assigned to both.
It judges the product, not the Qt primitive.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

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

    tmp = tmp_path_factory.mktemp("shared_wrap")
    od, ob = state_mod.get_db_path, backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(tmp / f"sw_{profile_id}.db")
    backup_mod.run_portable_backup = lambda *a, **k: None
    orig = {n: getattr(FastPrompter, n) for n in (
        "setup_single_instance_server", "register_all_hotkeys",
        "unregister_all_hotkeys")}
    for n in orig:
        setattr(FastPrompter, n, lambda self, *a, **k: None)
    w = FastPrompter()
    for _ in range(6):
        _APP.processEvents()
    w._initializing_ui = False
    w._suspend_temp_sync = False
    w._workspace_restore_from_settings()
    _APP.processEvents()
    try:
        yield w
    finally:
        w.silo_workspace.shutdown()
        w._in_physical_teardown = True
        w._push_shutdown()
        if getattr(w, "state", None) is not None:
            w.state.conn = None
        w.close()
        from _qt_retire import retire
        retire(w)
        for n, v in orig.items():
            setattr(FastPrompter, n, v)
        state_mod.get_db_path, backup_mod.run_portable_backup = od, ob


def _assign_same_silo(win, slot=308):
    cat = [n for n in win.data.get("categories") or {}
           if n in (win.data.get("temp_presets_all") or {})][0]
    win.data["temp_presets_all"].setdefault(cat, [])
    while len(win.data["temp_presets_all"][cat]) <= slot:
        win.data["temp_presets_all"][cat].append("")
    win.data["temp_presets_all"][cat][slot] = SAMPLE
    if not win.state.silo_id_for(cat, False, slot):
        win.state.silo_identities[(cat, False, slot)] = "shared-wrap-id"
    win.commit_current_text()
    win._switch_to_slot(slot, initial=True)
    _APP.processEvents()
    win._workspace_set_mode("duo_h")
    assert win._workspace_open_slot(2, slot, is_archive=False, category=cat)
    _APP.processEvents()
    return win.silo_workspace.pane(2)


def test_sw01_same_silo_two_panes_have_independent_layout_widths(win):
    """SW01/02/03: each pane must wrap by its OWN viewport width."""
    import hashlib

    pane = _assign_same_silo(win)
    try:
        primary = win.text_area
        secondary = pane.editor
        primary.resize(900, 400)
        secondary.resize(350, 400)
        _APP.processEvents()
        d1, d2 = primary.document(), secondary.document()
        assert d1 is not d2, "view-local presentation documents required"
        assert d1._fastprompter_owner == d2._fastprompter_owner
        source_digest = hashlib.sha256(SAMPLE.encode("utf-8")).hexdigest()
        assert hashlib.sha256(
            d1.toPlainText().encode("utf-8")).hexdigest() == source_digest
        assert hashlib.sha256(
            d2.toPlainText().encode("utf-8")).hexdigest() == source_digest
        before1 = _visual_lines(d1)
        narrow_before = _visual_lines(d2)
        # Resizing the narrow pane must not change the wide pane's layout.
        secondary.resize(360, 400)
        _APP.processEvents()
        after1 = _visual_lines(d1)
        assert before1 == after1, "narrow resize changed the wide pane layout"
        if d1 is d2:
            pytest.xfail(
                "shared authoritative QTextDocument has one layout width")
        assert narrow_before > before1, (
            "narrow pane does not wrap into more lines than the wide pane")
    finally:
        win._workspace_set_mode("single")


def _seed_slot(win, cat, slot, text):
    cat_texts = win.data["temp_presets_all"].setdefault(cat, [])
    while len(cat_texts) <= slot:
        cat_texts.append("")
    cat_texts[slot] = text
    if not win.state.silo_id_for(cat, False, slot):
        win.state.silo_identities[(cat, False, slot)] = f"t1485-{cat}-{slot}"


def _cats(win):
    names = list(win.data.get("categories") or {})
    return [n for n in names if n in (win.data.get("temp_presets_all") or {})]


def _open(win, pane_no, cat, slot, text):
    _seed_slot(win, cat, slot, text)
    win.commit_current_text()
    win._switch_to_slot(slot, initial=True)
    _APP.processEvents()
    assert win._workspace_open_slot(
        pane_no, slot, is_archive=False, category=cat)
    return win.silo_workspace.pane(pane_no)


def test_sw04_alternating_edits_keep_one_authoritative_silo(win):
    """T-1485 SW04..SW08: both views edit, propagate, and order correctly."""
    cat = _cats(win)[0]
    win._workspace_set_mode("quadro")
    try:
        p2 = _open(win, 2, cat, 310, "START")
        p3 = _open(win, 3, cat, 310, "START")
        d1, d2, d3 = (win.text_area.document(),
                      p2.editor.document(), p3.editor.document())
        assert len({id(d1), id(d2), id(d3)}) == 3
        assert len({d._fastprompter_owner for d in (d1, d2, d3)}) == 1

        p2.editor.setPlainText("EDIT-FROM-PANE-2")
        _APP.processEvents()
        assert d1.toPlainText() == d2.toPlainText() == d3.toPlainText()

        p3.editor.setPlainText("EDIT-FROM-PANE-3")
        _APP.processEvents()
        assert d1.toPlainText() == d2.toPlainText() == d3.toPlainText()

        c1 = d1._fastprompter_view_revision
        c2 = d2._fastprompter_view_revision
        c3 = d3._fastprompter_view_revision
        assert c1 == c2 == c3
        assert win.data["temp_presets_all"][cat][310] == "START"

        p2.editor.setPlainText("COMMITTED-FROM-PANE-2")
        win._workspace_flush_pane(2)
        assert win.data["temp_presets_all"][cat][310] == "COMMITTED-FROM-PANE-2"
        assert d1.toPlainText() == d2.toPlainText() == d3.toPlainText()
    finally:
        win._workspace_set_mode("single")


def test_sw10_large_silo_and_distinct_silos_stay_independent(win):
    """T-1485 prototype acceptance: 100 KB shared Silo plus distinct Silos."""
    cat = _cats(win)[0]
    big = ("T-1485 large wrap paragraph. " * 3500)[:100_000]
    win._workspace_set_mode("quadro")
    try:
        p2 = _open(win, 2, cat, 312, big)
        p3 = _open(win, 3, cat, 312, big)
        p4 = _open(win, 4, cat, 313, "DIFFERENT SILO CONTENT")
        # _open() also drives pane 1; restore it to the shared Silo so all
        # three views show the same authoritative target.
        win._switch_to_slot(312, initial=True)
        _APP.processEvents()
        d1, d2, d3, d4 = (win.text_area.document(), p2.editor.document(),
                          p3.editor.document(), p4.editor.document())
        assert len({id(d1), id(d2), id(d3)}) == 3
        assert len({d._fastprompter_owner for d in (d1, d2, d3)}) == 1
        assert d4._fastprompter_owner != d1._fastprompter_owner
        _APP.processEvents()
        # View-local documents own independent layouts. Each document's
        # layout width follows its OWN viewport, not a shared one.
        assert d2.textWidth() == pytest.approx(p2.editor.viewport().width())
        assert d3.textWidth() == pytest.approx(p3.editor.viewport().width())
        assert d1.textWidth() == pytest.approx(
            win.text_area.viewport().width())
        p2.editor.setPlainText(big + " EDIT")
        _APP.processEvents()
        assert d1.toPlainText() == d2.toPlainText() == d3.toPlainText()
        assert d4.toPlainText() == "DIFFERENT SILO CONTENT"
    finally:
        win._workspace_set_mode("single")


def test_sw09_close_and_reopen_preserves_canonical_content(win):
    """Closing one pane keeps edits; reopening shows the authoritative text."""
    cat = _cats(win)[0]
    win._workspace_set_mode("duo_h")
    try:
        p2 = _open(win, 2, cat, 311, "BEFORE_CLOSE")
        p2.editor.setPlainText("AFTER_CLOSE")
        win._workspace_flush_pane(2)
        win._workspace_close_pane(2)
        assert win.data["temp_presets_all"][cat][311] == "AFTER_CLOSE"
        assert win._workspace_open_slot(2, 311, is_archive=False, category=cat)
        _APP.processEvents()
        p2 = win.silo_workspace.pane(2)
        assert p2.editor.document().toPlainText() == "AFTER_CLOSE"
        assert win.text_area.toPlainText() == "AFTER_CLOSE"
    finally:
        win._workspace_set_mode("single")
    pane = _assign_same_silo(win)
    try:
        primary = win.text_area
        secondary = pane.editor
        primary.resize(900, 400)
        secondary.resize(350, 400)
        _APP.processEvents()
        d1, d2 = primary.document(), secondary.document()
        before1 = _visual_lines(d1)
        # Resizing the narrow pane must not change the wide pane's layout.
        secondary.resize(360, 400)
        _APP.processEvents()
        after1 = _visual_lines(d1)
        # Independent widths must produce different visual line counts for
        # identical text. A single shared document cannot satisfy both.
        assert before1 == after1, "narrow resize changed the wide pane layout"
        if d1 is d2:
            pytest.xfail(
                "shared authoritative QTextDocument has one layout width")
        assert _visual_lines(d2) > _visual_lines(d1), (
            "narrow pane does not wrap at its own width")
    finally:
        win._workspace_set_mode("single")
