"""Ephemeral per-document selection interaction undo/redo history (T-1426).

Enables user-intent undo where meaningful selection transitions
(selection created, selection collapsed, selection altered) can be
reversed with Ctrl+Z and reapplied with Ctrl+Y without modifying
document text or interfering with native text or data undo chronology.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Per-document retention window for selection-interaction records: the
#: OLDEST records fall off on push (one named limit, not a scattered literal).
INTERACTION_HISTORY_LIMIT = 512


@dataclass(frozen=True)
class CursorSelectionState:
    anchor: int
    position: int
    scroll: int = 0

    @property
    def has_selection(self) -> bool:
        return self.anchor != self.position

    @property
    def selection_start(self) -> int:
        return min(self.anchor, self.position)

    @property
    def selection_end(self) -> int:
        return max(self.anchor, self.position)

    @property
    def is_forward(self) -> bool:
        return self.position >= self.anchor


@dataclass(frozen=True)
class InteractionViewContext:
    """Which view produced (and may replay) a selection interaction.

    A document can be shown by more than one editor, and a pane can be
    retargeted to another Silo or another profile. Document identity alone
    therefore cannot decide where a recorded cursor state belongs.
    """
    pane: int
    editor_id: int
    document_id: int
    silo_id: str
    profile_id: int
    view_generation: int


@dataclass(frozen=True)
class SelectionInteractionRecord:
    before: CursorSelectionState
    after: CursorSelectionState
    doc_id: int
    doc_generation: int
    text_length: int
    text_undo_steps: int
    action_seq: int
    # View ownership. Defaults are UNSPECIFIED, not "any view": a record
    # without an explicit view context is only trusted in legacy pane 1.
    view_id: int = 0
    pane: int = 0
    silo_id: str = ""
    profile_id: int = 0
    view_generation: int = 0


def view_matches(record: SelectionInteractionRecord,
                 context: InteractionViewContext) -> bool:
    """Pure oracle for the view half of interaction-record validation."""
    if record.doc_id != context.document_id:
        return False
    if record.view_id == 0 and record.view_generation == 0:
        # Pre-view-ownership records carry no editor stamp. They are only
        # trusted in the legacy pane-1 view, never redirected to a secondary.
        return context.pane == 1
    if record.view_id != context.editor_id:
        return False
    if record.pane and record.pane != context.pane:
        return False
    if record.silo_id and record.silo_id != context.silo_id:
        return False
    if record.profile_id and record.profile_id != context.profile_id:
        return False
    return record.view_generation == context.view_generation


def is_meaningful_selection_transition(
    before: CursorSelectionState,
    after: CursorSelectionState,
) -> bool:
    """Predicate for recording selection transitions.

    Records:
    1. no-selection -> selection
    2. selection -> no-selection
    3. selection A -> materially different selection B

    Does NOT record:
    - ordinary caret navigation (no selection in both before and after)
    - identical before/after states
    """
    if before.anchor == after.anchor and before.position == after.position:
        return False
    if not before.has_selection and not after.has_selection:
        return False
    return True


class DocumentInteractionHistory:
    def __init__(self, doc_id: int, generation: int = 0,
                 undo_limit: int = INTERACTION_HISTORY_LIMIT):
        self.doc_id = doc_id
        self.generation = generation
        self.undo_limit = undo_limit
        self.undo_stack: list[SelectionInteractionRecord] = []
        self.redo_stack: list[SelectionInteractionRecord] = []

    def _trim_oldest(self, stack: list[SelectionInteractionRecord]) -> None:
        # undo_limit is read dynamically: consumers may retune it after init.
        while len(stack) > self.undo_limit:
            del stack[0]

    def push(self, record: SelectionInteractionRecord) -> None:
        self.undo_stack.append(record)
        self.redo_stack.clear()
        self._trim_oldest(self.undo_stack)

    def update_top_after(self, new_after: CursorSelectionState) -> bool:
        if not self.undo_stack:
            return False
        top = self.undo_stack[-1]
        if not is_meaningful_selection_transition(top.before, new_after):
            self.undo_stack.pop()
            return True
        updated = SelectionInteractionRecord(
            before=top.before,
            after=new_after,
            doc_id=top.doc_id,
            doc_generation=top.doc_generation,
            text_length=top.text_length,
            text_undo_steps=top.text_undo_steps,
            action_seq=top.action_seq,
            view_id=top.view_id,
            pane=top.pane,
            silo_id=top.silo_id,
            profile_id=top.profile_id,
            view_generation=top.view_generation,
        )
        self.undo_stack[-1] = updated
        return True

    def can_undo(self) -> bool:
        return bool(self.undo_stack)

    def can_redo(self) -> bool:
        return bool(self.redo_stack)

    def peek_undo(self) -> SelectionInteractionRecord | None:
        return self.undo_stack[-1] if self.undo_stack else None

    def pop_undo(self) -> SelectionInteractionRecord | None:
        return self.undo_stack.pop() if self.undo_stack else None

    def peek_redo(self) -> SelectionInteractionRecord | None:
        return self.redo_stack[-1] if self.redo_stack else None

    def pop_redo(self) -> SelectionInteractionRecord | None:
        return self.redo_stack.pop() if self.redo_stack else None

    def push_redo(self, record: SelectionInteractionRecord) -> None:
        self.redo_stack.append(record)
        self._trim_oldest(self.redo_stack)

    def clear_redo(self) -> None:
        self.redo_stack.clear()

    def clear(self) -> None:
        self.undo_stack.clear()
        self.redo_stack.clear()


def capture_cursor_state(editor) -> CursorSelectionState:
    """Capture the visible selection from any QTextEdit-family view."""
    cursor = editor.textCursor()
    scroll = editor.verticalScrollBar().value()
    return CursorSelectionState(
        anchor=cursor.anchor(), position=cursor.position(), scroll=scroll)


def apply_cursor_state(editor, state: CursorSelectionState) -> bool:
    """Restore a selection on the OWNING view, never on another pane.

    Position validation happens before any widget mutation, so failure leaves
    the view untouched and the caller can leave the history unchanged.
    """
    from PyQt6 import sip
    from PyQt6.QtGui import QTextCursor

    doc = editor.document()
    if doc is None or sip.isdeleted(doc) or sip.isdeleted(editor):
        return False
    max_pos = max(0, doc.characterCount() - 1)
    if (state.anchor < 0 or state.position < 0
            or state.anchor > max_pos or state.position > max_pos):
        return False
    previous = getattr(editor, "_suppress_interaction_recording", None)
    editor._suppress_interaction_recording = True
    try:
        cursor = editor.textCursor()
        cursor.setPosition(state.anchor, QTextCursor.MoveMode.MoveAnchor)
        cursor.setPosition(state.position, QTextCursor.MoveMode.KeepAnchor)
        editor.setTextCursor(cursor)
        if state.scroll is not None:
            editor.verticalScrollBar().setValue(state.scroll)
        editor.ensureCursorVisible()
        editor.setFocus()
        return True
    finally:
        if previous is None:
            try:
                del editor._suppress_interaction_recording
            except AttributeError:
                pass
        else:
            editor._suppress_interaction_recording = previous


def get_document_interaction_history(doc) -> DocumentInteractionHistory | None:
    if doc is None:
        return None
    history = getattr(doc, "_fastprompter_interaction_history", None)
    if history is None:
        gen = getattr(doc, "_fastprompter_generation", 0)
        history = DocumentInteractionHistory(doc_id=id(doc), generation=gen)
        doc._fastprompter_interaction_history = history
    return history
