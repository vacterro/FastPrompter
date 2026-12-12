"""Multi-pane Silo workspace — Duo and Quadro layouts (T-1466).

Architecture
------------
The workspace wraps the existing single-editor stack (``silo_view`` +
``text_area``) as pane 1 and adds up to three independent secondary
panes. The split lives INSIDE the central editor host: the outer
application splitter (sidebar / center / files dock) and Zen mode are
untouched.

Pane 1 stays the legacy editor, which means every existing feature —
search, Kanban, Table, Reading preview, bundles, owner-stamped flushes
(T-1227/T-1465) — keeps working against the very same widgets. Only the
layout hosting changes.

Secondary panes (2..4) are VIEWS, never storage owners. Each holds an
assignment resolved through stable Silo identity
(``state.silo_id_for``), a document handed out by the window's document
allocator, and its own debounce timer whose callback captures the owner
coordinates at SCHEDULE time, so a delayed flush can never land on a
different Silo merely because the user clicked elsewhere first — the
core T-1465 invariant, ported per pane.

The layout model (modes, assignments, ratios, validation) is Qt-free
and pinned by tests/test_workspace_layout.py.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass

from PyQt6.QtCore import QEvent, QMimeData, QObject, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QCursor, QDrag, QTextOption
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QSplitterHandle,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from fastprompter.ui.edit_guard import edit_block

# -----------------------------------------------------------------------
# Pure layout model (Qt-free, unit-tested)
# -----------------------------------------------------------------------

WORKSPACE_LAYOUT_KEY = "workspace_layout_v1"
WORKSPACE_ENABLED_KEY = "workspace_enabled"
WORKSPACE_SCHEMA_VERSION = 1

# FPB6 Phase F: distinct drag kinds. A pane-header drag NEVER retargets the
# underlying Silo's storage; a Silo reference opens a view; pane-local text
# is an explicit selection transfer. External files match none of these.
MIME_SILO_REF = "application/x-fastprompter-silo-ref"
MIME_PANE_HEADER = "application/x-fastprompter-pane-header"
MIME_PANE_TEXT = "application/x-fastprompter-pane-text"

#: FPB6 named presets. These are PURE layouts — stable Silo references,
#: split ratios and view modes, never a copy of any Silo's text.
BUILTIN_PRESETS = {
    "Single": {
        "schema_version": WORKSPACE_SCHEMA_VERSION, "mode": "single",
        "active_pane": 1, "vertical_duo_default": False,
        "assignments": {}, "ratios": {}},
    "Duo Horizontal": {
        "schema_version": WORKSPACE_SCHEMA_VERSION, "mode": "duo_h",
        "active_pane": 1, "vertical_duo_default": False,
        "assignments": {}, "ratios": {}},
    "Duo Vertical": {
        "schema_version": WORKSPACE_SCHEMA_VERSION, "mode": "duo_v",
        "active_pane": 1, "vertical_duo_default": True,
        "assignments": {}, "ratios": {}},
    "Quadro": {
        "schema_version": WORKSPACE_SCHEMA_VERSION, "mode": "quadro",
        "active_pane": 1, "vertical_duo_default": False,
        "assignments": {}, "ratios": {}},
    "Compare 2": {
        "schema_version": WORKSPACE_SCHEMA_VERSION, "mode": "duo_h",
        "active_pane": 2, "vertical_duo_default": False,
        "assignments": {}, "ratios": {}},
}
WORKSPACE_PRESETS_KEY = "workspace_presets_v1"

#: Canonical cycle order for the layout hotkey:
#: Single -> Duo Horizontal -> Duo Vertical -> Quadro -> Single.
WORKSPACE_MODES = ("single", "duo_h", "duo_v", "quadro")

#: Muted default pane association colors (Golden Default starting point).
PANE_COLORS = ("#B59A45", "#557D9C", "#638B69", "#85837B")

#: Clamp for persisted split ratios — a zero-width pane must be unreachable.
_RATIO_MIN = 0.05
_RATIO_MAX = 0.95

_MAX_SLOT = 999999


@dataclass(frozen=True)
class PaneAssignment:
    """A pane's document target, resolved through stable Silo identity.

    ``category``/``slot``/``is_archive`` name the position; ``silo_id``
    is the stable identity authority. Every flush re-validates that
    ``state.silo_id_for(category, is_archive, slot) == silo_id``; if the
    Silo moved, was deleted or the category was renamed (which mints
    new ids), the mismatch fails closed — the pane detaches instead of
    writing into whatever document now occupies the old slot.
    """

    pane: int
    category: str
    slot: int
    is_archive: bool = False
    silo_id: str = ""

    def key(self):
        return (self.category, bool(self.is_archive), int(self.slot))


def default_layout() -> dict:
    """Fresh validated workspace layout for a migrated profile.

    Migration contract: existing profiles have no Duo/Quadro state and
    MUST default to Single mode, byte-for-byte compatible with the
    previous editor behavior. No Silo content is ever rewritten during
    migration.
    """
    return {
        "schema_version": WORKSPACE_SCHEMA_VERSION,
        "mode": "single",
        "active_pane": 1,
        "vertical_duo_default": False,
        "assignments": {},
        "ratios": {},
        "pane_modes": {},
    }


def cycle_mode(mode: str) -> str:
    idx = WORKSPACE_MODES.index(mode) if mode in WORKSPACE_MODES else 0
    return WORKSPACE_MODES[(idx + 1) % len(WORKSPACE_MODES)]


def pane_capacity(mode: str) -> int:
    """How many panes the mode makes available (1, 2 or 4)."""
    if mode == "quadro":
        return 4
    if mode in ("duo_h", "duo_v"):
        return 2
    return 1


def normalize_ratio(value) -> float:
    try:
        r = float(value)
    except (TypeError, ValueError):
        return 0.5
    return round(min(_RATIO_MAX, max(_RATIO_MIN, r)), 4)


def ratios_from_sizes(sizes) -> list:
    """Normalized proportions from widget pixel sizes; never pixels."""
    nums = []
    for s in sizes:
        try:
            nums.append(max(0.0, float(s)))
        except (TypeError, ValueError):
            nums.append(0.0)
    total = sum(nums)
    if total <= 0:
        count = max(1, len(nums))
        return [round(1.0 / count, 4)] * count
    return [round(v / total, 4) for v in nums]


def absolute_sizes_from_ratios(ratios, total) -> list:
    """Pixel hints from normalized proportions (hidden/padded widgets OK)."""
    if not isinstance(ratios, (list, tuple)) or not ratios:
        return []
    if total <= 0:
        total = 1
    out = []
    for r in ratios:
        try:
            out.append(int(round(float(r) * total)))
        except (TypeError, ValueError):
            out.append(0)
    return out


def _normalize_assignment(pane_no: int, raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    if not (isinstance(pane_no, int) and 2 <= pane_no <= 4):
        return None  # pane 1 is the legacy editor; never persisted
    category = raw.get("category")
    silo_id = raw.get("silo_id")
    slot = raw.get("slot")
    is_archive = raw.get("is_archive", False)
    if not isinstance(category, str) or not category:
        return None
    if not isinstance(silo_id, str) or not silo_id or silo_id.startswith("pending::"):
        return None
    if not isinstance(slot, int) or not (0 <= slot <= _MAX_SLOT):
        return None
    return {
        "pane": int(pane_no),
        "category": str(category),
        "slot": int(slot),
        "is_archive": bool(is_archive),
        "silo_id": str(silo_id),
    }


def normalize_layout(raw) -> dict:
    """Validate arbitrary persisted data into a safe workspace layout.

    Malformed JSON, stale ids and invalid dimensions fail SAFE: invalid
    fields fall back to defaults, nothing raises, and no pane is ever
    silently re-targeted at a Silo that merely occupies an old slot —
    an assignment survives only when every identity field validates.
    """
    layout = default_layout()
    if not isinstance(raw, dict):
        return layout
    if raw.get("mode") in WORKSPACE_MODES:
        layout["mode"] = raw["mode"]
    active = raw.get("active_pane", 1)
    if isinstance(active, int) and 1 <= active <= 4:
        layout["active_pane"] = active
    layout["vertical_duo_default"] = bool(raw.get("vertical_duo_default", False))
    assignments = {}
    raw_assignments = raw.get("assignments")
    if isinstance(raw_assignments, dict):
        for key, entry in raw_assignments.items():
            try:
                pane_no = int(key)
            except (TypeError, ValueError):
                continue
            norm = _normalize_assignment(pane_no, entry)
            if norm is not None:
                assignments[pane_no] = norm
    layout["assignments"] = assignments
    # T-1470: per-pane presentation is independent of Silo type and of the
    # overall workspace mode. Only panes 2..4 own a visual mode; pane 1 keeps
    # the legacy preview combo. Unknown keys/modes are dropped, never trusted.
    pane_modes = {}
    raw_modes = raw.get("pane_modes")
    if isinstance(raw_modes, dict):
        for key, mode in raw_modes.items():
            try:
                pane_no = int(key)
            except (TypeError, ValueError):
                continue
            if 2 <= pane_no <= 4 and mode in PANE_MODES:
                pane_modes[str(pane_no)] = mode
    layout["pane_modes"] = pane_modes
    ratios = {}
    if isinstance(raw.get("ratios"), dict):
        for mode in WORKSPACE_MODES:
            entry = raw["ratios"].get(mode)
            if not isinstance(entry, dict):
                continue
            ratios[mode] = {
                str(role): [normalize_ratio(v) for v in role_sizes]
                for role, role_sizes in entry.items()
                if isinstance(role_sizes, (list, tuple))
            }
    layout["ratios"] = ratios
    return layout


def layout_to_jsonable(layout: dict) -> dict:
    """Settings payload; assignments only for secondary panes (pane 1
    is the legacy editor and follows the existing silo session)."""
    out = default_layout()
    if isinstance(layout, dict):
        out["mode"] = layout.get("mode") if layout.get("mode") in WORKSPACE_MODES else "single"
        if isinstance(layout.get("active_pane"), int) and 1 <= layout["active_pane"] <= 4:
            out["active_pane"] = int(layout["active_pane"])
        out["vertical_duo_default"] = bool(layout.get("vertical_duo_default", False))
        assignments = layout.get("assignments")
        if isinstance(assignments, dict):
            norm = {}
            for key, entry in assignments.items():
                try:
                    pane_no = int(key)
                except (TypeError, ValueError):
                    continue
                clean = _normalize_assignment(pane_no, entry)
                if clean is not None:
                    norm[str(pane_no)] = clean
            out["assignments"] = norm
        modes = layout.get("pane_modes")
        if isinstance(modes, dict):
            clean = {}
            for key, mode in modes.items():
                try:
                    pane_no = int(key)
                except (TypeError, ValueError):
                    continue
                if 2 <= pane_no <= 4 and mode in PANE_MODES:
                    clean[str(pane_no)] = mode
            out["pane_modes"] = clean
        if isinstance(layout.get("ratios"), dict):
            out["ratios"] = copy.deepcopy(layout["ratios"])
    out["schema_version"] = WORKSPACE_SCHEMA_VERSION
    return out


# -----------------------------------------------------------------------
# Qt workspace
# -----------------------------------------------------------------------

_HANDLE_WIDTH = 4
_DEBOUNCE_MS = 800
_RATIO_PERSIST_MS = 350


class _ResettableHandle(QSplitterHandle):
    """Splitter handle supporting double-click reset to 50/50."""

    def mouseDoubleClickEvent(self, event):
        splitter = self.splitter()
        if isinstance(splitter, _ResettableSplitter):
            if event.button() == Qt.MouseButton.LeftButton:
                splitter.reset_equally()
                return
        super().mouseDoubleClickEvent(event)


class _ResettableSplitter(QSplitter):
    """Workspace splitter: non-collapsing, equal-reset on double-click.

    Only the divider the user double-clicks resets — in Quadro the
    other split axes keep their proportions.
    """

    handleDoubleClicked = pyqtSignal()

    def __init__(self, orientation, parent=None):
        super().__init__(orientation, parent)
        self.setChildrenCollapsible(False)
        self.setHandleWidth(_HANDLE_WIDTH)

    def createHandle(self):
        return _ResettableHandle(self.orientation(), self)

    def reset_equally(self):
        if self.count() < 2:
            return
        self.setSizes([1] * self.count())

    def visible_count(self) -> int:
        n = 0
        for i in range(self.count()):
            w = self.widget(i)
            if w is not None and not w.isHidden():
                n += 1
        return n


class _PaneHeader(QWidget):
    """Minimal pane header: color chip, silo title, close button.

    Deliberately thin: no padding waste, no duplicate toolbars (the
    user values dense, functional layout)."""

    activated = pyqtSignal(int)
    closeRequested = pyqtSignal(int)
    menuRequested = pyqtSignal(int, object)

    def __init__(self, pane_no: int, color_hex: str, parent=None):
        super().__init__(parent)
        self.pane_no = pane_no
        self.setFixedHeight(20)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_menu)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 1, 2, 1)
        lay.setSpacing(4)

        self.chip = QFrame()
        self.chip.setFixedSize(8, 8)
        self.chip.setStyleSheet(
            f"background: {color_hex}; border: 1px solid rgba(0,0,0,60); border-radius: 2px;")
        lay.addWidget(self.chip)

        self.title = QLabel("")
        self.title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        lay.addWidget(self.title, 1)

        self.close_btn = QPushButton("✕")
        self.close_btn.setFixedSize(18, 16)
        self.close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_btn.clicked.connect(lambda: self.closeRequested.emit(self.pane_no))
        lay.addWidget(self.close_btn)
        self._drag_origin = None

    def mousePressEvent(self, event):
        if (event.button() == Qt.MouseButton.LeftButton
                and not self.close_btn.geometry().contains(
                    event.position().toPoint())):
            self._drag_origin = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        origin = getattr(self, "_drag_origin", None)
        if (origin is not None
                and (event.position() - origin).manhattanLength() > 8):
            self._drag_origin = None
            drag_owner = getattr(self, "_pane_owner", None)
            if drag_owner is not None:
                drag_owner._start_header_drag()
                return
        super().mouseMoveEvent(event)

    def set_title(self, text: str, note: str = ""):
        self._last_title = text
        self._last_note = note
        shown = f"{text} · {note}" if note else text
        self.title.setText(shown)

    def set_note(self, note: str):
        self.set_title(getattr(self, "_last_title", ""), note)

    def set_active(self, on: bool):
        self.setAutoFillBackground(bool(on))
        # Keep visual weight subtle: text strength only, no chrome.

    def _show_menu(self, point):
        """Compact pane menu: one action, reset every divider equally."""
        from PyQt6.QtWidgets import QMenu

        from fastprompter.core.translations import tr
        lang = getattr(getattr(self, "_lang_owner", None),
                       "_current_lang", "EN")
        menu = QMenu(self)
        action = menu.addAction(tr("Reset all dividers", lang))
        action.triggered.connect(
            lambda: self.menuRequested.emit(self.pane_no, self))
        menu.exec(self.mapToGlobal(point))


PANE_MODES = ("text", "preview", "kanban", "table")


class _SecondaryPane(QFrame):
    """Independent, mode-capable view for panes 2..4.

    The pane is a VIEW of a document, never its storage owner: the
    document object comes from and belongs to the window's document
    allocator, and writes go through the guarded window flush path.

    QTextEdit (not VaultTextEdit, and not QPlainTextEdit) on purpose:
    the heavy editor's hotkey/undo machinery is bound to the single
    legacy active editor; a second instance would route editing actions
    and idle captures into the wrong document (the exact T-1465
    hazard). QPlainTextEdit is excluded because it installs a different
    document layout, so it CANNOT share the same QTextDocument with the
    legacy QTextEdit-based editor — live same-silo sync would break at
    the layout level. Basic editing, undo, copy/paste and drag/drop are
    native QTextEdit behavior.
    """

    activated = pyqtSignal(int)
    closeRequested = pyqtSignal(int)

    def __init__(self, pane_no: int, color_hex: str, reference_font, parent=None):
        super().__init__(parent)
        self.pane_no = pane_no
        self.color_hex = color_hex
        self.setFrameShape(QFrame.Shape.NoFrame)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self.header = _PaneHeader(pane_no, color_hex)
        self.header._pane_owner = self
        self.setAcceptDrops(True)
        self.header.activated.connect(self.activated)
        self.header.closeRequested.connect(self.closeRequested)
        outer.addWidget(self.header)

        self.editor = QTextEdit()
        self.editor.setUndoRedoEnabled(True)
        self.editor.setAcceptRichText(False)
        self.editor.setWordWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        self.editor.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        if reference_font is not None:
            self.editor.setFont(reference_font)
        self.editor.textChanged.connect(self._on_text_edited)
        # Clicking or tabbing anywhere inside the pane makes it the
        # workspace's active pane: the destination for Silo selection
        # and assignment gestures.
        self.editor.installEventFilter(self)
        self.header.installEventFilter(self)
        outer.addWidget(self.editor, 1)

        # Per-pane debounce. The callback captures the timed context
        # (via pane_no resolution on the window side, re-validated at
        # fire time) so a delayed flush can never retarget.
        self.debounce = QTimer(self)
        self.debounce.setSingleShot(True)
        self.debounce.setInterval(_DEBOUNCE_MS)

        self._active = False
        # FPB6 Phase F: per-pane visual modes. Every mode reads/writes the
        # SAME source document handed out by the window allocator. Visual
        # widgets are created on demand and owned by THIS pane, never moved
        # in from the legacy silo_view (which would steal pane 1's widget).
        self.mode = "text"
        self._composition_active = False
        self._composition_pending_commit = False
        self._composition_timer = None
        self.preview_view = None
        self.kanban_view = None
        self.table_view = None
        self.document = None

    @property
    def visual_view(self):
        return {
            "preview": self.preview_view,
            "kanban": self.kanban_view,
            "table": self.table_view,
        }.get(self.mode)

    def set_mode(self, mode: str):
        """Switch this pane's presentation without changing its document.

        Each visual widget is a child of this pane; switching modes hides
        the text editor for preview/kanban/table and shows only the matching
        widget. The source QTextDocument stays attached to `self.editor`
        throughout, so a mode change never forks or converts content.
        """
        if mode not in PANE_MODES:
            return
        from PyQt6 import sip

        old = self.mode
        if old == mode:
            return
        # A pending visual edit must land in the source BEFORE its widget is
        # retired, otherwise a coalesced timer would write a stale model back
        # after the switch.
        view = self.visual_view
        if view is not None and not sip.isdeleted(view):
            # A parked coalesced edit is uncommitted USER DATA. Commit it to
            # the shared source BEFORE retiring the widget; only then drop
            # the timer, so a pending timer cannot write a stale model into
            # the NEXT document (legacy _reconcile_visual_after_history).
            # Only commit when the widget has an ACTUAL pending edit. A freshly
            # loaded board/grid with no user change must never serialize its
            # default shape into the source (unrequested conversion).
            timer = getattr(view, "_sync_timer", None)
            pending = bool(timer is not None and timer.isActive())
            serialize = getattr(view, "serialize", None)
            if pending and serialize is not None:
                try:
                    text = serialize()
                    if isinstance(text, str):
                        self._on_visual_changed(view, text)
                except Exception:
                    pass
            discard = getattr(view, "discard_pending_sync", None)
            if discard is not None:
                try:
                    discard()
                except Exception:
                    pass
        self.mode = mode
        self.editor.setVisible(mode == "text")
        self._hide_visual_views(except_mode=mode)
        if mode == "text":
            return
        view = self._ensure_visual_view(mode)
        if view is not None:
            view.setVisible(True)
            self._refresh_visual_view(view)

    def _hide_visual_views(self, except_mode):
        from PyQt6 import sip
        for key, view in (("preview", self.preview_view),
                          ("kanban", self.kanban_view),
                          ("table", self.table_view)):
            if key == except_mode or view is None:
                continue
            try:
                if not sip.isdeleted(view):
                    view.setVisible(False)
            except RuntimeError:
                pass

    def _ensure_visual_view(self, mode):
        from PyQt6 import sip
        view = self.visual_view
        if view is not None:
            try:
                if not sip.isdeleted(view):
                    return view
            except RuntimeError:
                pass
        owner = getattr(self, "_main_win", None) or self.window()
        if mode == "preview":
            from fastprompter.ui.rich_preview_view import RichPreviewView
            view = RichPreviewView(self)
            view.setObjectName(f"WorkspacePane{self.pane_no}Preview")
        elif mode == "kanban":
            from fastprompter.ui.kanban_widget import KanbanBoardWidget
            view = KanbanBoardWidget(owner or self)
            view.setObjectName(f"WorkspacePane{self.pane_no}Kanban")
            view.changed.connect(
                lambda text, w=view: self._on_visual_changed(w, text))
        else:
            from fastprompter.ui.table_widget import TableGridWidget
            view = TableGridWidget(owner or self)
            view.setObjectName(f"WorkspacePane{self.pane_no}Table")
            view.changed.connect(
                lambda text, w=view: self._on_visual_changed(w, text))
        self.layout().addWidget(view, 1)
        setattr(self, f"{mode}_view", view)
        return view

    def _refresh_visual_view(self, view):
        text = self.text() or ""
        load = getattr(view, "load_markdown", None)
        if load is not None:
            try:
                load(text)
                return
            except Exception:
                pass
        html = getattr(view, "setHtml", None)
        main = getattr(self, "_main_win", None)
        render = getattr(main, "simple_markdown_to_html", None) if main else None
        if render is not None and html is not None:
            try:
                html(render(text))
            except Exception:
                pass

    def _on_visual_changed(self, view, new_text):
        """Write a visual edit back into THIS pane's source document.

        Kanban/Table serialize the whole silo; replace the document text in
        one edit block (mirroring the legacy `_on_visual_widget_changed`
        contract). The guarded per-pane debounce then persists it.
        """
        from PyQt6 import sip
        if sip.isdeleted(view) or self.editor.isReadOnly():
            return
        doc = self.editor.document()
        if doc is None or sip.isdeleted(doc):
            return
        try:
            if doc.toPlainText() == new_text:
                return
        except RuntimeError:
            return
        cursor = self.editor.textCursor()
        with edit_block(cursor):
            cursor.select(cursor.SelectionType.Document)
            cursor.insertText(new_text)
        self._on_text_edited()

    def eventFilter(self, obj, event):
        if obj is self.editor and event.type() == event.Type.KeyPress:
            # T-1470: Ctrl+T (strike) lived ONLY in VaultTextEdit.keyPressEvent,
            # so a secondary pane's plain QTextEdit had no strike path. Dispatch
            # the SAME canonical window operation here, exactly once. The
            # legacy editor keeps its own handler and never reaches this filter.
            from fastprompter.ui.editor import (
                is_strike_shortcut as _is_strike_shortcut,
            )
            if _is_strike_shortcut(event):
                mw = getattr(self, "_main_win", None)
                if mw is not None:
                    mw.play_sound("strike")
                    mw.apply_format("strike")
                event.accept()
                return True
            if (event.modifiers() == Qt.KeyboardModifier.ControlModifier
                    and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)):
                # T-1470: smart checkbox lists are part of the editor parity
                # contract. The shared helper edits THIS pane's document only.
                from fastprompter.ui.editor import toggle_checkboxes
                toggle_checkboxes(self.editor)
                self._on_text_edited()
                event.accept()
                return True
        if obj is self.editor and event.type() == QEvent.Type.InputMethod:
            # T-1485/T-1487: Qt6 delivers preedit, commit and cancel as
            # InputMethod events. A preedit must NOT end composition; a
            # commit or an empty-commit cancel must reconcile it.
            commit = str(getattr(event, "commitString", lambda: "")() or "")
            preedit = str(getattr(event, "preeditString", lambda: "")() or "")
            self._composition_active = True
            if commit or not preedit:
                self._composition_pending_commit = True
                timer = self._composition_timer
                if timer is None:
                    timer = self._composition_timer = QTimer(self)
                    timer.setSingleShot(True)
                    timer.timeout.connect(self._finish_composition)
                timer.start(0)
            # else: intermediate preedit change — stay deferred, no timer.
        elif obj is self.editor and event.type() == QEvent.Type.FocusOut:
            if self._composition_pending_commit:
                self._finish_composition()
            self._composition_active = False
        if event.type() in (event.Type.MouseButtonPress, event.Type.FocusIn):
            self.activated.emit(self.pane_no)
        return super().eventFilter(obj, event)

    # -- wiring ---------------------------------------------------------

    def _finish_composition(self):
        """Resume shared-view sync when an IME commit has actually settled."""
        from PyQt6 import sip
        if sip.isdeleted(self):
            return
        if not self._composition_pending_commit:
            return
        self._composition_pending_commit = False
        self._composition_active = False
        main = getattr(self, "_main_win", None)
        hook = getattr(main, "_workspace_ime_composition_ended", None)
        if callable(hook):
            hook(self.pane_no, self.editor)

    def _on_text_edited(self):
        if self.editor.isReadOnly():
            return
        self.debounce.start()
        # Independent view-local documents stay synchronized through the
        # window's revision-checked controller. The debounce above remains the
        # persistence path; this hook is the live presentation path.
        main = getattr(self, "_main_win", None)
        hook = getattr(main, "_workspace_view_text_changed", None)
        if callable(hook):
            hook(self.pane_no, self.editor)

    def set_document(self, doc, title: str, note: str = ""):
        """Attach a document. A None doc detaches the pane onto a small
        read-only placeholder document (QTextEdit cannot hold None)."""
        if doc is None and getattr(self, "_placeholder_doc", None) is None:
            from PyQt6.QtGui import QTextDocument
            self._placeholder_doc = QTextDocument(self)
        attach = doc if doc is not None else self._placeholder_doc
        # A view parked from the OLD document must commit its pending edit
        # to THAT document first, then stop its timer so it cannot fire into
        # the newly attached one.
        timer = getattr(self, "_composition_timer", None)
        if timer is not None:
            timer.stop()
        if self._composition_pending_commit:
            self._finish_composition()
        self._composition_active = False
        self._composition_pending_commit = False
        view = self.visual_view
        if view is not None:
            from PyQt6 import sip
            try:
                if not sip.isdeleted(view):
                    timer = getattr(view, "_sync_timer", None)
                    if timer is not None and timer.isActive():
                        serialize = getattr(view, "serialize", None)
                        if serialize is not None:
                            text = serialize()
                            if isinstance(text, str):
                                self._on_visual_changed(view, text)
                    discard = getattr(view, "discard_pending_sync", None)
                    if discard is not None:
                        discard()
            except Exception:
                pass
        self.editor.blockSignals(True)
        try:
            self.editor.setDocument(attach)
        finally:
            self.editor.blockSignals(False)
        self.editor.setReadOnly(doc is None)
        self.document = attach
        # T-1472: a cached document can carry the font from an earlier session
        # or profile. The document default font is part of the canonical font
        # state; re-assert it on attachment without touching view layout.
        getter = getattr(getattr(self, "_main_win", None), "configured_font", None)
        if callable(getter):
            try:
                attach.setDefaultFont(getter())
            except (RuntimeError, AttributeError):
                pass
        self.header.set_title(title, note)
        # Re-render any active visual view against the newly attached source.
        if self.mode != "text":
            view = self.visual_view
            if view is not None:
                self._refresh_visual_view(view)

    def set_active(self, on: bool):
        self._active = bool(on)
        self.header.set_active(on)
        self._apply_border()

    def _apply_border(self):
        if self._active:
            self.setStyleSheet(
                f"#{self.objectName()} {{ border: 2px solid {self.color_hex}; }}")
        else:
            self.setStyleSheet(
                f"#{self.objectName()} {{"
                " border: 1px solid rgba(255,255,255,0.10); }")

    def set_detached_note(self, note: str):
        self.header.set_note(note)

    def text(self) -> str | None:
        try:
            return self.editor.toPlainText()
        except RuntimeError:
            return None

    # -- drag/drop (FPB6 Phase F) -----------------------------------------

    def _start_header_drag(self):
        """Drag this PANE (never its Silo's storage) to another pane."""
        mime = QMimeData()
        mime.setData(MIME_PANE_HEADER, str(self.pane_no).encode("ascii"))
        drag = QDrag(self)
        drag.setMimeData(mime)
        try:
            drag.exec(Qt.DropAction.MoveAction)
        except Exception:
            pass

    def dragEnterEvent(self, event):
        mime = event.mimeData()
        if (mime.hasFormat(MIME_SILO_REF)
                or mime.hasFormat(MIME_PANE_HEADER)
                or mime.hasFormat(MIME_PANE_TEXT)):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        mime = event.mimeData()
        if (mime.hasFormat(MIME_SILO_REF)
                or mime.hasFormat(MIME_PANE_HEADER)
                or mime.hasFormat(MIME_PANE_TEXT)):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        handler = getattr(self._main_win, "_workspace_handle_drop", None) \
            if getattr(self, "_main_win", None) else None
        if handler is not None and handler(self.pane_no, event.mimeData()):
            event.acceptProposedAction()
            return
        super().dropEvent(event)


class SiloWorkspace(QObject):
    """Owns the Duo/Quadro splitter tree around the legacy editor.

    One controller, one legacy editor (pane 1), lightweight secondary
    views — no second application, database or timer tree. The outer
    application splitter is untouched: the tree lives inside the center
    panel only.
    """

    activePaneChanged = pyqtSignal(int)
    modeChanged = pyqtSignal(str)
    paneCloseRequested = pyqtSignal(int)
    layoutDirty = pyqtSignal()

    def __init__(self, main_win, parent=None):
        super().__init__(parent)
        self.main_win = main_win
        self.enabled = False
        self.mode = "single"
        self.active_pane = 1
        self.panes = {}
        self._closed = set()
        self._ratios = {}
        self._splitters = {}
        self.maximized_pane = None
        self._pre_maximize_ratios = None

        self.host = QWidget()
        self.host_layout = QVBoxLayout(self.host)
        self.host_layout.setContentsMargins(0, 0, 0, 0)
        self.host_layout.setSpacing(0)

        self.pane1_host = QFrame()
        self.pane1_host.setObjectName("WorkspacePane1Host")
        self.pane1_host.setFrameShape(QFrame.Shape.NoFrame)
        self.pane1_lay = QVBoxLayout(self.pane1_host)
        self.pane1_lay.setContentsMargins(0, 0, 0, 0)
        self.pane1_lay.setSpacing(0)

        self._persist_timer = QTimer(self)
        self._persist_timer.setSingleShot(True)
        self._persist_timer.setInterval(_RATIO_PERSIST_MS)
        self._persist_timer.timeout.connect(self._emit_layout_dirty)

    # -- mount ----------------------------------------------------------

    def mount(self, into_layout, stretch=1):
        """Host the workspace plus the legacy editor inside the center
        panel layout (below the search frame)."""
        into_layout.addWidget(self.host, stretch)
        # Clicking pane 1 (the legacy editor) must make IT the active
        # pane again — otherwise a secondary pane would keep receiving
        # sidebar Silo clicks while the user edits the main editor.
        self.pane1_host.installEventFilter(self)
        self._rebuild_tree()

    def eventFilter(self, obj, event):
        if self.enabled and event.type() in (QEvent.Type.MouseButtonPress,
                                             QEvent.Type.FocusIn):
            if obj is self.pane1_host or self._inside_pane1(obj):
                self.set_active_pane(1)
        return super().eventFilter(obj, event)

    def _inside_pane1(self, widget):
        """True for any widget INSIDE pane 1 (the legacy editor stack)."""
        w = widget
        for _ in range(12):
            if w is None:
                return False
            if w is self.pane1_host:
                return True
            w = getattr(w, "parentWidget", lambda: None)()
        return False

    def adopt_pane1(self, legacy_widget: QWidget):
        """Re-parent the legacy silo_view stack into pane 1's host."""
        legacy_widget.setParent(self.pane1_host)
        self.pane1_lay.addWidget(legacy_widget)

    # -- mode ------------------------------------------------------------

    def set_enabled(self, enabled: bool):
        self.enabled = bool(enabled)
        if not self.enabled:
            self._teardown_secondary()
        self._rebuild_tree()

    def set_mode(self, mode: str, persist_ratios: bool = True):
        if mode not in WORKSPACE_MODES:
            mode = "single"
        old = self.mode
        if not self.enabled:
            mode = "single"
        self.mode = mode
        self._rebuild_tree()
        if old != mode:
            self.modeChanged.emit(mode)
            self.layoutDirty.emit()

    def cycle_mode(self):
        self.set_mode(cycle_mode(self.mode))

    def pane_capacity(self) -> int:
        return pane_capacity(self.mode) if self.enabled else 1

    def pane_available(self, pane_no: int) -> bool:
        return self.enabled and 1 <= pane_no <= self.pane_capacity()

    # -- panes -----------------------------------------------------------

    def pane(self, pane_no: int):
        if pane_no == 1:
            return self.pane1_host
        return self.panes.get(pane_no)

    def _ensure_pane(self, pane_no: int) -> _SecondaryPane:
        if pane_no in self.panes:
            return self.panes[pane_no]
        pane = _SecondaryPane(
            pane_no, PANE_COLORS[pane_no - 1],
            self._reference_font(), self.host)
        pane._main_win = self.main_win
        pane.setObjectName(f"WorkspacePane{pane_no}")
        pane.header._lang_owner = self.main_win
        pane.header.menuRequested.connect(
            lambda *a: self.reset_all_dividers())
        from fastprompter.core.translations import tr
        pane.header.close_btn.setToolTip(tr(
            "Close pane", getattr(self.main_win, "_current_lang", "EN")))
        pane.activated.connect(self.set_active_pane)
        # Closing goes through the WINDOW first so the pane's pending
        # edits are flushed before the view disappears (closing a view
        # must never discard text).
        pane.closeRequested.connect(self.paneCloseRequested)
        pane.debounce.timeout.connect(
            lambda pno=pane_no: self._flush_cb_for(pno))
        self.panes[pane_no] = pane
        return pane

    def _reference_font(self):
        getter = getattr(self.main_win, "configured_font", None)
        if callable(getter):
            try:
                return getter()
            except (RuntimeError, TypeError):
                pass
        ta = getattr(self.main_win, "text_area", None)
        try:
            return ta.font() if ta is not None else None
        except RuntimeError:
            return None

    def sync_fonts(self, font):
        """Re-apply the canonical font to every live pane / attached doc.

        T-1472: this is a font-ONLY push. It never rebuilds panes, swaps
        documents or changes the persisted preference.
        """
        from PyQt6 import sip
        for pane_no, pane in list(self.panes.items()):
            if pane is None or sip.isdeleted(pane):
                continue
            editor = getattr(pane, "editor", None)
            if editor is None or sip.isdeleted(editor):
                continue
            try:
                editor.setFont(font)
                doc = editor.document()
                if doc is not None and not sip.isdeleted(doc):
                    doc.setDefaultFont(font)
                # T-1472: pin the size inline so a later global QSS re-polish
                # cannot replace 17pt with the theme's 11px (~8pt) rule.
                family = font.family() or "Verdana"
                size = int(font.pointSize() if font.pointSize() > 0 else 11)
                editor.setStyleSheet(f"font-family: {family}; font-size: {size}pt;")
            except (RuntimeError, AttributeError):
                continue
            view = getattr(pane, "visual_view", None)
            if view is not None and not sip.isdeleted(view) and hasattr(view, "setFont"):
                try:
                    view.setFont(font)
                except (RuntimeError, AttributeError):
                    pass

    def close_pane(self, pane_no: int):
        """Close a pane VIEW only — never deletes a Silo or destroys the
        shared document. The last available editor is never closed."""
        if pane_no == 1 or pane_no not in self.panes:
            return
        pane = self.panes[pane_no]
        pane.debounce.stop()
        self._closed.add(int(pane_no))
        pane.setVisible(False)
        if self.active_pane == pane_no:
            self.set_active_pane(1)
        self._rebuild_tree()
        self.layoutDirty.emit()

    def show_pane(self, pane_no: int):
        if not self.enabled or pane_no == 1 or pane_no > 4:
            return
        self._closed.discard(int(pane_no))
        self._ensure_pane(pane_no).setVisible(True)
        self._rebuild_tree()
        self.layoutDirty.emit()

    def set_active_pane(self, pane_no: int):
        if not self.pane_available(pane_no):
            pane_no = 1
        if self.active_pane == pane_no:
            return
        self.active_pane = pane_no
        for no, pane in self.panes.items():
            pane.set_active(no == pane_no)
        pane1_active = pane_no == 1
        self._style_pane1_host(pane1_active)
        self.activePaneChanged.emit(pane_no)
        self.layoutDirty.emit()

    def _style_pane1_host(self, active: bool):
        if not self.enabled or self.mode == "single":
            self.pane1_host.setStyleSheet("")
            return
        color = PANE_COLORS[0]
        width = 2 if active else 1
        self.pane1_host.setStyleSheet(
            "#WorkspacePane1Host {"
            f" border: {width}px solid {color}; "
            "}")

    # -- splitter tree ----------------------------------------------------

    def _new_splitter(self, orientation, role: str) -> _ResettableSplitter:
        sp = _ResettableSplitter(orientation)
        sp.splitterMoved.connect(lambda *a, r=role: self._on_splitter_moved(r))
        sp.handleDoubleClicked.connect(lambda r=role: self._on_splitter_moved(r))
        self._splitters[role] = sp
        return sp

    def _on_splitter_moved(self, role: str):
        if self.mode not in WORKSPACE_MODES:
            return
        ratios = self._ratios.setdefault(self.mode, {})
        sp = self._splitters.get(role)
        if sp is None:
            return
        ratios[role] = ratios_from_sizes(sp.sizes())
        self._persist_timer.start()

    def _emit_layout_dirty(self):
        self.layoutDirty.emit()

    def _rebuild_tree(self):
        # Detach every pane from a doomed splitter FIRST: QSplitter's
        # destructor destroys its child widgets, so queueing a splitter
        # for deleteLater while a pane is still inside it deletes the
        # pane and leaves a dangling wrapper in self.panes (operator-
        # reported crash: 'wrapped C/C++ object of type _SecondaryPane
        # has been deleted' on the next mode cycle).
        from PyQt6 import sip
        self.pane1_host.setParent(self.host)
        for no in list(self.panes):
            pane = self.panes.get(no)
            try:
                if pane is None or sip.isdeleted(pane):
                    self.panes.pop(no, None)
                    continue
                pane.setParent(self.host)
            except RuntimeError:
                self.panes.pop(no, None)
        for sp in list(self._splitters.values()):
            sp.setParent(None)
            sp.deleteLater()
        self._splitters = {}

        while self.host_layout.count():
            item = self.host_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(self.host)

        if not self.enabled or self.mode == "single":
            for pane in self.panes.values():
                pane.setVisible(False)
            pane1 = self.pane1_host
            pane1.setParent(self.host)
            self._style_pane1_host(False)
            self.host_layout.addWidget(self.pane1_host)
            self.modeChanged_emit_guarded()
            return

        def place(widget):
            widget.setParent(self.host)
            return widget

        capacity = self.pane_capacity()
        for no in range(2, 5):
            pane = self.panes.get(no)
            if pane is not None and no <= capacity:
                # re-parent first: setParent hides a widget, so the
                # visibility decision has to come after place()
                place(pane)
                # a pane closed by its header button stays closed (an empty
                # placeholder floating in Duo/Quadro is a hidden-pane defect)
                if no not in self._closed:
                    pane.setVisible(True)
            elif pane is not None:
                pane.setVisible(False)

        if capacity == 2:
            orientation = (Qt.Orientation.Vertical if self.mode == "duo_v"
                           else Qt.Orientation.Horizontal)
            sp = self._new_splitter(orientation, "root")
            sp.addWidget(place(self.pane1_host))
            sp.addWidget(place(self._ensure_pane(2)))
            self.host_layout.addWidget(sp)
        elif capacity == 4:
            outer = self._new_splitter(Qt.Orientation.Horizontal, "root")
            left = self._new_splitter(Qt.Orientation.Vertical, "top")
            right = self._new_splitter(Qt.Orientation.Vertical, "bottom")
            left.addWidget(place(self.pane1_host))
            left.addWidget(place(self._ensure_pane(3)))
            right.addWidget(place(self._ensure_pane(2)))
            right.addWidget(place(self._ensure_pane(4)))
            outer.addWidget(left)
            outer.addWidget(right)
            self.host_layout.addWidget(outer)
        else:
            place(self.pane1_host)
            self.host_layout.addWidget(self.pane1_host)

        self._style_pane1_host(self.active_pane == 1)
        for no, pane in self.panes.items():
            pane.set_active(no == self.active_pane)
        self._apply_ratios()
        self.modeChanged_emit_guarded()

    _mode_changed_state = None

    def modeChanged_emit_guarded(self):
        state = (self.mode, self.enabled)
        if self._mode_changed_state != state:
            self._mode_changed_state = state
            self.modeChanged.emit(self.mode)

    def _apply_ratios(self):
        ratios = self._ratios.get(self.mode) or {}
        for role, sp in self._splitters.items():
            entry = ratios.get(role)
            if not entry:
                continue
            self._set_splitter_sizes(sp, entry)

    def _set_splitter_sizes(self, sp, ratios):
        if sp.count() < 2:
            return
        total = sum(sp.sizes()) or max(1, sp.width() or 1)
        sp.setSizes(absolute_sizes_from_ratios(ratios, total) or [1] * sp.count())

    def reset_all_dividers(self):
        for sp in self._splitters.values():
            sp.reset_equally()

    # -- arrangement (FPB6 Phase F) ---------------------------------------

    def maximize_pane(self, pane_no: int) -> bool:
        """Give one pane nearly all space, remembering the current ratios."""
        if not self.pane_available(pane_no) or self.maximized_pane is not None:
            return False
        self._pre_maximize_ratios = copy.deepcopy(self._ratios)
        self.maximized_pane = int(pane_no)
        widget = self.pane1_host if pane_no == 1 else self.panes.get(pane_no)
        # T-1470: in Quadro the target is nested under BOTH the outer and an
        # inner splitter. Walk its ancestry and, at EVERY splitter on the way,
        # enlarge the direct child that leads to the target — not a hardcoded
        # index 0, which maximized the wrong quadrant/branch.
        chain = []
        node = widget
        while node is not None:
            parent = node.parentWidget()
            if isinstance(parent, QSplitter):
                idx = parent.indexOf(node)
                if idx < 0:
                    break
                chain.append((parent, idx))
                node = parent
            else:
                break
        # 0.94 / 0.06 in each axis; hidden panes are ignored by Qt.
        for role, sp in self._splitters.items():
            focus_idx = next((idx for parent, idx in chain if parent is sp), None)
            if focus_idx is None:
                continue
            # Qt clamps small hint values to each child's minimum size, which
            # turned 94/6 into ~56/44 on a narrow pane. Large proportional
            # hints survive the clamp and give the intended 94/6 ratio.
            sizes = [9400 if idx == focus_idx else 600
                     for idx in range(sp.count())]
            sp.setSizes(sizes)
        self.layoutDirty.emit()
        return True

    def restore_panes(self) -> bool:
        """Undo maximize: restore the exact ratios from before it."""
        if self.maximized_pane is None:
            return False
        self.maximized_pane = None
        if self._pre_maximize_ratios is not None:
            self._ratios = self._pre_maximize_ratios
            self._pre_maximize_ratios = None
            self._apply_ratios()
        self.layoutDirty.emit()
        return True

    def swap_pane_positions(self, a: int, b: int) -> bool:
        """Swap the geometry positions of two panes (window half moves the
        assignments/docs). No silo text is touched by this controller."""
        if a == b or not self.pane_available(a) or not self.pane_available(b):
            return False
        wa = self.pane1_host if a == 1 else self.panes.get(a)
        wb = self.pane1_host if b == 1 else self.panes.get(b)
        if wa is None or wb is None:
            return False
        parents = []
        for w in (wa, wb):
            parent = w.parentWidget()
            index = parent.indexOf(w) if parent is not None else -1
            parents.append((parent, index))
        # Reparenting via splitter insert swaps positions; layout rebuild is
        # not needed because the window half swaps the assignment records.
        for w in (wa, wb):
            w.setParent(None)
        for (parent, index), w in zip(parents, (wb, wa)):
            if parent is not None and hasattr(parent, "insertWidget"):
                parent.insertWidget(max(0, index), w)
            else:
                w.setParent(parent)
        self.layoutDirty.emit()
        return True

    # -- teardown ---------------------------------------------------------

    def _teardown_secondary(self):
        # a pane whose C++ object an external deletion already took down
        # must not raise here (dangling-wrapper class, operator P0)
        from PyQt6 import sip
        for pane in self.panes.values():
            if sip.isdeleted(pane):
                continue
            pane.debounce.stop()
            pane.setVisible(False)
        self.mode = "single"
        self.active_pane = 1

    def shutdown(self):
        """Stop every pane timer; flush coordination happens window-side."""
        from PyQt6 import sip
        self._persist_timer.stop()
        for pane in self.panes.values():
            if sip.isdeleted(pane):
                continue
            if pane._composition_pending_commit:
                pane._finish_composition()
            pane.debounce.stop()

    def flush_pane_now(self, pane_no: int):
        """Force an immediate guarded flush of one pane (close/save)."""
        from PyQt6 import sip
        pane = self.panes.get(pane_no)
        if pane is None or sip.isdeleted(pane):
            return
        pane.debounce.stop()
        self._flush_cb_for(pane_no)

    def _flush_cb_for(self, pane_no: int):
        """The debounce target: the window-side guarded flush. The pane
        number is captured in the connection, and the window re-resolves
        (and re-validates) the pane's owner identity at fire time."""
        cb = getattr(self.main_win, "_workspace_flush_pane", None)
        if cb is not None:
            cb(pane_no)

    # -- persistence ------------------------------------------------------

    def restore(self, layout: dict):
        """Apply a validated layout (see normalize_layout) at startup."""
        norm = normalize_layout(layout)
        self._ratios = norm.get("ratios") or {}
        self.active_pane = norm.get("active_pane", 1) or 1
        if self.enabled:
            self.set_mode(norm.get("mode", "single"))
        # Apply per-pane modes AFTER the layout mode/assignments resolve, so a
        # restored visual mode never gets overwritten by a rebuild.
        for key, mode in (norm.get("pane_modes") or {}).items():
            try:
                pane_no = int(key)
            except (TypeError, ValueError):
                continue
            pane = self.pane(pane_no)
            if pane is not None and getattr(pane, "mode", None) != mode:
                pane.set_mode(mode)
        if norm.get("active_pane"):
            self.set_active_pane(norm["active_pane"])

    def payload(self) -> dict:
        pane_modes = {}
        for pane_no, pane in self.panes.items():
            mode = getattr(pane, "mode", None)
            if mode in PANE_MODES:
                pane_modes[str(pane_no)] = mode
        out = layout_to_jsonable({
            "mode": self.mode,
            "active_pane": self.active_pane,
            "assignments": self._assignments_payload(),
            "ratios": self._ratios,
            "pane_modes": pane_modes,
        })
        return out

    def _assignments_payload(self) -> dict:
        get = getattr(self.main_win, "_workspace_assignment_payload", None)
        if get is not None:
            return get()
        return {}

    def set_ratios_from_settings(self, ratios: dict):
        if isinstance(ratios, dict):
            self._ratios = ratios


class WorkspacePaneKeyFilter(QObject):
    """Shift+1..4 assigns the Silo row under the pointer to that pane.

    The gesture is valid ONLY while the pointer hovers a Silo list
    button; everywhere else the keystroke keeps its normal meaning, so
    typing a shifted digit in an editor (or any widget) is never
    stolen. The assignment never edits the hovered Silo's content.
    """

    _PANE_KEYS = {
        Qt.Key.Key_1: 1, Qt.Key.Key_2: 2, Qt.Key.Key_3: 3, Qt.Key.Key_4: 4,
    }

    def __init__(self, main_win, parent=None):
        super().__init__(parent)
        self.main_win = main_win

    def eventFilter(self, obj, event):
        if event.type() != QEvent.Type.KeyPress:
            return False
        if event.isAutoRepeat():
            return False
        mods = event.modifiers()
        has_shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        shift_only = (has_shift
                      and not (mods & Qt.KeyboardModifier.ControlModifier)
                      and not (mods & Qt.KeyboardModifier.AltModifier)
                      and not (mods & Qt.KeyboardModifier.MetaModifier))
        if not shift_only:
            return False
        pane_no = self._PANE_KEYS.get(event.key())
        if pane_no is None:
            return False
        button = self._hovered_silo_button()
        if button is None:
            return False
        handler = getattr(self.main_win, "_workspace_assign_hovered", None)
        if handler is None:
            return False
        return bool(handler(pane_no, button))

    @staticmethod
    def _hovered_silo_button():
        """The silo list button under the pointer, or None. Child widgets
        (pin buttons, stickers) resolve up to the button that carries
        the slot identity (global_idx)."""
        widget = QApplication.widgetAt(QCursor.pos())
        for _ in range(3):
            if widget is None:
                return None
            if hasattr(widget, "global_idx"):
                return widget
            widget = widget.parentWidget()
        return None
