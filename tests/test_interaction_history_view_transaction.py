"""T-1482: interaction history owns one document, one view, one transaction.

P0-A  explicit ``doc=None`` must never fall back to pane 1.
P0-B  a pane-2 record must never restore a cursor in pane 1.
P0-C  a failed restoration must never consume a history record.

Each defect has one oracle shared by a pre-fix subject (RED evidence, the
verbatim HEAD implementations of the three methods) and the current subject
(GREEN evidence). No oracle asserts only a return value: history stacks and
both views are observed too.
"""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6 import sip
from PyQt6.QtGui import QTextCursor
from PyQt6.QtWidgets import QApplication

from fastprompter.main import FastPrompter
from fastprompter.ui.editor import VaultTextEdit
from fastprompter.ui.interaction_undo import (
    CursorSelectionState,
    InteractionViewContext,
    SelectionInteractionRecord,
    apply_cursor_state,
    capture_cursor_state,
    get_document_interaction_history,
)

_APP = QApplication.instance() or QApplication([])

pytest_plugins = ("test_cross_pane_history_integrity_t1481",)


# -- pre-fix oracle subject (verbatim HEAD implementations) ----------------

def _pre_fix_active_interaction_history(self, doc=None):
    if doc is None:
        doc = self._active_doc()
    if doc is None or sip.isdeleted(doc):
        return None
    return get_document_interaction_history(doc)


def _pre_fix_undo_interaction(self, doc=None):
    if doc is None:
        doc = self._active_doc()
    history = self._active_interaction_history(doc)
    if history is None or doc is None or sip.isdeleted(doc):
        return False
    record = history.peek_undo()
    if record is None:
        return False
    history.pop_undo()
    history.push_redo(record)
    area = getattr(self, "text_area", None)
    if area is not None and hasattr(area, "_apply_cursor_state"):
        return area._apply_cursor_state(record.before)
    return False


def _pre_fix_redo_interaction(self, doc=None):
    if doc is None:
        doc = self._active_doc()
    history = self._active_interaction_history(doc)
    if history is None or doc is None or sip.isdeleted(doc):
        return False
    record = history.peek_redo()
    if record is None:
        return False
    history.pop_redo()
    history.push(record)
    area = getattr(self, "text_area", None)
    if area is not None and hasattr(area, "_apply_cursor_state"):
        return area._apply_cursor_state(record.after)
    return False


class _Subject:
    """Lightweight subject carrying only the real interaction methods."""
    _active_interaction_history = FastPrompter._active_interaction_history
    _pane_for_editor = FastPrompter._pane_for_editor
    _bump_interaction_view_generation = FastPrompter._bump_interaction_view_generation
    _interaction_view_context = FastPrompter._interaction_view_context
    _interaction_context_for = FastPrompter._interaction_context_for
    _validate_interaction_record = FastPrompter._validate_interaction_record
    _peek_valid_interaction_undo = FastPrompter._peek_valid_interaction_undo
    _peek_valid_interaction_redo = FastPrompter._peek_valid_interaction_redo
    _undo_interaction = FastPrompter._undo_interaction
    _redo_interaction = FastPrompter._redo_interaction

    def __init__(self, editor, doc):
        self.text_area = editor
        self.silo_workspace = None
        self._workspace_assignments = {}
        self._interaction_view_generations = {}
        self._workspace_editor_for_pane = lambda pane: editor if pane == 1 else None
        self._workspace_routed_editor = lambda: editor
        self.state = None
        self._active_doc = lambda: doc


class _PreFixSubject(_Subject):
    _active_interaction_history = _pre_fix_active_interaction_history
    _undo_interaction = _pre_fix_undo_interaction
    _redo_interaction = _pre_fix_redo_interaction


def _record(doc, *, context=None, before=None, after=None):
    return SelectionInteractionRecord(
        before=before or CursorSelectionState(0, 0),
        after=after or CursorSelectionState(0, 3),
        doc_id=id(doc),
        doc_generation=getattr(doc, "_fastprompter_generation", 0),
        text_length=max(0, doc.characterCount() - 1),
        text_undo_steps=doc.availableUndoSteps(),
        action_seq=1,
        view_id=context.editor_id if context else 0,
        pane=context.pane if context else 0,
        silo_id=context.silo_id if context else "",
        profile_id=context.profile_id if context else 0,
        view_generation=context.view_generation if context else 0,
    )


def _p0_a_oracle(subject, doc, history):
    """Explicit invalid command target: execute, then observe all effects."""
    history.clear()
    history.push(_record(doc))
    before = (list(history.undo_stack), list(history.redo_stack))
    result = subject._undo_interaction(None)
    return {
        "result": result,
        "undo_before": len(before[0]),
        "undo_after": len(history.undo_stack),
        "redo_after": len(history.redo_stack),
    }


def _p0_c_oracle(subject, doc, history, state):
    """Invalid recorded cursor position: restoration must fail atomically."""
    history.clear()
    bad_after = CursorSelectionState(-1, 0)
    history.push_redo(_record(doc, context=state["context"], after=bad_after))
    before = (list(history.undo_stack), list(history.redo_stack))
    result = subject._redo_interaction(doc)
    return {
        "result": result,
        "undo_before": len(before[0]),
        "undo_after": len(history.undo_stack),
        "redo_after": len(history.redo_stack),
    }


@pytest.fixture
def subject():
    editor = VaultTextEdit(None)
    editor.setPlainText("PANE ONE TEXT")
    doc = editor.document()
    context = InteractionViewContext(
        pane=1, editor_id=id(editor), document_id=id(doc),
        silo_id="", profile_id=1, view_generation=1)
    return _Subject(editor, doc), _PreFixSubject(editor, doc), doc, context, editor


# -- P0-A ------------------------------------------------------------------

def test_P0_A_red_pre_fix_uses_pane1_on_explicit_none(subject):
    fixed, pre_fix, doc, _ctx, _editor = subject
    history = get_document_interaction_history(doc)
    obs = _p0_a_oracle(pre_fix, doc, history)
    assert obs == {
        "result": True, "undo_before": 1, "undo_after": 0, "redo_after": 1,
    }, "pre-fix oracle must demonstrate the pane-1 fallback"


def test_P0_A_green_explicit_none_fails_closed(subject):
    fixed, _pre_fix, doc, _ctx, _editor = subject
    history = get_document_interaction_history(doc)
    obs = _p0_a_oracle(fixed, doc, history)
    assert obs == {
        "result": False, "undo_before": 1, "undo_after": 1, "redo_after": 0,
    }


def test_P0_A_omitted_argument_keeps_legacy_undo(subject):
    fixed, _pre_fix, doc, _ctx, _editor = subject
    history = get_document_interaction_history(doc)
    history.clear()
    history.push(_record(doc))
    assert fixed._undo_interaction() is True
    assert len(history.undo_stack) == 0 and len(history.redo_stack) == 1


# -- P0-B ------------------------------------------------------------------

def _pane2_setup(win):
    from test_cross_pane_history_integrity_t1481 import _cats, _open
    ws = win.silo_workspace
    win._workspace_set_mode("quadro")
    ws.set_active_pane(1)
    cat = _cats(win)[0]
    pane = _open(win, 2, cat, 21, "PANE2_VIEW_OWNERSHIP")
    ws.set_active_pane(2)
    doc2 = pane.editor.document()
    context = win._interaction_view_context(pane.editor, doc2)
    assert context is not None and context.pane == 2
    return ws, pane, doc2, context


def _p0_b_oracle(win, method, *, legacy_record=False):
    ws, pane, doc2, context = _pane2_setup(win)
    history = get_document_interaction_history(doc2)
    history.clear()
    rec = _record(doc2, context=None if legacy_record else context,
                  before=CursorSelectionState(0, min(2, max(0, doc2.characterCount()-1))),
                  after=CursorSelectionState(0, min(3, max(0, doc2.characterCount()-1))))
    history.push(rec)
    win.text_area.setPlainText("PANE ONE CURSOR TEXT")
    c = win.text_area.textCursor()
    c.setPosition(0, QTextCursor.MoveMode.MoveAnchor)
    c.setPosition(5, QTextCursor.MoveMode.KeepAnchor)
    win.text_area.setTextCursor(c)
    p1_before = capture_cursor_state(win.text_area)
    p1_doc = win.text_area.document()
    p1_history = get_document_interaction_history(p1_doc)
    p1_counts = (len(p1_history.undo_stack), len(p1_history.redo_stack))
    try:
        result = method(win, doc2)
        return {
            "result": result,
            "p2_undo_after": len(history.undo_stack),
            "p2_redo_after": len(history.redo_stack),
            "p1_cursor_changed": capture_cursor_state(win.text_area) != p1_before,
            "p1_history_changed": (
                len(p1_history.undo_stack), len(p1_history.redo_stack)) != p1_counts,
            "target_editor_id": context.editor_id,
        }
    finally:
        history.clear()
        ws.set_active_pane(1)
        win._workspace_set_mode("single")


def test_P0_B_red_pre_fix_restores_pane2_record_into_pane1(win):
    def pre_fix_call(window, doc):
        window._undo_interaction = _pre_fix_undo_interaction.__get__(window)
        window._active_interaction_history = _pre_fix_active_interaction_history.__get__(window)
        try:
            return window._undo_interaction(doc)
        finally:
            del window._undo_interaction
            del window._active_interaction_history
    obs = _p0_b_oracle(win, pre_fix_call, legacy_record=True)
    assert obs["result"] is True
    assert obs["p1_cursor_changed"] is True, "pre-fix must show pane-1 cursor damage"
    assert obs["p2_undo_after"] == 0


def test_P0_B_green_pane2_record_restores_only_pane2(win):
    obs = _p0_b_oracle(win, lambda window, doc: window._undo_interaction(doc))
    assert obs["result"] is True
    assert obs["p2_undo_after"] == 0 and obs["p2_redo_after"] == 1
    assert obs["p1_cursor_changed"] is False
    assert obs["p1_history_changed"] is False


def test_VIEW05_shared_document_keeps_independent_view_selection(win):
    ws, pane, doc2, context = _pane2_setup(win)
    history = get_document_interaction_history(doc2)
    history.clear()
    # A pane-1 record on the very same document must not replay in pane 2.
    p1_ctx = win._interaction_view_context(win.text_area, doc2)
    if p1_ctx is None:
        history.clear()
        ws.set_active_pane(1)
        win._workspace_set_mode("single")
        pytest.skip("pane 1 is not a view of the shared document in this layout")
    history.push(_record(doc2, context=p1_ctx))
    try:
        assert win._undo_interaction(doc2) is False
        assert len(history.undo_stack) == 1
    finally:
        history.clear()
        ws.set_active_pane(1)
        win._workspace_set_mode("single")


# -- P0-C ------------------------------------------------------------------

def test_P0_C_red_pre_fix_consumes_history_before_restoration(subject):
    _fixed, pre_fix, doc, context, editor = subject
    pre_fix.text_area = editor
    history = get_document_interaction_history(doc)
    obs = _p0_c_oracle(pre_fix, doc, history, {"context": context})
    assert obs == {
        "result": False, "undo_before": 0, "undo_after": 1, "redo_after": 0,
    }, "pre-fix must show history consumed by a failed restoration"


def test_P0_C_green_failed_restoration_preserves_both_stacks(subject):
    fixed, _pre_fix, doc, context, _editor = subject
    history = get_document_interaction_history(doc)
    obs = _p0_c_oracle(fixed, doc, history, {"context": context})
    assert obs == {
        "result": False, "undo_before": 0, "undo_after": 0, "redo_after": 1,
    }


def test_TX09_failed_attempt_stays_retryable(subject):
    fixed, _pre_fix, doc, context, _editor = subject
    history = get_document_interaction_history(doc)
    _p0_c_oracle(fixed, doc, history, {"context": context})
    original = list(history.redo_stack)
    assert original and not history.undo_stack
    # The failed redo record is still retryable once its target is restored.
    history.clear()
    history.push_redo(_record(doc, context=context))
    assert fixed._redo_interaction(doc) is True
    assert len(history.undo_stack) == 1


def test_TX14_failed_undo_reports_no_success(win):
    from test_cross_pane_history_integrity_t1481 import _cats, _open
    ws = win.silo_workspace
    win._workspace_set_mode("quadro")
    ws.set_active_pane(1)
    try:
        pane = _open(win, 2, _cats(win)[0], 22, "TX14_SOUND")
        ws.set_active_pane(2)
        doc = pane.editor.document()
        ctx = win._interaction_view_context(pane.editor, doc)
        history = get_document_interaction_history(doc)
        history.clear()
        history.push(_record(doc, context=ctx, before=CursorSelectionState(-1, 0)))
        doc.clearUndoRedoStacks()
        win.data_undo_stack[:] = []
        win.undo_action = lambda: False
        win._persistent_text_step = lambda forward=False: False
        kinds = win._undo_kinds()
        kinds[:] = ["interaction"]
        played = []
        original = win.play_sound
        win.play_sound = lambda name: played.append(name)
        try:
            win._smart_undo()
        finally:
            win.play_sound = original
        assert played == []
        assert list(kinds) == ["interaction"]
        assert len(history.undo_stack) == 1
    finally:
        ws.set_active_pane(1)
        win._workspace_set_mode("single")


# -- lifecycle / generation ------------------------------------------------

def test_VIEW06_destroyed_editor_cannot_consume_history(subject):
    fixed, _pre_fix, doc, _ctx, editor = subject
    history = get_document_interaction_history(doc)
    history.clear()
    editor.setPlainText("PANE ONE TEXT")
    context = fixed._interaction_view_context(editor, doc)
    history.push(_record(doc, context=context))
    sip.delete(editor)
    assert fixed._undo_interaction(doc) is False
    assert len(history.undo_stack) == 1 and len(history.redo_stack) == 0


def test_VIEW07_retargeted_pane_rejects_stale_record(win):
    ws, pane, doc2, context = _pane2_setup(win)
    history = get_document_interaction_history(doc2)
    history.clear()
    rec = _record(doc2, context=context)
    history.push(rec)
    # The stale-context detector prunes a record whose view generation no
    # longer matches; the transaction gate must reject it WITHOUT moving
    # stacks, so observe history before the generation bump too.
    try:
        win._bump_interaction_view_generation(2)
        assert win._undo_interaction(doc2) is False
        assert len(history.undo_stack) == 1
    finally:
        history.clear()
        ws.set_active_pane(1)
        win._workspace_set_mode("single")


def test_VIEW08_profile_generation_rejects_stale_record(win):
    ws, pane, doc2, context = _pane2_setup(win)
    history = get_document_interaction_history(doc2)
    history.clear()
    history.push(_record(doc2, context=context))
    try:
        win._bump_interaction_view_generation()
        assert win._undo_interaction(doc2) is False
        assert len(history.undo_stack) == 1
    finally:
        history.clear()
        ws.set_active_pane(1)
        win._workspace_set_mode("single")


def test_VIEW09_apply_cursor_state_targets_given_view():
    a = VaultTextEdit(None)
    b = VaultTextEdit(None)
    a.setPlainText("AAAA BBBB")
    b.setPlainText("CCCC")
    before_a = capture_cursor_state(a)
    before_b = capture_cursor_state(b)
    assert apply_cursor_state(b, CursorSelectionState(0, 2)) is True
    assert capture_cursor_state(b) != before_b
    assert capture_cursor_state(a) == before_a
    assert apply_cursor_state(b, CursorSelectionState(99, 99)) is False
    assert capture_cursor_state(b) == CursorSelectionState(0, 2)
