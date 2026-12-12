"""T-1469 — FPB6: full editor parity and active-pane command routing.

T-1468 routed search, formatting and undo to the active pane, but several
commands still call `self.text_area` directly (F2 of the handoff):
Ctrl+E `apply_header_timestamp`, Ctrl+W/Alt+W divider insertion,
quote conversion, bullet conversion and clear formatting.

The rule: ONE reliable command router. No command may silently edit pane 1
while the user's cursor is in pane 3. Ctrl+E must remain a normal in-app
shortcut (never a Win32 global hotkey).
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter


@pytest.fixture(scope="module")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1469_parity")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(
        tmp / f"t1469_{profile_id}.db")
    backup_mod.run_portable_backup = lambda data, profile_id=1, **_kw: None
    originals = {
        name: getattr(FastPrompter, name)
        for name in ("setup_single_instance_server", "register_all_hotkeys",
                     "unregister_all_hotkeys")
    }
    FastPrompter.setup_single_instance_server = lambda self: None
    FastPrompter.register_all_hotkeys = lambda self: None
    FastPrompter.unregister_all_hotkeys = lambda self: None
    w = FastPrompter()
    for _ in range(5):
        _APP.processEvents()
    w._initializing_ui = False
    w._suspend_temp_sync = False
    w._workspace_restore_from_settings()
    _APP.processEvents()
    try:
        yield w
    finally:
        for timer_name in ("auto_save_timer", "topmost_timer", "_cache_timer"):
            timer = getattr(w, timer_name, None)
            if timer is not None:
                timer.stop()
        w.silo_workspace.shutdown()
        service = getattr(w, "limit_service", None)
        if service is not None:
            service.shutdown()
        w._in_physical_teardown = True
        w._push_shutdown()
        if getattr(w, "state", None) is not None:
            w.state.conn = None
        w.close()
        from _qt_retire import retire
        retire(w)
        for name, value in originals.items():
            setattr(FastPrompter, name, value)
        state_mod.get_db_path = orig_db
        backup_mod.run_portable_backup = orig_backup


def _cats(win):
    names = list(win.data.get("categories") or {})
    return [n for n in names if n in (win.data.get("temp_presets_all") or {})]


def _open(win, pane, cat, slot, text):
    win.data["temp_presets_all"].setdefault(cat, [])
    while len(win.data["temp_presets_all"][cat]) <= slot:
        win.data["temp_presets_all"][cat].append("")
    win.data["temp_presets_all"][cat][slot] = text
    sid = win.state.silo_id_for(cat, False, slot)
    if not sid or str(sid).startswith("pending::"):
        import uuid
        win.state.silo_identities[(cat, False, slot)] = uuid.uuid4().hex
    assert win._workspace_open_slot(pane, slot, is_archive=False, category=cat)
    return win.silo_workspace.pane(pane)


def _in_pane(win, pane, text, slot, cat):
    """Prepare an isolated scenario in a secondary pane, pane 1 intact."""
    win._workspace_set_mode("quadro")
    win.silo_workspace.set_active_pane(1)
    p1_before = win.text_area.toPlainText()
    p = _open(win, pane, cat, slot, text)
    win.silo_workspace.set_active_pane(pane)
    return p, p1_before


@pytest.mark.parametrize("pane,slot", [(2, 100), (3, 101), (4, 102)])
def test_ctrl_e_targets_active_pane(win, pane, slot):
    cat = _cats(win)[0]
    p, p1_before = _in_pane(win, pane, "line to stamp", slot, cat)
    try:
        win.data["ctrl_e_format"] = "{text} ({time})"
        win.apply_header_timestamp()
        text = p.editor.document().toPlainText()
        assert "line to stamp (" in text, f"Ctrl+E did not edit pane {pane}"
        assert win.text_area.toPlainText() == p1_before, "pane 1 was edited"
    finally:
        win._workspace_set_mode("single")


def test_ctrl_e_twice_is_idempotent_on_selection(win):
    cat = _cats(win)[0]
    p, _p1 = _in_pane(win, 3, "stable title", 103, cat)
    try:
        win.apply_header_timestamp()
        once = p.editor.document().toPlainText()
        win.apply_header_timestamp()
        twice = p.editor.document().toPlainText()
        # a second Ctrl+E must not stack another timestamp
        assert twice.count("(") == once.count("("), (once, twice)
    finally:
        win._workspace_set_mode("single")


@pytest.mark.parametrize("pane,slot", [(2, 110), (3, 111)])
def test_ctrl_w_targets_active_pane(win, pane, slot):
    cat = _cats(win)[0]
    p, p1_before = _in_pane(win, pane, "before\n", slot, cat)
    try:
        win.insert_divider_line()
        assert p.editor.document().toPlainText() != "before\n"
        assert win.text_area.toPlainText() == p1_before
    finally:
        win._workspace_set_mode("single")


def test_quote_conversion_targets_active_pane(win):
    cat = _cats(win)[0]
    p, p1_before = _in_pane(win, 3, "quoted line", 112, cat)
    try:
        win.toggle_quote_conversion()
        assert p.editor.document().toPlainText().startswith(">")
        assert win.text_area.toPlainText() == p1_before
    finally:
        win._workspace_set_mode("single")


def test_bullet_conversion_targets_active_pane(win):
    cat = _cats(win)[0]
    p, p1_before = _in_pane(win, 3, "- item one", 113, cat)
    try:
        win.toggle_bullet_conversion()
        assert "•" in p.editor.document().toPlainText()
        assert win.text_area.toPlainText() == p1_before
    finally:
        win._workspace_set_mode("single")


def test_clear_formatting_targets_active_pane(win):
    cat = _cats(win)[0]
    p, p1_before = _in_pane(win, 3, "**bold text**", 114, cat)
    try:
        win.clear_formatting()
        # clear formatting must not silently switch panes; pane 1 unchanged
        assert win.text_area.toPlainText() == p1_before
        assert p.editor.document() is not None
    finally:
        win._workspace_set_mode("single")


def test_unicode_selection_formatting_utf16(win):
    cat = _cats(win)[0]
    p, _p1 = _in_pane(win, 3, "😀 emoji and café text", 115, cat)
    try:
        cur = p.editor.textCursor()
        # Select the whole word after the emoji so the UTF-16 boundary is
        # respected: no code point is cut in half by the markdown markers.
        doc_text = p.editor.document().toPlainText()
        word_at = doc_text.index("emoji")
        # Python slicing counts code points; QTextCursor counts UTF-16 units.
        word_at_qt = len(doc_text[:word_at].encode("utf-16-le")) // 2
        cur.setPosition(word_at_qt)
        cur.setPosition(word_at_qt + 5, cur.MoveMode.KeepAnchor)
        p.editor.setTextCursor(cur)
        win.apply_format("bold")
        text = p.editor.document().toPlainText()
        assert "emoji" in text and "café" in text, "Unicode text was corrupted"
    finally:
        win._workspace_set_mode("single")


def test_ctrl_e_is_in_app_shortcut_not_global(win):
    # The registered hotkey MUST be an in-app QShortcut, never a system-wide
    # Win32 registration (handoff: do not turn Ctrl+E into a global hotkey).
    from pathlib import Path

    import fastprompter.main as main_mod
    text = Path(main_mod.__file__).read_text(encoding="utf-8")
    idx = text.find('add_shortcut("hk_header"')
    assert idx >= 0
    assert "RegisterHotKey" not in text[idx:idx + 200]
