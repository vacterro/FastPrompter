"""T-1465: a restored category's documents must carry THAT category's owner stamp.

The live log showed a flush refusal with document_owner_stamp=['Code', False, 29]
while the claimed category was 'SAIPEN' slot 14, and the reverse after switching
back. The category document LRU restores QTextDocuments without re-stamping
their owner, so the T-1227 guard correctly refuses the flush and the editor
text is never written to the silo it belongs to.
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
    tmp = tmp_path_factory.mktemp("t1465")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(tmp / f"t1465_{profile_id}.db")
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
    try:
        yield w
    finally:
        for name in ("auto_save_timer", "topmost_timer", "_cache_timer"):
            timer = getattr(w, name, None)
            if timer is not None:
                timer.stop()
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


def test_restored_category_documents_carry_the_current_category_stamp(win):
    cats = win.data.get("categories") or {}
    if len(cats) < 2:
        pytest.skip("needs at least two categories")
    names = list(cats)
    a, b = names[0], names[1]

    def switch_to(name):
        idx = next(i for i in range(win.cat_combo.count())
                   if win.cat_combo.itemData(i) == name)
        win.cat_combo.setCurrentIndex(idx)
        win.on_tab_changed(idx)
        _APP.processEvents()
        return idx

    # Visit A so its documents are cached, then B, then back to A.
    switch_to(a)
    win._remember_category_documents(a)
    switch_to(b)
    win._remember_category_documents(b)
    switch_to(a)

    for slot, doc in enumerate(win.silo_docs):
        if doc is None:
            continue
        stamp = getattr(doc, "_fastprompter_owner", None)
        assert stamp == (a, False, slot), (
            f"restored document for {a!r} slot {slot} still has owner {stamp!r}")


def test_owner_guard_accepts_a_restored_category_document(win):
    cats = win.data.get("categories") or {}
    if len(cats) < 2:
        pytest.skip("needs at least two categories")
    a, b = list(cats)[:2]

    def switch_to(name):
        idx = next(i for i in range(win.cat_combo.count())
                   if win.cat_combo.itemData(i) == name)
        win.cat_combo.setCurrentIndex(idx)
        win.on_tab_changed(idx)
        _APP.processEvents()

    switch_to(a)
    win._remember_category_documents(a)
    switch_to(b)
    win._remember_category_documents(b)
    switch_to(a)

    doc = win._active_doc()
    slot = win.active_temp_slot
    assert win._document_owner_matches(slot, False, doc=doc), (
        "owner guard refuses the just-restored silo document")


def test_autosave_during_category_switch_does_not_refuse_or_misflush(win, monkeypatch):
    """The timer can fire after the combo changes category but before the
    new document is attached. The switch wrapper must suspend autosave for
    that whole window so the T-1227 guard never sees a stale owner."""
    cats = win.data.get("categories") or {}
    if len(cats) < 2:
        pytest.skip("needs at least two categories")
    a, b = list(cats)[:2]

    def index_of(name):
        return next(i for i in range(win.cat_combo.count())
                    if win.cat_combo.itemData(i) == name)

    ia, ib = index_of(a), index_of(b)
    win.cat_combo.setCurrentIndex(ia)
    win.on_tab_changed(ia)
    _APP.processEvents()

    refusals = []
    monkeypatch.setattr(win, "_refuse_unowned_flush",
                        lambda slot, is_arc, doc, text: refusals.append(slot))

    # The real signal goes through the wrapper, which suspends autosave
    # before calling on_tab_changed. Check that a timer tick observed during
    # the switch body is harmless.
    observed = {}

    def original_tab_changed(index, prev_identity=None):
        observed["suspended"] = getattr(win, "_suspend_cache", False)
        # A timer tick inside the switch must be inert: no flush, no refusal.
        win.cache_current_text()
        observed["after_cache"] = list(refusals)
        return _real_on_tab_changed(index, prev_identity)

    _real_on_tab_changed = win.on_tab_changed
    monkeypatch.setattr(win, "on_tab_changed", original_tab_changed)
    win.cat_combo.setCurrentIndex(ib)
    assert observed.get("suspended") is True, "switch did not suspend autosave"
    assert observed.get("after_cache") == [], "cache tick during switch hit the owner guard"


def test_switch_commits_outgoing_silo_under_its_own_owner(win, monkeypatch):
    """commit_current_text() at the top of on_tab_changed must flush the
    OUTGOING silo, not the incoming one. The combo has already changed by
    then, so get_current_category() and the owner stamp are the NEW category
    while the attached document is still the OLD one."""
    cats = win.data.get("categories") or {}
    if len(cats) < 2:
        pytest.skip("needs at least two categories")
    a, b = list(cats)[:2]

    def index_of(name):
        return next(i for i in range(win.cat_combo.count())
                    if win.cat_combo.itemData(i) == name)

    win.cat_combo.setCurrentIndex(index_of(a))
    _APP.processEvents()

    refusals = []
    monkeypatch.setattr(win, "_refuse_unowned_flush",
                        lambda slot, is_arc, doc, text: refusals.append(slot))

    win.cat_combo.setCurrentIndex(index_of(b))
    _APP.processEvents()
    assert not refusals, f"outgoing silo flush refused: {refusals}"


def test_switch_preserves_outgoing_silo_text(win):
    """Skipping the mid-switch commit must not lose the outgoing silo's edits."""
    cats = win.data.get("categories") or {}
    if len(cats) < 2:
        pytest.skip("needs at least two categories")
    a, b = list(cats)[:2]
    def idx(name):
        return next(i for i in range(win.cat_combo.count())
                    if win.cat_combo.itemData(i) == name)

    win.cat_combo.setCurrentIndex(idx(a))
    _APP.processEvents()
    slot = win.active_temp_slot
    marker = "T1465_UNIQUE_OUTGOING_TEXT"
    win.data["temp_presets_all"][a][slot] = marker

    win.cat_combo.setCurrentIndex(idx(b))
    _APP.processEvents()
    win.cat_combo.setCurrentIndex(idx(a))
    _APP.processEvents()
    assert win.data["temp_presets_all"][a][slot] == marker
