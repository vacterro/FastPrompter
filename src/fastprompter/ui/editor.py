import os
import random
import re
import subprocess
import sys

from PyQt6 import sip
from PyQt6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, QUrl
from PyQt6.QtGui import (
    QColor,
    QCursor,
    QDesktopServices,
    QFont,
    QPainter,
    QPen,
    QPixmap,
    QTextBlockUserData,
    QTextCursor,
    QTextFormat,
)
from PyQt6.QtWidgets import QApplication, QTextEdit, QWidget

from fastprompter.core.link_tokens import (
    is_fence_closer,
    is_fence_line,
    tokenize_block,
)
from fastprompter.core.logging import logger
from fastprompter.core.text_stats import word_count
from fastprompter.core.translations import tr
from fastprompter.ui.edit_guard import edit_block
from fastprompter.ui.interaction_undo import (
    CursorSelectionState,
    SelectionInteractionRecord,
    get_document_interaction_history,
    is_meaningful_selection_transition,
)
from fastprompter.ui.markdown_highlighter import QUEUED_BIT, SENT_BIT
from fastprompter.ui.qt_lifetime import weak_qt_callback
from fastprompter.utils.paths import exists_within

# Matches every stamp shape Ctrl+E ever wrote: "17.07 - 04:19",
# "17 Jul - 04:19", optional seconds, optional day-part word prefix.
# The refresh glyph lives on this regex — a stamp format added in
# main.py MUST be reflected here or the glyph silently disappears.
TS_STAMP_LINE_RE = re.compile(
    r"(?:Morning |Day |Evening |Night )?"
    r"(?:\d{2}\.\d{2}|\d{1,2} [A-Za-z]{3}) - \d{2}:\d{2}(?::\d{2})?(?: [AP]M)?"
)
MD_IMAGE_RE = re.compile(r'!\[.*?\]\((.*?)\)')
MD_LINK_RE = re.compile(r'(?<!!)\[([^\]]+)\]\(([^)]+)\)')

# T-1349: how long a far-placed inline Copy stays painted after the pointer
# leaves the target's NARROW ownership zone. The spatial gap between a
# non-adjacent Copy and its target is deliberately dead (T-1338), so time --
# not space -- carries the pointer across it. One bounded interval: long
# enough to cross the gap, short enough that a stray mouse move cannot leave
# a control hanging.
INLINE_HOVER_GRACE_MS = 200

# T-1403: an image pill OWNS its Copy control. The lane is a fixed square
# inside the pill's right edge, reserved in the pill's text geometry at ALL
# times so the filename cannot shift when hover starts. Ordinary links keep
# the external occupancy search (``_inline_copy_rect``) untouched.
IMAGE_COPY_INSET = 3   # px between the Copy square and the pill's right edge
IMAGE_COPY_GAP = 2     # px of clear space between the filename and the lane

# T-1409: the Pack control's glyph. U+25A4 sits in the same Geometric Shapes
# block as the fold arrow's U+25B8 / U+25BE this painter already renders, so it
# inherits the font coverage those two prove instead of betting on an emoji
# codepoint that would paint in colour. One constant, one swap.
SILO_BUNDLE_GLYPH = "\u25a4"

# PERF-004: how long a structural edit may leave the word count unreconciled
# before the deferred recount runs. Long enough that a burst of pasted lines
# or a held Backspace collapses into ONE traversal, short enough that the
# top-bar count is back before the eye moves to it.
WORD_COUNT_SETTLE_MS = 120


def _sip_deleted(obj) -> bool:
    """sip.isdeleted for a possibly-non-Qt object.

    ``sip.isdeleted`` raises TypeError on anything that is not a sip wrapper.
    The deferred word-count settle fires from a QTimer, so it can run after a
    test (or a partially constructed editor) left a plain Python double in
    ``main_win``; asking sip about that must not raise inside the event loop.
    A non-wrapper is, by definition, not a deleted C++ object.
    """
    try:
        return bool(sip.isdeleted(obj))
    except TypeError:
        return False


def _mid_top(rect, size):
    """Top edge that vertically centres a ``size`` box inside ``rect``."""
    return rect.top() + (rect.height() - size) // 2


# File types the editor can meaningfully load as plain text
TEXT_EXTENSIONS = {
    ".txt", ".md", ".py", ".js", ".ts", ".jsx", ".tsx", ".html", ".css",
    ".json", ".xml", ".yaml", ".yml", ".csv", ".ini", ".cfg", ".conf",
    ".log", ".bat", ".sh", ".ps1", ".sql", ".rb", ".php", ".java",
    ".c", ".cpp", ".h", ".hpp", ".cs", ".go", ".rs", ".swift",
    ".kt", ".scala", ".pl", ".lua", ".r", ".m", ".mm", ".tex",
    ".rst", ".toml", ".lock", ".env", ".gitignore", ".editorconfig",
    ".properties", ".gradle", ".sln", ".csproj", ".vcxproj",
}


def _read_text_file(path):
    """Read a file as UTF-8 text for pasting into the editor."""
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


TEXT_FILE_PASTE_STYLES = ("content", "path")


def text_file_paste_style(main_win):
    """How a pasted text-file path lands: ``content`` or ``path``.

    The setting is a plain preference, not document state; a missing or
    malformed value falls back to the new path behaviour the operator asked
    for, never to an exception in the middle of a paste. The canonical
    resolver is shared with the settings loader/combo and the bake tool.
    """
    from fastprompter.core.state import normalize_text_file_paste_style
    try:
        value = main_win.data.get("text_file_paste_style", "path")
    except Exception:
        return "path"
    return normalize_text_file_paste_style(value)


def describe_clipboard_mime(mime):
    """Bounded metadata about one clipboard payload — never its CONTENT.

    T-1269C append. NEW seeds a silo through
    ``SnippetOpsMixin._clipboard_text_for_new_silo`` (``clipboard.text()``),
    while Ctrl+V goes through ``insertFromMimeData``, which selects its branch
    from the FORMATS present. A clipboard carrying text PLUS an image or URL
    payload can therefore seed a new silo and still paste nothing, so the
    moment of failure needs this shape recorded: which representations exist,
    how long the text is, and how many URLs are local — lengths, flags and
    counts only, never the text itself.
    """
    info = {
        "has_text": False,
        "text_length": 0,
        "text_stripped_length": 0,
        "has_urls": False,
        "url_count": 0,
        "local_url_count": 0,
        "any_url_is_local": False,
        "has_image": False,
        "formats": [],
    }
    if mime is None:
        return info
    try:
        info["has_text"] = bool(mime.hasText())
        if info["has_text"]:
            text = mime.text() or ""
            info["text_length"] = len(text)
            info["text_stripped_length"] = len(text.strip())
    except Exception:
        pass
    try:
        info["has_urls"] = bool(mime.hasUrls())
        if info["has_urls"]:
            urls = mime.urls() or []
            info["url_count"] = len(urls)
            info["local_url_count"] = sum(1 for u in urls if u.isLocalFile())
            info["any_url_is_local"] = bool(info["local_url_count"])
    except Exception:
        pass
    try:
        info["has_image"] = bool(mime.hasImage())
    except Exception:
        pass
    try:
        # Bounded: some providers expose dozens of platform formats.
        info["formats"] = [str(f) for f in (mime.formats() or [])][:12]
    except Exception:
        pass
    return info


def _describe_mime_cheap(mime):
    """Diagnostics-off mime summary: flags only, never payload raises.

    _finish_paste needs exactly two facts -- has_text (fallback may run)
    and text_stripped_length (the no-change warning, diagnostics-only).
    hasText() is O(1); the text itself is read at most once, only when the
    plain-text fallback actually fires. text_stripped_length stays None
    here: with diagnostics off nothing reads it.
    """
    info = {
        "has_text": False,
        "text_length": 0,
        "text_stripped_length": None,
        "has_urls": False,
        "url_count": 0,
        "local_url_count": 0,
        "any_url_is_local": False,
        "has_image": False,
        "formats": [],
    }
    if mime is None:
        return info
    try:
        info["has_text"] = bool(mime.hasText())
    except Exception:
        pass
    return info

def _mime_urls(mime):
    """Return a safe URL snapshot for malformed/custom MIME providers."""
    try:
        return list(mime.urls() or [])
    except Exception:
        return []


def _mime_text(mime):
    """Return MIME text without allowing a broken provider to abort paste."""
    try:
        return mime.text() or ""
    except Exception:
        return ""


def _paste_record(branch, mime_info, before, after, fallback):
    """One paste attempt, as the evidence the acceptance asks for.

    Carries the branch that ran, whether the KEY path reached the editor and
    called ``self.paste()``, whether ``insertFromMimeData`` ran at all, and
    the document revision on both sides of the attempt — so "sound played and
    nothing appeared" is decided by the document, not by the cue.
    """
    record = dict(after)
    record.update({
        "branch": branch,
        "document_changed": (before.get("document_revision")
                             != after.get("document_revision")),
        "document_revision_before": before.get("document_revision"),
        "document_revision_after": after.get("document_revision"),
        "text_fallback_used": bool(fallback),
        "mime": mime_info,
    })
    for key in (
        "document_id", "silo_document_id", "cursor_position",
        "has_selection", "editor_visible", "editor_enabled",
        "editor_read_only", "focus_widget", "focus_widget_id",
        "preview_mode", "silo_view_page",
        "document_owned_by_active_silo",
    ):
        record[f"{key}_before"] = before.get(key)
    return record


def classify_paste_failure(record):
    """Name which of the three observed failure classes a record belongs to.

    T-1269 append A1 asks the diagnostics to DISTINGUISH the classes, not to
    guess at them:

    * ``key_routing``             the Ctrl+V key never reached this editor's
                                  paste route -- no ``paste()`` call to blame,
                                  so the failure is outside the app (another
                                  window, a shortcut owner, an external tool);
    * ``clipboard_ownership_race`` the key arrived, but the OS clipboard
                                  GENERATION moved while the paste ran, so the
                                  payload consumed may be an older item the
                                  operator never copied last;
    * ``fastprompter_paste_route`` the key arrived, the route ran, and the
                                  document still did not change;
    * ``None``                    no failure evidence: the document changed, or
                                  a branch deliberately consumed the payload.

    Every answer comes from the record itself, so the working attempt and the
    failing one stay comparable field for field.
    """
    if not record.get("key_path_reached"):
        return "key_routing"
    if record.get("clipboard_changed_during_paste"):
        return "clipboard_ownership_race"
    if record.get("document_changed") or record.get("branch_settled"):
        return None
    if not record.get("paste_called"):
        return "key_routing"
    return "fastprompter_paste_route"


def _draw_horizontal_rule(painter, hr_color, y_pos, width):
    """Draw a horizontal rule line at the given y position."""
    margin = 4
    painter.setPen(QColor(hr_color))
    painter.drawLine(margin, y_pos, width - margin, y_pos)
    painter.setPen(QColor(0, 0, 0, 30))
    painter.drawLine(margin, y_pos + 2, width - margin, y_pos + 2)


def _task_checkbox_rect(marker_rect):
    marker = marker_rect.toRect() if isinstance(marker_rect, QRectF) else QRect(marker_rect)
    size = max(9, min(14, round(marker.height() * 0.72)))
    size = min(size, marker.width(), marker.height())
    return QRect(
        marker.x() + (marker.width() - size) // 2,
        marker.y() + (marker.height() - size) // 2,
        size,
        size,
    )


def _paint_task_checkbox(painter, rect, checked):
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    painter.fillRect(rect, QColor("#4a9a4a" if checked else "#222222"))
    painter.setPen(QPen(QColor("#202020"), 1))
    painter.drawLine(rect.topLeft(), rect.topRight())
    painter.drawLine(rect.topLeft(), rect.bottomLeft())
    painter.setPen(QPen(QColor("#75c475" if checked else "#666666"), 1))
    painter.drawLine(rect.bottomLeft(), rect.bottomRight())
    painter.drawLine(rect.topRight(), rect.bottomRight())
    if checked:
        inset = max(2, rect.width() // 5)
        check_left = rect.left() + inset + 1
        mid_x = rect.left() + max(4, rect.width() * 2 // 5 + 1)
        mid_y = rect.top() + rect.height() * 2 // 3
        check_pen = QPen(QColor("#ffffff"), 2 if rect.width() >= 12 else 1)
        check_pen.setCapStyle(Qt.PenCapStyle.SquareCap)
        check_pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
        painter.setPen(check_pen)
        painter.drawLine(check_left, rect.center().y(), mid_x, mid_y)
        painter.drawLine(mid_x, mid_y, rect.right() - inset, rect.top() + inset)
    painter.restore()


# How much of the gutter belongs to the mark widget. Left of this a click
# cycles the line mark; right of it the margin behaves like Word's, where
# the cursor mirrors and a click takes the whole line. Widenended 16 -> 24
# so the mark column is an easy target rather than a pixel hunt (the painted
# square is allowed to be smaller than the hit zone).
MARK_ZONE_PX = 24

# The curated mark palette. IDs are persistent (they ride in userState and in
# saved view metadata), so old saved marks keep loading; the SHAPES were
# retired -- every mark now paints as the same object, a plain filled square
# box, and only the colour carries the distinction. Colours are fixed
# high-contrast hexes hand-checked against both light and dark gutter
# backgrounds (Win95 crisp fill, no alpha, no antialiasing), not generated
# from the theme.
MARK_PALETTE = {
    1: ("#3DA43D", "green"),    # strong leaf green, clear on light and dark
    2: ("#D9483B", "red"),      # solid brick red
    3: ("#E0A400", "yellow"),   # amber/yellow, dark enough to read on white
    4: ("#3D6FD9", "blue"),     # medium blue
    5: ("#A26FD9", "purple"),   # violet
}

# Marks with the mixed shapes/dots of the old presentation map onto the
# same-ID colour square: 1 was already a green box, 2 (red dot) and 3
# (yellow rhombus) keep their colour, 4 (blue square) keeps its colour, and
# 5 is the new slot. No saved id changes meaning.
_RANDOM_MARK_IDS = tuple(MARK_PALETTE)

_MARGIN_CURSOR = None


def reset_margin_cursor():
    """Drop the cached shape, so a changed cursor set is picked up."""
    global _MARGIN_CURSOR
    _MARGIN_CURSOR = None


def margin_cursor():
    """Word's mirrored margin arrow.

    The whole point of the shape is that it is the ordinary arrow flipped -
    that is the signal people already read as "click here takes the entire
    line" - so it is the user's OWN arrow, mirrored, whenever the cursor set
    can supply one. Drawing a polygon instead put a heavier, differently
    shaped arrow next to theirs, which read as a foreign cursor rather than
    a reversed one.

    The hand-drawn shape is only the fallback for when there is no set to
    borrow from: Qt has no stock cursor pointing up and to the right.
    """
    global _MARGIN_CURSOR
    if _MARGIN_CURSOR is not None:
        return _MARGIN_CURSOR

    try:
        from fastprompter.ui.cursor_theme import mirrored_arrow
        borrowed = mirrored_arrow()
    except Exception:
        from fastprompter.core.logging import logger
        logger.debug("could not mirror the set's arrow", exc_info=True)
        borrowed = None
    if borrowed is not None:
        _MARGIN_CURSOR = borrowed
        return _MARGIN_CURSOR

    w = h = 20
    pix = QPixmap(w, h)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    try:
        # no antialiasing: UI.md wants crisp Win95 edges everywhere
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        body = [
            QPoint(18, 2), QPoint(18, 14), QPoint(14, 11), QPoint(11, 17),
            QPoint(7, 15), QPoint(10, 9), QPoint(5, 8),
        ]
        painter.setPen(QPen(QColor("#000000"), 1))
        painter.setBrush(QColor("#ffffff"))
        painter.drawPolygon(body)
    finally:
        painter.end()
    # hot spot at the tip, so the click lands on the line being pointed at
    _MARGIN_CURSOR = QCursor(pix, 18, 2)
    return _MARGIN_CURSOR


class LineNumberArea(QWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor
        self.setMouseTracking(True)
        self.hover_y = -1

    def sizeHint(self):
        return QSize(self.editor.line_number_area_width(), 0)

    def _in_margin(self, x):
        """Marks own the left strip only while marks are actually on."""
        if self.editor.main_win.data.get("line_marks", "False") != "True":
            return True
        return x >= MARK_ZONE_PX

    def mouseReleaseEvent(self, event):
        self.editor._gutter_anchor_block = None
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        self.editor.line_number_area_paint_event(event)

    def mousePressEvent(self, event):
        if (self._in_margin(event.pos().x())
                and event.button() == Qt.MouseButton.LeftButton):
            self.editor.margin_select_line(event.pos().y(), extend=False)
            return
        self.editor.line_number_area_mouse_press_event(event)

    def mouseMoveEvent(self, event):
        self.hover_y = event.pos().y()
        self.setCursor(margin_cursor() if self._in_margin(event.pos().x())
                       else Qt.CursorShape.ArrowCursor)
        # dragging down the margin sweeps whole lines, as in Word
        if event.buttons() & Qt.MouseButton.LeftButton:
            if self.editor._gutter_anchor_block is not None:
                self.editor.margin_select_line(event.pos().y(), extend=True)

        # T-1415: Tooltip on pack coverage marker hover
        if self.editor.is_pack_coverage_visible() and event.pos().x() >= self.width() - 8:
            block = self.editor._block_at_y(self.hover_y)
            tip = ""
            if block is not None and self.editor._coverage_map:
                line_no = block.blockNumber() + 1
                state, item = self.editor._coverage_map.get_line_state(line_no)
                if state is not None and item is not None:
                    tip = self.editor._format_coverage_tooltip(state, item)
            if tip:
                from PyQt6.QtWidgets import QToolTip
                QToolTip.showText(event.globalPosition().toPoint(), tip, self)
            else:
                from PyQt6.QtWidgets import QToolTip
                QToolTip.hideText()
        else:
            from PyQt6.QtWidgets import QToolTip
            QToolTip.hideText()

        self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        from PyQt6.QtWidgets import QToolTip
        QToolTip.hideText()
        self.hover_y = -1
        self.update()
        super().leaveEvent(event)

    def helpEvent(self, event):
        if self.editor.is_pack_coverage_visible() and event.pos().x() >= self.width() - 8:
            block = self.editor._block_at_y(event.pos().y())
            tip = ""
            if block is not None and self.editor._coverage_map:
                line_no = block.blockNumber() + 1
                state, item = self.editor._coverage_map.get_line_state(line_no)
                if state is not None and item is not None:
                    tip = self.editor._format_coverage_tooltip(state, item)
            if tip:
                from PyQt6.QtWidgets import QToolTip
                QToolTip.showText(event.globalPos(), tip, self)
                event.accept()
                return None
        return super().helpEvent(event)


class _BlockData(QTextBlockUserData):
    """Everything carried BY a block rather than by its line number.

    Storing this against line NUMBERS would smear it across the wrong lines
    the moment anything is inserted or deleted above. Qt moves a block's
    userData with the block, so a mark stays on the text the user actually
    touched.

    A block has exactly ONE userData slot, so everything that wants to ride
    along has to share this object. Edit heat was here first; the watcher
    queue anchor joined it. Replacing the object wholesale - which is what
    `setUserData(_LineHeat(ts))` used to do - would silently drop whichever
    field the caller did not know about.
    """

    __slots__ = ("ts", "queue_id", "fold_count")

    def __init__(self, ts=None, queue_id=""):
        super().__init__()
        self.ts = ts
        self.queue_id = queue_id
        self.fold_count = 0


# Kept so existing callers and tests can still say _LineHeat(ts).
_LineHeat = _BlockData


# Windows set-1 scan codes for the letter and digit rows. A scan code is the
# PHYSICAL key: it does not change with the keyboard layout, while
# QKeyEvent.key() does. Without this, Ctrl+B on a Russian layout reports
# Key_I and fired italic instead of bold - the wrong command, with nothing
# logged. Only these two rows are mapped because only they carry shortcuts;
# anything else falls back to whatever Qt reported.
_SCAN_TO_KEY = {}
if sys.platform == "win32":
    _SCAN_TO_KEY = {
        0x1E: Qt.Key.Key_A, 0x30: Qt.Key.Key_B, 0x2E: Qt.Key.Key_C,
        0x20: Qt.Key.Key_D, 0x12: Qt.Key.Key_E, 0x21: Qt.Key.Key_F,
        0x22: Qt.Key.Key_G, 0x23: Qt.Key.Key_H, 0x17: Qt.Key.Key_I,
        0x24: Qt.Key.Key_J, 0x25: Qt.Key.Key_K, 0x26: Qt.Key.Key_L,
        0x32: Qt.Key.Key_M, 0x31: Qt.Key.Key_N, 0x18: Qt.Key.Key_O,
        0x19: Qt.Key.Key_P, 0x10: Qt.Key.Key_Q, 0x13: Qt.Key.Key_R,
        0x1F: Qt.Key.Key_S, 0x14: Qt.Key.Key_T, 0x16: Qt.Key.Key_U,
        0x2F: Qt.Key.Key_V, 0x11: Qt.Key.Key_W, 0x2D: Qt.Key.Key_X,
        0x15: Qt.Key.Key_Y, 0x2C: Qt.Key.Key_Z,
        0x02: Qt.Key.Key_1, 0x03: Qt.Key.Key_2, 0x04: Qt.Key.Key_3,
        0x05: Qt.Key.Key_4, 0x06: Qt.Key.Key_5, 0x07: Qt.Key.Key_6,
        0x08: Qt.Key.Key_7, 0x09: Qt.Key.Key_8, 0x0A: Qt.Key.Key_9,
        0x0B: Qt.Key.Key_0,
    }


def toggle_checkboxes(editor):
    """Toggle markdown checkboxes in the current block/selection.

    T-1470: shared by the legacy VaultTextEdit (Ctrl+Return) and secondary
    panes. It operates on ANY QTextEdit's own document/cursor, so a pane
    never edits the legacy editor's document. The strike helpers are pure
    string transforms borrowed from VaultTextEdit (imported lazily to avoid
    a module-load cycle).
    """
    from fastprompter.ui.edit_guard import edit_block
    from fastprompter.ui.editor import VaultTextEdit as _VTE

    doc = editor.document()
    cursor = editor.textCursor()
    if cursor.hasSelection():
        start_block = doc.findBlock(cursor.selectionStart())
        end_block = doc.findBlock(cursor.selectionEnd())
    else:
        start_block = end_block = cursor.block()
    with edit_block(cursor, editor):
        block = start_block
        while True:
            text = block.text()
            stripped = text.lstrip()
            if not stripped:
                if block == end_block:
                    break
                block = block.next()
                continue
            indent = text[:len(text) - len(stripped)]
            if stripped.startswith("[x] ") or stripped.startswith("[X] "):
                new_text = f"{indent}{_VTE.strip_strike(stripped[4:])}"
            elif stripped.startswith("[ ] "):
                new_text = f"{indent}[x] {_VTE.wrap_strike(stripped[4:])}"
            else:
                new_text = f"{indent}[ ] {stripped}"
            if new_text != text:
                bcursor = QTextCursor(block)
                bcursor.movePosition(QTextCursor.MoveOperation.StartOfBlock)
                bcursor.movePosition(
                    QTextCursor.MoveOperation.EndOfBlock,
                    QTextCursor.MoveMode.KeepAnchor)
                bcursor.insertText(new_text)
            if block == end_block:
                break
            block = block.next()


def is_strike_shortcut(event):
    """Ctrl+T on the physical T key, whatever the active keyboard layout.

    T-1470: one canonical decision for both the legacy editor and the
    secondary-pane filter. A Russian layout reports a Cyrillic character in
    ``event.key()``; the Windows scan code names the physical T key and keeps
    the chord working there (and keeps Ctrl+T from firing on another key).
    """
    if event.modifiers() != Qt.KeyboardModifier.ControlModifier:
        return False
    if event.isAutoRepeat():
        return False
    physical = _SCAN_TO_KEY.get(event.nativeScanCode())
    if physical is not None:
        return physical == Qt.Key.Key_T
    return Qt.Key(event.key()) == Qt.Key.Key_T


def block_data(block, create=False):
    """The block's payload, optionally creating it.

    Always go through this rather than setUserData(): it preserves the
    fields the caller is not interested in.
    """
    data = block.userData()
    if isinstance(data, _BlockData):
        return data
    if not create:
        return None
    data = _BlockData()
    block.setUserData(data)
    return data


def stamp_heat(block, ts):
    """Set the edit timestamp without disturbing the queue anchor."""
    data = block_data(block, create=True)
    if data is not None:
        data.ts = ts
    return data


# T-1269C append: chords the EDITOR owns because Qt's own editing machinery
# binds them (Select All / Copy / Paste / Cut). A profile may map one of these
# to a FastPrompter command; `keyPressEvent` runs the configurable hotkeys
# BEFORE the editing four, so a user mapping silently stole the key and the
# symptom was "Ctrl+V does nothing" with no sound and nothing logged. The
# editing keys win deterministically and the conflict is reported once.
_RESERVED_EDITING_SEQUENCES = ("Ctrl+A", "Ctrl+C", "Ctrl+V", "Ctrl+X")


class VaultTextEdit(QTextEdit):
    def __init__(self, main_win):
        super().__init__()
        self.main_win = main_win
        self.setTabChangesFocus(False)
        self.document().setUndoRedoEnabled(True)
        self._right_drag_start = None
        self._dragged = False
        # T-1269C: explicit state for one synchronous Ctrl+V attempt. These
        # flags keep route evidence separate from sound playback and from
        # insertFromMimeData calls caused by drag/drop.
        self._paste_key_path = False
        self._paste_paste_called = False
        self._paste_insert_reached = False
        self._paste_diagnostics_active = False

        self.line_number_area = LineNumberArea(self)
        self.document().documentLayout().documentSizeChanged.connect(self.update_line_number_area_width)
        self.verticalScrollBar().valueChanged.connect(self.line_number_area.update)
        self._last_scroll_value = 0
        self.verticalScrollBar().valueChanged.connect(self._watch_scroll_reset)
        # the text moves under a stationary mouse, so the hovered line has to
        # be re-derived on scroll as well as on mouse move
        self.verticalScrollBar().valueChanged.connect(
            lambda _v: self.rehover_from_pointer())
        # T-1337: stale inline-Copy geometry must be recomputed on scroll, or
        # the control floats over whatever line scrolled under the pointer.
        self.verticalScrollBar().valueChanged.connect(
            lambda _v: self._rehover_inline_from_pointer())
        self.document().contentsChange.connect(self._stamp_edited_blocks)
        self.textChanged.connect(self.refresh_extra_selections)
        self.textChanged.connect(self.line_number_area.update)
        self.cursorPositionChanged.connect(self.line_number_area.update)
        self.cursorPositionChanged.connect(self._sync_conceal_reveal)
        self._last_hover_pos = QPoint(-10000, -10000)
        self._hover_block = None
        self._gutter_anchor_block = None
        self._doc_has_checkbox = False
        self._doc_has_code = False
        self._code_sel_dirty = True  # code-panel selections need a (re)build
        self._code_selections_cache = []  # last code-panel build, reused until dirty
        self._opener_cache = None  # set of opener block numbers, invalidated on text change
        self._pending_link = None  # (QUrl, QPoint) recorded on press in Live Preview
        self._link_copy_pressed = None
        # T-1337: ONE reusable hover-only inline Copy affordance. Derived
        # from the pointer, never persisted, never grows with document size.
        # kind is None | "link" | "image"; the rects are in viewport coords.
        self._hover_inline_kind = None
        self._hover_inline_block = -1
        self._hover_inline_target = None      # URL (link) or local path (image)
        self._hover_inline_target_rect = None  # link glyph / image pill rect
        self._hover_inline_copy_rect = None    # the Copy control's own rect
        self._hover_inline_mode = None         # preview mode it was armed in
        # T-1349: ONE bounded temporal grace so a far-placed Copy stays
        # reachable across the dead spatial gap. A single cancellable QTimer
        # per editor -- never one per token, never a fire-and-forget
        # singleShot that cannot be stopped.
        self._inline_hover_grace_timer = QTimer(self)
        self._inline_hover_grace_timer.setSingleShot(True)
        self._inline_hover_grace_timer.setInterval(INLINE_HOVER_GRACE_MS)
        self._inline_hover_grace_timer.timeout.connect(
            self._on_inline_hover_grace_expired)
        # T-1349: a view switch re-renders the markup, so any armed inline
        # control (and its pending grace) is stale the moment it happens. The
        # combo signal is optional: owner test doubles need not carry one.
        _combo = getattr(getattr(self, "main_win", None), "preview_combo", None)
        _switched = getattr(_combo, "currentIndexChanged", None)
        if hasattr(_switched, "connect"):
            _switched.connect(self._on_preview_mode_changed)

        # T-1494: the shared link token index. Tokens are computed per block
        # and cached until the document changes, so a mouse move never
        # re-scans the document. The cache is keyed by the document object
        # and by the block text; a replacement document or an edit drops
        # every entry at once.
        self._link_token_cache = {}      # block number -> (text, tokens)
        self._link_code_state = {}       # block number -> inside a code fence
        self._link_token_cache_doc = None
        # T-1494: the Source-view press that may turn into a link opening.
        self._source_link_press = None   # (token, QPoint)
        self.textChanged.connect(self._invalidate_link_tokens)

        # T-1415: Pack Coverage Overlay Experiment
        self._coverage_map = None
        self._session_pack_coverage_hidden = False
        self._coverage_fade_start_time = 0.0
        self._coverage_fade_timer = QTimer(self)
        self._coverage_fade_timer.setInterval(100)
        self._coverage_fade_timer.timeout.connect(self._on_coverage_fade_tick)
        self._coverage_reconcile_timer = QTimer(self)
        self._coverage_reconcile_timer.setSingleShot(True)
        self._coverage_reconcile_timer.setInterval(250)
        self._coverage_reconcile_timer.timeout.connect(self.refresh_pack_coverage)
        self.textChanged.connect(self._on_text_changed_coverage)
        from fastprompter.core import silo_coverage as _sc
        self._coverage_reconciler = _sc.CoverageReconciler(
            self._run_coverage_reconcile, self._apply_coverage_result)

        # Persistent Ctrl+click word selections: list of QTextCursor objects.
        # Toggle with Ctrl+click; clear all with Ctrl+triple-click on any
        # word. Cursors track their own document and stay valid across edits
        # and silo switches (each silo keeps its own pins).
        self._pinned_cursors = []
        # consecutive Ctrl+left clicks within the double-click interval (for
        # triple-click detection — Qt never delivers a "triple click" event).
        self._ctrl_click_ts = None
        self._ctrl_click_pos = None
        self._ctrl_click_count = 0
        # T-815: instead of invalidating the whole opener cache on EVERY
        # keystroke (which forces a full rescan on the next fence query),
        # reconcile edits incrementally and only drop the cache when a fence
        # line is actually touched.
        self.document().contentsChange.connect(self._reconcile_edits)
        QTimer.singleShot(0, weak_qt_callback(
            self, type(self)._refresh_checkbox_flag))

        # Debounced state capture: scroll-only browsing (no typing) also
        # persists the view position, cursor, and marks. Fires 2 s after
        # the last scroll or resize event.
        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.setInterval(2000)
        self._idle_timer.timeout.connect(self._on_idle_timeout)
        self.verticalScrollBar().valueChanged.connect(self._kick_idle_timer)

        # T-1426: Ephemeral selection interaction tracking for user-intent undo/redo
        self._mouse_gesture_pre_state = None
        self._mouse_gesture_doc_rev = -1
        self._mouse_gesture_undo_steps = -1
        self._in_mouse_gesture = False
        self._last_key_was_shift_nav = False
        self._suppress_interaction_recording = False

        # PERF-004: a structural edit (insert/remove of a block separator, a
        # merge, a multi-line paste, a multi-line selection delete) used to
        # force a full O(block count) recount inside the textChanged handler,
        # i.e. on the GUI thread between keystrokes. The recount is deferred
        # to one bounded settle instead, and until it runs the aggregate is
        # None so ``document_word_count`` reports the truth by counting rather
        # than displaying a stale number as authoritative.
        self._word_count_settle_timer = QTimer(self)
        self._word_count_settle_timer.setSingleShot(True)
        self._word_count_settle_timer.setInterval(WORD_COUNT_SETTLE_MS)
        self._word_count_settle_timer.timeout.connect(self._settle_word_count)

    def _capture_cursor_state(self) -> CursorSelectionState:
        cur = self.textCursor()
        scroll = self.verticalScrollBar().value()
        return CursorSelectionState(
            anchor=cur.anchor(),
            position=cur.position(),
            scroll=scroll,
        )

    def _apply_cursor_state(self, state: CursorSelectionState) -> bool:
        doc = self.document()
        if doc is None or sip.isdeleted(doc):
            return False
        max_pos = max(0, doc.characterCount() - 1)
        if (state.anchor > max_pos or state.position > max_pos
                or state.anchor < 0 or state.position < 0):
            return False

        self._suppress_interaction_recording = True
        try:
            cur = self.textCursor()
            cur.setPosition(state.anchor, QTextCursor.MoveMode.MoveAnchor)
            cur.setPosition(state.position, QTextCursor.MoveMode.KeepAnchor)
            self.setTextCursor(cur)
            if state.scroll is not None:
                self.verticalScrollBar().setValue(state.scroll)
            self.ensureCursorVisible()
            self.setFocus()
            return True
        finally:
            self._suppress_interaction_recording = False

    def _record_selection_interaction_if_meaningful(
        self, before: CursorSelectionState, after: CursorSelectionState
    ) -> bool:
        if getattr(self, "_suppress_interaction_recording", False):
            return False
        if not is_meaningful_selection_transition(before, after):
            return False

        doc = self.document()
        if doc is None or sip.isdeleted(doc):
            return False

        history = get_document_interaction_history(doc)
        if history is None:
            return False

        top = history.peek_undo()
        if top is not None and top.before == before and top.after == after:
            return False

        mw = getattr(self, "main_win", None)
        seq = mw._bump_action_seq() if mw and hasattr(mw, "_bump_action_seq") else 0
        text_steps = doc.availableUndoSteps()
        doc_gen = getattr(doc, "_fastprompter_generation", 0)
        text_len = max(0, doc.characterCount() - 1)

        context = mw._interaction_view_context(self, doc) if mw and hasattr(mw, "_interaction_view_context") else None
        if context is None:
            return False
        record = SelectionInteractionRecord(
            before=before,
            after=after,
            doc_id=id(doc),
            doc_generation=doc_gen,
            text_length=text_len,
            text_undo_steps=text_steps,
            action_seq=seq,
            view_id=context.editor_id,
            pane=context.pane,
            silo_id=context.silo_id,
            profile_id=context.profile_id,
            view_generation=context.view_generation,
        )
        history.push(record)

        if mw and hasattr(mw, "_undo_kinds"):
            kinds = mw._undo_kinds()
            if kinds:
                mw._undo_kinds()[:] = [k for k in kinds if k != "interaction"]
        return True

    def selectAll(self):
        pre = self._capture_cursor_state()
        super().selectAll()
        post = self._capture_cursor_state()
        self._record_selection_interaction_if_meaningful(pre, post)

    def _first_visible_block(self):
        doc = self.document()
        if not doc or sip.isdeleted(doc):
            return None
        cursor = self.cursorForPosition(QPoint(0, 0))
        if cursor.isNull():
            return None
        blk = cursor.block()
        return blk if blk.isValid() else None

    def _refresh_checkbox_flag(self, first=None, last=None):
        """Update checkbox/code flags and report fences in the edited range.

        These flags control gutter auto-show for code blocks. Once a
        document has a checkbox or code fence there is nothing new to discover — the
        flags stay True. Deleting the last such line leaves the gutter
        marginally wider than needed until reload, which is invisible in
        practice and saves scanning ~200 blocks on every keystroke for the
        lifetime of the edit session.

        T-815: when ``first``/``last`` block numbers are supplied (from the
        incremental ``_reconcile_edits`` path) only that changed range is
        scanned — an ordinary keystroke no longer walks O(total blocks). A
        full scan still runs on document attach (the no-arg SingleShot(0)).
        """
        # Guard SELF first: this runs from QTimer.singleShot(0, ...) and from
        # the contentsChange reconcile, so the editor can be gone by the time
        # it fires and self.document() would then touch a dead C++ object.
        if sip.isdeleted(self):
            return
        doc = self.document()
        if not doc or sip.isdeleted(doc):
            return

        # A document attach only needs the flags. Edits also need to know
        # whether this particular range contains a fence, even in a code silo.
        editing = first is not None and last is not None
        if not editing and self._doc_has_checkbox and self._doc_has_code:
            return

        if first is None or last is None:
            first = 0
            last = doc.blockCount() - 1
            # Attaching a huge document is navigation, not a license to scan
            # every block synchronously.  Inspect only the first viewport-ish
            # chunk; later edits reconcile their own ranges incrementally.
            try:
                threshold = int(getattr(self.main_win, "_LARGE_DOC_THRESHOLD", 500000))
                block_threshold = int(getattr(
                    self.main_win, "_LARGE_DOC_BLOCK_THRESHOLD", 2000))
            except (AttributeError, TypeError, ValueError):
                threshold = 500000
                block_threshold = 2000
            if (doc.characterCount() >= threshold
                    or doc.blockCount() >= block_threshold):
                last = min(last, 200)
        else:
            last = min(last, doc.blockCount() - 1)

        has_cb = self._doc_has_checkbox  # continue from current state
        has_code = self._doc_has_code
        fence_touched = False

        for i in range(first, last + 1):
            if i >= doc.blockCount():
                break
            txt = doc.findBlockByNumber(i).text()
            if not has_cb and "[" in txt:
                has_cb = True
            if not fence_touched and txt.lstrip().startswith("```"):
                fence_touched = True
                has_code = True
            if has_cb and has_code and (not editing or fence_touched):
                break

        changed = False
        if has_cb != self._doc_has_checkbox:
            self._doc_has_checkbox = has_cb
            changed = True
        if has_code != self._doc_has_code:
            self._doc_has_code = has_code
            changed = True
        if changed:
            self.update_line_number_area_width()
        # Store derived flags on the QTextDocument wrapper itself.  The
        # revision makes this a per-document/per-generation cache, and the
        # document owns its metadata without a global id() table that can leak
        # or collide after a wrapper is destroyed.
        try:
            doc._fastprompter_feature_revision = doc.revision()
            doc._fastprompter_has_checkbox = self._doc_has_checkbox
            doc._fastprompter_has_code = self._doc_has_code
        except (AttributeError, RuntimeError):
            pass
        return fence_touched

    def _reconcile_edits(self, position, removed, added):
        """T-815: incrementally maintain derived block metadata.

        ``contentsChange`` already reports the affected character range
        (``position``/``removed``/``added``), so only the touched blocks need
        re-derivation — not the whole document. A plain edit inside a line
        updates the checkbox/code flags for its block and leaves the opener
        cache and code-panel selections untouched."""
        if sip.isdeleted(self):
            return
        doc = self.document()
        if not doc or sip.isdeleted(doc):
            return
        first = doc.findBlock(position)
        last = doc.findBlock(max(position, position + added))
        fence_touched = self._refresh_checkbox_flag(first.blockNumber(), last.blockNumber())

        # T-1349: an edit can delete or rewrite the token an inline Copy is
        # still holding. Drop the control and its grace the moment its target
        # stops resolving, so a stale rect can never be clicked into a copy
        # of a URL/path that is no longer in the document.
        if (self._hover_inline_kind is not None
                and first.blockNumber() <= self._hover_inline_block <= last.blockNumber()
                and not self._inline_hover_still_valid()):
            self._clear_inline_hover()

        # A fence line (```` ``` ````) is the only edit that can change code
        # membership or opener parity, so only a fence-touching edit must
        # invalidate them. Everything else keeps the cached state valid.
        if fence_touched:
            self._opener_cache = None
            self._code_sel_dirty = True

    def _sync_conceal_reveal(self):
        """Tell the highlighter which block the caret is on, so Obsidian-style
        preview can un-hide the markup on just that line."""
        hl = getattr(self.main_win, "highlighter", None) if hasattr(self, "main_win") else None
        if hl is None or sip.isdeleted(hl) or not getattr(hl, "conceal", False):
            return
        if hl.document() is not self.document():
            return                  # highlighter is attached to another silo
        hl.set_reveal_block(self.textCursor().blockNumber())

    def _gutter_active(self):
        """The line-number gutter follows the user's toggle alone — a reliable
        master on/off. (It used to force itself on whenever the document held
        a code block, which made the # toggle appear dead on code silos.)
        Code auto-numbering is opt-in via the 'code_auto_gutter' setting."""
        if not hasattr(self, 'main_win'):
            return False
        if self.main_win.data.get("show_line_numbers", "False") == "True":
            return True
        if (self.main_win.data.get("code_auto_gutter", "False") == "True"
                and self._doc_has_code):
            return True
        return False

    def set_active_document(self, doc):
        hl = getattr(self.main_win, 'highlighter', None)
        if hl and not sip.isdeleted(hl) and hl.document() != doc:
            hl.setDocument(None)
        cur_doc = self.document()
        if cur_doc and not sip.isdeleted(cur_doc):
            try:
                cur_doc.documentLayout().documentSizeChanged.disconnect(self.update_line_number_area_width)
            except Exception:
                pass
            try:
                cur_doc.contentsChange.disconnect(self._stamp_edited_blocks)
            except Exception:
                pass
            try:
                cur_doc.contentsChange.disconnect(self._on_contents_change)
            except Exception:
                pass
            try:
                cur_doc.contentsChange.disconnect(self._reconcile_edits)
            except Exception:
                pass
        self.setDocument(doc)
        self.document().setUndoRedoEnabled(True)
        self._words_dirty = True
        self._aggregate_word_count = None
        # PERF-004: the previous document's cached aggregate belongs to the
        # document we just left, so it is invalid here. With the top bar in
        # words mode the label now reads "recalculating" instead of a stale
        # number -- so the settle timer has to be armed on the SWAP too, or
        # the count stays blank until the user happens to type. Nothing else
        # in this method recounts, and a doc switch is never on a keystroke
        # path, so one deferred walk here is cheap.
        self._arm_word_count_settle()
        # PERF-005: the metadata cache belongs to the new document
        self._invalidate_view_metadata()
        # Each silo is its own QTextDocument, so the heat hook has to follow
        # the swap — connecting once in __init__ only ever stamped the very
        # first document.
        self.document().contentsChange.connect(self._stamp_edited_blocks)
        # NOT a lambda: this used to be `lambda *_a: self.refresh_extra_selections()`,
        # which nothing could ever disconnect. Documents outlive the swap (one
        # per silo), so every switch BACK to a silo stacked another copy on the
        # same document — after N switches one paste fired N identical handlers,
        # and the connection also outlived the editor itself (a dead C++ object
        # reached from a document signal is an access violation, H-406 class).
        self.document().contentsChange.connect(self._on_contents_change)
        # T-815: the incremental reconcile must follow the swap too, and a
        # swapped-in document needs a fresh code-panel rebuild.
        self.document().contentsChange.connect(self._reconcile_edits)
        self._code_sel_dirty = True
        self.refresh_extra_selections()
        self.document().documentLayout().documentSizeChanged.connect(self.update_line_number_area_width)
        self.update_line_number_area_width()
        # The persisted global setting is the authority.  ``self.font()`` can
        # still hold the font of the document we just left (or a style-polish
        # default), which made returning to a silo sporadically render at 11pt
        # while Settings correctly continued to show the user's chosen size.
        configured_font = getattr(self.main_win, "configured_font", None)
        font = configured_font() if callable(configured_font) else self.font()
        font.setStyleStrategy(QFont.StyleStrategy.NoAntialias | QFont.StyleStrategy.NoSubpixelAntialias)
        self.setFont(font)
        self.document().setDefaultFont(font)
        # T-1008: every silo swap must resynchronise the highlighter state
        # (large-doc degradation + reveal block) for THIS document, or a big
        # document inherits the previous one's skip state and loses headers.
        # This helper is also the only code allowed to attach the highlighter:
        # attaching here first can make Qt rehighlight a huge document before
        # the helper gets a chance to apply the huge-document guard.
        if hl and not sip.isdeleted(hl):
            sync = getattr(self.main_win, "_sync_live_preview_highlighter", None)
            if callable(sync):
                sync()
        self._opener_cache = None
        cached_revision = getattr(
            doc, "_fastprompter_feature_revision", None)
        if cached_revision == doc.revision():
            self._doc_has_checkbox = bool(getattr(
                doc, "_fastprompter_has_checkbox", False))
            self._doc_has_code = bool(getattr(
                doc, "_fastprompter_has_code", False))
            self.update_line_number_area_width()
        else:
            # Sticky-True flags are only valid for the document they were
            # found on.  A changed document gets one bounded scan; an
            # unchanged warm document reuses the metadata above.
            self._doc_has_checkbox = False
            self._doc_has_code = False
            self._refresh_checkbox_flag()

    def line_number_area_width(self):
        if not self._gutter_active():
            return 0
        digits = 1
        m = max(1, self.document().blockCount())
        while m >= 10:
            m /= 10
            digits += 1
        width = 3 + self.fontMetrics().horizontalAdvance('9') * digits + 10
        if self.main_win.data.get("line_marks", "False") == "True":
            # the mark widget owns the left strip; without this the margin
            # left for Word-style whole-line clicks is only a few pixels
            width = max(width, MARK_ZONE_PX + 14)
        return width

    def update_line_number_area_width(self):
        self.setViewportMargins(self.line_number_area_width(), 0, 0, 0)
        cr = self.contentsRect()
        self.line_number_area.setGeometry(QRect(cr.left(), cr.top(), self.line_number_area_width(), cr.height()))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        cr = self.contentsRect()
        self.line_number_area.setGeometry(QRect(cr.left(), cr.top(), self.line_number_area_width(), cr.height()))
        self._kick_idle_timer()

    def _gutter_colors(self):
        """Gutter background and number colour, taken from the theme.

        These used to be hardcoded per theme NAME, and the test was
        `"vintage" in name` - so "Vintage Dark", whose editor background is
        #181818, got the golden-vintage brown #2A1C0A with gold numbers. Any
        theme not named in the chain fell back to a flat grey. Deriving both
        from the active palette means new themes are handled for free.
        """
        from fastprompter.theme.themes import blend_hex

        raw = {}
        try:
            cache = getattr(self.main_win, "_theme_cache", None)
            if cache:
                raw = cache.get("raw_colors") or {}
            custom = self.main_win._get_custom_colors()
            if isinstance(custom, dict):
                raw = {**raw, **custom}
        except Exception:
            logger.debug("gutter colours: theme lookup failed", exc_info=True)

        editor_bg = raw.get("bg_text") or raw.get("bg_main")
        text_main = raw.get("text_main")
        if not editor_bg:
            base = self.palette().base().color()
            editor_bg = base.name()
        if not text_main:
            text_main = self.palette().text().color().name()

        # the gutter sits just off the page: a touch lighter on dark themes,
        # a touch darker on light ones, so it reads as a margin either way
        toward = "#ffffff" if QColor(editor_bg).lightness() < 128 else "#000000"
        bg = QColor(blend_hex(editor_bg, toward, 0.08))
        # numbers are deliberately quieter than body text
        numbers = QColor(blend_hex(text_main, editor_bg, 0.45))
        if not bg.isValid():
            bg = self.palette().base().color()
        if not numbers.isValid():
            numbers = QColor("#808080")
        return bg, numbers

    def is_pack_coverage_visible(self) -> bool:
        """True if pack coverage overlay is enabled and not hidden for session (T-1415 § 4, 33)."""
        if getattr(self, "_session_pack_coverage_hidden", False):
            return False
        main_win = getattr(self, "main_win", None)
        if not main_win or not hasattr(main_win, "data"):
            return False
        return main_win.data.get("show_pack_coverage", "False") == "True"

    def _coverage_document_identity(self) -> tuple[int, int]:
        """The identity of the document being reconciled, plus its revision.

        The token keys on the C++ address: PyQt can hand back a NEW Python
        wrapper for the SAME QTextDocument, so keying on ``id()`` made a
        settled edit drop its own reconciliation result on the floor.
        """
        doc = self.document()
        if doc is None or sip.isdeleted(doc):
            return 0, 0
        return int(sip.unwrapinstance(doc)), int(doc.revision())

    def _coverage_token(self) -> tuple[int, int]:
        return self._coverage_document_identity()

    def _on_text_changed_coverage(self):
        if self.is_pack_coverage_visible():
            self._coverage_reconcile_timer.start()

    def refresh_pack_coverage(self, trigger_fade=False):
        """Reconcile live document text against coverage ledger (T-1415 §§ 5, 27).

        PERF-001: the reconcile runs through the one-in-flight / one-pending
        reconciler, so a document that changes mid-reconcile can never have an
        older result painted over a newer one.
        """
        if not self.is_pack_coverage_visible():
            self._coverage_map = None
            if self._gutter_active():
                self.line_number_area.update()
            self.viewport().update()
            return

        main_win = getattr(self, "main_win", None)
        if not main_win or not hasattr(main_win, "_get_coverage_store"):
            return

        cutoff = 0.0
        if getattr(self, "_coverage_fade_start_time", 0.0) > 0.0:
            cutoff = self._coverage_fade_start_time

        # Everything the reconcile needs is captured HERE, on the GUI thread:
        # the runner reads no widget, so it may move off-thread unchanged.
        self._coverage_reconciler.submit(
            self._coverage_token(),
            (self.toPlainText(), cutoff, trigger_fade, main_win))

    def _run_coverage_reconcile(self, request):
        """Reconcile one frozen capture and deliver it back through the reconciler."""
        token, (text, cutoff, trigger_fade, main_win) = request
        store = main_win._get_coverage_store()
        silo_id = getattr(main_win, "_active_silo_id", lambda: None)()
        ledger = store.get_ledger(str(silo_id)) if silo_id else None

        from fastprompter.core import silo_coverage as sc
        cmap = sc.reconcile_pack_coverage(
            text, ledger, recent_epoch_cutoff=cutoff)
        self._coverage_reconciler.result(token, (cmap, trigger_fade))

    def _on_coverage_result(self, token, coverage_map, trigger_fade=False):
        self._coverage_reconciler.result(token, (coverage_map, trigger_fade))

    def _apply_coverage_result(self, token, value):
        """Paint a delivered result, unless it no longer describes this document."""
        coverage_map, trigger_fade = value
        if token != self._coverage_token():
            return                            # the document moved on
        if not self.is_pack_coverage_visible():
            return                            # hidden for the session
        self._coverage_map = coverage_map

        main_win = getattr(self, "main_win", None)
        if trigger_fade and main_win is not None and \
                main_win.data.get("pack_coverage_fade", "True") == "True":
            self._start_coverage_fade()

        if self._gutter_active():
            self.line_number_area.update()
        self.viewport().update()

    def trigger_pack_coverage_event(self):
        """Called immediately when a bundle coverage event is recorded (T-1415 § 23)."""
        import time
        self._coverage_fade_start_time = time.time()
        self.refresh_pack_coverage(trigger_fade=True)

    def _start_coverage_fade(self):
        if hasattr(self, "_coverage_fade_timer"):
            self._coverage_fade_timer.start()

    def _on_coverage_fade_tick(self):
        import time
        now = time.time()
        elapsed = now - getattr(self, "_coverage_fade_start_time", 0.0)
        if elapsed >= 2.5:
            self._coverage_fade_timer.stop()
            self._coverage_fade_start_time = 0.0
            self.refresh_pack_coverage(trigger_fade=False)
        else:
            if self._gutter_active():
                self.line_number_area.update()
            self.viewport().update()

    def _coverage_theme_colors(self):
        """Derive accent and covered colors from the active theme or palette (T-1415 § 37)."""
        raw = {}
        try:
            cache = getattr(self.main_win, "_theme_cache", None)
            if cache:
                raw = cache.get("raw_colors") or {}
            custom = getattr(self.main_win, "_get_custom_colors", lambda: {})()
            if isinstance(custom, dict):
                raw = {**raw, **custom}
        except Exception:
            pass
        accent = raw.get("accent") or raw.get("btn_text")
        if not accent:
            accent = self.palette().highlight().color().name()
        covered = raw.get("border_light") or raw.get("text_main")
        if not covered:
            covered = self.palette().text().color().name()
        return accent, covered

    def _paint_coverage_marker(self, painter, line_no, top, height, is_hovered=False, cov_x=1, theme=None):
        """Render coverage indicator (fresh notch, full bar, or partial dashed) (T-1415 §§ 3, 12, 23, 26).

        ``theme`` is the (accent, covered) pair already resolved for this paint
        pass: resolving it per row re-read the theme cache for every visible
        line, so the passes hand theirs down and the fallback stays for
        callers that have none.
        """
        if not self._coverage_map:
            return
        cov_state, _item = self._coverage_map.get_line_state(line_no)
        if cov_state is None:
            return

        from fastprompter.core.silo_coverage import CoverageState

        if theme is None:
            accent_color, covered_color = self._coverage_theme_colors()
        else:
            accent_color, covered_color = theme
        cov_w = 2
        h = max(1, height)

        fade_progress = 0.0
        if getattr(self, "_coverage_fade_start_time", 0.0) > 0.0:
            import time
            fade_progress = min(1.0, max(0.0, (time.time() - self._coverage_fade_start_time) / 2.5))

        painter.setPen(Qt.PenStyle.NoPen)

        if cov_state == CoverageState.FRESH:
            notch_h = min(4, max(2, h - 4))
            notch_y = top + (h - notch_h) // 2
            c = QColor(accent_color)
            c.setAlpha(int(255 * (0.95 if is_hovered else 0.80)))
            painter.setBrush(c)
            painter.drawRect(cov_x, notch_y, cov_w, notch_h)

        elif cov_state in (CoverageState.FULL, CoverageState.RECENT_FULL):
            c = QColor(accent_color if cov_state == CoverageState.RECENT_FULL else covered_color)
            if cov_state == CoverageState.RECENT_FULL:
                op = 0.85 - fade_progress * (0.85 - 0.22)
            else:
                op = 0.55 if is_hovered else 0.22
            c.setAlpha(int(255 * op))
            painter.setBrush(c)
            painter.drawRect(cov_x, top + 1, cov_w, max(1, h - 2))

        elif cov_state in (CoverageState.PARTIAL, CoverageState.RECENT_PARTIAL):
            c = QColor(accent_color if cov_state == CoverageState.RECENT_PARTIAL else covered_color)
            if cov_state == CoverageState.RECENT_PARTIAL:
                op = 0.85 - fade_progress * (0.85 - 0.22)
            else:
                op = 0.55 if is_hovered else 0.22
            c.setAlpha(int(255 * op))
            painter.setBrush(c)
            seg_y = top + 1
            max_y = top + max(1, h - 2)
            while seg_y < max_y:
                seg_h = min(2, max_y - seg_y)
                painter.drawRect(cov_x, seg_y, cov_w, seg_h)
                seg_y += 4

    def _format_coverage_tooltip(self, state, item):
        """Format compact factual metadata for marker hover (T-1415 § 31)."""
        if not item or not state:
            return ""
        from fastprompter.core.silo_coverage import CoverageState
        lang = getattr(self.main_win, "_current_lang", "EN")
        if state == CoverageState.FRESH:
            return tr("Not bundled in this form", lang)

        receipt = item.receipt
        if not receipt:
            return tr("Not bundled in this form", lang)

        parts = []
        if receipt.coverage_kind == "full":
            parts.append(tr("Bundled", lang))
        else:
            parts.append(tr("Partially bundled", lang))

        if receipt.last_bundled_epoch > 0:
            import datetime
            dt = datetime.datetime.fromtimestamp(receipt.last_bundled_epoch)
            parts.append(f"{tr('Last: {}', lang).format(dt.strftime('%d %b %H:%M'))}")

        if receipt.bundle_kind:
            via = (
                tr("Fast Selection", lang)
                if receipt.bundle_kind == "selection_bundle"
                else tr("Full Silo", lang)
            )
            parts.append(f"{tr('Via: {}', lang).format(via)}")

        if receipt.times_bundled > 1:
            parts.append(tr("Bundled {} times", lang).format(receipt.times_bundled))

        if not receipt.clipboard_success:
            parts.append(tr("Clipboard copy failed", lang))

        return "\n".join(parts)

    def _toggle_pack_coverage_from_menu(self, checked):
        self._session_pack_coverage_hidden = False
        if hasattr(self.main_win, "toggle_pack_coverage"):
            self.main_win.toggle_pack_coverage(checked)

    def hide_pack_coverage_session(self):
        """Temporary hide for this session without changing saved setting (T-1415 § 33)."""
        self._session_pack_coverage_hidden = True
        self.refresh_pack_coverage()

    def _confirm_clear_coverage_history(self):
        """Confirm and clear coverage history for active silo (T-1415 § 34)."""
        from PyQt6.QtWidgets import QMessageBox
        lang = getattr(self.main_win, '_current_lang', 'EN')
        reply = QMessageBox.question(
            self,
            tr("Clear Coverage History", lang),
            tr("Are you sure you want to clear pack coverage history for the active silo? This will not delete any ZIP archives or modify text.", lang),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            if hasattr(self.main_win, "clear_pack_coverage_for_current_silo"):
                self.main_win.clear_pack_coverage_for_current_silo()

    def gutter_rows(self, limit=200):
        """Which blocks get a number, and how tall their row really is.

        Yields ``(block, top, row_height)``. Split out of the paint loop so
        the anti-overlap rule is testable without rendering: numbers used to
        be drawn at every block's top in a box a full font-height tall
        whatever the block's REAL height was, and a block the highlighter
        collapses to 1pt (a `---` rule, an image ref, concealed markup) is
        only ~2px, so its digits landed on top of the next line's. A block
        whose top falls inside the band the previous number already occupies
        is skipped — a 1pt filler row carries no visible text anyway.
        """
        doc = self.document()
        if not doc or sip.isdeleted(doc):
            return
        first = self._first_visible_block()
        if not first:
            return
        first_number = first.blockNumber()
        last_number = min(doc.blockCount(), first_number + limit)
        fm_height = self.fontMetrics().height()
        last_bottom = -1
        for block_number in range(first_number, last_number):
            block = doc.findBlockByNumber(block_number)
            if not block.isValid():
                break
            if not block.isVisible():       # folded away
                continue
            rect = self.cursorRect(QTextCursor(block))
            top = int(rect.top())
            if top < last_bottom:
                continue
            last_bottom = top + fm_height
            yield block, top, max(2, min(fm_height, int(rect.height()) or fm_height))

    def line_number_area_paint_event(self, event):
        if not self._gutter_active():
            return
        doc = self.document()
        if not doc or sip.isdeleted(doc):
            return
        # Deliberately NO blockCount() bail here: the gutter rows are found by
        # _first_visible_block()/cursorRect over the visible region only, so
        # cost is O(visible), and the old `> 2000 -> return` left large
        # documents with numbers but no marks and no queue stripes.
        painter = QPainter(self.line_number_area)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            painter.setFont(self.font())
            bg, text_color = self._gutter_colors()
            painter.fillRect(event.rect(), bg)
            # PERF-001: the coverage theme is resolved once per pass, not per row
            cov_theme = (
                self._coverage_theme_colors())

            for block, top, row_height in self.gutter_rows():
                block_number = block.blockNumber()
                mark = max(0, block.userState()) & 0xFF
                hover_y = getattr(self.line_number_area, "hover_y", -1)
                is_hovered = hover_y != -1 and top <= hover_y <= top + row_height

                # Fold count badge: when a header is folded, replace the line
                # number with the hidden line count — more useful at a glance.
                fold_bit = max(0, block.userState()) & self.FOLD_BIT
                fc_data = block_data(block) if fold_bit else None
                fold_count = fc_data.fold_count if fc_data else 0
                if fold_count > 0:
                    label = f"{fold_count}L"
                    old_font = painter.font()
                    smaller = QFont(old_font)
                    smaller.setPixelSize(max(7, old_font.pixelSize() - 3))
                    painter.setFont(smaller)
                    painter.setPen(text_color)
                    painter.drawText(
                        2, top, self.line_number_area.width() - 4,
                        self.fontMetrics().height(),
                        Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                        label)
                    painter.setFont(old_font)
                else:
                    painter.setPen(text_color)
                    painter.drawText(0, top, self.line_number_area.width() - 4,
                                     self.fontMetrics().height(), Qt.AlignmentFlag.AlignRight,
                                     str(block_number + 1))

                marks_enabled = self.main_win.data.get("line_marks", "False") == "True"

                if marks_enabled and (mark > 0 or is_hovered):
                    h = row_height
                    cx = 9
                    cy = top + h // 2
                    # A real box: ~12-14px where the row allows, clamped for
                    # small/collapsed rows. Every mark paints as the SAME
                    # object -- a filled square -- and the colour carries the
                    # distinction, never the shape.
                    size = max(6, min(h - 4, 14))

                    if is_hovered and not mark:
                        # empty-slot affordance: crisp 1px outline of the box
                        # that would appear, no fill
                        painter.setPen(QPen(text_color, 1))
                        painter.setBrush(Qt.BrushStyle.NoBrush)
                        painter.drawRect(cx - size//2, cy - size//2, size, size)
                    else:
                        color, _name = MARK_PALETTE.get(mark, MARK_PALETTE[1])
                        painter.setPen(QPen(QColor("#000000"), 1))
                        painter.setBrush(QColor(color))
                        # filled square + crisp dark border, no antialiasing
                        # (Win95 box; drawRect insets by the pen width)
                        painter.drawRect(cx - size//2, cy - size//2, size, size)

                # Queue state, drawn as a stripe down the gutter's right edge
                # rather than a glyph beside the user's mark. Two reasons: it
                # cannot collide with a mark or a digit however wide the
                # gutter gets, and it does not read as a fifth kind of user
                # mark - these are the watcher's, not the user's.
                #
                # Deliberately NOT gated on marks_enabled: that setting is
                # about the user's own margin marks. Hiding queue state with
                # it would leave a silo whose lines are queued looking
                # identical to one that is not.
                queue_state = max(0, block.userState()) & (QUEUED_BIT | SENT_BIT)
                if queue_state:
                    stripe = QColor("#46b98a") if queue_state & SENT_BIT \
                        else QColor("#6aa9ff")
                    h = row_height
                    width = self.line_number_area.width()
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(stripe)
                    painter.drawRect(width - 3, top + 1, 2, max(1, h - 2))

                # T-1415: Pack Coverage Overlay Gutter Rendering
                if self.is_pack_coverage_visible() and self._coverage_map:
                    self._paint_coverage_marker(
                        painter,
                        block_number + 1,
                        top,
                        row_height,
                        is_hovered=is_hovered,
                        cov_x=(self.line_number_area.width() - 6 if queue_state
                               else self.line_number_area.width() - 3),
                        theme=cov_theme,
                    )

        finally:
            painter.end()

    def _block_at_y(self, y):
        """Which block is under this gutter y, or None past the last one.

        PERF-010: gutter drag fires on every pointermove, so the lookup
        must NOT walk from doc.begin() through an arbitrary document prefix.
        Qt's direct position lookup maps the viewport y to the block under
        it in O(visible region); the visible-block walk below is only a
        fallback."""
        doc = self.document()
        try:
            cursor = self.cursorForPosition(QPoint(0, int(y)))
            block = cursor.block()
            if block.isValid() and block.isVisible():
                # cursorForPosition CLAMPS an out-of-range y to the last
                # block; verify the point is actually within this block's
                # viewport band before accepting it (PERF-010 guardrail:
                # a Y below the last line must still read as "no block").
                rect = self.cursorRect(QTextCursor(block))
                if rect.top() <= y <= rect.top() + max(1, rect.height()):
                    return block
        except Exception:
            pass
        block = doc.firstBlock()
        while block.isValid():
            if block.isVisible():
                rect = self.cursorRect(QTextCursor(block))
                height = doc.documentLayout().blockBoundingRect(block).height()
                if rect.top() <= y <= rect.top() + height:
                    return block
            block = block.next()
        return None

    def margin_select_line(self, y, extend=False):
        """Select whole lines from the margin, Word-style.

        A plain click takes the line under the pointer; dragging sweeps from
        wherever the drag started, in either direction.
        """
        block = self._block_at_y(y)
        if block is None or not block.isValid():
            return False

        if not extend or self._gutter_anchor_block is None:
            self._gutter_anchor_block = block.blockNumber()

        doc = self.document()
        anchor = doc.findBlockByNumber(self._gutter_anchor_block)
        if not anchor.isValid():
            anchor = block

        first, last = (anchor, block)
        if block.blockNumber() < anchor.blockNumber():
            first, last = (block, anchor)

        cursor = QTextCursor(doc)
        cursor.setPosition(first.position())
        end = last.position() + last.length() - 1
        # include the newline so a swept range reads as whole lines, the way
        # dragging the margin does in a word processor
        if last.next().isValid():
            end += 1
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        self.setTextCursor(cursor)
        self.setFocus()
        return True

    def line_number_area_mouse_press_event(self, event):
        if self.main_win.data.get("line_marks", "False") != "True":
            return
        # PERF: resolve ONLY the block under the pointer via _block_at_y
        # (O(visible region)). The old implementation bailed on documents
        # above 2000 blocks and then walked from doc.begin() -- a full-
        # document prefix scan -- so big documents had a dead gutter. There
        # is no size bail any more: marks work in any document and cost
        # nothing extra on click.
        step = 1 if event.button() == Qt.MouseButton.LeftButton else -1
        block = self._block_at_y(event.pos().y())
        if block is None or not block.isValid():
            return
        state = max(0, block.userState())
        mark = state & 0xFF
        # cycle through the curated palette, OFF included: left forward,
        # right backward (so overshooting doesn't mean clicking around)
        new_mark = (mark + step) % (len(MARK_PALETTE) + 1)
        block.setUserState((state & ~0xFF) | new_mark)
        self.line_number_area.update()
        self._invalidate_view_metadata()
        self.main_win.save_line_marks()

    # ---- margin marks: persistence ------------------------------------
    def _invalidate_view_metadata(self):
        """PERF-005: the cached view metadata is stale -- the next
        collect_view_metadata rebuilds from scratch."""
        self._view_metadata_cache = None
        self._view_metadata_dirty = True

    def collect_view_metadata(self):
        """Collect marks, heat and folded anchors in one pass for view-state
        persistence. PERF-005: the result is cached and invalidated only when
        marks/folds/heat actually change, so a scroll-idle capture reuses the
        cached data instead of walking the full document again."""
        if not getattr(self, "_view_metadata_dirty", True):
            cached = getattr(self, "_view_metadata_cache", None)
            if cached is not None:
                return cached
        import time as _t
        marks = {}
        heat = {}
        folded = []
        
        try:
            span = self._heat_window()
        except Exception:
            span = 24 * 3600
        now = _t.time()
        
        doc = self.document()
        block = doc.begin()
        while block.isValid():
            # Marks
            state = max(0, block.userState())
            mark = state & 0xFF
            if mark:
                marks[block.blockNumber()] = mark
                
            # Heat
            ts = getattr(block.userData(), "ts", None)
            if ts is not None and (now - ts) < span:
                heat[block.blockNumber()] = round(float(ts), 1)
                
            # Folded anchors
            if state & self.FOLD_BIT:
                text = block.text().strip()
                if text:
                    folded.append(text)
                    
            block = block.next()
        
        self._view_metadata_cache = (marks, heat, folded)
        self._view_metadata_dirty = False
        return marks, heat, folded

    def apply_line_heat(self, heat):
        """Restore saved edit timestamps onto their blocks."""
        if not heat:
            return
        doc = self.document()
        for num, ts in heat.items():
            try:
                num, ts = int(num), float(ts)
            except (TypeError, ValueError):
                continue
            block = doc.findBlockByNumber(num)
            if block.isValid():
                stamp_heat(block, ts)
        self.viewport().update()

    def apply_line_marks(self, marks):
        """Restore saved marks, preserving the code/fold bits already set."""
        if not marks:
            return
        doc = self.document()
        for num, mark in marks.items():
            try:
                num, mark = int(num), int(mark) & 0xFF
            except (TypeError, ValueError):
                continue
            block = doc.findBlockByNumber(num)
            if block.isValid():
                state = max(0, block.userState())
                block.setUserState((state & ~0xFF) | mark)
        self.line_number_area.update()

    def _ts_glyph_rect(self, block):
        """Rect of the inline timestamp-refresh glyph for a stamped line."""
        if not TS_STAMP_LINE_RE.search(block.text()):
            return None
        cur = QTextCursor(block)
        cur.movePosition(QTextCursor.MoveOperation.EndOfBlock)
        r = self.cursorRect(cur)
        size = max(16, r.height())
        return QRect(r.right() + 8, r.top() + (r.height() - size) // 2, size + 2, size)

    def _ts_glyph_block_at(self, pos):
        """Return the block whose refresh glyph contains pos, else None."""
        block = self._first_visible_block()
        vp_h = self.viewport().height()
        while block is not None and block.isValid():
            if not block.isVisible():
                block = block.next()
                continue
            r = self.cursorRect(QTextCursor(block))
            if r.top() > vp_h:
                break
            g = self._ts_glyph_rect(block)
            if g is not None and g.contains(pos):
                return block
            block = block.next()
        return None

    # ------------------------------------------------------------------
    # T-1409: the Pack control. It belongs to the SILO, not to a heading,
    # so exactly one block in the document may own it -- the first
    # top-level Markdown heading. One rect serves paint, press, release
    # and hit testing; four rectangles would drift.
    # ------------------------------------------------------------------

    def _primary_header_block(self):
        """The first top-level Markdown heading, or None.

        Priority for the Ctrl+E stamped header falls out of "first": the
        stamp is written into the user's own title line, which is the first
        heading by construction. Cached per (document, revision) so a paint
        pass over thousands of blocks never rescans the document; a hit test
        or a click is a single attribute read.
        """
        doc = self.document()
        if doc is None or sip.isdeleted(doc):
            return None
        key = (id(doc), doc.revision())
        cached = getattr(self, "_primary_header_cache", None)
        if cached is not None and cached[0] == key:
            return doc.findBlockByNumber(cached[1]) if cached[1] >= 0 else None
        number = -1
        in_code = False
        block = doc.firstBlock()
        while block.isValid():
            stripped = block.text().strip()
            # Same bare-fence rule as _rebuild_opener_cache: only a plain ```
            # opens or closes, so ```python can only open. Without this a
            # "# comment" inside a code block would claim the Pack control.
            if stripped.startswith("```") and stripped.rstrip("`") == "":
                in_code = not in_code
            elif not in_code and self._header_level(block.text()) == 1:
                number = block.blockNumber()
                break
            block = block.next()
        self._primary_header_cache = (key, number)
        return doc.findBlockByNumber(number) if number >= 0 else None

    def _silo_bundle_available(self):
        """T-1410: may the Pack control exist at all right now?

        One capability query — no side effects, no network, no filesystem
        scan — answering exactly what a click would be told. Paint, hit
        testing, the cursor and the tooltip all read it, so the glyph cannot
        appear where the action would be refused, and — the defect this
        ticket fixes — its visibility never depends on whether the silo
        folder happens to exist on disk yet.

        Fail-OPEN: a window that cannot answer is a partial one (a test
        double), and quietly hiding a control the user can still use would be
        a worse lie than showing one.
        """
        query = getattr(self.main_win, "can_pack_active_silo", None)
        if not callable(query):
            return True
        try:
            return bool(query())
        except Exception:
            return True

    def _silo_bundle_rect(self, block):
        """Rect of the Pack control on a block, or None if it is not the owner.

        The capability gate lives HERE so all six surfaces that ask for this
        rect — paint, hit-test, cursor, press, release and the context menu —
        agree by construction rather than by six copies of a condition.
        """
        if not self._silo_bundle_available():
            return None
        primary = self._primary_header_block()
        if primary is None or not primary.isValid():
            return None
        if block is None or not block.isValid():
            return None
        if block.blockNumber() != primary.blockNumber():
            return None
        anchor = self._fold_rect(block)
        if anchor is None:
            anchor = self._ts_glyph_rect(block)
        if anchor is not None:
            return QRect(anchor.right() + 6, anchor.top(),
                         anchor.width(), anchor.height())
        cur = QTextCursor(block)
        cur.movePosition(QTextCursor.MoveOperation.EndOfBlock)
        r = self.cursorRect(cur)
        size = max(14, r.height() - 2)
        return QRect(r.right() + 6, r.top() + (r.height() - size) // 2, size, size)

    def _silo_bundle_block_at(self, pos):
        """The block owning the Pack control under ``pos``, else None.

        No visible-region walk is needed: only one block in the whole
        document can own the control, so the candidate is known.
        """
        if self.document().blockCount() > 2000:
            return None
        block = self._primary_header_block()
        if block is None or not block.isVisible():
            return None
        rect = self._silo_bundle_rect(block)
        if rect is not None and rect.contains(pos):
            return block
        return None

    def _silo_bundle_dispatch_mode(self, mode: str):
        """Hand the click to the window by resolved modifier mode (T-1411)."""
        if mode == "copy_last":
            action = getattr(self.main_win, "_silo_bundle_copy_last", None)
        elif mode == "open_last_folder":
            action = getattr(self.main_win, "_silo_bundle_open_last_folder", None)
        elif mode == "force_repack":
            action = getattr(self.main_win, "silo_bundle_force_repack", None)
        elif mode == "with_options":
            action = getattr(self.main_win, "silo_bundle_with_options", None)
        else:
            action = getattr(self.main_win, "silo_bundle_quick_pack", None)
        if callable(action):
            action()

    def _silo_bundle_dispatch(self, with_options: bool):
        """Legacy helper for callers passing boolean."""
        self._silo_bundle_dispatch_mode("with_options" if with_options else "quick_pack")

    def _invalidate_opener_cache(self):
        """Drop the fence-opener cache on any text change — lazy rebuild on next access."""
        self._opener_cache = None

    def _rebuild_opener_cache(self):
        """Scan all blocks and cache which ``` lines open a code block.

        Called lazily on first _fence_is_opener call after an edit. The
        cache is then O(1) for every subsequent call until the next edit.

        A closing fence is bare ``` (no info string after the backticks).
        A ```lang line can only OPEN a block, never close one.  The old
        code toggled on any ``` line, so a nested ```python inside a
        block would flip the state and desync every fence after it.
        """
        doc = self.document()
        if not doc or sip.isdeleted(doc):
            self._opener_cache = set()
            return
        cache = set()
        in_code = False
        b = doc.firstBlock()
        while b.isValid():
            stripped = b.text().strip()
            if stripped.startswith("```"):
                if not in_code:
                    # any ``` line outside code opens a block
                    cache.add(b.blockNumber())
                    in_code = True
                elif stripped.rstrip("`") == "":
                    # bare ``` inside code closes it
                    in_code = False
                # else: ```lang inside code — ignore (stays in code)
            b = b.next()
        self._opener_cache = cache

    def _fence_is_opener(self, block):
        """True when this ``` line OPENS a code block (cached, O(1) after first call).

        Uses a lazily-built cache: on first call after any edit, scans the
        whole document once and caches opener block numbers. Subsequent calls
        are a set lookup. Avoids stale highlighter state AND repeated O(N)
        scans on every mouse move over ``` lines.
        """
        if not block.text().strip().startswith("```"):
            return False
        prev = block.previous()
        if not prev.isValid():
            return True
        if self._opener_cache is None:
            self._rebuild_opener_cache()
        return block.blockNumber() in self._opener_cache

    # ---- prompt queue (Alt+C) ---------------------------------------------

    def queue_current_line(self):
        """Alt+C: hand the current line (or the selection) to the queue.

        Returns (text, block) for the caller to enqueue, or (None, None) when
        there is nothing worth queuing. The block is what the queue anchors
        to - see block_data(): line NUMBERS shift under any edit above, so
        they cannot be the anchor.
        """
        cursor = self.textCursor()
        if cursor.hasSelection():
            text = cursor.selectedText().replace("\u2029", " ").strip()
            block = self.document().findBlock(cursor.selectionStart())
        else:
            block = cursor.block()
            text = block.text().strip()

        if not text:
            return None, None            # an empty line is not a prompt

        # the payload itself is created by set_queue_anchor once the caller
        # has an item id to put in it
        state = max(0, block.userState())
        block.setUserState(state | QUEUED_BIT)

        # to the next line, so ten follow-ups are ten keystrokes
        move = QTextCursor(block)
        move.movePosition(QTextCursor.MoveOperation.EndOfBlock)
        if block.next().isValid():
            move = QTextCursor(block.next())
        else:
            move.movePosition(QTextCursor.MoveOperation.EndOfBlock)
        self.setTextCursor(move)
        self.line_number_area.update()
        return text, block

    def set_queue_anchor(self, block, item_id):
        """Tie a queued item to the block it came from.

        Memory-only by contract: the persistence API (collect_queue_marks /
        apply_queue_marks) was retired with the T-1183 watcher subsystem, and
        no production route writes anchors into a save file. Anchors live as
        long as the document does.
        """
        data = block_data(block, create=True)
        if data is not None:
            data.queue_id = item_id or ""
        # PERF-004: populate the per-document anchor index so periodic
        # watcher ticks do not repeatedly scan from doc.begin().
        if not hasattr(self, "_queue_anchor_index"):
            self._queue_anchor_index = {}
        if item_id:
            self._queue_anchor_index[item_id] = block
        return data

    def block_for_queue_item(self, item_id):
        """The block still carrying this item's anchor, or None if the line
        was deleted - which is what makes an item `detached`."""
        if not item_id:
            return None
        # PERF-004: consult the index first; validate the cached block
        idx = getattr(self, "_queue_anchor_index", None)
        if idx is not None and item_id in idx:
            block = idx[item_id]
            if block.isValid() and block.blockNumber() >= 0:
                data = block.userData()
                if getattr(data, "queue_id", "") == item_id:
                    return block
            del idx[item_id]  # stale: remove from index
        doc = self.document()
        block = doc.begin()
        while block.isValid():
            data = block.userData()
            if getattr(data, "queue_id", "") == item_id:
                return block
            block = block.next()
        return None

    def blocks_for_queue_items(self, item_ids):
        """Find the blocks for multiple queue items in one pass.

        PERF-004: consult the index first; fall back to a full scan only
        for any remaining items the index did not resolve."""
        if not item_ids:
            return {}
        ids = set(item_ids)
        result = {}
        idx = getattr(self, "_queue_anchor_index", None)
        if idx is not None:
            for item_id in list(ids):
                block = idx.get(item_id)
                if block is not None and block.isValid() and block.blockNumber() >= 0:
                    data = block.userData()
                    if getattr(data, "queue_id", "") == item_id:
                        result[item_id] = block
                        ids.discard(item_id)
                        continue
                if item_id in idx:
                    del idx[item_id]  # stale
            if not ids:
                return result
        doc = self.document()
        block = doc.begin()
        while block.isValid() and ids:
            data = block.userData()
            qid = getattr(data, "queue_id", "")
            if qid in ids:
                result[qid] = block
                ids.discard(qid)
            block = block.next()
        return result

    def mark_queue_sent(self, item_id):
        """Tick the gutter for a line whose prompt has gone out."""
        block = self.block_for_queue_item(item_id)
        if block is None:
            return False
        # PERF-004: remove from the index; a sent anchor is no longer
        # needed by the periodic watcher scans.
        idx = getattr(self, "_queue_anchor_index", None)
        if idx is not None:
            idx.pop(item_id, None)
        state = max(0, block.userState())
        block.setUserState((state | SENT_BIT) & ~QUEUED_BIT)
        self.line_number_area.update()
        return True

    def clear_queue_marks(self, item_id=None):
        """Drop the queue bits, for one item or for the whole document."""
        doc = self.document()
        block = doc.begin()
        cleared = 0
        while block.isValid():
            data = block.userData()
            if item_id is None or getattr(data, "queue_id", "") == item_id:
                state = max(0, block.userState())
                if state & (QUEUED_BIT | SENT_BIT):
                    block.setUserState(state & ~(QUEUED_BIT | SENT_BIT))
                    cleared += 1
                if data is not None and hasattr(data, "queue_id"):
                    data.queue_id = ""
            block = block.next()
        if cleared:
            self.line_number_area.update()
        return cleared

    def prune_queue_marks(self):
        """Drop queue bits from blocks that carry no anchor.

        Deleting a line makes Qt merge blocks, and the surviving block can
        inherit the userState bits while the userData does NOT come with
        them - measured. The anchor is the truth and the bits are a cache,
        so a bit without an anchor is stale and would otherwise paint a tick
        beside a line that was never sent.
        """
        doc = self.document()
        block = doc.begin()
        pruned = 0
        while block.isValid():
            state = max(0, block.userState())
            if (state & (QUEUED_BIT | SENT_BIT)
                    and not getattr(block.userData(), "queue_id", "")):
                block.setUserState(state & ~(QUEUED_BIT | SENT_BIT))
                pruned += 1
            block = block.next()
        if pruned:
            self.line_number_area.update()
        return pruned

    # ---- folding (code fences + markdown headers) -------------------------

    FOLD_BIT = 1 << 9

    @staticmethod
    def _header_level(text):
        """1-6 for '# ...' .. '###### ...' lines, else 0."""
        stripped = text.lstrip()
        n = 0
        while n < len(stripped) and stripped[n] == "#":
            n += 1
        return n if 0 < n <= 6 and stripped[n:n + 1] == " " else 0

    @staticmethod
    def _is_divider_line(text):
        """A '---' / '***' / '___' horizontal rule: 3+ of one character.

        Deliberately not a regex: the backreference form of this pattern
        keeps getting mangled when the file is edited by a script, and it
        failed silently (matching a control character instead).
        """
        stripped = text.strip()
        if len(stripped) < 3 or stripped[0] not in "-*_":
            return False
        return set(stripped) == {stripped[0]}
    @staticmethod
    def _is_quote_line(text):
        return text.lstrip().startswith(">")

    def _is_quote_start(self, block):
        """First line of a quote run — that line carries the fold toggle.

        A one-line quote counts too: it still gets the toggle, it just has
        nothing to hide, so it stays a single wrapped line on screen.
        """
        if not self._is_quote_line(block.text()):
            return False
        prev = block.previous()
        return not (prev.isValid() and self._is_quote_line(prev.text()))

    def _is_fold_anchor(self, block):
        text = block.text()
        if self._header_level(text):
            return True
        if self._is_quote_start(block):
            return True
        return text.strip().startswith("```") and self._fence_is_opener(block)

    def _fold_range(self, block):
        """Blocks hidden when this anchor folds: (first, last) or None."""
        text = block.text()
        lvl = self._header_level(text)
        first = block.next()
        if not first.isValid():
            return None
        if self._is_quote_start(block):
            # collapse through the last consecutive '>' line, leaving the
            # quote showing as its own first line (like a footnote)
            last = None
            b = first
            while b.isValid() and self._is_quote_line(b.text()):
                last = b
                b = b.next()
            return (first, last) if last is not None else None
        if lvl:
            last = None
            b = first
            # If --- sits directly below the header, skip it — treat it
            # as header decoration, not a section boundary. The fold
            # still hides the --- line; it just looks past it for the
            # next real boundary.
            if self._is_divider_line(b.text()):
                b = b.next()
            while b.isValid():
                other = self._header_level(b.text())
                if other and other <= lvl:
                    break
                # a horizontal rule closes the section too — people use it as
                # an explicit "this part ends here" marker, and without it a
                # header swallowed everything up to the NEXT header
                if self._is_divider_line(b.text()):
                    break
                last = b
                b = b.next()
            return (first, last) if last is not None else None
        # fence opener: hide through the closing fence (bare ``` only)
        b = first
        last = None
        while b.isValid():
            last = b
            s = b.text().strip()
            if s.startswith("```") and s.rstrip("`") == "":
                break
            b = b.next()
        return (first, last) if last is not None else None

    def _fold_rect(self, block):
        """Rect of the fold toggle box on an anchor line."""
        if block.text().strip().startswith("```"):
            c = self._code_copy_rect(block)
            return QRect(c.right() + 6, c.top(), c.width(), c.height())
        ts = self._ts_glyph_rect(block)
        if ts is not None:
            size = ts.height()
            return QRect(ts.right() + 6, ts.top(), size, size)
        cur = QTextCursor(block)
        cur.movePosition(QTextCursor.MoveOperation.EndOfBlock)
        r = self.cursorRect(cur)
        size = max(14, r.height() - 2)
        return QRect(r.right() + 6, r.top() + (r.height() - size) // 2, size, size)

    def _fold_block_at(self, pos):
        if self.document().blockCount() > 2000:
            return None
        block = self._first_visible_block()
        vp_h = self.viewport().height()
        while block is not None and block.isValid():
            if block.isVisible():
                r = self.cursorRect(QTextCursor(block))
                if r.top() > vp_h:
                    break
                if self._is_fold_anchor(block) and self._fold_rect(block).contains(pos):
                    return block
            block = block.next()
        return None

    def toggle_fold(self, anchor):
        """Collapse/expand the region under a header or code fence."""
        rng = self._fold_range(anchor)
        if rng is None:
            return
        first, last = rng
        state = max(0, anchor.userState())
        collapse = not (state & self.FOLD_BIT)
        b = first
        while b.isValid():
            b.setVisible(not collapse)
            if b.blockNumber() >= last.blockNumber():
                break
            b = b.next()
        anchor.setUserState(state | self.FOLD_BIT if collapse else state & ~self.FOLD_BIT)
        self._invalidate_view_metadata()
        # Store hidden line count on the anchor block for the gutter badge
        data = block_data(anchor, create=True)
        if data is not None:
            data.fold_count = (last.blockNumber() - first.blockNumber() + 1) if collapse else 0
        doc = self.document()
        doc.markContentsDirty(anchor.position(),
                              last.position() + last.length() - anchor.position())
        self.viewport().update()
        if hasattr(self, "line_number_area"):
            self.line_number_area.update()

    def expand_fold_at(self, block):
        """Expand the region under `block` if it is a collapsed anchor.

        Call this BEFORE any edit that could stop a line from being a fold
        anchor — otherwise the hidden lines stay hidden with nothing left to
        re-expand them, and the text looks destroyed even though it is all
        still in the document.
        """
        if not block.isValid():
            return False
        if not (max(0, block.userState()) & self.FOLD_BIT):
            return False
        self.toggle_fold(block)
        return True

    def rescue_orphan_folds(self):
        """Un-hide blocks whose collapsed anchor no longer exists.

        A last-resort net: any edit that removes a fold anchor while its
        region is collapsed would otherwise strand those lines invisible
        forever (no anchor left to click).
        """
        doc = self.document()
        anchors = []
        b = doc.firstBlock()
        while b.isValid():
            if self._is_fold_anchor(b) and (max(0, b.userState()) & self.FOLD_BIT):
                rng = self._fold_range(b)
                if rng is not None:
                    anchors.append((rng[0].blockNumber(), rng[1].blockNumber()))
            b = b.next()

        changed = False
        b = doc.firstBlock()
        while b.isValid():
            if not b.isVisible():
                n = b.blockNumber()
                if not any(first <= n <= last for first, last in anchors):
                    b.setVisible(True)
                    changed = True
            b = b.next()
        if changed:
            doc.markContentsDirty(0, doc.characterCount())
            self.viewport().update()
            if hasattr(self, "line_number_area"):
                self.line_number_area.update()
        return changed

    def undo(self):
        """Undo one step, then make sure no block is stranded invisible.

        The auto-collapse of a freshly quoted group hides blocks through
        visibility flags, which are not part of the document undo data: a
        plain Ctrl+Z could otherwise restore the text while the previously
        hidden blocks stay invisible with no anchor left to click.
        """
        super().undo()
        try:
            self.rescue_orphan_folds()
        except Exception:
            pass

    def redo(self):
        """Redo one step with the same no-stranded-hidden-blocks net."""
        super().redo()
        try:
            self.rescue_orphan_folds()
        except Exception:
            pass

    def unfold_all(self):
        """Safety hatch: show every block and clear all fold bits."""
        doc = self.document()
        b = doc.firstBlock()
        changed = False
        while b.isValid():
            if not b.isVisible():
                b.setVisible(True)
                changed = True
            state = max(0, b.userState())
            if state & self.FOLD_BIT:
                b.setUserState(state & ~self.FOLD_BIT)
            b = b.next()
        if changed:
            doc.markContentsDirty(0, doc.characterCount())
            self.viewport().update()
            if hasattr(self, "line_number_area"):
                self.line_number_area.update()

    def _code_copy_rect(self, block):
        """Rect of the inline copy button on an opening fence line."""
        cur = QTextCursor(block)
        cur.movePosition(QTextCursor.MoveOperation.EndOfBlock)
        r = self.cursorRect(cur)
        size = max(14, r.height() - 2)
        return QRect(r.right() + 6, r.top() + (r.height() - size) // 2, size, size)

    def _link_copy_at(self, pos):
        """(url, rect) for the VISIBLE link Copy control under ``pos``, else
        None.

        T-1337: Copy is hover-only, so an invisible control is never
        clickable. This answers only for the one control the pointer currently
        owns. Click handlers refresh the hover from the press position first,
        so a direct press onto the control still resolves it.

        T-1349: grace keeps a FAR control alive across the dead gap, so the
        revalidation guard is what stops it from acting on a token an edit or
        a view switch has already invalidated.
        """
        if (self._hover_inline_kind == "link"
                and self._hover_inline_copy_rect is not None
                and self._hover_inline_copy_rect.contains(pos)
                and self._inline_hover_still_valid()):
            return self._hover_inline_target, self._hover_inline_copy_rect
        return None

    def _link_glyph_rect(self, block, match):
        """Viewport rect of one ``[label](url)`` token on the visual row its
        START sits on. Kept for callers that want the first fragment; the
        full per-row set is ``_link_glyph_rects`` (T-1339)."""
        frags = self._link_glyph_rects(block, match)
        return frags[0] if frags else QRect()

    def _link_glyph_rects(self, block, match):
        """T-1339: one precise viewport rect per visual QTextLine fragment the
        token occupies, so every visible row of a WRAPPED link is hoverable.

        Each rect is the horizontal segment of ``match.start()..match.end()``
        that falls on that visual line -- never the whole remaining row width,
        so trailing/other-token prose on the token's final row is not made
        part of the target (T-1338 §6 preserved). One-row tokens return a
        single rect.

        ``match`` may be a regex match (the historical callers) or a
        ``(start, end)`` span (the T-1494 token index).
        """
        rects = []
        if isinstance(match, tuple):
            m_start, m_end = match
        else:
            m_start, m_end = match.start(), match.end()
        try:
            layout = block.layout()
            br = self.document().documentLayout().blockBoundingRect(block)
            y_off = -self.verticalScrollBar().value()
            base = block.position()
            for i in range(layout.lineCount()):
                line = layout.lineAt(i)
                ls = line.textStart()
                le = ls + line.textLength()
                seg_start = max(m_start, ls)
                seg_end = min(m_end, le)
                if seg_start >= seg_end:
                    continue
                cs = QTextCursor(block)
                cs.setPosition(base + seg_start)
                ce = QTextCursor(block)
                ce.setPosition(base + seg_end)
                r0, r1 = self.cursorRect(cs), self.cursorRect(ce)
                left = r0.left()
                # end cursor may fall on the next row when seg_end is the wrap
                # point; clamp width to this row's natural right in that case
                if r1.top() == r0.top():
                    right = r1.left()
                else:
                    lr = line.naturalTextRect().translated(
                        br.topLeft()).translated(0, y_off)
                    right = int(lr.right())
                rects.append(QRect(left, r0.top(),
                                   max(4, right - left), r0.height()))
        except Exception:
            pass
        if rects:
            return rects
        # fallback: single rect from cursor geometry
        start = QTextCursor(block)
        start.setPosition(block.position() + m_start)
        end = QTextCursor(block)
        end.setPosition(block.position() + m_end)
        r_start, r_end = self.cursorRect(start), self.cursorRect(end)
        width = (r_end.left() - r_start.left()
                 if r_end.top() == r_start.top()
                 else self._visual_row_right(block, r_start) - r_start.left())
        return [QRect(r_start.left(), r_start.top(),
                      max(4, width), r_start.height())]


    def _copy_rect_inside_viewport(self, rect):
        """T-1349: is ``rect`` fully inside the viewport on BOTH axes?

        The old clamp only constrained X, so a vertical fallback happily
        returned a control whose bottom hung below the last visible pixel --
        painted off-screen and unclickable. Any candidate failing this is
        rejected outright, never clamped into an unreachably thin sliver.
        """
        vp = self.viewport().rect()
        return (rect.left() >= 2
                and rect.right() <= vp.width() - 2
                and rect.top() >= 2
                and rect.bottom() <= vp.height() - 2)

    def _inline_copy_rect(self, block, target_rect):
        """T-1339: THE one occupancy-aware placement authority for the hover
        Copy control of an ordinary LINK.

        T-1403: links only. An image's Copy is a fixed lane inside its own
        pill (``_image_copy_lane_rect``) and must never come through here --
        this search is what made the image icon wander.

        A slot is acceptable only when it does not intersect visible text and
        lies fully inside the viewport on BOTH axes (T-1349). Priority:

          1. immediately RIGHT of the target on its row, if text-free;
          2. immediately LEFT of the target on its row, if text-free;
          3. the trailing free space AFTER a visual row's text, choosing the
             row nearest the target row (its own row first) -- so a wrapped
             label with prose on its row still gets a slot on a neighbouring
             row's empty tail rather than on top of prose;
          4. a vertical slot below/above the target row, then below/above
             its visible block rows. Every slot is checked against ALL
             viewport text: a tall control can reach another wrapped row
             or more than one neighbouring paragraph (T-1352).
          5. a bounded viewport-overlay strip on the target's row, scanned
             inward from the far edge. It never leaves the viewport, never
             covers the target when a free slot exists, and never inserts
             whitespace into the document to make room.

        Every returned rect satisfies 2 <= left/right <= width - 2 and the
        same on top/bottom against the viewport height.
        """
        gap = 6
        size = max(14, target_rect.height() - 2)
        vp_w = self.viewport().width()
        # A 16px Copy can straddle two 13px text rows. Protecting only the
        # hovered row left the other rows of this block unprotected, even
        # though adjacent paragraphs were checked. The pill also extends
        # beyond its concealed markup, so it remains an explicit blocker.
        blockers = self._visible_text_rects() + [target_rect]

        def _hits_text(rect):
            return any(rect.intersects(o) for o in blockers)

        def _free(x, y):
            r = QRect(x, y, size, size)
            if not self._copy_rect_inside_viewport(r) or _hits_text(r):
                return None
            return r

        # 1. immediate right of target
        r = _free(target_rect.right() + gap, _mid_top(target_rect, size))
        if r is not None:
            return r
        # 2. immediate left of target
        r = _free(target_rect.left() - gap - size, _mid_top(target_rect, size))
        if r is not None:
            return r
        # 3. trailing free space on the nearest visual row
        rows = self._block_visual_rows(block, visible_only=True)
        if rows:
            ty = target_rect.center().y()
            for _dist, row in sorted(
                    ((abs(rw["cy"] - ty), rw) for rw in rows),
                    key=lambda t: t[0]):
                r = _free(row["right"] + gap,
                          row["top"] + (row["height"] - size) // 2)
                if r is not None:
                    return r
            # 4. Try the target row first, then the block boundary. A dense
            # wrapped block may have no room between its own rows; the free
            # space after it is usable only when no later text occupies it.
            left = max(2, min(target_rect.left(), vp_w - 2 - size))
            for y in (target_rect.bottom() + gap,
                      target_rect.top() - gap - size,
                      rows[-1]["top"] + rows[-1]["height"] + gap,
                      rows[0]["top"] - gap - size):
                r = _free(left, y)
                if r is not None:
                    return r
        # 5. bounded viewport overlay on the target's row, far edge inward.
        y = max(2, min(_mid_top(target_rect, size),
                       self.viewport().height() - 2 - size))
        x = vp_w - 2 - size
        while x > 2:
            r = _free(x, y)
            if r is not None:
                return r
            x -= gap
        # 6. No searched slot is free: keep the control fully bounded at the
        # far edge. In a crowded/tiny viewport overlap can be unavoidable.
        return QRect(vp_w - 2 - size, y, size, size)


    def _visible_text_rects(self):
        """T-1352: text occupancy bounded to the viewport, never the document."""
        out = []
        nb = self._first_visible_block()
        vp_h = self.viewport().height()
        while nb is not None and nb.isValid():
            if self.cursorRect(QTextCursor(nb)).top() > vp_h:
                break
            if not nb.isVisible():
                nb = nb.next()
                continue
            for r in self._block_visual_rows(nb, visible_only=True):
                w = r["right"] - r["left"]
                if w > 1:
                    out.append(QRect(r["left"], r["top"], w, r["height"]))
            nb = nb.next()
        return out

    def _block_visual_rows(self, block, *, visible_only=False):
        """[{left, top, height, cy, right}] for each visual line of ``block``
        in viewport coords. ``visible_only`` also bounds a huge wrapped block
        to its on-screen lines instead of walking its whole layout."""
        rows = []
        try:
            layout = block.layout()
            br = self.document().documentLayout().blockBoundingRect(block)
            y_off = -self.verticalScrollBar().value()
            first = 0
            if visible_only:
                top_cursor = self.cursorForPosition(QPoint(0, 0))
                if top_cursor.block() == block:
                    line = layout.lineForTextPosition(top_cursor.position() - block.position())
                    if line.isValid():
                        first = line.lineNumber()
            for i in range(first, layout.lineCount()):
                lr = layout.lineAt(i).naturalTextRect().translated(
                    br.topLeft()).translated(0, y_off)
                if visible_only:
                    if lr.top() > self.viewport().height():
                        break
                    if lr.bottom() < 0:
                        continue
                rows.append({"left": int(lr.left()),
                             "top": int(lr.top()),
                             "height": int(lr.height()),
                             "cy": int(lr.center().y()),
                             "right": int(lr.right())})
        except Exception:
            pass
        return rows


    def _visual_row_right(self, block, rect):
        """Natural text right edge (viewport coords) of the visual line that
        contains ``rect``'s vertical centre, from QTextLayout geometry so
        wrapped rows stay independent."""
        try:
            layout = block.layout()
            br = self.document().documentLayout().blockBoundingRect(block)
            y_off = -self.verticalScrollBar().value()
            centre_y = rect.center().y()
            best = rect.right()
            for i in range(layout.lineCount()):
                line = layout.lineAt(i)
                lr = line.naturalTextRect().translated(
                    br.topLeft()).translated(0, y_off)
                if lr.top() <= centre_y <= lr.bottom():
                    return int(lr.right())
                best = int(lr.right())
            return best
        except Exception:
            end = QTextCursor(block)
            end.movePosition(QTextCursor.MoveOperation.EndOfBlock)
            return self.cursorRect(end).right()





    def _image_pills_enabled(self):
        """T-1338: THE single, STRICT decision for whether collapsed image
        pills may paint / hit-test. A pill exists only when the raw
        ``![](target)`` markup is provably being concealed by the active
        highlighter -- otherwise the raw file:/// path is on screen and a pill
        over it is the hybrid corruption T-1337 removed.

        Enabled requires ALL of:
          * current view is Live Preview;
          * a highlighter object exists and is not deleted;
          * it is attached to THIS document;
          * ``highlighter.conceals_images()`` is True.

        Every other state -- Source View, no highlighter (a transient
        lifecycle gap), a highlighter detached to another document or set to
        None for a huge document, or one running essential-only rules --
        disables pills and shows honest raw markdown. T-1337 defaulted True
        when no highlighter was wired, which let the hybrid bug reappear during
        highlighter-none windows; that default is gone.
        """
        if self._preview_mode() != "Live Preview":
            return False
        hl = getattr(self.main_win, "highlighter", None) \
            if hasattr(self, "main_win") else None
        if hl is None or sip.isdeleted(hl):
            return False
        if hl.document() is not self.document():
            return False
        conceals = getattr(hl, "conceals_images", None)
        return bool(conceals()) if callable(conceals) else False

    def _image_pill_rect(self, block, match):
        """Screen rect of the collapsed image pill for one ![](...) match.

        Same geometry paintEvent draws, derived from cursor rects so the two
        cannot disagree: the pill runs from the start of the match to its end
        on the same visual line, and falls back to a fixed width when the
        match wraps.
        """
        start = QTextCursor(block)
        start.setPosition(block.position() + match.start())
        end = QTextCursor(block)
        end.setPosition(block.position() + match.end())
        r_start, r_end = self.cursorRect(start), self.cursorRect(end)
        height = max(18, r_start.height())
        width = (abs(r_end.left() - r_start.left())
                 if r_end.top() == r_start.top() else 150)
        top = r_start.top() + (r_start.height() - height) // 2
        return QRect(r_start.left(), top, max(40, width), height)

    def _image_copy_lane_rect(self, pill):
        """T-1403: THE image Copy geometry authority -- a fixed square INSIDE
        the pill, pinned to its right edge and centred on its row.

        This is deliberately NOT ``_inline_copy_rect``. That helper is
        occupancy-adaptive: right, left, the free tail of a nearest visual row,
        a vertical slot, then the viewport edge -- so an image Copy's position
        was a function of the prose around it, the wrapping and the viewport
        width. The operator saw it as a detached icon on the left of the pill,
        "randomly" placed (screenshot shape measured at a 210 px left and
        35 px below displacement). An image Copy is part of the pill, so its
        position must be part of the pill too.

        Depends ONLY on the pill rect and the row height, never on surrounding
        text, other rows or free viewport space. Paint, hover, press, release
        and hit test all read this one function, so they cannot disagree --
        the class of bug this ticket exists to close.

        ponytail: the square is ``pill.height() - 2`` tall, which is centred
        exactly by the integer division below. If a future row height ever
        exceeds what a pill can usefully carry, revisit the sizing here rather
        than letting the lane grow.
        """
        size = max(8, pill.height() - 2)
        left = pill.right() - IMAGE_COPY_INSET - size + 1
        top = pill.top() + (pill.height() - size) // 2
        return QRect(left, top, size, size)

    def _image_copy_rect(self, block, pill):
        """Rect of the Copy control for an image pill.

        T-1403: the pill owns its Copy, so this is the fixed internal lane.
        ``block`` is kept in the signature because the placement search it used
        to delegate to needed it -- nothing else does.
        """
        return self._image_copy_lane_rect(pill)

    def _image_pill_text_rect(self, pill):
        """T-1403: the area the pill's filename is drawn and elided in.

        The Copy lane is reserved here ALWAYS, not only while the icon is
        shown, so revealing Copy cannot reflow the label. The pill is never
        widened to make room: a narrow pill elides the filename harder, which
        is the right trade because stable interaction geometry is primary and
        the filename is secondary.
        """
        lane = self._image_copy_lane_rect(pill)
        reserve = 4 + lane.width() + IMAGE_COPY_GAP
        # A very short pill cannot give the lane half its own width; clamp so
        # the text rect never goes negative and the filename just disappears.
        reserve = min(reserve, max(0, pill.width() // 2 - 4))
        return pill.adjusted(4, 0, -reserve, 0)

    def _image_copy_at(self, pos):
        """(path, rect) for the VISIBLE image Copy control under ``pos``, else
        None.

        T-1337: hover-only. Answers only for the single control the pointer
        currently owns, so an idle document has no clickable copy squares.
        T-1349: same stale-token guard as links.
        """
        if (self._hover_inline_kind == "image"
                and self._hover_inline_copy_rect is not None
                and self._hover_inline_copy_rect.contains(pos)
                and self._inline_hover_still_valid()):
            return self._hover_inline_target, self._hover_inline_copy_rect
        return None


    def image_pill_at(self, pos):
        """(block, match) for the image pill under `pos`, or None.

        Only answers when pills are actually painted (``_image_pills_enabled``);
        otherwise the raw markdown is on screen and there is no pill to hit.
        """
        if not self._image_pills_enabled():
            return None
        block = self._first_visible_block()
        vp_h = self.viewport().height()
        while block is not None and block.isValid():
            if not block.isVisible():
                block = block.next()
                continue
            if self.cursorRect(QTextCursor(block)).top() > vp_h:
                break
            for match in MD_IMAGE_RE.finditer(block.text()):
                if self._image_pill_rect(block, match).contains(pos):
                    return block, match
            block = block.next()
        return None

    @staticmethod
    def _image_url_for(target):
        """``![](...)`` target or rendered path -> QUrl, or None if unusable."""
        raw = str(target or "").strip()
        if not raw:
            return None
        if raw.startswith("http"):
            return QUrl(raw)
        return QUrl.fromLocalFile(raw.replace("file:///", ""))

    def _markdown_image_for(self, path):
        """(block, match) whose image link resolves to ``path``, or None.

        A RENDERED image knows only where its bytes came from. Renaming needs
        the markdown link too, or the file would move and the document would
        keep pointing at the old name. Rather than keep a second geometry
        table in sync with the renderer, the link is recovered from the text.
        """
        wanted = os.path.normcase(os.path.abspath(
            str(path or "").replace("file:///", "")))
        if not wanted:
            return None
        doc = self.document()
        if doc.blockCount() > 2000:
            return None
        block = doc.firstBlock()
        while block.isValid():
            for match in MD_IMAGE_RE.finditer(block.text()):
                target = match.group(1)
                url = self._image_url_for(target)
                if url is None or not url.isLocalFile():
                    continue
                candidate = os.path.normcase(os.path.abspath(
                    url.toLocalFile()))
                if candidate == wanted:
                    return block, match
            block = block.next()
        return None

    def image_hit_at(self, pos):
        """THE image hit test: ``(block, match, url)`` under ``pos``, or None.

        One resolver for both worlds, on purpose. Live Preview collapses the
        markup to a pill (``image_pill_at``, gated on ``_image_pills_enabled``);
        Live Preview and Reading mode also paint the real raster and record its
        rect in ``_rendered_images``. Source View paints NO pill -- the raw
        ``![](...)`` markdown is shown literally there (T-1337 contract) -- so
        in Source View this resolves only through a rendered raster, never a
        pill. These used to be two independent click paths with two different
        gestures, which is how "click to view" ended up meaning Ctrl+click in
        one mode and double-click-to-rename in another.

        ``block``/``match`` are None when the visual could not be tied back to
        a markdown link. Such a hit can still be OPENED; it must never be
        renamed, because there would be no link to move with the file.
        """
        hit = self.image_pill_at(pos)
        if hit is not None:
            block, match = hit
            url = self._image_url_for(match.group(1))
            return None if url is None else (block, match, url)
        for rect, path in (getattr(self, "_rendered_images", None) or ()):
            try:
                if not rect.contains(pos):
                    continue
            except (TypeError, AttributeError):
                continue
            url = self._image_url_for(path)
            if url is None:
                return None
            found = self._markdown_image_for(path) if url.isLocalFile() else None
            if found is not None:
                return found[0], found[1], url
            return None, None, url
        return None

    @staticmethod
    def _image_hit_is_renameable(block, match, url):
        """Only a LOCAL file with a link behind it may be renamed.

        An http image is somebody else's file; a rendered visual with no
        recoverable link would leave the document pointing at a name that no
        longer exists.
        """
        return (block is not None and match is not None
                and url is not None and url.isLocalFile())

    def rename_image_at(self, block, match):
        """Rename the file a pill points at, and the link with it.

        The gesture is Ctrl+LEFT-CLICK (T-1265 C3). It used to be
        double-click, which collided with the one thing a user actually wants
        from an image - looking at it - and meant a plain double-click could
        pop a rename dialog nobody asked for. Plain click now opens the
        viewer; Ctrl+click renames.

        Renaming is worth a gesture at all because the file was written as
        `paste-20260730_140826.png`, which says when it arrived and nothing
        about what it is.
        """
        import os as _os

        from PyQt6.QtCore import QUrl
        from PyQt6.QtWidgets import QInputDialog

        target = match.group(1)
        path = QUrl(target).toLocalFile() if target.startswith("file:") else target
        path = _os.path.normpath(path) if path else ""
        old_name = _os.path.basename(path) or target
        stem, ext = _os.path.splitext(old_name)

        mw = self.main_win
        lang = getattr(mw, "_current_lang", "EN")
        if hasattr(mw, "_increment_focus_lock"):
            mw._increment_focus_lock()      # the window hides on focus loss
        try:
            new_stem, ok = QInputDialog.getText(
                self, tr("Rename image", lang), tr("New name:", lang),
                text=stem)
        finally:
            if hasattr(mw, "_decrement_focus_lock"):
                QTimer.singleShot(300, weak_qt_callback(
                    mw, type(mw)._decrement_focus_lock))
        new_stem = (new_stem or "").strip()
        if not ok or not new_stem or new_stem == stem:
            return False

        # keep the extension unless the user typed one themselves
        new_name = new_stem if _os.path.splitext(new_stem)[1] else new_stem + ext
        new_name = re.sub(r'[\\/:*?"<>|]+', "_", new_name)

        new_path = path
        if path and _os.path.isfile(path):
            from fastprompter.ui.file_container import _unique_dest
            new_path = _unique_dest(_os.path.dirname(path), new_name)
            try:
                _os.rename(path, new_path)
            except OSError:
                logger.exception("could not rename the pasted image")
                return False        # link untouched: it still points at a file

        # the link follows the file, in ONE undo step with it
        new_target = (QUrl.fromLocalFile(new_path).toString()
                      if target.startswith("file:") else new_path)
        cursor = self.textCursor()
        from fastprompter.ui.edit_guard import edit_block
        with edit_block(cursor, self):
            cursor.setPosition(block.position() + match.start(1))
            cursor.setPosition(block.position() + match.end(1),
                               QTextCursor.MoveMode.KeepAnchor)
            cursor.insertText(new_target)
        fc = getattr(mw, "_file_container", None)
        if fc is not None and not sip.isdeleted(fc):
            prev = getattr(mw, "ignore_focus_loss", False)
            mw.ignore_focus_loss = True
            try:
                fc.refresh()
            finally:
                mw.ignore_focus_loss = prev
        return True

    def _code_copy_block_at(self, pos):
        """Return the opening fence block whose copy button contains pos."""
        if self.document().blockCount() > 2000:
            return None
        block = self._first_visible_block()
        vp_h = self.viewport().height()
        while block is not None and block.isValid():
            if not block.isVisible():
                block = block.next()
                continue
            r = self.cursorRect(QTextCursor(block))
            if r.top() > vp_h:
                break
            if block.text().strip().startswith("```") and self._fence_is_opener(block):
                if self._code_copy_rect(block).contains(pos):
                    return block
            block = block.next()
        return None

    def copy_code_block(self, opener_block):
        """Copy the fenced block's content (between the fences) to clipboard."""
        lines = []
        b = opener_block.next()
        while b.isValid():
            if b.text().strip().startswith("```"):
                break
            lines.append(b.text())
            b = b.next()
        QApplication.clipboard().setText("\n".join(lines))
        try:
            self.main_win.play_tick_sound()
        except Exception:
            pass

    def copy_link_at(self, url):
        """Copy a markdown link's URL to the clipboard (its ``(...)`` target)."""
        QApplication.clipboard().setText(str(url))
        self._play_link_feedback()
        return True

    def copy_image_at(self, path):
        """Put the image at ``path`` on the clipboard as pixels + a file URL.

        The same payload the file container's Ctrl+C produces, so a picture
        pasted out of the editor and one pasted out of the silo file list are
        indistinguishable on the receiving side.
        """
        from fastprompter.ui.image_viewer import copy_image_to_clipboard
        if not copy_image_to_clipboard(path):
            return False
        try:
            self.main_win.play_tick_sound()
        except Exception:
            pass
        return True

    # ---- T-1337: one reusable hover-only inline Copy affordance --------

    def _clear_inline_hover(self):
        # T-1349: clearing always kills the grace timer, so a cleared control
        # can never be resurrected by a timeout that was already pending.
        self._stop_inline_hover_grace()
        if self._hover_inline_kind is None:
            return
        self._hover_inline_kind = None
        self._hover_inline_block = -1
        self._hover_inline_target = None
        self._hover_inline_target_rect = None
        self._hover_inline_copy_rect = None
        self._hover_inline_mode = None
        self.viewport().update()

    # ---- T-1349: bounded temporal grace across the dead spatial gap ----

    def _stop_inline_hover_grace(self):
        timer = getattr(self, "_inline_hover_grace_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()

    def _arm_inline_hover_grace(self):
        """Hold the painted control for one bounded interval after the pointer
        leaves its ownership zone.

        Armed ONLY from a genuine leave, and only while a control is actually
        armed -- so ordinary unrelated mouse movement cannot keep a Copy
        alive forever (the timer is never re-armed from the timeout, and a
        leave that lands nowhere with nothing armed does nothing). This is
        temporal hysteresis, not a widened target: the spatial gap between a
        far Copy and its token stays dead for every other feature.
        """
        timer = getattr(self, "_inline_hover_grace_timer", None)
        if timer is None:
            return
        if (self._hover_inline_kind is None
                or self._hover_inline_copy_rect is None
                or not self._inline_hover_still_valid()):
            # Nothing is painted to keep alive -- cleared, or its geometry was
            # nulled by a scroll/resize before the re-resolve. Grace holds a
            # VISIBLE control across a gap; it never invents one.
            self._clear_inline_hover()
            return
        if not timer.isActive():
            timer.start()

    def _on_inline_hover_grace_expired(self):
        if sip.isdeleted(self):
            return
        # The pointer never came back within the interval: the control goes.
        self._clear_inline_hover()

    def _inline_hover_still_valid(self):
        """T-1349: does the armed control still point at a REAL token?

        Grace keeps an already-visible control alive for a quarter second.
        It must never be a licence to act on a token that is gone: an edit
        can delete the link, a preview switch re-renders the markup, and an
        image pill stops existing the moment concealment is off. Anything
        stale is refused at the click, not merely at the paint.
        """
        if self._hover_inline_kind is None or self._hover_inline_target is None:
            return False
        if self._hover_inline_mode != self._preview_mode():
            return False
        doc = self.document()
        if not doc or sip.isdeleted(doc):
            return False
        try:
            block = doc.findBlockByNumber(self._hover_inline_block)
        except Exception:
            return False
        if not block.isValid():
            return False
        target = self._hover_inline_target
        if self._hover_inline_kind == "image":
            if not self._image_pills_enabled():
                return False
            for m in MD_IMAGE_RE.finditer(block.text()):
                url = self._image_url_for(m.group(1))
                if url is None or not url.isLocalFile():
                    continue
                path = os.path.realpath(os.path.abspath(
                    url.toLocalFile()))
                if path == target:
                    return True
            return False
        return any(token.destination == target
                   for token in self._link_tokens(block)
                   if token.kind != "image")

    def _on_preview_mode_changed(self, *_a):
        """T-1349: a view switch re-renders the markup under the pointer, so
        any armed inline control is stale geometry. Drop it instead of letting
        the grace timer hold a control over a document that moved on."""
        if sip.isdeleted(self):
            return
        self._clear_inline_hover()

    def _inline_hover_zone_contains(self, pos):
        """Is ``pos`` inside the CURRENT hover ownership zone?

        T-1339: NARROW bridge, not the bounding union. Ownership is the target
        rect and the Copy rect, each padded by a small connector margin -- just
        enough to cross the gap to an ADJACENT Copy without flicker. The old
        ``target.united(copy)`` made every glyph between a far-placed Copy and
        its target part of link hover ownership (and, when Copy was dropped
        below the row, the whole row); here the span between two non-adjacent
        rects is a dead zone owned by neither, so unrelated prose is never
        swallowed.
        """
        if self._hover_inline_kind is None:
            return False
        tr = self._hover_inline_target_rect
        cr = self._hover_inline_copy_rect
        if tr is None or cr is None:
            return False
        pad = 8
        return (tr.adjusted(-pad, -pad, pad, pad).contains(pos)
                or cr.adjusted(-pad, -pad, pad, pad).contains(pos))

    def _update_inline_hover(self, pos):
        """Resolve the inline Copy target under ``pos`` and (re)arm the one
        reusable hover control. O(tokens in the hovered block).

        Order matters (T-1338 §7/§8, T-1349 §13):
          1. a concrete token (image pill, then link glyph) directly under the
             pointer WINS -- so hovering token B never stays stuck on token
             A's far-right Copy bridge, and geometry is recomputed fresh every
             move (a resize/scroll/font change cannot leave a stale rect);
          2. otherwise, if the pointer is still inside the CURRENT control's
             own rect or the small bridge to it, keep it alive (no flicker);
          3. otherwise START the bounded grace and keep the control painted
             (T-1349). A far-placed Copy is deliberately NOT spatially joined
             to its token, so without time the crossing is impossible;
          4. on grace expiry, clear.

        T-1403 splits step 3/4 by kind: an image Copy is a fixed lane INSIDE
        its own pill, so leaving the pill clears at once and never arms the
        grace timer. Links keep steps 3-4 unchanged.

        Links resolve in every view (copyable wherever they render); image
        pills only where they are painted (``_image_pills_enabled``).
        """
        token = self._inline_token_at(pos)
        if token is not None:
            # T-1494: the Copy affordance is a setting, not a law. With it
            # off, a hovered link shows no control at all.
            if token[0] == "link" and not (
                    self._smart_links_enabled()
                    and self._smart_link_flag("smart_links_copy_hover")):
                self._clear_inline_hover()
                return
            self._stop_inline_hover_grace()
            self._set_inline_hover(*token)
            return
        # T-1403: an image's Copy lane sits INSIDE its pill, so the pointer
        # never has to cross a dead gap to reach it and the temporal grace
        # buys nothing here: leaving the pill hides the control at once. Links
        # still need it -- their Copy really is placed elsewhere.
        if self._hover_inline_kind == "image":
            self._clear_inline_hover()
            return
        if self._inline_hover_zone_contains(pos):
            self._stop_inline_hover_grace()
            return
        self._arm_inline_hover_grace()

    # ---- T-1494: the shared link token index -----------------------------

    def _invalidate_link_tokens(self, *_a):
        """Drop the cached tokens after any edit.

        One signal covers every kind of change (typing, paste, undo, a
        document replacement), so a stale token can never survive an edit.
        """
        self._link_token_cache = {}
        self._link_code_state = {}

    def _link_tokens(self, block):
        """The recognised link tokens of one block.

        The tokens come from the ONE shared authority
        (``fastprompter.core.link_tokens``), so Source, Live Preview, the
        hover Copy control and the context menu all agree on what a link is.
        They are cached per block and dropped on every edit, so a mouse move
        never re-scans the document.
        """
        if block is None or not block.isValid():
            return []
        doc = self.document()
        if doc is None or sip.isdeleted(doc):
            return []
        if doc is not self._link_token_cache_doc:
            self._link_token_cache = {}
            self._link_code_state = {}
            self._link_token_cache_doc = doc
        number = block.blockNumber()
        text = block.text()
        cached = self._link_token_cache.get(number)
        if cached is not None and cached[0] == text:
            return cached[1]
        tokens = tokenize_block(text, in_code=self._block_in_code(block))
        self._link_token_cache[number] = (text, tokens)
        return tokens

    def _block_in_code(self, block):
        """True when the block sits inside a fenced code region.

        The fence state is a property of the document from the top down, so
        it is computed once per block and cached with the tokens.  A block
        that IS a fence line is not itself code; the blocks after it are.
        """
        number = block.blockNumber()
        cached = self._link_code_state.get(number)
        if cached is not None:
            return cached
        doc = self.document()
        in_code = False
        if doc is not None and not sip.isdeleted(doc):
            current = doc.firstBlock()
            while current.isValid() and current.blockNumber() < number:
                self._link_code_state[current.blockNumber()] = in_code
                text = current.text()
                if is_fence_line(text):
                    in_code = (not in_code) if is_fence_closer(text) else True
                current = current.next()
        self._link_code_state[number] = in_code
        return in_code

    def _link_token_at(self, pos):
        """``(token, block)`` for the link under ``pos``, else None.

        The same geometry authority as the hover Copy control, so the thing
        the pointer is over is the thing every action acts on.
        """
        try:
            block = self.cursorForPosition(pos).block()
        except Exception:
            return None
        if not block.isValid():
            return None
        for token in self._link_tokens(block):
            if token.kind == "image":
                continue
            for frag in self._link_glyph_rects(block, token.span):
                if frag.contains(pos):
                    return token, block
        return None

    # ---- T-1494: link settings -------------------------------------------

    def _smart_link_flag(self, key, default="True"):
        """A Smart Links setting, read from the one settings authority."""
        data = getattr(getattr(self, "main_win", None), "data", None)
        if not isinstance(data, dict):
            return default == "True"
        return str(data.get(key, default)) == "True"

    def _smart_links_enabled(self):
        """The master switch: are the Smart Links affordances on at all?

        T-1494: "Automatic link detection" gates the whole feature -- the
        hover Copy, the destination tooltip, the Source click-to-open and
        the link context menu.  Plain text editing, and the Markdown links
        Live Preview has always rendered, are untouched by it.
        """
        return self._smart_link_flag("smart_links_enabled")

    def _source_link_click_mode(self):
        """``"Single-click"`` or ``"Ctrl+Click"`` -- the Source-view gesture."""
        data = getattr(getattr(self, "main_win", None), "data", None)
        if not isinstance(data, dict):
            return "Single-click"
        return str(data.get("source_link_click", "Single-click"))

    # ---- T-1494: link actions --------------------------------------------

    def _play_link_feedback(self):
        """The short confirmation sound of a link action, when it is on."""
        if not self._smart_link_flag("smart_links_feedback"):
            return
        try:
            self.main_win.play_tick_sound()
        except Exception:
            pass

    def copy_markdown_link_at(self, token):
        """Copy ``[label](destination)`` for a recognised link."""
        label = token.label or token.destination
        QApplication.clipboard().setText(f"[{label}]({token.destination})")
        self._play_link_feedback()
        return True

    def copy_link_text_at(self, token):
        """Copy the visible text of a recognised link."""
        QApplication.clipboard().setText(token.label or token.destination)
        self._play_link_feedback()
        return True

    def edit_link_at(self, token, block=None):
        """Edit a Markdown link's destination in place."""
        from PyQt6.QtWidgets import QInputDialog, QLineEdit

        lang = getattr(getattr(self, "main_win", None), "_current_lang", "EN")
        if block is None:
            return False
        new_value, ok = QInputDialog.getText(
            self, tr("Edit Link", lang), tr("Link destination:", lang),
            QLineEdit.EchoMode.Normal, token.destination)
        if not ok:
            return False
        new_value = new_value.strip()
        if not new_value or new_value == token.destination:
            return False
        cursor = QTextCursor(block)
        cursor.setPosition(block.position() + token.target_span[0])
        cursor.setPosition(block.position() + token.target_span[1],
                           QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(new_value)
        return True

    def _add_link_menu(self, menu, token, block, lang):
        """Context actions for one recognised link.

        Returns True when the "Open Containing Folder" action was added, so
        the caller can skip the older anchor-based copy of that action.
        """
        folder_offered = False
        url = self._safe_link_url(QUrl(token.normalized))
        if url is not None:
            menu.addAction(
                tr("Open Link", lang),
                lambda _c=False, u=url: VaultTextEdit.authorize_and_open_url(
                    u, self, lang))
        menu.addAction(
            tr("Copy Link", lang),
            lambda _c=False, d=token.destination: self.copy_link_at(d))
        menu.addAction(
            tr("Copy Markdown Link", lang),
            lambda _c=False, t=token: self.copy_markdown_link_at(t))
        menu.addAction(
            tr("Copy Link Text", lang),
            lambda _c=False, t=token: self.copy_link_text_at(t))
        if url is not None and url.isLocalFile():
            menu.addAction(
                tr("Open Containing Folder", lang),
                lambda _c=False, u=url: self.open_containing_folder(u))
            folder_offered = True
        if token.kind == "markdown":
            menu.addAction(
                tr("Edit Link…", lang),
                lambda _c=False, t=token, b=block: self.edit_link_at(t, b))
        menu.addSeparator()
        return folder_offered

    def _open_link_if_click(self, event):
        """Open the link under a click that the surface is allowed to open.

        The press is NOT swallowed, so a drag that starts on a link still
        selects text and ordinary editing keeps working.  The release
        decides: left button, the gesture the user asked for, the pointer
        barely moved, nothing got selected, and the pointer is still over
        the SAME token.

        Live Preview always opens on a plain click.  Source view follows the
        configured mode (Single-click or Ctrl+Click).  Alt+click is the
        explicit "put the caret inside the link" gesture and never opens
        anything.
        """
        pending = getattr(self, "_source_link_press", None)
        self._source_link_press = None
        if pending is None:
            return False
        if not self._smart_links_enabled():
            return False
        surface = self._preview_mode()
        if surface not in ("Source View", "Live Preview"):
            return False
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        mods = event.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        if surface == "Live Preview":
            if ctrl or alt or shift:
                return False
        else:
            mode = self._source_link_click_mode()
            if mode == "Single-click":
                # Alt+click is the explicit "put the caret here" gesture, so
                # it never opens anything.
                if ctrl or alt or shift:
                    return False
            elif mode == "Ctrl+Click":
                if not ctrl or alt or shift:
                    return False
            else:
                return False
        if self.textCursor().hasSelection():
            return False
        token, press_pos = pending
        if (event.pos() - press_pos).manhattanLength() \
                > QApplication.startDragDistance():
            return False
        current = self._link_token_at(event.pos())
        if current is None or current[0].span != token.span:
            return False
        url = self._safe_link_url(QUrl(token.normalized))
        if url is None:
            return False
        lang = getattr(getattr(self, "main_win", None), "_current_lang", "EN")
        VaultTextEdit.authorize_and_open_url(url, self, lang)
        return True

    def _inline_token_at(self, pos):
        """(kind, target, target_rect, copy_rect) for the image pill or link
        glyph directly under ``pos``, else None. Pills are checked first: a
        pill visually replaces its markup, so a pointer on it means the image,
        not the concealed link-shaped markup inside."""
        try:
            block = self.cursorForPosition(pos).block()
        except Exception:
            return None
        if not block.isValid():
            return None
        text = block.text()
        if self._image_pills_enabled():
            for m in MD_IMAGE_RE.finditer(text):
                pill = self._image_pill_rect(block, m)
                if pill.contains(pos):
                    url = self._image_url_for(m.group(1))
                    if url is not None and url.isLocalFile():
                        path = os.path.realpath(os.path.abspath(
                            url.toLocalFile()))
                        return ("image", block, path, pill,
                                self._image_copy_lane_rect(pill))
        for token in self._link_tokens(block):
            if token.kind == "image":
                continue
            for frag in self._link_glyph_rects(block, token.span):
                if frag.contains(pos):
                    # anchor Copy to the ACTUAL visual fragment hovered, so a
                    # wrapped link's row-2 hover puts Copy on row 2 (T-1339).
                    return ("link", block, token.destination, frag,
                            self._inline_copy_rect(block, frag))
        return None

    def _set_inline_hover(self, kind, block, target, target_rect, copy_rect):
        changed = (self._hover_inline_kind != kind
                   or self._hover_inline_target != target
                   or self._hover_inline_copy_rect != copy_rect)
        self._hover_inline_kind = kind
        self._hover_inline_block = block.blockNumber()
        self._hover_inline_target = target
        self._hover_inline_target_rect = target_rect
        self._hover_inline_copy_rect = copy_rect
        self._hover_inline_mode = self._preview_mode()
        if changed:
            self.viewport().update()

    def _interactive_target_at(self, pos):
        """W2-006/PERF-006: ONE visible-block walk answering every hover
        target. Returns True when ``pos`` hits a checkbox, timestamp glyph,
        fold anchor, code-copy button, or the current inline hover Copy
        control.

        The four features used to run four independent visible-region walks
        per qualifying pointer movement; the geometry question is the same,
        so it is answered once here. Click handlers keep their specific
        helpers (clicks are not high-frequency).
        """
        # T-1337: the inline Copy control is derived from hover state, not by
        # scanning every visible image on each mouse move -- one rect check.
        if (self._hover_inline_copy_rect is not None
                and self._hover_inline_copy_rect.contains(pos)):
            return True
        doc = self.document()
        if not doc or sip.isdeleted(doc):
            return False
        try:
            block = self._first_visible_block()
            vp_h = self.viewport().height()
        except Exception:
            return False
        if not block:
            return False
        big = doc.blockCount() > 2000
        check_cb = self._doc_has_checkbox
        while block is not None and block.isValid():
            if not block.isVisible():
                block = block.next()
                continue
            r = self.cursorRect(QTextCursor(block))
            if r.top() > vp_h:
                break
            g = self._ts_glyph_rect(block)
            if g is not None and g.contains(pos):
                return True
            if check_cb and r.bottom() >= 0 and self._checkbox_hit_in_block(block, pos):
                return True
            if not big:
                if self._is_fold_anchor(block) and self._fold_rect(block).contains(pos):
                    return True
                if (block.text().strip().startswith("```")
                        and self._fence_is_opener(block)
                        and self._code_copy_rect(block).contains(pos)):
                    return True
                pack_rect = self._silo_bundle_rect(block)
                if pack_rect is not None and pack_rect.contains(pos):
                    return True
            block = block.next()
        return False

    def _checkbox_hit_in_block(self, block, pos):
        """W2-006 helper: does ``pos`` hit THIS block's task checkbox?

        The guard is PER BLOCK, not around the whole walk. It used to wrap
        the entire loop, so one block that upset the layout maths aborted
        the scan and every checkbox below it became unclickable - measured:
        a single raising block made the third checkbox in a three-line
        document impossible to hit. A bad block is skipped now; the ones
        after it still answer.
        """
        try:
            text = block.text()
            stripped = text.lstrip()
            indent = len(text) - len(stripped)
            if stripped.startswith(("[ ] ", "[x] ", "[X] ")):
                cursor = QTextCursor(block)
                cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock)
                cursor.movePosition(QTextCursor.MoveOperation.Right,
                                    QTextCursor.MoveMode.MoveAnchor, indent)
                r_start = self.cursorRect(cursor)
                cursor.movePosition(QTextCursor.MoveOperation.Right,
                                    QTextCursor.MoveMode.MoveAnchor, 4)
                r_end = self.cursorRect(cursor)
                b_w = int(r_end.x() - r_start.x())
                # A wrapped line can put the closing bracket on the
                # next visual row, which makes the width negative and
                # QRect.contains() false for every point - the
                # checkbox would simply stop responding. Fall back to
                # the line height, which is close enough to the glyph
                # box to stay clickable.
                if b_w <= 0:
                    b_w = int(r_start.height())
                if QRect(int(r_start.x()), int(r_start.top()),
                         b_w, int(r_start.height())).contains(pos):
                    return True
        except Exception as exc:
            logger.debug("checkbox hit test skipped block %s: %s",
                         block.blockNumber(), exc)
        return False

    def _checkbox_at_pos(self, pos):
        """Which checkbox, if any, is under this viewport point."""
        if not self._doc_has_checkbox:
            return None
        doc = self.document()
        if not doc:
            return None
        try:
            vp_h = self.viewport().height()
            block = self._first_visible_block()
        except Exception as exc:
            logger.debug("checkbox hit test could not start: %s", exc)
            return None
        if not block:
            return None

        while block.isValid():
            r = self.cursorRect(QTextCursor(block))
            if r.top() > vp_h:
                break
            if r.bottom() >= 0 and self._checkbox_hit_in_block(block, pos):
                return block
            block = block.next()
        return None

    @staticmethod
    def strip_strike(text):
        """Remove every layer of ~~…~~ wrapping.

        Loops instead of stripping once: a naive wrap/unwrap pair can leave
        text like ``~~~~done~~~~`` behind, and one pass would only peel the
        outer layer, so the tildes accumulate a little more each toggle.
        """
        s = text
        while len(s) >= 4 and s.startswith("~~") and s.endswith("~~"):
            inner = s[2:-2]
            # Peel only when what's left is either clean, or itself a
            # well-formed wrapper (the "~~~~x~~~~" over-wrap case). Bail on
            # stray tildes — "~~a~~ and ~~b~~" is two spans, not one wrap,
            # and unwrapping it would corrupt the line.
            if "~~" in inner and not (
                len(inner) >= 4 and inner.startswith("~~") and inner.endswith("~~")
            ):
                break
            s = inner
        return s

    @classmethod
    def wrap_strike(cls, text):
        """Wrap in ~~…~~ exactly once, whatever state it starts in."""
        inner = cls.strip_strike(text)
        if not inner.strip():
            return inner  # never strike an empty line into "~~~~"
        # a stray unbalanced "~~" would fuse with ours into "~~~~"
        if "~~" in inner:
            return inner
        return f"~~{inner}~~"

    def _toggle_single_line(self, block):
        """Cycle one line: plain -> checked+struck -> unchecked -> plain."""
        try:
            text = block.text()
            stripped = text.lstrip()
            indent = text[:len(text) - len(stripped)]
            if stripped.startswith("[x] ") or stripped.startswith("[X] "):
                # checked -> unchecked, drop the strikethrough
                new_text = f"{indent}[ ] {self.strip_strike(stripped[4:])}"
            elif stripped.startswith("[ ] "):
                # unchecked -> no checkbox at all (3rd click returns to plain)
                new_text = f"{indent}{self.strip_strike(stripped[4:])}"
            elif stripped:
                # plain -> checked AND struck in one go
                new_text = f"{indent}[x] {self.wrap_strike(stripped)}"
            else:
                return
            bcursor = QTextCursor(block)
            bcursor.movePosition(QTextCursor.MoveOperation.StartOfBlock)
            bcursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
            bcursor.insertText(new_text)
            # Clicking a checkbox in the text made NO sound at all, and
            # everywhere that did make one asked for "tick" in both
            # directions — so un-ticking sounded exactly like ticking.
            mw = getattr(self, "main_win", None)
            if mw is not None and hasattr(mw, "play_tick_sound"):
                mw.play_tick_sound(new_text.lstrip().startswith(("[x] ", "[X] ")))
        except Exception as e:
            logger.debug(f"checkbox toggle error: {e}")

    _RE_ORDERED = re.compile(r"^(\s*)(\d+)\.(\s)")

    def _delete_line_smart(self, block):
        """Delete the line under the cursor, then keep any surrounding
        ordered list sequential. Bullet/checkbox lists need no renumber, so
        the plain block removal already leaves them well-formed."""
        try:
            doc = self.document()
            was_ordered = self._RE_ORDERED.match(block.text())
            # Anchor the renumber to the previous block: it survives the
            # deletion and its next sibling becomes the new run head.
            prev_no = block.previous().blockNumber() if block.previous().isValid() else -1
            start_pos = block.position()
            end_pos = start_pos + len(block.text())
            nxt, prev = block.next(), block.previous()
            cursor = QTextCursor(doc)
            with edit_block(cursor, self):
                # Take exactly one paragraph separator with the line so no
                # blank gap survives: the trailing one when a block follows,
                # otherwise the leading one (last block).
                if nxt.isValid():
                    cursor.setPosition(start_pos)
                    cursor.setPosition(nxt.position(), QTextCursor.MoveMode.KeepAnchor)
                elif prev.isValid():
                    cursor.setPosition(start_pos - 1)
                    cursor.setPosition(end_pos, QTextCursor.MoveMode.KeepAnchor)
                else:
                    cursor.setPosition(start_pos)
                    cursor.setPosition(end_pos, QTextCursor.MoveMode.KeepAnchor)
                cursor.removeSelectedText()
                if was_ordered:
                    start = doc.findBlockByNumber(prev_no + 1) if prev_no >= 0 else doc.firstBlock()
                    self._renumber_ordered_run(start)
        except Exception as e:
            logger.debug(f"smart line delete error: {e}")

    def _renumber_ordered_run(self, start_block):
        """Rewrite the contiguous ordered-list run containing ``start_block``
        as 1., 2., 3., ... at each item's own indent. Walks back to the true
        head first so a mid-run start still fixes the whole run."""
        block = start_block
        if not block.isValid() or not self._RE_ORDERED.match(block.text()):
            return
        # rewind to the first item of the run
        while block.previous().isValid() and self._RE_ORDERED.match(block.previous().text()):
            block = block.previous()
        n = 1
        while block.isValid():
            m = self._RE_ORDERED.match(block.text())
            if not m:
                break
            want = f"{m.group(1)}{n}.{m.group(3)}"
            have = block.text()[:m.end()]
            if want != have:
                bc = QTextCursor(block)
                bc.movePosition(QTextCursor.MoveOperation.StartOfBlock)
                bc.setPosition(block.position() + m.end(),
                               QTextCursor.MoveMode.KeepAnchor)
                bc.insertText(want)
            n += 1
            block = block.next()

    def _set_line_mark(self, block):
        """Strict toggle of the colored line mark on ``block``.

        Unmarked -> a random palette colour; marked -> OFF. The second click
        NEVER re-rolls the colour (remove, then apply again for a new one).
        Marks ride in the low userState byte, so queue/fold bits survive;
        text is never touched. The caller decides whether to accept the
        mouse event.
        """
        if block is None or not block.isValid():
            return
        state = max(0, block.userState())
        mark = state & 0xFF
        if mark:
            new_mark = 0                       # marked -> remove, strict
        else:
            new_mark = random.choice(_RANDOM_MARK_IDS)
        block.setUserState((state & ~0xFF) | new_mark)
        self.line_number_area.update()
        self._invalidate_view_metadata()
        self.main_win.save_line_marks()

    def _ensure_line_marks_visible(self):
        """Turn line-mark visibility ON if it is currently off.

        An explicit mark request must never create an INVISIBLE mark: the
        toggle goes through the settings checkbox's own callback (blocked
        signal, we set the state and drive the callback directly) so the
        settings UI, gutter geometry and the persisted value all agree.
        Returns True when the setting was flipped here.
        """
        if self.main_win.data.get("line_marks", "False") == "True":
            return False
        self.main_win.data["line_marks"] = "True"
        cb = getattr(self.main_win, "cb_line_marks", None)
        if cb is not None:
            from PyQt6.QtCore import QSignalBlocker
            with QSignalBlocker(cb):
                cb.setChecked(True)          # UI mirrors without re-firing
            cb.toggled.emit(True)            # run the builder's own callback
        self.update_line_number_area_width()
        self.line_number_area.update()
        return True

    def mouseDoubleClickEvent(self, event):
        """Double-click an image pill to rename the file it points at.

        Anywhere else this is the normal word-select, so the gesture costs
        nothing: a pill is not text you would double-click to select.
        The second press of a Ctrl+triple-click arrives here, so the press
        counter is bumped here too (the third press lands in mousePressEvent).
        """
        if event.button() == Qt.MouseButton.MiddleButton:
            # Ctrl+Middle deletes a line; the second press of a fast double
            # middle-click must not delete a SECOND line. Swallow it -- one
            # gesture, one line. Other middle-click gestures still route to the
            # press handler as before.
            if event.modifiers() == Qt.KeyboardModifier.ControlModifier:
                event.accept()
                return
            self.mousePressEvent(event)
            return
        if (not sip.isdeleted(self)
                and event.button() == Qt.MouseButton.LeftButton):
            if not getattr(self, "_in_mouse_gesture", False) and not getattr(self, "_suppress_interaction_recording", False):
                self._mouse_gesture_pre_state = self._capture_cursor_state()
                doc = self.document()
                self._mouse_gesture_doc_rev = doc.revision() if doc else -1
                self._mouse_gesture_undo_steps = doc.availableUndoSteps() if doc else -1
                self._in_mouse_gesture = True
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self._ctrl_click_bump(event.pos())
            if self.image_hit_at(event.pos()) is not None:
                # T-1265 C3: SWALLOWED, not acted on. The first press of this
                # sequence already opened the viewer (or renamed, on Ctrl), so
                # doing anything here would open a second viewer or a second
                # rename dialog. Double-click is no longer a rename gesture.
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def _handle_image_click(self, event, block, match, url):
        """Plain click -> view. Ctrl+click -> rename. Ctrl+Shift -> folder.

        Returns True when the click was consumed. Anything else (Shift alone,
        Alt, an unhandled combination) falls through to the normal handling
        rather than being silently eaten.
        """
        mods = event.modifiers()
        ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        alt = bool(mods & Qt.KeyboardModifier.AltModifier)
        if alt or (shift and not ctrl):
            return False

        # Live Preview records a link under the press and opens it on RELEASE.
        # Leaving that armed would open the same image a second time.
        self._pending_link = None

        if ctrl and shift:
            if url.isLocalFile():
                self.open_containing_folder(url)
                self._suppress_context_menu = True
                return True
            return False
        if ctrl:
            if not self._image_hit_is_renameable(block, match, url):
                # An http image, or a visual with no recoverable link: there is
                # nothing local to rename, and inventing a target would be
                # worse than doing nothing.
                return True
            self.rename_image_at(block, match)
            return True
        VaultTextEdit.authorize_and_open_url(
            url, self, getattr(self.main_win, "_current_lang", "EN"))
        return True

    def mouseTripleClickEvent(self, event):
        """Ctrl+triple-click on a word clears all pinned selections."""
        if (not sip.isdeleted(self)
                and event.button() == Qt.MouseButton.LeftButton
                and event.modifiers() & Qt.KeyboardModifier.ControlModifier
                and getattr(self, "_pinned_cursors", None)):
            self._clear_pinned_selections()
            event.accept()
            return
        # QTextEdit has no mouseTripleClickEvent — Qt reports the third press
        # as an ordinary press. The method is kept because the suite drives it
        # directly, so the super() call has to tolerate its absence.
        parent = getattr(super(), "mouseTripleClickEvent", None)
        if callable(parent):
            parent(event)
        else:
            event.accept()

    def mousePressEvent(self, event):
        if sip.isdeleted(self):
            return
        if (event.button() == Qt.MouseButton.LeftButton
                and not getattr(self, "_suppress_interaction_recording", False)):
            self._mouse_gesture_pre_state = self._capture_cursor_state()
            doc = self.document()
            self._mouse_gesture_doc_rev = doc.revision() if doc else -1
            self._mouse_gesture_undo_steps = doc.availableUndoSteps() if doc else -1
            self._in_mouse_gesture = True
        try:
            # Live Preview: remember a link under the press (open is deferred to
            # release, so a drag/selection that starts on a link still works).
            self._record_pending_link(event)
            # T-1494: both editing surfaces record the link under the press;
            # the release decides whether it was a click or a drag.
            self._source_link_press = None
            if event.button() == Qt.MouseButton.LeftButton:
                hit = self._link_token_at(event.pos())
                if hit is not None:
                    self._source_link_press = (hit[0], QPoint(event.pos()))
            if event.button() == Qt.MouseButton.LeftButton:
                # T-1337: resolve the hover Copy control from the PRESS point
                # first, so a direct click on it (no prior move) still hits.
                self._update_inline_hover(event.pos())
                link_copy = self._link_copy_at(event.pos())
                if link_copy is not None:
                    self._pending_link = None
                    # T-1494: a press on the Copy control must never open the
                    # link underneath it.
                    self._source_link_press = None
                    self._link_copy_pressed = link_copy[0]
                    self.viewport().update()
                    event.accept()
                    return
                # The image Copy control is hover-only; ask it BEFORE the pill
                # so a press on it copies and never opens the viewer.
                image_copy = self._image_copy_at(event.pos())
                if image_copy is not None:
                    self._image_copy_pressed = image_copy[0]
                    self.viewport().update()
                    event.accept()
                    return
                fold_block = self._fold_block_at(event.pos())
                if fold_block is not None:
                    self._fold_pressed_block = fold_block.blockNumber()
                    self.viewport().update()
                    event.accept()
                    return
                code_block = self._code_copy_block_at(event.pos())
                if code_block is not None:
                    self._copy_pressed_block = code_block.blockNumber()
                    self.viewport().update()
                    event.accept()
                    return
                ts_block = self._ts_glyph_block_at(event.pos())
                if ts_block is not None:
                    # show the pushed state; the action fires on release
                    self._ts_pressed_block = ts_block.blockNumber()
                    self.viewport().update()
                    event.accept()
                    return
                pack_block = self._silo_bundle_block_at(event.pos())
                if pack_block is not None:
                    self._silo_bundle_pressed_block = pack_block.blockNumber()
                    # Modifiers are read HERE, at press (T-1411 § 2). Reading at
                    # release would let modifiers pressed during drag pick wrong action.
                    mods = event.modifiers()
                    has_ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
                    has_shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
                    has_alt = bool(mods & Qt.KeyboardModifier.AltModifier)
                    if has_ctrl and has_shift:
                        self._silo_bundle_pressed_mode = "copy_last"
                    elif has_alt:
                        self._silo_bundle_pressed_mode = "open_last_folder"
                    elif has_ctrl:
                        self._silo_bundle_pressed_mode = "force_repack"
                    elif has_shift:
                        self._silo_bundle_pressed_mode = "with_options"
                    else:
                        self._silo_bundle_pressed_mode = "quick_pack"
                    self._silo_bundle_pressed_shift = (self._silo_bundle_pressed_mode == "with_options")
                    self.viewport().update()
                    event.accept()
                    return
                cb_block = self._checkbox_at_pos(event.pos())
                if cb_block:
                    self._toggle_single_line(cb_block)
                    event.accept()
                    return

                # T-1265 C3: an image is a VISUAL CONTROL, like the fold arrow
                # and the copy button above it, so it answers an ordinary
                # click. Ctrl+click renames it. This is deliberately an
                # exception to the Source-mode "links need Ctrl" rule: that
                # rule protects arbitrary hrefs, and it still does -- opening
                # goes through authorize_and_open_url, the ONE router, which
                # decodes rasters internally and still demands confirmation
                # before any local file reaches the shell.
                image_hit = self.image_hit_at(event.pos())
                if image_hit is not None:
                    handled = self._handle_image_click(event, *image_hit)
                    if handled:
                        event.accept()
                        return
            
            mods = event.modifiers()
            
            # Check for image stub clicks
            if mods & Qt.KeyboardModifier.ControlModifier:
                img_path = None
                for rect, path in getattr(self, "_rendered_images", []):
                    if rect.contains(event.pos()):
                        img_path = path
                        break
                
                if img_path:
                    url = QUrl(img_path) if img_path.startswith("http") else QUrl.fromLocalFile(img_path.replace("file:///", ""))
                    wants_folder = (event.button() == Qt.MouseButton.RightButton or bool(mods & Qt.KeyboardModifier.ShiftModifier))
                    if wants_folder and url.isLocalFile():
                        self.open_containing_folder(url)
                        self._suppress_context_menu = True
                    elif event.button() == Qt.MouseButton.LeftButton:
                        VaultTextEdit.authorize_and_open_url(url, self, getattr(self.main_win, '_current_lang', 'EN'))
                    else:
                        return
                    event.accept()
                    return
            if (mods & Qt.KeyboardModifier.ControlModifier
                    and event.button() == Qt.MouseButton.LeftButton):
                tag = self.hashtag_at(event.pos())
                if tag:
                    self.main_win.open_hashtag_dialog(tag)
                    event.accept()
                    return
            if mods & Qt.KeyboardModifier.ControlModifier:
                url = self._safe_link_url(self.anchor_url_at(event.pos()))
                if url is not None:
                    wants_folder = (
                        event.button() == Qt.MouseButton.RightButton
                        or bool(mods & Qt.KeyboardModifier.ShiftModifier))
                    if wants_folder and url.isLocalFile():
                        self.open_containing_folder(url)
                        self._suppress_context_menu = True
                    elif event.button() == Qt.MouseButton.LeftButton:
                        VaultTextEdit.authorize_and_open_url(url, self, getattr(self.main_win, '_current_lang', 'EN'))
                    else:
                        return      # Ctrl+right on a web link: let the menu open
                    event.accept()
                    return
        except Exception:
            self._fold_pressed_block = None
            self._copy_pressed_block = None
            self._image_copy_pressed = None
            self._link_copy_pressed = None
            self._ts_pressed_block = None
            self._silo_bundle_pressed_block = None
            self._silo_bundle_pressed_mode = None
            logger.exception("mouse press handling failed at %s", event.pos())
        _line_drag_mods = (Qt.KeyboardModifier.ControlModifier
                           | Qt.KeyboardModifier.ShiftModifier)
        if (event.button() == Qt.MouseButton.LeftButton
                and (event.modifiers() & _line_drag_mods) == _line_drag_mods):
            self._cancel_line_drag()
            cursor = self.textCursor()
            click_pos = self.cursorForPosition(event.pos()).position()
            if cursor.hasSelection() and cursor.selectionStart() <= click_pos <= cursor.selectionEnd():
                start = self.document().findBlock(cursor.selectionStart()).blockNumber()
                end = self.document().findBlock(cursor.selectionEnd()).blockNumber()
                self._line_drag_source_block = (start, end)
            else:
                blk = self.cursorForPosition(event.pos()).block().blockNumber()
                self._line_drag_source_block = (blk, blk)
            self._line_drag_press_pos = event.pos()
            self._line_drag_active = False
            self._line_drag_hover_block = None
            event.accept()
            return
        # T-1494: in Source view with the Ctrl+Click gesture selected, a
        # Ctrl+click ON A LINK is a link action. Every other word keeps the
        # Ctrl+click word-pin gesture, so the two never fight over the same
        # click: the link is the more specific target.
        if (event.button() == Qt.MouseButton.LeftButton
                and event.modifiers() == Qt.KeyboardModifier.ControlModifier
                and self._preview_mode() == "Source View"
                and self._smart_links_enabled()
                and self._source_link_click_mode() == "Ctrl+Click"):
            hit = self._link_token_at(event.pos())
            if hit is not None:
                self._source_link_press = (hit[0], QPoint(event.pos()))
                event.accept()
                return
        # exact match, so Ctrl+Shift doesn't also fire the bullet toggle
        if event.button() == Qt.MouseButton.LeftButton and event.modifiers() == Qt.KeyboardModifier.ControlModifier:
            # Plain Ctrl+click on a word pins it as a persistent selection
            # (toggle off with the same gesture). Bullet/list lines keep the
            # old Ctrl+click behaviour — toggling the bullet — so the two do
            # not fight over the same click.
            # Ctrl+triple-click on any word clears all pinned selections.
            blk = self.cursorForPosition(event.pos()).block()
            is_list_line = blk.isValid() and bool(
                re.match(r'^\s*(?:[-*•]|\d+[.)])\s+', blk.text()))
            if not is_list_line:
                count = self._ctrl_click_bump(event.pos())
                if count >= 3:
                    self._clear_pinned_selections()
                else:
                    self._toggle_pinned_selection(event.pos())
                event.accept()
                return
            super().mousePressEvent(event)
            cursor = self.textCursor()
            with edit_block(cursor, self):
                cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock)
                cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
                line = cursor.selectedText()
                if re.match(r'^\s*\u2022\s*', line):
                    new_line = re.sub(r'^(\s*)\u2022\s*', r'\1- ', line)
                elif re.match(r'^\s*-\s+', line):
                    # NB: non-raw string \u2014 \u escapes are valid in a regex
                    # *pattern* but not in an re.sub *replacement template*,
                    # where they raise "bad escape \u" and crash the app.
                    new_line = re.sub(r'^(\s*)-\s+', '\\1\u2022 ', line)
                else:
                    new_line = None
                if new_line is not None:
                    cursor.insertText(new_line)
            event.accept()
            return
        if event.button() == Qt.MouseButton.MiddleButton:
            if event.modifiers() == Qt.KeyboardModifier.AltModifier:
                cursor = self.textCursor()
                if not cursor.hasSelection():
                    cursor.setPosition(self.cursorForPosition(event.pos()).position())
                
                with edit_block(cursor, self):
                    start_block = self.document().findBlock(cursor.selectionStart())
                    end_block = self.document().findBlock(cursor.selectionEnd())
                    
                    b = start_block
                    while b.isValid() and b.blockNumber() <= end_block.blockNumber():
                        text = b.text()
                        if text.strip():
                            if not re.match(r'^\s*[-*•]\s+', text):
                                c = QTextCursor(b)
                                c.movePosition(QTextCursor.MoveOperation.StartOfBlock)
                                m = re.match(r'^(\s*)', text)
                                ind = m.group(1) if m else ""
                                c.setPosition(b.position() + len(ind))
                                c.insertText("• ")
                        b = b.next()
                self.main_win.mark_dirty()
                event.accept()
                return

            block = self.cursorForPosition(event.pos()).block()
            if event.modifiers() == (Qt.KeyboardModifier.ControlModifier
                                     | Qt.KeyboardModifier.ShiftModifier):
                return                       # Ctrl+Shift+MB: unbound, no text change
            if event.modifiers() == Qt.KeyboardModifier.ControlModifier:
                # Ctrl+Middle deletes the whole line under the pointer -- from
                # anywhere on the line, no need to hit the gutter. The colored
                # line mark is still reachable by clicking the gutter box (see
                # line_number_area_mouse_press_event). A double middle-click is
                # guarded in mouseDoubleClickEvent so one gesture removes one
                # line, never two.
                if block.isValid():
                    self._delete_line_smart(block)
                    self.main_win.mark_dirty()
                event.accept()
                return
            # Plain middle-click a line cycles it: plain -> checked+struck ->
            # unchecked -> plain. (This used to clear the whole silo, which
            # was a lot of destruction for a stray scroll-wheel press.)
            if block.isValid() and block.text().strip():
                self._toggle_single_line(block)
                self.main_win.mark_dirty()
            event.accept()
            return
        if event.button() == Qt.MouseButton.RightButton:
            self._right_drag_start = event.globalPosition().toPoint()
            self._dragged = False
        super().mousePressEvent(event)

    def _move_lines(self, start_num, end_num, target_num):
        """Line-blocking drop: move a block of lines to a new position.

        The dragged range lands AFTER the drop line when dragged down and
        BEFORE it when dragged up, which is what the drop indicator draws.
        Rich content (bold, checkboxes, image pills) survives the trip: the
        lines travel as a QTextDocumentFragment, not as plain text.
        """
        if start_num > end_num:
            start_num, end_num = end_num, start_num
        if start_num <= target_num <= end_num:
            return  # target is inside the dragged range

        doc = self.document()
        if not (0 <= start_num and end_num < doc.blockCount() and 0 <= target_num < doc.blockCount()):
            return

        start_block = doc.findBlockByNumber(start_num)
        end_block = doc.findBlockByNumber(end_num)
        if not start_block.isValid() or not end_block.isValid():
            return

        count = end_num - start_num + 1
        last_num = doc.blockCount() - 1

        cursor = self.textCursor()
        with edit_block(cursor, self):
            cursor.setPosition(start_block.position())
            # length() counts the block separator, so -1 lands on end-of-block
            cursor.setPosition(end_block.position() + end_block.length() - 1,
                               QTextCursor.MoveMode.KeepAnchor)
            fragment = cursor.selection()

            # Swallow exactly ONE newline with the lines, or the move leaves a
            # blank line where they were. Prefer the one after; at the end of
            # the document there is none, so take the one before instead.
            if end_num < last_num:
                cursor.setPosition(cursor.position() + 1, QTextCursor.MoveMode.KeepAnchor)
            elif start_num > 0:
                sel_end = cursor.position()
                cursor.setPosition(start_block.position() - 1)
                cursor.setPosition(sel_end, QTextCursor.MoveMode.KeepAnchor)
            cursor.removeSelectedText()

            # Blocks after the removed range shifted down by `count`
            new_target = target_num if target_num < start_num else target_num - count
            target_block = doc.findBlockByNumber(new_target)
            if not target_block.isValid():
                target_block = doc.lastBlock()

            cursor.setPosition(target_block.position())
            if target_num > end_num:
                cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock)
                cursor.insertText("\n")
                cursor.insertFragment(fragment)
            else:
                cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock)
                cursor.insertFragment(fragment)
                cursor.insertText("\n")

    def mouseReleaseEvent(self, event):
        line_drag_source = getattr(self, "_line_drag_source_block", None)
        if getattr(self, "_in_mouse_gesture", False) and (
            line_drag_source is not None
            or getattr(self, "_fold_pressed_block", None) is not None
            or getattr(self, "_link_copy_pressed", None) is not None
            or getattr(self, "_image_copy_pressed", None) is not None
            or getattr(self, "_copy_pressed_block", None) is not None
            or getattr(self, "_ts_pressed_block", None) is not None
            or getattr(self, "_silo_bundle_pressed_block", None) is not None
        ):
            self._in_mouse_gesture = False
            self._mouse_gesture_pre_state = None
        if line_drag_source is not None and event.button() == Qt.MouseButton.LeftButton:
            was_active = getattr(self, "_line_drag_active", False)
            hover = getattr(self, "_line_drag_hover_block", None)
            
            start_num, end_num = line_drag_source
            self._cancel_line_drag()
            
            if was_active and hover is not None and not (start_num <= hover <= end_num):
                self._move_lines(start_num, end_num, hover)
            event.accept()
            return
        pressed_fold = getattr(self, "_fold_pressed_block", None)
        if pressed_fold is not None and event.button() == Qt.MouseButton.LeftButton:
            self._fold_pressed_block = None
            self.viewport().update()
            block = self._fold_block_at(event.pos())
            if block is not None and block.blockNumber() == pressed_fold:
                self.toggle_fold(block)
            event.accept()
            return
        pressed_link = getattr(self, "_link_copy_pressed", None)
        if pressed_link is not None:
            self._link_copy_pressed = None
            self.viewport().update()
            if event.button() == Qt.MouseButton.LeftButton:
                hit = self._link_copy_at(event.pos())
                if hit is not None and hit[0] == pressed_link:
                    self.copy_link_at(pressed_link)
            event.accept()
            return
        pressed_img = getattr(self, "_image_copy_pressed", None)
        if pressed_img is not None:
            self._image_copy_pressed = None
            self.viewport().update()
            if event.button() == Qt.MouseButton.LeftButton:
                hit = self._image_copy_at(event.pos())
                if hit is not None and hit[0] == pressed_img:
                    self.copy_image_at(pressed_img)
                    event.accept()
                    return
            else:
                event.accept()
                return
        pressed_copy = getattr(self, "_copy_pressed_block", None)
        if pressed_copy is not None and event.button() == Qt.MouseButton.LeftButton:
            self._copy_pressed_block = None
            self.viewport().update()
            block = self._code_copy_block_at(event.pos())
            if block is not None and block.blockNumber() == pressed_copy:
                self.copy_code_block(block)
            event.accept()
            return
        pressed = getattr(self, "_ts_pressed_block", None)
        if pressed is not None and event.button() == Qt.MouseButton.LeftButton:
            self._ts_pressed_block = None
            self.viewport().update()
            block = self._ts_glyph_block_at(event.pos())
            if block is not None and block.blockNumber() == pressed:
                self.main_win.refresh_timestamp_in_block(block)
            event.accept()
            return
        pressed_pack = getattr(self, "_silo_bundle_pressed_block", None)
        if pressed_pack is not None and event.button() == Qt.MouseButton.LeftButton:
            self._silo_bundle_pressed_block = None
            mode = getattr(self, "_silo_bundle_pressed_mode", "quick_pack")
            self._silo_bundle_pressed_mode = None
            self.viewport().update()
            # The release must land on the SAME control: a drag that started
            # here and ended elsewhere is a selection, not a pack.
            block = self._silo_bundle_block_at(event.pos())
            if block is not None and block.blockNumber() == pressed_pack:
                self._silo_bundle_dispatch_mode(mode)
            event.accept()
            return
        super().mouseReleaseEvent(event)
        if getattr(self, "_in_mouse_gesture", False) and event.button() == Qt.MouseButton.LeftButton:
            self._in_mouse_gesture = False
            pre = getattr(self, "_mouse_gesture_pre_state", None)
            self._mouse_gesture_pre_state = None
            if pre is not None and not getattr(self, "_suppress_interaction_recording", False):
                doc = self.document()
                if doc is not None and not sip.isdeleted(doc):
                    post = self._capture_cursor_state()
                    doc_rev = doc.revision()
                    undo_steps = doc.availableUndoSteps()
                    if (doc_rev == getattr(self, "_mouse_gesture_doc_rev", -1)
                            and undo_steps == getattr(self, "_mouse_gesture_undo_steps", -1)):
                        self._record_selection_interaction_if_meaningful(pre, post)
        # Live Preview: a plain click that landed on a link (and didn't turn
        # into a drag/selection) opens it. Deferred from press so dragging
        # across a link still selects text.
        if self._open_pending_link_if_click(event):
            return
        # T-1494: Source view opens a link under the gesture the user chose;
        # Live Preview opens it on a plain click.
        if self._open_link_if_click(event):
            return

    def _open_pending_link_if_click(self, event):
        """Open a link recorded on press, but only if it was a real click.

        Guards (all required): left button, same link under press and release,
        the pointer barely moved (under the drag threshold), no text got
        selected by the press, and we are still in Live Preview. A drag that
        began on a link must select text, never launch a browser.
        """
        pending = getattr(self, "_pending_link", None)
        self._pending_link = None
        if pending is None:
            return False
        if self._preview_mode() != "Live Preview":
            return False
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        press_url, press_pos = pending
        if self.textCursor().hasSelection():
            return False  # a real selection was made — do not navigate
        if (event.pos() - press_pos).manhattanLength() > QApplication.startDragDistance():
            return False
        release_url = self._safe_link_url(self.anchor_url_at(event.pos()))
        if release_url != press_url:
            return False
        mods = event.modifiers()
        if mods & (Qt.KeyboardModifier.ControlModifier
                   | Qt.KeyboardModifier.AltModifier):
            return False
        wants_folder = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        if wants_folder and release_url.isLocalFile():
            self.open_containing_folder(release_url)
        else:
            VaultTextEdit.authorize_and_open_url(release_url, self, getattr(self.main_win, '_current_lang', 'EN'))
        return True

    def leaveEvent(self, event):
        # otherwise the wash stays stuck on whatever line the mouse left from
        if getattr(self, "_hover_block", None) is not None:
            self._hover_block = None
            self.viewport().update()
        self._clear_inline_hover()   # T-1337: no orphan Copy control
        super().leaveEvent(event)

    def hashtag_at(self, pos):
        """The #tag under a viewport point, or None."""
        from fastprompter.core.hashtags import tag_at
        try:
            cursor = self.cursorForPosition(pos)
            return tag_at(cursor.block().text(), cursor.positionInBlock())
        except Exception:
            logger.debug("hashtag lookup failed", exc_info=True)
            return None

    def _cancel_line_drag(self):
        timer = getattr(self, "_line_drag_autoscroll_timer", None)
        if timer is not None:
            timer.stop()
        self._line_drag_source_block = None
        self._line_drag_active = False
        self._line_drag_hover_block = None
        self._line_drag_scroll_direction = 0
        self.viewport().update()

    def _update_line_drag_autoscroll(self, pos):
        self._line_drag_last_pos = QPoint(pos)
        height = self.viewport().height()
        edge = min(36, max(12, height // 4))
        distance = edge - pos.y() if pos.y() < edge else pos.y() - (height - edge)
        direction = -1 if pos.y() < edge else (1 if pos.y() > height - edge else 0)
        self._line_drag_scroll_direction = direction
        self._line_drag_scroll_speed = max(1, min(6, 1 + max(0, distance) // 8))
        timer = getattr(self, "_line_drag_autoscroll_timer", None)
        if timer is None:
            timer = self._line_drag_autoscroll_timer = QTimer(self)
            timer.setInterval(40)
            timer.timeout.connect(self._line_drag_autoscroll_tick)
        if direction:
            if not timer.isActive():
                timer.start()
        else:
            timer.stop()

    def _line_drag_autoscroll_tick(self):
        if (not getattr(self, "_line_drag_active", False)
                or getattr(self, "_line_drag_source_block", None) is None
                or not (QApplication.mouseButtons() & Qt.MouseButton.LeftButton)):
            self._cancel_line_drag()
            return
        bar = self.verticalScrollBar()
        bar.setValue(bar.value() + self._line_drag_scroll_direction
                     * self._line_drag_scroll_speed * max(1, bar.singleStep()))
        pos = self._line_drag_last_pos
        rect = self.viewport().rect()
        probe = QPoint(max(0, min(pos.x(), rect.right())),
                       max(0, min(pos.y(), rect.bottom())))
        block = self.cursorForPosition(probe).block()
        self._line_drag_hover_block = block.blockNumber() if block.isValid() else None
        self.viewport().update()

    def anchor_url_at(self, pos):
        """The link under this viewport point, or None."""
        try:
            fmt = self.cursorForPosition(pos).charFormat()
            if not fmt.isAnchor():
                return None
            url = QUrl(fmt.anchorHref())
            return url if url.isValid() else None
        except Exception:
            logger.debug("anchor lookup failed", exc_info=True)
            return None

    # Only these schemes are ever handed to the OS. A markdown link can carry
    # anything from a `javascript:` exploit to a typo'd scheme; we never turn
    # those into a launch request.
    _SAFE_LINK_SCHEMES = ("http", "https", "ftp", "mailto", "file")

    # A local file handed to the OS shell is executed according to the user's
    # file-type associations: .py launches the interpreter, .cpl opens Control
    # Panel, .msi/.msp run installers, .js/.vbs/.wsf/.jse/.vbe run script hosts,
    # .lnk/.url resolve to whatever they point at, and so on. An extension
    # denylist is the wrong shape for this — every class left out silently
    # bypasses the prompt and is handed straight to the shell. The central
    # authorization below therefore fails CLOSED: ANY local file requires
    # explicit confirmation before the shell sees it, independent of suffix.

    @staticmethod
    def authorize_and_open_url(url, parent, lang="EN"):
        """Central target router: internal raster decoding or guarded shell open."""
        from fastprompter.ui.image_viewer import IMAGE_SUFFIXES, open_image_viewer

        raw = url.toString() if isinstance(url, QUrl) else str(url)
        if re.match(r"^[A-Za-z]:[/\\]", raw):
            url = QUrl.fromLocalFile(raw)
        elif not isinstance(url, QUrl):
            url = QUrl(raw)
        if VaultTextEdit._safe_link_url(url) is None:
            return False
        if not url.isLocalFile():
            return QDesktopServices.openUrl(url)

        from PyQt6.QtWidgets import QMessageBox

        from fastprompter.core.i18n import tr

        path = os.path.realpath(os.path.abspath(url.toLocalFile()))
        if os.path.isdir(path):
            return VaultTextEdit.open_containing_folder(parent, QUrl.fromLocalFile(path))
        if os.path.splitext(url.toLocalFile())[1].lower() in IMAGE_SUFFIXES:
            return open_image_viewer(path, parent, lang)
        msg = tr("This link points to a file on your computer:\n\n{}\n\n"
                 "Opening it may run a program. Are you sure you want to open it?",
                 lang).format(path)
        reply = QMessageBox.warning(
            parent, tr("Security Warning", lang), msg,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if reply != QMessageBox.StandardButton.Yes:
            return False

        return QDesktopServices.openUrl(url)

    @staticmethod
    def _safe_link_url(url):
        """Return ``url`` if its scheme is one we will actually open, else None."""
        if url is None or not isinstance(url, QUrl) or not url.isValid():
            return None
        if re.match(r"^[A-Za-z]:[/\\]", url.toString()):
            url = QUrl.fromLocalFile(url.toString())
        scheme = (url.scheme() or "").lower()
        if scheme not in VaultTextEdit._SAFE_LINK_SCHEMES:
            return None
        # A `file:` href with no path (or a bare `mailto:` with no address) is
        # not something we can usefully hand to the shell.
        if scheme in ("file", "mailto") and not url.path() and not url.encodedPath():
            return None
        return url

    def _preview_mode(self):
        """The current Source / Live Preview / Reading mode, or '' if unknown."""
        combo = getattr(getattr(self, "main_win", None), "preview_combo", None)
        if combo is None:
            return ""
        try:
            return combo.currentData() or combo.currentText()
        except Exception:
            return ""

    def _record_pending_link(self, event):
        """Live Preview only: remember a link under the press, but do NOT open.

        Opening is deferred to the release so a drag/selection that starts on a
        link still works. Plain Source-view clicks are never recorded here —
        there a link opens only on Ctrl+click (handled in mousePressEvent).
        """
        if self._preview_mode() != "Live Preview":
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if event.modifiers() & (Qt.KeyboardModifier.ControlModifier
                                | Qt.KeyboardModifier.AltModifier):
            return
        url = self._safe_link_url(self.anchor_url_at(event.pos()))
        if url is None:
            self._pending_link = None
            return
        self._pending_link = (url, event.pos())

    def open_containing_folder(self, url):
        """Reveal a local file in the file manager.

        Was copy-pasted in three places (Ctrl+Shift+click, the context menu,
        and now Ctrl+right-click), which is two places too many for logic
        that shells out.
        """
        if url is None or not url.isLocalFile():
            return False
        path = os.path.normpath(url.toLocalFile())
        try:
            if os.name == "nt":
                # /select, needs the path as its own argument, and the comma
                # belongs to the switch - explorer is fussy about both.
                # Popen, not run: run() waits for explorer to exit, on the GUI
                # thread, with no timeout. Revealing a file on a share that has
                # gone away would freeze the window for as long as explorer
                # took to give up. Nothing here needs its exit code.
                subprocess.Popen(["explorer", "/select,", path])
            else:
                QDesktopServices.openUrl(
                    QUrl.fromLocalFile(os.path.dirname(path)))
        except Exception:
            logger.debug("could not reveal %s", path, exc_info=True)
            return False
        return True

    def _watch_scroll_reset(self, value):
        """Record who threw the view back to the top.

        Reported symptom: clicking to type sometimes snaps the document to
        the very beginning. It has not been reproducible on demand, so this
        catches the moment it happens and writes the call stack to the log
        rather than guessing at a fix. Only fires on a real slam to zero
        from far down, so it cannot spam an ordinary scroll.
        """
        previous, self._last_scroll_value = self._last_scroll_value, value
        if value == 0 and previous > 200:
            import traceback
            logger.warning(
                "view jumped to the top from %s\n%s",
                previous, "".join(traceback.format_stack(limit=12)))

    def _kick_idle_timer(self):
        """Restart the 2 s idle timer — called on every scroll event."""
        self._idle_timer.start()

    def _on_idle_timeout(self):
        """Capture silo state after 2 s of inactivity (scroll-only browsing).

        A raised exception has nowhere to go here: Qt delivers this slot from
        the event loop, so PyQt6 escalates it to ``qFatal()`` and the process
        aborts inside whatever unrelated code pumped the loop next -- no
        failing test name, no traceback the caller can act on. The owner must
        be asked whether it can still service the capture before calling it,
        because a half-torn-down window and a test double both reach this slot
        with ``main_win`` set and no ``capture_silo_state``.
        """
        mw = getattr(self, "main_win", None)
        capture = getattr(mw, "capture_silo_state", None)
        if not callable(capture):
            return
        try:
            capture()
            # PERF-002: scroll-idle capture is view metadata (settings)
            mark_dirty = getattr(mw, "mark_dirty", None)
            if callable(mark_dirty):
                mark_dirty("settings")
        except Exception:
            # The capture is view metadata: losing one snapshot of the scroll
            # position costs nothing, while letting this escape aborts the
            # process from inside the event loop.
            logger.debug("idle capture failed", exc_info=True)

    def rehover_from_pointer(self, point=None):
        """Re-derive the hovered line without the mouse having moved.

        Hover was only ever recomputed from mouseMoveEvent, so scrolling
        under a stationary pointer left the wash on the block number it
        started on while a different line sat under the cursor.
        """
        if self.main_win.data.get("hover_line", "True") != "True":
            return False
        if point is None:
            # Geometry, not underMouse(). `underMouse()` answers "has Qt seen
            # an enter event for me", which is False whenever the enter was
            # missed — an unfocused window, a cursor warped in by software, a
            # widget scrolled under a stationary pointer. Every one of those
            # is exactly when this method is worth calling, so it bailed out
            # in the cases it exists for. The rect test below already answers
            # the real question: is the pointer over my viewport.
            point = self.viewport().mapFromGlobal(QCursor.pos())
        if not self.viewport().rect().contains(point):
            return False
        blk = self.cursorForPosition(point).block()
        new_hover = blk.blockNumber() if blk.isValid() else None
        if new_hover == getattr(self, "_hover_block", None):
            return False
        self._hover_block = new_hover
        self._last_hover_pos = point
        self.viewport().update()
        return True

    def _rehover_inline_from_pointer(self):
        """T-1337: recompute the inline Copy control after a scroll/layout
        change, using the current pointer position (the mouse did not move but
        the text did). Clears it if the pointer is off the viewport."""
        if sip.isdeleted(self):
            return
        # T-1349: a grace started before the scroll describes geometry that has
        # already moved; it is dropped here and only re-armed by the fresh
        # resolve below, if the pointer still owns something.
        self._stop_inline_hover_grace()
        point = self.viewport().mapFromGlobal(QCursor.pos())
        if not self.viewport().rect().contains(point):
            self._clear_inline_hover()
            return
        # force a fresh resolve rather than trusting the cached zone, since
        # the geometry the zone was built from has just moved
        self._hover_inline_target_rect = None
        self._hover_inline_copy_rect = None
        self._update_inline_hover(point)

    def mouseMoveEvent(self, event):
        if sip.isdeleted(self):
            return
        if (getattr(self, "_line_drag_source_block", None) is not None
                and (event.buttons() & Qt.MouseButton.LeftButton)):
            if not self._line_drag_active:
                delta = event.pos() - self._line_drag_press_pos
                if delta.manhattanLength() >= QApplication.startDragDistance():
                    self._line_drag_active = True
            if self._line_drag_active:
                self._update_line_drag_autoscroll(event.pos())
                block = self.cursorForPosition(event.pos()).block()
                new_hover = block.blockNumber() if block.isValid() else None
                if new_hover != getattr(self, "_line_drag_hover_block", None):
                    self._line_drag_hover_block = new_hover
                    self.viewport().update()
                event.accept()
                return
        if (getattr(self, "_line_drag_source_block", None) is not None
                and not (event.buttons() & Qt.MouseButton.LeftButton)):
            self._cancel_line_drag()
        try:
            if not event.buttons():
                p = event.pos()
                if (p - self._last_hover_pos).manhattanLength() > 3:
                    self._last_hover_pos = p
                    # T-1337: (re)arm the one reusable inline Copy affordance
                    # for the token under the pointer (O(tokens in block)).
                    self._update_inline_hover(p)
                    if self.main_win.data.get("hover_line", "True") == "True":
                        blk = self.cursorForPosition(p).block()
                        new_hover = blk.blockNumber() if blk.isValid() else None
                        if new_hover != getattr(self, "_hover_block", None):
                            self._hover_block = new_hover
                            # The wash is painted in paintEvent, NOT through
                            # extra selections, so asking for those to be
                            # rebuilt repainted nothing: the hover appeared
                            # to stick until some other event forced a paint
                            # (and over 2000 blocks that path bails out
                            # entirely, so it never repainted at all).
                            self.viewport().update()
                    over_target = self._interactive_target_at(p)
                    is_link = bool(self.anchorAt(p)) or bool(self.hashtag_at(p))
                    target = Qt.CursorShape.PointingHandCursor if (over_target or is_link) else Qt.CursorShape.IBeamCursor
                    cur = self.viewport().cursor()
                    if cur.shape() != target:
                        # through the main window so the user's own cursor
                        # set is honoured when that toggle is on
                        self.viewport().setCursor(
                            self.main_win.themed_cursor(target))
        except Exception as e:
            logger.debug(f"checkbox cursor error: {e}")
        if event.buttons() & Qt.MouseButton.RightButton and self._right_drag_start is not None:
            delta = event.globalPosition().toPoint() - self._right_drag_start
            if not self._dragged and delta.manhattanLength() > 3:
                self._dragged = True
            if self._dragged:
                self.main_win.move(self.main_win.pos() + delta)
                self._right_drag_start = event.globalPosition().toPoint()
                return
        super().mouseMoveEvent(event)

    def helpEvent(self, event):
        """T-1409: the Pack control's translated tooltip.

        The other inline header controls ship without one, so this handler
        exists only for Pack and returns immediately for everything else.

        T-1410: the last line is the Pack command's CURRENT key, read from
        the same binding the QShortcut is built from. A control that has a
        shortcut and does not show it is the defect this fixes, so the glyph
        is no exception.
        """
        # T-1494: a link shows its destination, so the user can see where a
        # click would go BEFORE clicking it. The tooltip is a setting.
        if self._smart_links_enabled() and self._smart_link_flag(
                "smart_links_tooltip"):
            hit = self._link_token_at(event.pos())
            if hit is not None:
                from PyQt6.QtWidgets import QToolTip
                tip = hit[0].destination
                if len(tip) > 120:
                    tip = tip[:117] + "..."
                QToolTip.showText(event.globalPos(), tip, self)
                event.accept()
                return None

        # T-1415: Tooltip on viewport coverage marker (when gutter is disabled)
        if not self._gutter_active() and self.is_pack_coverage_visible() and event.pos().x() <= 8:
            blk = self.cursorForPosition(event.pos()).block()
            if blk.isValid() and self._coverage_map:
                state, item = self._coverage_map.get_line_state(blk.blockNumber() + 1)
                if state is not None and item is not None:
                    tip = self._format_coverage_tooltip(state, item)
                    if tip:
                        from PyQt6.QtWidgets import QToolTip
                        QToolTip.showText(event.globalPos(), tip, self)
                        event.accept()
                        return None

        try:
            if self._silo_bundle_block_at(event.pos()) is None:
                return super().helpEvent(event)
        except Exception:
            return super().helpEvent(event)
        from PyQt6.QtWidgets import QToolTip
        lang = getattr(self.main_win, '_current_lang', 'EN')
        tip = self._pack_tooltip_text(lang)
        QToolTip.showText(event.globalPos(), tip, self)
        event.accept()
        return None

    def _pack_tooltip_text(self, lang="EN"):
        """T-1409 / T-1428: Complete hover cheat sheet for the header Pack control.
        Shows all keyboard and mouse shortcuts for bundling/packing."""
        from fastprompter.ui.shortcut_display import resolve
        hk_pack = resolve(self.main_win, "hk_pack_silo")
        hk_sel = resolve(self.main_win, "hk_pack_selection")
        hk_export = resolve(self.main_win, "hk_export_silo")
        title = tr("Pack Silo ({})", lang).format(hk_pack) if hk_pack else tr("Pack Silo", lang)
        lines = [title]
        if hk_sel:
            lines.append(f"{tr('Fast Pack Selection', lang)}: {hk_sel}")
        if hk_export:
            lines.append(f"{tr('Export Silo to file', lang)}: {hk_export}")
        lines.extend([
            tr("Click: Smart Quick Pack (reuses identical bundle)", lang),
            tr("Shift+Click: Pack With Options", lang),
            tr("Ctrl+Click: Force Repack", lang),
            tr("Ctrl+Shift+Click: Copy Last Bundle", lang),
            tr("Alt+Click: Open Last Bundle Folder", lang),
            tr("Right-click: more bundle actions", lang),
        ])
        return "\n".join(lines)

    def _silo_bundle_dispatch_fallback(self, _checked=False):
        self._silo_bundle_dispatch(False)

    def _silo_bundle_dispatch_with_options(self, _checked=False):
        self._silo_bundle_dispatch(True)

    def _add_silo_bundle_menu(self, menu, lang):
        """T-1409: the Pack right-click menu, plus the no-header fallback.

        The two leading actions are ALSO appended to the generic context menu,
        so a silo with no formatted title can still be packed through the same
        backend.
        """
        from fastprompter.ui.silo_bundle_actions import build_bundle_menu
        return build_bundle_menu(self, menu, lang)

    def contextMenuEvent(self, event):
        if self._dragged:
            self._dragged = False
            event.ignore()
            return
        # Ctrl+right-click already revealed the folder on press; without this
        # the menu would still pop up over the file manager it just opened
        if getattr(self, "_suppress_context_menu", False):
            self._suppress_context_menu = False
            event.ignore()
            return
        menu = self.createStandardContextMenu()
        menu.addSeparator()

        # T-1409: right-clicking the Pack control offers the bundle actions
        # first, exactly as an image offers its own actions. A silo with NO
        # formatted title still gets the two leading actions further down, so
        # a missing header never makes bundling impossible.
        pack_hit = False
        try:
            pack_hit = self._silo_bundle_block_at(event.pos()) is not None
        except Exception:
            pack_hit = False
        if pack_hit:
            lang_pack = getattr(self.main_win, '_current_lang', 'EN')
            self._add_silo_bundle_menu(menu, lang_pack)
            menu.addSeparator()

        # An image under the pointer: view it / grab it without opening
        # anything. Placed first - it is what the right-click was aimed at.
        hit = self.image_hit_at(event.pos())
        if hit is not None and hit[2].isLocalFile():
            from fastprompter.ui.image_viewer import (
                copy_image_path,
                copy_image_to_clipboard,
            )
            img_url = hit[2]
            img_path = os.path.realpath(os.path.abspath(img_url.toLocalFile()))
            img_lang = getattr(self.main_win, '_current_lang', 'EN')
            menu.addAction(
                tr("Open Image in Viewer", img_lang),
                lambda _c=False, u=img_url: VaultTextEdit.authorize_and_open_url(
                    u, self, img_lang))
            menu.addAction(
                tr("Copy Image", img_lang),
                lambda _c=False, p=img_path: copy_image_to_clipboard(p))
            menu.addAction(
                tr("Copy Image Path", img_lang),
                lambda _c=False, p=img_path: copy_image_path(p))
            menu.addSeparator()

        # T-1494: link actions for the recognised token under the pointer.
        # The token comes from the shared index, so a bare URL behaves like a
        # Markdown link: same actions, same destination, same safety route.
        link_hit = self._link_token_at(event.pos())
        link_folder_offered = False
        if link_hit is not None and self._smart_links_enabled():
            link_lang = getattr(self.main_win, '_current_lang', 'EN')
            link_folder_offered = self._add_link_menu(
                menu, link_hit[0], link_hit[1], link_lang)

        # Handle "Open Folder" for local file links
        url = self.anchor_url_at(event.pos())
        if url is not None and url.isLocalFile() and not link_folder_offered:
            path = os.path.normpath(url.toLocalFile())
            action = menu.addAction(
                f"Open folder containing {os.path.basename(path)}\tCtrl+RClick")
            action.triggered.connect(
                lambda _checked=False, u=url: self.open_containing_folder(u))
            menu.addSeparator()

        lang = getattr(self.main_win, '_current_lang', 'EN')
        # first, because it acts on what the user has just selected - the
        # reason they right-clicked - and it is disabled when nothing is
        # selected rather than hidden, so its existence is discoverable
        self.main_win.build_send_selection_menu(menu)
        menu.addSeparator()
        menu.addAction(tr("Pack Silo", lang), self._silo_bundle_dispatch_fallback)
        menu.addAction(tr("Pack Silo With Options…", lang),
                       self._silo_bundle_dispatch_with_options)
        pack_sel_act = menu.addAction(
            f"{tr('Fast Pack Selection', lang)}\tCtrl+Shift+C",
            lambda: self.main_win.fast_pack_selection(),
        )
        if not self.textCursor().hasSelection():
            pack_sel_act.setEnabled(False)

        # T-1456: run the selected code through the Smart Code Runner. Disabled
        # (not hidden) when the selection is not runnable, so it stays
        # discoverable. Execution still requires the approval dialog.
        if hasattr(self.main_win, "run_selection_code"):
            run_sel_act = menu.addAction(
                tr("Run Selected Code", lang),
                self.main_win.run_selection_code,
            )
            try:
                if not self.main_win.selection_has_runnable_code():
                    run_sel_act.setEnabled(False)
            except Exception:
                run_sel_act.setEnabled(False)

        # T-1415: Pack Coverage Overlay submenu
        cov_menu = menu.addMenu(tr("Pack Coverage", lang))
        show_cov_act = cov_menu.addAction(tr("Show Pack Coverage", lang))
        show_cov_act.setCheckable(True)
        show_cov_act.setChecked(self.is_pack_coverage_visible())
        show_cov_act.triggered.connect(self._toggle_pack_coverage_from_menu)

        if self.is_pack_coverage_visible():
            hide_session_act = cov_menu.addAction(tr("Hide Pack Coverage for This Session", lang))
            hide_session_act.triggered.connect(self.hide_pack_coverage_session)

        clear_cov_act = cov_menu.addAction(tr("Clear Coverage History for This Silo…", lang))
        clear_cov_act.triggered.connect(self._confirm_clear_coverage_history)
        menu.addSeparator()
        menu.addAction(tr("Expand All Folds", lang), self.unfold_all)
        # rare toolbar actions live here too (hidden from narrow headers)
        menu.addAction(tr("Clear Formatting", lang), self.main_win.clear_formatting)
        menu.addAction(tr("Insert Divider Line\tCtrl+W", lang), self.main_win.insert_divider_line)
        menu.addAction(tr("Insert Table", lang), self._insert_table)
        menu.addAction(tr("Insert Kanban", lang), self._insert_kanban)
        # T-1462: a text silo can hold a markdown table, and a table is
        # miserable to edit character by character. This opens the SAME grid
        # the Table silo uses, over the table under the caret — and only
        # appears when the caret really is in one, so it is discoverable
        # without cluttering the menu everywhere else.
        if self.table_at_caret():
            menu.addAction(tr("Edit Table…", lang), self.edit_table_dialog)
        self._add_table_menu(menu, lang)
        self._add_kanban_menu(menu, lang)
        state = tr("ON", lang) if self.main_win.data.get("auto_bullet", "False") == "True" else tr("OFF", lang)
        menu.addAction(f"{tr('Auto-Bullet:', lang)} {state}", self._toggle_auto_bullet)
        # Typecheck: suggestions + "add to dictionary" for the flagged word
        # under the cursor. Built by main.py so the dictionary lives there.
        if hasattr(self.main_win, "build_spelling_menu"):
            try:
                self.main_win.build_spelling_menu(menu, event.pos())
            except Exception:
                pass
        menu.exec(event.globalPos())

    def _add_table_menu(self, menu, lang):
        """Table ops, shown only when the caret is actually in a table."""
        if not self.table_at_caret():
            return
        menu.addSeparator()
        sub = menu.addMenu(tr("SiloTable", lang))
        sub.addAction(tr("Row above", lang),
                      lambda: self.table_edit("row_above"))
        sub.addAction(tr("Row below	Enter", lang),
                      lambda: self.table_edit("row_below"))
        sub.addAction(tr("Delete row", lang),
                      lambda: self.table_edit("row_delete"))
        sub.addSeparator()
        sub.addAction(tr("Column left", lang),
                      lambda: self.table_edit("col_left"))
        sub.addAction(tr("Column right", lang),
                      lambda: self.table_edit("col_right"))
        sub.addAction(tr("Delete column", lang),
                      lambda: self.table_edit("col_delete"))
        sub.addSeparator()
        sub.addAction(tr("Align left", lang),
                      lambda: self.table_edit("align_left"))
        sub.addAction(tr("Align center", lang),
                      lambda: self.table_edit("align_center"))
        sub.addAction(tr("Align right", lang),
                      lambda: self.table_edit("align_right"))
        sub.addSeparator()
        sub.addAction(tr("Tidy up the pipes", lang), self.table_realign)

    def _add_kanban_menu(self, menu, lang):
        """Board ops, shown only when the caret is on a card."""
        if not self.in_kanban():
            return
        menu.addSeparator()
        sub = menu.addMenu(tr("SiloKanban", lang))
        sub.addAction(tr("Move card left	Alt+Left", lang),
                      lambda: self.kanban_move(dx=-1))
        sub.addAction(tr("Move card right	Alt+Right", lang),
                      lambda: self.kanban_move(dx=1))
        sub.addAction(tr("Move card up	Alt+Up", lang),
                      lambda: self.kanban_move(dy=-1))
        sub.addAction(tr("Move card down	Alt+Down", lang),
                      lambda: self.kanban_move(dy=1))
        sub.addSeparator()
        sub.addAction(tr("Tick / untick card", lang), self.kanban_toggle)
        sub.addAction(tr("New card in this column", lang), self.kanban_add_card)

    # ---- SiloTable / SiloKanban -------------------------------------------
    #
    # Both are markdown, not widgets. A silo is stored as plain text — that is
    # what the DB holds, what the disk mirror writes and what gets pasted into
    # an agent — so a QTextTable would look right until the first save and
    # then be gone. The text IS the table; these methods give it behaviour.

    def _doc_lines(self):
        return self.toPlainText().split("\n")

    def _replace_lines(self, first, last, new_lines, caret_line=None,
                       caret_col=0, select_to=None):
        """Swap lines [first, last] for `new_lines` as ONE undo step."""
        doc = self.document()
        start_block = doc.findBlockByNumber(first)
        end_block = doc.findBlockByNumber(last)
        if not start_block.isValid() or not end_block.isValid():
            return False
        from fastprompter.ui.edit_guard import edit_block

        # A QTextBlock carries the margin mark for its line, and replacing
        # text destroys every block it spans. Remember marks by POSITION
        # first (same text at same position = exact match), then by CONTENT
        # as fallback so a moved card keeps its mark. Two-level: position
        # match avoids the duplicate-text bug (two identical lines trading
        # states when one is rewritten), content fallback preserves marks
        # across kanban reorder where lines genuinely move.
        old_state_by_pos = {}
        old_state_by_text = {}
        for n in range(first, last + 1):
            blk = doc.findBlockByNumber(n)
            if blk.isValid() and blk.userState() > 0:
                old_state_by_pos[(blk.text(), n - first)] = blk.userState()
                old_state_by_text.setdefault(blk.text(), []).append(blk.userState())

        cursor = self.textCursor()
        # guarded: an exception between begin and end leaves the document
        # stuck inside an edit block forever, which is the whole history of
        # "the app froze after formatting" in this codebase
        with edit_block(cursor, self):
            cursor.setPosition(start_block.position())
            cursor.setPosition(end_block.position() + len(end_block.text()),
                               QTextCursor.MoveMode.KeepAnchor)
            cursor.insertText("\n".join(new_lines))

        for offset, text in enumerate(new_lines):
            blk = doc.findBlockByNumber(first + offset)
            if not blk.isValid():
                continue
            # Exact (text, position) match wins — handles unchanged lines
            key = (text, offset)
            if key in old_state_by_pos:
                blk.setUserState(old_state_by_pos[key])
                continue
            # Fallback: text match for reordered lines (kanban move)
            states = old_state_by_text.get(text)
            if states:
                blk.setUserState(states.pop(0))

        if caret_line is not None:
            target = doc.findBlockByNumber(caret_line)
            if target.isValid():
                cursor.setPosition(target.position() + min(caret_col, len(target.text())))
                if select_to is not None:
                    cursor.setPosition(
                        target.position() + min(select_to, len(target.text())),
                        QTextCursor.MoveMode.KeepAnchor)
        self.setTextCursor(cursor)
        self.ensureCursorVisible()
        return True

    def table_at_caret(self):
        """(Table, line index, column index) for the caret, or None."""
        from fastprompter.ui import silo_table as st
        cursor = self.textCursor()
        line = cursor.blockNumber()
        lines = self._doc_lines()
        table = st.parse(lines, line)
        if table is None:
            return None
        col = st.cell_index(lines[line], cursor.positionInBlock())
        return table, line, col

    def edit_table_dialog(self):
        """T-1462: open the interactive grid over the table at the caret.

        The grid is the SAME one the Table silo uses, and the write-back goes
        through the same region-targeted, one-undo-step path, so a table
        edited here and one edited in the Table view land identically. The
        silo's TYPE is never changed: this is a dialog over the document, and
        the markdown stays the source of truth.
        """
        from fastprompter.ui.table_edit_dialog import open_table_edit_dialog
        return open_table_edit_dialog(self)

    def _table_body_index(self, table, line):
        """Which BODY row a document line is, skipping the separator."""
        from fastprompter.ui import silo_table as st
        lines = self._doc_lines()
        idx = -1
        for i in range(table.first_block, min(line + 1, table.last_block + 1)):
            if st.is_separator_row(lines[i]) and i > table.first_block:
                continue
            if st.is_separator_row(lines[i]) and i == table.first_block:
                continue
            idx += 1
        return max(0, idx)

    def _table_line_of_body(self, table, body_index):
        """Inverse of _table_body_index, on the CURRENT text."""
        from fastprompter.ui import silo_table as st
        lines = self._doc_lines()
        idx = -1
        for i in range(table.first_block, table.last_block + 1):
            if i >= len(lines):
                break
            if st.is_separator_row(lines[i]):
                continue
            idx += 1
            if idx == body_index:
                return i
        return table.last_block

    def table_move_cell(self, forward=True):
        """Tab / Shift+Tab: next or previous cell, its content selected.

        Walks off the end of a row into the next one, and off the end of the
        table into a fresh row — the behaviour every table editor has and the
        reason a markdown table is otherwise miserable to fill in.
        """
        from fastprompter.ui import silo_table as st
        found = self.table_at_caret()
        if not found:
            return False
        table, line, col = found
        lines = self._doc_lines()
        width = max(table.columns, len(table.aligns))

        target_col = col + (1 if forward else -1)
        target_line = line
        if target_col >= width or target_col < 0:
            step = 1 if forward else -1
            target_line = line + step
            # the separator is not a cell the user can type in
            while (table.first_block <= target_line <= table.last_block
                   and st.is_separator_row(lines[target_line])):
                target_line += step
            target_col = 0 if forward else width - 1
            if target_line > table.last_block:
                if not forward:
                    return False
                body = self._table_body_index(table, table.last_block)
                grown = st.with_row(table, body)
                rendered = st.render(grown)
                if not self._replace_lines(table.first_block, table.last_block,
                                           rendered):
                    return False
                new_last = table.first_block + len(rendered) - 1
                span = st.cell_span(self._doc_lines()[new_last], 0)
                return self._place_caret(new_last, span)
            if target_line < table.first_block:
                return False

        span = st.cell_span(lines[target_line], target_col)
        return self._place_caret(target_line, span)

    def _place_caret(self, line, span):
        doc = self.document()
        block = doc.findBlockByNumber(line)
        if not block.isValid():
            return False
        cursor = self.textCursor()
        cursor.setPosition(block.position() + min(span[0], len(block.text())))
        if span[1] > span[0]:
            cursor.setPosition(block.position() + min(span[1], len(block.text())),
                               QTextCursor.MoveMode.KeepAnchor)
        self.setTextCursor(cursor)
        self.ensureCursorVisible()
        return True

    def table_new_row(self):
        """Enter inside a table: a fresh row under this one, caret in cell 1."""
        from fastprompter.ui import silo_table as st
        found = self.table_at_caret()
        if not found:
            return False
        table, line, _col = found
        body = self._table_body_index(table, line)
        grown = st.with_row(table, body)
        rendered = st.render(grown)
        if not self._replace_lines(table.first_block, table.last_block, rendered):
            return False
        new_line = self._table_line_of_body(
            st.Table(table.first_block, table.first_block + len(rendered) - 1,
                     grown.rows, grown.aligns, grown.has_header), body + 1)
        span = st.cell_span(self._doc_lines()[new_line], 0)
        return self._place_caret(new_line, span)

    def table_realign(self):
        """Re-render the table under the caret with every pipe lined up."""
        from fastprompter.ui import silo_table as st
        found = self.table_at_caret()
        if not found:
            return False
        table, line, col = found
        rendered = st.render(table)
        current = self._doc_lines()[table.first_block:table.last_block + 1]
        if current == rendered:
            return False                     # already tidy: no undo entry
        offset = line - table.first_block
        if not self._replace_lines(table.first_block, table.last_block, rendered):
            return False
        new_line = min(table.first_block + offset,
                       table.first_block + len(rendered) - 1)
        span = st.cell_span(self._doc_lines()[new_line], col)
        return self._place_caret(new_line, (span[0], span[0]))

    def table_edit(self, action):
        """Structural table ops, driven from the context menu."""
        from fastprompter.ui import silo_table as st
        found = self.table_at_caret()
        if not found:
            return False
        table, line, col = found
        body = self._table_body_index(table, line)
        ops = {
            "row_above": lambda t: st.with_row(t, body - 1),
            "row_below": lambda t: st.with_row(t, body),
            "row_delete": lambda t: st.without_row(t, body),
            "col_left": lambda t: st.with_column(t, col - 1),
            "col_right": lambda t: st.with_column(t, col),
            "col_delete": lambda t: st.without_column(t, col),
            "align_left": lambda t: st.set_align(t, col, st.ALIGN_LEFT),
            "align_center": lambda t: st.set_align(t, col, st.ALIGN_CENTER),
            "align_right": lambda t: st.set_align(t, col, st.ALIGN_RIGHT),
        }
        op = ops.get(action)
        if op is None:
            return False
        changed = op(table)
        rendered = st.render(changed)
        offset = min(line - table.first_block, len(rendered) - 1)
        if not self._replace_lines(table.first_block, table.last_block, rendered):
            return False
        new_line = table.first_block + max(0, offset)
        lines = self._doc_lines()
        if new_line < len(lines):
            span = st.cell_span(lines[new_line], min(col, changed.columns - 1))
            self._place_caret(new_line, (span[0], span[0]))
        return True

    def kanban_move(self, dx=0, dy=0):
        """Alt+arrows: move the card under the caret across the board."""
        from fastprompter.ui import silo_kanban as sk
        lines = self._doc_lines()
        line = self.textCursor().blockNumber()
        moved = sk.move_card(lines, line, dx, dy)
        if moved is None:
            return False
        new_lines, at = moved
        # Rewrite the BOARD, not the silo. A move only rearranges lines
        # inside the board, and rewriting everything threw away the blocks —
        # and the margin marks — of text that has nothing to do with it.
        span = sk.board_span(lines)
        if span is None:
            return False
        first, last = span
        if not self._replace_lines(first, last, new_lines[first:last + 1]):
            return False
        block = self.document().findBlockByNumber(at)
        if block.isValid():
            cursor = self.textCursor()
            cursor.setPosition(block.position() + len(block.text()))
            self.setTextCursor(cursor)
            self.ensureCursorVisible()
        return True

    def kanban_toggle(self):
        from fastprompter.ui import silo_kanban as sk
        lines = self._doc_lines()
        line = self.textCursor().blockNumber()
        out = sk.toggle_card(lines, line)
        if out is None:
            return False
        col = self.textCursor().positionInBlock()
        # exactly one line changes: rewrite exactly that line
        return self._replace_lines(line, line, [out[line]], caret_line=line,
                                   caret_col=col)

    def kanban_add_card(self):
        from fastprompter.ui import silo_kanban as sk
        lines = self._doc_lines()
        line = self.textCursor().blockNumber()
        added = sk.add_card(lines, line)
        if added is None:
            return False
        out, at = added
        span = sk.board_span(lines)
        if span is None:
            return False
        first, last = span
        # one line longer than the span it replaces
        return self._replace_lines(first, last, out[first:last + 2],
                                   caret_line=at, caret_col=len(out[at]))

    def in_kanban(self):
        from fastprompter.ui import silo_kanban as sk
        lines = self._doc_lines()
        board = sk.parse(lines)
        return board.card_at(self.textCursor().blockNumber()) is not None

    def _insert_table(self):
        from PyQt6.QtWidgets import (
            QDialog,
            QGridLayout,
            QHBoxLayout,
            QLabel,
            QPushButton,
            QSpinBox,
            QVBoxLayout,
        )

        from fastprompter.ui import silo_table as st

        lang = getattr(self.main_win, "_current_lang", "EN")
        # The dialog opens on the user's saved template, so accepting it
        # produces exactly the table the template describes (T-1466). A
        # different choice is honoured as typed -- it never snaps back to the
        # old fixed 9x7.
        template = self.main_win._default_table_layout()
        template_cols, template_rows = st.template_shape(template)

        dlg = QDialog(self)
        dlg.setWindowTitle(tr("Insert Table", lang))
        dlg.setStyleSheet(self.main_win.styleSheet())
        layout = QVBoxLayout(dlg)

        grid = QGridLayout()
        # The spin counts every row the grid will show, the header row
        # included, so the number is the one thing the user can check by
        # looking at the table: the body is `value - 1` rows.
        grid.addWidget(QLabel(tr("Rows:", lang)), 0, 0)
        spin_rows = QSpinBox()
        spin_rows.setRange(1, max(100, template_rows))
        spin_rows.setValue(template_rows)
        grid.addWidget(spin_rows, 0, 1)

        grid.addWidget(QLabel(tr("Columns:", lang)), 1, 0)
        spin_cols = QSpinBox()
        spin_cols.setRange(1, max(100, template_cols))
        spin_cols.setValue(template_cols)
        grid.addWidget(spin_cols, 1, 1)

        layout.addLayout(grid)

        btn_layout = QHBoxLayout()
        btn_ok = QPushButton("OK")
        btn_ok.clicked.connect(dlg.accept)
        btn_cancel = QPushButton("Cancel")
        btn_cancel.clicked.connect(dlg.reject)
        btn_layout.addWidget(btn_ok)
        btn_layout.addWidget(btn_cancel)
        layout.addLayout(btn_layout)

        if dlg.exec():
            visible = spin_rows.value()
            columns = spin_cols.value()

            if visible == template_rows and columns == template_cols:
                table = st.default_table(template)
            else:
                # the spin counts visible rows; the body is everything
                # below the header row
                table = st.new_table(visible - 1, columns)
            lines = st.render(table)
            cursor = self.textCursor()
            cursor.insertText("\n".join(lines) + "\n")

    def _insert_kanban(self):
        from fastprompter.ui import silo_kanban as sb
        cursor = self.textCursor()
        cursor.insertText("\n".join(sb.new_board()) + "\n")

    def _toggle_auto_bullet(self):
        # goes through the main window so the change is saved and the
        # toolbar button/tooltip stay in step with it
        cur = self.main_win.data.get("auto_bullet", "False") == "True"
        self.main_win.set_auto_bullet(not cur)
        self.main_win.mark_dirty()

    def _ask_binary_drop_choice(self, name):
        from PyQt6.QtWidgets import QMessageBox
        box = QMessageBox(self.main_win)
        lang = getattr(self.main_win, '_current_lang', 'EN')
        box.setWindowTitle(tr("Add dropped file", lang))
        box.setText(tr("How should '{}' be added?", lang).format(name))
        btn_file = box.addButton(tr("📥 Copy to Silo Files 📁", lang), QMessageBox.ButtonRole.AcceptRole)
        btn_files_link = box.addButton(tr("🔗 Link in Silo Files 📁", lang), QMessageBox.ButtonRole.ActionRole)
        btn_editor_link = box.addButton(tr("🔗 Link in Text", lang), QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(btn_file)
        box.exec()
        clicked = box.clickedButton()
        if clicked is btn_file: return "file"
        if clicked is btn_files_link: return "files_link"
        if clicked is btn_editor_link: return "editor_link"
        return "cancel"

    def _drop_overlay(self):
        from fastprompter.ui.drop_overlay import DropOverlay
        if getattr(self, "_overlay", None) is None:
            self._overlay = DropOverlay(self)
        return self._overlay

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls() and any(
            u.isLocalFile() for u in event.mimeData().urls()
        ):
            paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            any_text = any(
                os.path.splitext(p)[1].lower() in TEXT_EXTENSIONS
                or not os.path.splitext(p)[1]
                for p in paths
            )
            self._drop_overlay().begin(has_text_option=any_text)
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        ov = getattr(self, "_overlay", None)
        if ov is not None and ov.isVisible():
            ov.track(event.position().toPoint())
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dragLeaveEvent(self, event):
        ov = getattr(self, "_overlay", None)
        if ov is not None:
            ov.end()
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        ov = getattr(self, "_overlay", None)
        if ov is not None and ov.isVisible():
            zone = ov.zone_at(event.position().toPoint())
            ov.end()
            paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            self._drop_paths(paths, zone)
            event.acceptProposedAction()
            return
        super().dropEvent(event)

    def _drop_paths(self, paths, zone):
        """Route dropped files according to the chosen zone."""
        to_files = []
        to_links = []
        for path in paths:
            ext = os.path.splitext(path)[1].lower()
            is_text = ext in TEXT_EXTENSIONS or not ext
            if zone == "text" and is_text:
                try:
                    with open(path, encoding="utf-8", errors="replace") as f:
                        self.insertPlainText(f.read())
                except OSError:
                    import traceback
                    traceback.print_exc()
            elif zone == "editor_link":
                name = os.path.basename(path)
                clean_path = path.replace("\\", "/")
                self.insertPlainText(f"[{name}](file:///{clean_path})")
            elif zone == "files_link":
                to_links.append(path)
            else:
                to_files.append(path)

        if to_files:
            self.main_win.add_files_to_active_silo(to_files)
        if to_links:
            self.main_win.add_links_to_active_silo(to_links)

    IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".bmp",
                        ".webp", ".ico", ".tif", ".tiff", ".svg"}

    def image_paste_markup(self, name, url):
        """How a pasted image should land in the text.

        `pill` — the default and what it always used to be — is `![](...)`,
        the only shape `MD_IMAGE_RE` matches and therefore the only one the
        painter collapses into the golden chip you can click to open. A
        pasted image PATH went in as `[name](...)` instead: a plain markdown
        link, no chip, and nothing to click, which is the regression.
        `link` keeps that plain link, `path` inserts the bare path.
        """
        url = QUrl(url).toString(QUrl.ComponentFormattingOption.FullyEncoded)
        url = url.replace("(", "%28").replace(")", "%29")
        try:
            style = self.main_win.data.get("image_paste_style", "pill")
        except Exception:
            style = "pill"
        if style == "path":
            return url
        if style == "link":
            return f"[{name}]({url})"
        return f"![]({url})"

    def _paste_image_inline(self, markup):
        """Insert pasted image markup at the caret, with no forced new line.

        Both image paste branches used to append ``"\\n"`` (and, mid-line,
        prefix one as well), so every pasted screenshot shoved the caret onto
        a fresh line whether the user wanted that or not — the single most
        common complaint about pasting a picture. A caret sitting in the
        middle of a word gets a separating space instead of a line break, so
        the markup never glues itself onto the neighbouring text.
        """
        cursor = self.textCursor()
        block = cursor.block()
        pos = cursor.positionInBlock()
        before = block.text()[:pos]
        prefix = "" if (pos == 0 and not before.strip()) or (
            not before or before[-1].isspace()) else " "
        self.insertPlainText(f"{prefix}{markup}")

    # ------------------------------------------------------------------
    # T-1269C append — the Ctrl+V LIVE route, made answerable
    # ------------------------------------------------------------------
    #
    # The operator's report is "the paste sound plays and no text appears",
    # intermittently, on the real window. ``keyPressEvent`` emits the cue
    # BEFORE the paste runs, so the sound proves only that the key path was
    # reached — never that the document changed. Two questions must be
    # answerable from evidence instead of from a green unit test:
    #
    #   1. was the key path reached, and did ``self.paste()`` run?
    #      -> ``_paste_from_keyboard`` / ``_paste_key_path``
    #   2. which insertFromMimeData branch ran, and did it change anything?
    #      -> ``_insert_from_mime_data`` returns a branch LABEL and
    #         ``_finish_paste`` compares the document revision around it
    #
    # A rich branch that yields NOTHING while the same clipboard also carries
    # usable plain text now falls back to the text representation. That is the
    # MIME differential the operator hit from the other side: NEW reads
    # ``clipboard.text()`` (``SnippetOpsMixin._clipboard_text_for_new_silo``)
    # and seeds a silo, while Ctrl+V picks its branch from the FORMATS present
    # and could return with neither a document change nor a file/link action.
    #
    # NOTHING here records clipboard CONTENT — lengths, flags, counts, object
    # identities only. The ring is bounded per editor, and a record is written
    # only by a paste attempt, so ordinary typing cannot grow it.
    _PASTE_DIAG_LIMIT = 20

    def paste_diagnostics(self):
        """The bounded Ctrl+V record ring, oldest first. No clipboard text."""
        return list(getattr(self, "_paste_diag", ()))

    def _paste_contract(self, record):
        """Add the three route questions every record must answer.

        The acceptance asks, for any attempted paste: was ``keyPressEvent``
        reached, was ``self.paste()`` called, and was ``insertFromMimeData``
        reached at all? A successful record answers yes to all three by
        construction -- stating it here keeps every record the same shape, so
        the failing one and the working one can be compared field for field.
        """
        record["key_path_reached"] = bool(getattr(self, "_paste_key_path", False))
        record["paste_called"] = bool(
            getattr(self, "_paste_paste_called", False))
        record["insert_reached"] = bool(
            getattr(self, "_paste_insert_reached", False))
        return record

    def _paste_state(self):
        """Metadata about the paste TARGET — not one byte of clipboard text.

        This is the "prove it at failure time" set: editor and document
        identity, the document the ACTIVE silo owns, caret/selection, the
        focus widget, the view page, and the writable/visible/enabled state
        of the editor. Recorded before and after every paste attempt.
        """
        mw = self.main_win
        slot = getattr(mw, "active_temp_slot", None)
        state = {
            "editor_id": id(self),
            "document_id": None,
            "document_revision": None,
            "silo_document_id": None,
            "active_category": None,
            "active_slot": slot,
            "active_is_archive": bool(getattr(mw, "active_is_archive", False)),
            "cursor_position": None,
            "has_selection": None,
            "editor_visible": None,
            "editor_enabled": None,
            "editor_read_only": None,
            "focus_widget": None,
            "focus_widget_id": None,
            "preview_mode": None,
            "silo_view_page": None,
            "document_owned_by_active_silo": None,
            "event_key": None,
            "event_modifiers": None,
            "native_scan_code": None,
        }
        event_meta = getattr(self, "_paste_event_meta", None) or {}
        state.update({key: event_meta.get(key) for key in (
            "event_key", "event_modifiers", "native_scan_code")})
        try:
            state["active_category"] = mw.get_current_category()
        except Exception:
            pass
        try:
            state["document_id"] = id(self.document())
            state["document_revision"] = self.document().revision()
        except Exception:
            pass
        docs = getattr(
            mw,
            "archive_docs" if bool(getattr(mw, "active_is_archive", False))
            else "silo_docs",
            None,
        )
        if (isinstance(docs, (list, tuple)) and isinstance(slot, int)
                and 0 <= slot < len(docs)):
            owner_doc = docs[slot]
            state["silo_document_id"] = id(owner_doc)
            state["document_owned_by_active_silo"] = (
                owner_doc is self.document())
        try:
            cursor = self.textCursor()
            state["cursor_position"] = cursor.position()
            state["has_selection"] = bool(cursor.hasSelection())
            state["editor_visible"] = bool(self.isVisible())
            state["editor_enabled"] = bool(self.isEnabled())
            state["editor_read_only"] = bool(self.isReadOnly())
        except Exception:
            pass
        focus = QApplication.focusWidget()
        state["focus_widget"] = type(focus).__name__ if focus is not None else None
        state["focus_widget_id"] = id(focus) if focus is not None else None
        try:
            state["preview_mode"] = self._preview_mode()
        except Exception:
            pass
        try:
            state["silo_view_page"] = mw.silo_view.currentIndex()
        except Exception:
            pass
        return state

    def _clipboard_generation_probe(self, label=""):
        """One bounded OS + Qt clipboard generation sample -- never content.

        T-1269 A2: the Windows clipboard sequence number (the OS's own
        generation counter), the process that owns the clipboard, and the
        Qt-side notification count are gathered together, because a paste
        failure can sit on EITHER side of that boundary. Nothing here reads,
        copies, stores or logs clipboard text: the record carries lengths,
        flags, counters and a process name only. Every lookup is optional -- an
        unavailable API or a protected owner leaves a None/UNKNOWN entry
        instead of breaking the paste it is observing.
        """
        from fastprompter.core.win_clipboard import clipboard_generation
        try:
            probe = clipboard_generation(label)
        except Exception:
            probe = {"label": label, "monotonic": None, "sequence": None,
                     "owner": {}}
        try:
            from fastprompter.ui.clipboard_watch import (
                clipboard_watch_snapshot,
            )
            probe["qclipboard"] = clipboard_watch_snapshot()
        except Exception:
            probe["qclipboard"] = {}
        return probe

    def _apply_paste_clipboard_contract(self, record):
        """Attach the clipboard GENERATION evidence to one paste record.

        T-1269 A3: the three samples of one attempt -- key entry, immediately
        before the MIME payload is read, immediately after the paste returns --
        are compared here. If the OS generation moved between them, then an
        external clipboard owner replaced the payload WHILE the paste ran, and
        the record says so (``clipboard_changed_during_paste`` plus
        ``failure_class: clipboard_ownership_race``) instead of quietly
        presenting an older payload as the operator's newest copy.
        """
        from fastprompter.core.win_clipboard import (
            UNKNOWN,
            clipboard_race_evidence,
        )
        key_entry = (record.get("clipboard_key_entry")
                     or getattr(self, "_paste_clip_key_entry", None))
        mime_read = (record.get("clipboard_at_mime_read")
                     or getattr(self, "_paste_clip_mime_read", None))
        after = (record.get("clipboard_after_paste")
                 or getattr(self, "_paste_clip_after_paste", None))
        record["clipboard_key_entry"] = key_entry
        record["clipboard_at_mime_read"] = mime_read
        record["clipboard_after_paste"] = after
        try:
            evidence = clipboard_race_evidence((
                ("key_entry", key_entry),
                ("mime_read", mime_read),
                ("after_paste", after),
            ))
        except Exception:
            evidence = {"evidence": "unknown", "changed": False,
                        "sequences": {}, "owner_processes": [], "owner": {}}
        record["clipboard_race"] = evidence
        record["clipboard_changed_during_paste"] = bool(evidence["changed"])
        owner = evidence.get("owner") or {}
        if not owner:
            # An unresolved owner is still a SHAPED owner: the acceptance says
            # an unresolvable lookup must read UNKNOWN, and a consumer that has
            # to guess whether a key is missing or a lookup failed cannot tell
            # "no owner" from "this record is older than the field" (measured:
            # a paste on a machine whose clipboard had no live owner produced a
            # record with NO clipboard_owner key at all).
            owner = {"status": "unknown", "hwnd": None, "pid": None,
                     "process": UNKNOWN, "is_self": None}
        record["clipboard_owner"] = owner
        record["clipboard_owner_process"] = owner.get("process")
        record["failure_class"] = classify_paste_failure(record)
        return record

    def _close_paste_record(self):
        """Re-score the newest record now that the whole attempt has ended.

        The record is written while ``self.paste()`` runs -- that is, BEFORE
        the post-paste clipboard sample exists. Closing it here is what lets
        the third sample prove (or disprove) a race that began mid-paste.
        """
        record = getattr(self, "_paste_last_record", None)
        if isinstance(record, dict):
            self._apply_paste_clipboard_contract(record)

    def _log_clipboard_race(self, record):
        """One attributable warning when the OS clipboard moved mid-paste.

        Emitted at most once per record, and never containing clipboard text:
        generation numbers and the owning process name are the whole payload,
        so the operator can name the competing owner (ClipDiary, a clipboard+
        script, the OS clipboard history) instead of being told "try again".
        """
        if not record.get("clipboard_changed_during_paste"):
            return
        if record.get("clipboard_race_logged"):
            return
        record["clipboard_race_logged"] = True
        race = record.get("clipboard_race") or {}
        logger.warning(
            "Ctrl+V: the Windows clipboard generation changed DURING this "
            "paste (sequences=%s, owner processes=%s). The payload this paste "
            "consumed may not be the item that was copied last; the owner "
            "processes above identify the competing writer. record=%s",
            race.get("sequences"), race.get("owner_processes"), record)

    def paste_key_router_evidence(self):
        """Class-1 (key routing) evidence for the intermittent report.

        A Ctrl+V that never reaches FastPrompter writes no record, so "nothing
        was inserted" and "the key never arrived" would be indistinguishable
        from the ring alone. This heartbeat separates them: the counter moves
        only when a real Ctrl+V key event reaches this editor.
        """
        records = list(getattr(self, "_paste_diag", ()) or ())
        return {
            "key_events_seen": int(getattr(self, "_paste_key_events_seen", 0)),
            "last_key_monotonic": getattr(
                self, "_paste_last_key_monotonic", None),
            "record_count": len(records),
            "records_without_key_path": sum(
                1 for r in records if not r.get("key_path_reached")),
            "failure_classes": [r.get("failure_class") for r in records],
        }

    def _record_paste_diag(self, record):
        """Append to the bounded ring and hand the record back."""
        ring = getattr(self, "_paste_diag", None)
        if ring is None:
            ring = self._paste_diag = []
        # T-1269 A2/A3: every paste record leaves through this one door, so the
        # clipboard-generation contract and the failure classification are
        # applied uniformly -- the refusal, the no-callback and the ordinary
        # records all end up the same shape.
        record = self._apply_paste_clipboard_contract(record)
        ring.append(record)
        limit = self._PASTE_DIAG_LIMIT
        if len(ring) > limit:
            del ring[:-limit]
        self._paste_last_record = record
        self._log_clipboard_race(record)
        return record

    def _paste_block_reason(self):
        """Why the Ctrl+V cue AND the paste must be declined, or None.

        Read-only is the one state a real key event still reaches: Qt delivers
        the key, this handler runs, and an unconditional ``self.paste()`` is
        swallowed by ``insertFromMimeData``'s read-only guard — so the cue
        that ``keyPressEvent`` already played was a lie. Suppressing the cue
        exactly when the paste is refused is the fix; forcing the insertion
        would be the bug.

        A hidden or disabled widget never receives the key in the first place,
        so those two states are RECORDED by ``_paste_state`` (the contract
        requires proving them at failure time) but do not block the handler:
        programmatic and QTest routes to a not-yet-shown editor must keep
        working, and "no cue" there is already guaranteed by Qt.
        """
        try:
            if self.isReadOnly():
                return "read_only"
            if not self.isEnabled():
                return "disabled"
        except RuntimeError:      # underlying C++ object already gone
            return "deleted"
        return None

    def _paste_from_keyboard(self, event=None):
        """Ctrl+V's single entry point — the live key route, instrumented.

        Keeping the refusal here (and not inside ``insertFromMimeData``) is
        what lets the diagnostics separate the two failure classes the
        operator's report cannot distinguish on its own:

        * "key path reached, then the MIME/paste step produced nothing" — an
          in-app defect, which the records below name exactly;
        * "key path never reached" — which would point outside the app
          (another window, a shortcut owner, an external tool) and is
          recorded as ``paste_called: False``.
        """
        if event is not None:
            try:
                self._paste_event_meta = {
                    "event_key": int(event.key()),
                    "event_modifiers": int(event.modifiers().value),
                    "native_scan_code": int(event.nativeScanCode()),
                }
            except Exception:
                self._paste_event_meta = {}
        # T-1269 A1: the key-path heartbeat. A Ctrl+V that never reaches
        # FastPrompter writes NO record at all, so "nothing was inserted" and
        # "the app never saw the key" would look identical in the ring. These
        # counters move only when a real Ctrl+V key event arrives here, which
        # is what makes class 1 (key routing) decidable from evidence.
        self._paste_key_events_seen = (
            getattr(self, "_paste_key_events_seen", 0) + 1)
        # T-1269 A3: the OS clipboard GENERATION at the key entry. Two more
        # samples follow -- immediately before the MIME payload is read, and
        # immediately after the paste returns. A generation that moves between
        # them means an external clipboard owner (ClipDiary, a clipboard+
        # script, the OS clipboard history) rewrote the payload mid-paste.
        self._paste_last_record = None
        self._paste_clip_key_entry = self._clipboard_generation_probe(
            "key_entry")
        self._paste_clip_mime_read = None
        self._paste_clip_after_paste = None
        self._paste_last_key_monotonic = (
            self._paste_clip_key_entry or {}).get("monotonic")
        # The key DID reach this route, refusal or not: that is the class-1 /
        # class-2 boundary, and every record has to state it.
        self._paste_key_path = True
        self._paste_paste_called = False
        self._paste_insert_reached = False
        reason = self._paste_block_reason()
        if reason is not None:
            before = self._paste_state()
            mime_info = describe_clipboard_mime(
                QApplication.clipboard().mimeData())
            after = self._paste_state()
            record = self._paste_contract(_paste_record(
                "refused:" + reason, mime_info, before, after, False))
            self._record_paste_diag(record)
            logger.debug(
                "Ctrl+V declined in the editor (%s); no paste cue played and "
                "nothing was inserted: %s", reason, record)
            self._paste_event_meta = None
            self._paste_key_path = False
            return
        self._paste_paste_called = True
        self._paste_insert_reached = False
        self._paste_diagnostics_active = True
        before = self._paste_state()
        paste_error = False
        try:
            self.paste()
        except Exception:
            paste_error = True
            logger.exception("Ctrl+V paste call failed")
        finally:
            # A3: the third generation sample -- taken once the paste returned.
            self._paste_clip_after_paste = self._clipboard_generation_probe(
                "after_paste")
            # The attempt is over, so the record written while `paste()` ran
            # can be judged with all three clipboard samples in hand.
            self._close_paste_record()
            self._paste_diagnostics_active = False
        if not self._paste_insert_reached:
            after = self._paste_state()
            record = self._paste_contract(_paste_record(
                "paste_error" if paste_error else "paste_no_insert_callback",
                describe_clipboard_mime(QApplication.clipboard().mimeData()),
                before, after, False))
            self._record_paste_diag(record)
            logger.warning(
                "Ctrl+V reached the editor but insertFromMimeData was not "
                "reached: record=%s", record)
        self._paste_key_path = False
        self._paste_event_meta = None

    def insertFromMimeData(self, source):
        self._paste_insert_reached = True
        if self._paste_diagnostics_active:
            # A3: the second generation sample -- immediately before the MIME
            # payload is read by the branch below.
            self._paste_clip_mime_read = self._clipboard_generation_probe(
                "mime_read")
        if self.isReadOnly():
            if not self._paste_diagnostics_active:
                return
            before = self._paste_state()
            after = self._paste_state()
            record = self._paste_contract(_paste_record(
                "refused:read_only", describe_clipboard_mime(source),
                before, after, False))
            self._record_paste_diag(record)
            return

        before = self._paste_state()
        # PERF: describe_clipboard_mime reads AND strips the whole payload
        # (len + strip on 1MB) purely to record diagnostics. Every record
        # consumer is diagnostics-gated, and _finish_paste only needs
        # has_text/stripped-length for its fallback decision, so describe
        # lazily: diagnostics ON gets the full bounded record, diagnostics
        # OFF gets a cheap probe that never materializes the text twice.
        if self._paste_diagnostics_active:
            mime_info = describe_clipboard_mime(source)
        else:
            mime_info = _describe_mime_cheap(source)
        branch = self._insert_from_mime_data(source)
        self._finish_paste(branch, source, mime_info, before)

    def _finish_paste(self, branch, source, mime_info, before):
        """The paste RESULT contract, checked against the document itself.

        For a writable editor holding a text-capable clipboard, a paste that
        reached a branch and changed NOTHING is a real failure — unless the
        branch deliberately did something else (attached a file, recorded a
        link, read a file whose content is empty). Those cases are settled
        branches; everything else falls back to the plain text the same
        clipboard already carries, so no branch can silently do nothing while
        usable text is available.
        """
        settled = bool(getattr(self, "_paste_settled", False))
        changed = (before.get("document_revision") is not None
                   and before.get("document_revision")
                   != self._document_revision())
        text = (_mime_text(source) if source is not None
                and mime_info.get("has_text") else "")
        if not changed and text and not settled:
            self.insertPlainText(text)
            branch += "+text_fallback"
            after = self._paste_state()
            if self._paste_diagnostics_active:
                record = _paste_record(branch, mime_info, before, after,
                                       fallback=True)
                record["branch_settled"] = settled
                record = self._paste_contract(record)
                self._record_paste_diag(record)
                logger.warning(
                    "Ctrl+V: MIME branch produced no document change; the "
                    "plain-text representation was inserted instead. "
                    "clipboard=%s record=%s", mime_info, record)
            return
        after = self._paste_state()
        if not self._paste_diagnostics_active:
            return
        record = _paste_record(branch, mime_info, before, after,
                               fallback=False)
        record["branch_settled"] = settled
        record = self._paste_contract(record)
        self._record_paste_diag(record)
        if (not changed and not settled
                and mime_info.get("text_stripped_length")):
            logger.warning(
                "Ctrl+V produced NO document change and no file/link action "
                "although the clipboard carries usable text. clipboard=%s "
                "record=%s", mime_info, record)

    def _document_revision(self):
        try:
            return self.document().revision()
        except Exception:
            return None

    def _insert_from_mime_data(self, source):
        """The MIME-aware insert, returning the BRANCH it took.

        Behaviour is unchanged; the label is what turns "nothing appeared"
        into a named cause, and `self._paste_settled` records whether the
        branch deliberately consumed the paste even with no text inserted
        (file attached, dialog answered, empty file read).
        """
        self._paste_settled = False
        try:
            has_urls = bool(source.hasUrls())
        except Exception:
            has_urls = False
        try:
            has_image = bool(source.hasImage())
        except Exception:
            has_image = False
        urls = _mime_urls(source) if has_urls else []
        if has_urls and (not has_image or any(u.isLocalFile() for u in urls)):
            # Paste of copied files (Ctrl+V from Explorer) — no drag overlay.
            # A text-based file normally lands as its CONTENT (T-752), but the
            # operator can switch the paste to the path itself; binary files
            # keep the file/link choice either way.
            path_mode = text_file_paste_style(self.main_win) == "path"
            labels = []
            for url in urls:
                if url.isLocalFile():
                    path = url.toLocalFile()
                    ext = os.path.splitext(path)[1].lower()
                    if ext in self.IMAGE_EXTENSIONS:
                        labels.append("urls_image")
                        self._paste_settled = True
                        # T-1330: no forced line break. The image lands where
                        # the caret is; the user decides what follows it.
                        self._paste_image_inline(self.image_paste_markup(
                            os.path.basename(path), url.toString(QUrl.ComponentFormattingOption.FullyEncoded)))
                    elif ext in TEXT_EXTENSIONS or not ext:
                        if path_mode:
                            labels.append("urls_file_path")
                            self._paste_settled = True
                            if labels.count("urls_file_path") > 1:
                                self.insertPlainText("\n")
                            self.insertPlainText(path)
                            continue
                        try:
                            text_to_insert = _read_text_file(path)
                            labels.append("urls_file_text")
                            if text_to_insert:
                                self._paste_settled = True
                                self.insertPlainText(text_to_insert)
                            else:
                                labels.append("urls_file_empty")
                        except Exception:
                            # The read itself failed: NOT settled, so usable
                            # text on the same clipboard still reaches the
                            # caret instead of the paste vanishing
                            # (T-1269C append).
                            labels.append("urls_file_unreadable")
                            logger.debug(
                                "Ctrl+V local text-file URL read failed "
                                "(URL count=%s)", len(urls), exc_info=True)
                    else:
                        choice = self._ask_binary_drop_choice(os.path.basename(path))
                        if choice == "file":
                            labels.append("urls_binary_file")
                            self._paste_settled = True
                            self.main_win.add_files_to_active_silo([path])
                        elif choice == "files_link":
                            labels.append("urls_binary_link")
                            self._paste_settled = True
                            self.main_win.add_links_to_active_silo([path])
                        elif choice == "editor_link":
                            labels.append("urls_editor_link")
                            self._paste_settled = True
                            name = os.path.basename(path)
                            clean_path = path.replace("\\", "/")
                            text_to_insert = f"[{name}](file:///{clean_path})"
                            self.insertPlainText(text_to_insert)
                        else:
                            # Dismissed / unusable answer: deliberately NOT
                            # settled, so plain text (when present) is used.
                            labels.append("urls_binary_cancelled")
                else:
                    labels.append("urls_remote")
                    url_text = url.toString()
                    if url_text:
                        self._paste_settled = True
                        self.insertPlainText(url_text + "\n")
                    else:
                        labels.append("urls_remote_unusable")
            if not labels:
                # hasUrls() with an EMPTY list: the old code returned here with
                # nothing done at all.
                return "urls_empty"
            return "|".join(labels)
        if has_image:
            # Paste image from clipboard (FastCapture, screenshot, etc.)
            # Save to the silo's file folder and insert a markdown image ref
            try:
                image = source.imageData()
                image_invalid = image is None or image.isNull()
            except Exception:
                image = None
                image_invalid = True
            if image_invalid:
                # A payload that CLAIMS an image but decodes to nothing is the
                # silent-no-op shape this wave is about: returned unsettled, so
                # text on the same clipboard is used instead of the paste
                # disappearing (T-1269C append).
                return "image_no_payload"
            import datetime

            from fastprompter.ui.file_container import _unique_dest
            try:
                folder = self.main_win._silo_folder_dir(
                    getattr(self.main_win, "active_temp_slot", 0),
                    getattr(self.main_win, "active_is_archive", False))
                os.makedirs(folder, exist_ok=True)
                stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                name = _unique_dest(folder, f"paste-{stamp}.png")
                if image.save(name, "PNG"):
                    markup = self.image_paste_markup(
                        os.path.basename(name), QUrl.fromLocalFile(name).toString())
                    self._paste_image_inline(markup)
                    # T-1409: record when this media first entered the silo.
                    # This is the Added column's primary authority, and the
                    # one rung of its chain that survives a file being touched,
                    # copied or restored. It RECORDS a time and nothing else:
                    # it never owns, renames or deletes the media.
                    try:
                        note = getattr(self.main_win,
                                       "_silo_media_note_first_seen", None)
                        if callable(note):
                            note(self.main_win._active_silo_id(), [name])
                    except Exception:
                        pass
                    # Refresh file container if open.
                    # Guard with ignore_focus_loss: the file container
                    # is a Qt.Tool window when undocked, and touching
                    # it can fire WindowDeactivate on the main window,
                    # which hides it via changeEvent (T-732).
                    try:
                        fc = getattr(self.main_win, "_file_container", None)
                        if fc is not None:
                            prev = getattr(self.main_win, "ignore_focus_loss", False)
                            self.main_win.ignore_focus_loss = True
                            try:
                                fc.refresh()
                            finally:
                                self.main_win.ignore_focus_loss = prev
                    except Exception:
                        pass
                    self._paste_settled = True
                    return "image_saved"
                # The save itself failed: no file, no insertion -> unsettled,
                # so plain text still lands (T-1269C append).
                return "image_save_failed"
            except Exception:
                logger.exception("paste image failed")
                return "image_error"
        try:
            has_text = bool(source.hasText())
        except Exception:
            has_text = False
        if has_text:
            text = _mime_text(source).strip().strip('\"')
            # Selected text + a URL on the clipboard -> wrap the selection as
            # a markdown link instead of replacing it with the raw URL
            cursor = self.textCursor()
            if cursor.hasSelection() and text and "\n" not in text:
                url = QUrl(text)
                if url.isValid() and url.scheme() in ("http", "https", "ftp", "file"):
                    selected = cursor.selectedText().replace(" ", "\n")
                    text_to_insert = f"[{selected}]({text})"
                    self.textCursor().insertText(text_to_insert)
                    self._paste_settled = True
                    return "text_selection_url"
            # Plain text file path — insert as markdown link, or READ the file
            # when it is a text file (T-752). The link branch below stays for
            # binary/image files; a text file path pastes its content.
            # exists_within, not os.path.exists: this runs on the GUI thread for
            # every short paste, and an unreachable UNC path froze the window for
            # a measured 93 seconds. See fastprompter.utils.paths.
            if text and len(text) < 260 and "\n" not in text:
                if QUrl(text).isLocalFile():
                    text = QUrl(text).toLocalFile()
                normalized = os.path.normpath(text)
                if exists_within(normalized):
                    name = os.path.basename(normalized)
                    url = QUrl.fromLocalFile(normalized).toString(
                        QUrl.ComponentFormattingOption.FullyEncoded)
                    if os.path.splitext(name)[1].lower() in self.IMAGE_EXTENSIONS:
                        # An image path pasted as a plain link is the whole
                        # T-724 regression: it rendered as raw `[name](...)`
                        # text and could not be clicked.
                        text_to_insert = self.image_paste_markup(name, url)
                        self.insertPlainText(text_to_insert)
                        self._paste_settled = True
                        return "text_path_image"
                    elif os.path.splitext(name)[1].lower() in TEXT_EXTENSIONS \
                            or not os.path.splitext(name)[1]:
                        if text_file_paste_style(self.main_win) == "path":
                            self.insertPlainText(normalized)
                            self._paste_settled = True
                            return "text_path_path"
                        try:
                            text_to_insert = _read_text_file(normalized)
                            self.insertPlainText(text_to_insert)
                            self._paste_settled = True
                            return "text_path_content"
                        except Exception:
                            # An unreadable path is NOT settled: the raw text on
                            # the clipboard still lands instead of the paste
                            # doing nothing at all (T-1269C append).
                            logger.debug(
                                "Ctrl+V plain text file path read failed",
                                exc_info=True)
                            return "text_path_read_error"
                    else:
                        text_to_insert = f"[{name}]({url})"
                        self.insertPlainText(text_to_insert)
                        self._paste_settled = True
                        return "text_path_link"
            text_to_insert = _mime_text(source)
            self.insertPlainText(text_to_insert)
            self._paste_settled = True
            return "text_plain"
        return "empty_mime"

    def wheelEvent(self, event):
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            # Some trackpads report only pixelDelta (angleDelta stays 0),
            # which made Ctrl+wheel zoom silently do nothing on them
            delta = event.angleDelta().y() or event.pixelDelta().y()
            if delta:
                self.main_win.adjust_font_size(1 if delta > 0 else -1)
                event.accept()
                return
        super().wheelEvent(event)

    # Alt+arrow moves a SiloKanban card. Alt is free in the editor, and the
    # gesture matches what the arrows already mean: direction.
    _KANBAN_ARROWS = None      # built lazily; Qt enums are not module-level

    # Editing keys Qt handles itself. `hotkey` is the generic event, the same
    # one every unnamed registered shortcut uses, so these are re-mappable in
    # the Sound Settings dialog like everything else.
    _BUILTIN_KEY_SOUNDS = {
        Qt.Key.Key_A: "select_all",
        Qt.Key.Key_C: "copy",
        Qt.Key.Key_V: "paste",
        Qt.Key.Key_X: "cut",
    }

    def keyPressEvent(self, event):
        if getattr(self, "_suppress_interaction_recording", False):
            self._key_press_impl(event)
            return

        mods = event.modifiers()
        is_ctrl_or_ctrl_shift = (
            mods == Qt.KeyboardModifier.ControlModifier
            or mods == (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        )
        k = event.key()
        physical = _SCAN_TO_KEY.get(event.nativeScanCode())
        if is_ctrl_or_ctrl_shift and (k in (Qt.Key.Key_Z, Qt.Key.Key_Y) or physical in (Qt.Key.Key_Z, Qt.Key.Key_Y)):
            self._key_press_impl(event)
            return

        doc = self.document()
        if doc is None or sip.isdeleted(doc):
            self._key_press_impl(event)
            return

        pre_state = self._capture_cursor_state()
        pre_rev = doc.revision()
        pre_steps = doc.availableUndoSteps()
        is_repeat = event.isAutoRepeat()

        self._key_press_impl(event)

        cur_doc = self.document()
        if cur_doc is not doc or cur_doc is None or sip.isdeleted(cur_doc):
            return
        if getattr(self, "_suppress_interaction_recording", False):
            return

        if cur_doc.revision() != pre_rev or cur_doc.availableUndoSteps() != pre_steps:
            return

        post_state = self._capture_cursor_state()
        if is_repeat:
            history = get_document_interaction_history(cur_doc)
            if history and history.can_undo():
                history.update_top_after(post_state)
            else:
                self._record_selection_interaction_if_meaningful(pre_state, post_state)
        else:
            self._record_selection_interaction_if_meaningful(pre_state, post_state)

    def _key_press_impl(self, event):
        if event.key() == Qt.Key.Key_Escape and getattr(self, "_line_drag_source_block", None) is not None:
            self._cancel_line_drag()
            event.accept()
            return
        mods = event.modifiers()

        if mods == Qt.KeyboardModifier.ControlModifier and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._toggle_checkboxes()
            event.accept()
            return

        if mods == Qt.KeyboardModifier.AltModifier:
            if self._KANBAN_ARROWS is None:
                type(self)._KANBAN_ARROWS = {
                    Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0),
                    Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1),
                }
            step = self._KANBAN_ARROWS.get(event.key())
            # only swallow the key when a card really moved: Alt+arrow has to
            # stay inert in ordinary prose
            if step and self.kanban_move(*step):
                event.accept()
                return
            
        mw = self.main_win
        
        if mods == Qt.KeyboardModifier.NoModifier and event.key() == Qt.Key.Key_Delete:
            if not self.toPlainText().strip():
                from PyQt6.QtWidgets import QMessageBox
                reply = QMessageBox.question(
                    self,
                    tr("Trash, not delete", getattr(mw, "_current_lang", "EN")),
                    tr("Delete this silo and move it to trash?", getattr(mw, "_current_lang", "EN")),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No
                )
                if reply == QMessageBox.StandardButton.Yes:
                    is_archive = getattr(mw, "active_is_archive", False)
                    mw.trash_silo(mw.active_temp_slot, is_archive)
                event.accept()
                return

        from PyQt6.QtGui import QKeySequence
        key_val = event.key()
        # event.key() follows the ACTIVE LAYOUT, so on a Russian keyboard the
        # physical B key reports Key_I - and Ctrl+B fired italic instead of
        # bold. Not a miss: the wrong command, silently. The scan code is the
        # physical position and does not move with the layout, so it decides
        # when it is one we know.
        physical = _SCAN_TO_KEY.get(event.nativeScanCode())
        if physical is not None:
            key_val = physical
        if key_val > 0 and key_val != Qt.Key.Key_unknown:
            # Need to handle Qt's quirk where Shift+Ctrl+S can parse strangely if we don't use exact match
            # But QKeySequence(key_val | mods.value) is standard.
            seq_str = QKeySequence(key_val | mods.value).toString()

            def matches(name, default):
                configured = mw.data.get(name, default)
                canonical = QKeySequence(configured).toString() if configured else ""
                if canonical in _RESERVED_EDITING_SEQUENCES:
                    # Reserved for the editor's own editing keys (see
                    # _RESERVED_EDITING_SEQUENCES): the configured command does
                    # not get to steal Ctrl+V, and the collision is reported
                    # instead of leaving two silent owners of one chord.
                    self._note_reserved_hotkey_conflict(name, canonical)
                    return False
                return bool(seq_str) and seq_str == canonical

            # One dispatch table from ui.hotkey_spec, so the editor, the
            # Shortcut settings and the help sheet cannot drift apart. A new
            # editor hotkey is added THERE, not by hand-editing this ladder.
            from fastprompter.ui.hotkey_spec import EDITOR_HOTKEYS
            for hk in EDITOR_HOTKEYS:
                if matches(hk.key_name, hk.default):
                    hk.action(mw)
                    event.accept()
                    return

        if is_strike_shortcut(event):
            # Strikethrough is non-configurable (not in hotkey settings)
            try:
                if hasattr(mw, "play_sound"):
                    mw.play_sound("strike")
            except Exception:
                pass
            mw.apply_format("strike")
            event.accept()
            return

        # Qt's own editing shortcuts never pass through add_shortcut, so the
        # T-735 wrapper could not reach them and Ctrl+A was silent while every
        # registered hotkey had a sound. Play and fall through — the event is
        # NOT accepted here, Qt still does the editing.
        #
        # T-1269C: `key_val` here, not `event.key()`. The configurable
        # hotkeys were normalized to the PHYSICAL key by T-735, but the
        # standard editing four were left on the raw layout-dependent key,
        # so on a Russian layout Ctrl+A/C/V/X were silently dead: no sound,
        # no editing, nothing logged. Sound and action must agree on ONE key
        # identity, or "the paste sound played" stops being evidence about
        # the paste.
        std_key = key_val
        if mods == Qt.KeyboardModifier.ControlModifier:
            event_name = self._BUILTIN_KEY_SOUNDS.get(std_key)
            # T-1269C append: the cue must not outlive the ability to paste.
            # `_paste_block_reason()` is the SAME predicate `_paste_from_keyboard`
            # consults, so "paste sound played, nothing inserted" can never
            # again be produced by a read-only/hidden/disabled editor: the cue
            # is suppressed exactly when the paste would be refused, and the
            # refusal is recorded with its reason instead.
            if event_name and not (std_key == Qt.Key.Key_V
                                   and self._paste_block_reason()):
                try:
                    mw.play_sound(event_name)
                except Exception:
                    pass
            # Qt matches its own Cut/SelectAll shortcuts on the raw key too,
            # so under a non-Latin layout they never fire. Only that case is
            # intercepted — on a Latin layout the event still falls through
            # to Qt exactly as before.
            if std_key == Qt.Key.Key_A:
                self.selectAll()
                event.accept()
                return
            if std_key != event.key():
                if std_key == Qt.Key.Key_X and not self.isReadOnly():
                    self.cut()
                    event.accept()
                    return

        is_ctrl_z = (mods == Qt.KeyboardModifier.ControlModifier and (event.key() == Qt.Key.Key_Z or std_key == Qt.Key.Key_Z))
        is_ctrl_y = (mods == Qt.KeyboardModifier.ControlModifier and (event.key() == Qt.Key.Key_Y or std_key == Qt.Key.Key_Y))
        is_ctrl_shift_z = (mods == (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier) and (event.key() == Qt.Key.Key_Z or std_key == Qt.Key.Key_Z))

        if is_ctrl_z or is_ctrl_y or is_ctrl_shift_z:
            if is_ctrl_z:
                if hasattr(mw, "_smart_undo"): mw._smart_undo()
            else:
                if hasattr(mw, "_smart_redo"): mw._smart_redo()
            event.accept()
            return

        if mods & Qt.KeyboardModifier.ControlModifier and event.key() in (Qt.Key.Key_Home, Qt.Key.Key_End):
            cursor = self.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.Start if event.key() == Qt.Key.Key_Home else QTextCursor.MoveOperation.End)
            self.setTextCursor(cursor)
            self.ensureCursorVisible()
            event.accept()
            return

        if mods & Qt.KeyboardModifier.ControlModifier and event.key() in (
                Qt.Key.Key_Plus, Qt.Key.Key_Equal, Qt.Key.Key_Minus, Qt.Key.Key_Underscore):
            zoom_in = event.key() in (Qt.Key.Key_Plus, Qt.Key.Key_Equal)
            try:
                if hasattr(mw, "play_sound"):
                    mw.play_sound("zoom_in" if zoom_in else "zoom_out")
            except Exception:
                pass
            self.main_win.adjust_ui_scale(0.05 if zoom_in else -0.05)
            event.accept()
            return

        if event.key() == Qt.Key.Key_Home:
            cursor = self.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.Start)
            self.setTextCursor(cursor)
            self.ensureCursorVisible()
            event.accept()
            return

        if event.key() == Qt.Key.Key_End:
            cursor = self.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            self.setTextCursor(cursor)
            self.ensureCursorVisible()
            event.accept()
            return

        # T-1269C: std_key, so the copy contract holds on every layout.
        if std_key == Qt.Key.Key_C and mods == Qt.KeyboardModifier.ControlModifier:
            # Copy-All is the toolbar contract ("Copy all text (Ctrl+C)"), so
            # with no selection copy the WHOLE document straight to the
            # clipboard. Selecting the document first (the old route) left the
            # editor fully highlighted, and the next keystroke wiped the prompt.
            if self.textCursor().hasSelection():
                if std_key == event.key():
                    super().keyPressEvent(event)
                else:
                    # Non-Latin layout: Qt's own Copy shortcut matches the raw
                    # key and would never fire, so the selection is copied
                    # directly. Same action, reached by the physical key.
                    self.copy()
            else:
                QApplication.clipboard().setText(self.toPlainText())
            cb_ctrl_c = getattr(self.main_win, "cb_ctrl_c", None)
            ctrl_c_hides = (
                cb_ctrl_c.isChecked() if cb_ctrl_c is not None
                else self.main_win.data.get("ctrl_c_closes", "True") == "True"
            )
            if ctrl_c_hides:
                QTimer.singleShot(10, weak_qt_callback(
                    self.main_win, lambda window: window.hide_and_save()))
            return

        # T-1269C: std_key. `self.paste()` is the MIME-aware route
        # (insertFromMimeData), so image, file/URL and selection+URL pastes
        # keep their behaviour — this only decides WHICH key reaches it.
        if std_key == Qt.Key.Key_V and mods == Qt.KeyboardModifier.ControlModifier:
            self._paste_from_keyboard(event)
            event.accept()
            return

        if event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab) and mods in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier):
            # Inside a SiloTable, Tab walks the cells. Checked before the
            # indent path because four spaces inside a table row is never
            # what Tab was meant to do there.
            if not self.textCursor().hasSelection():
                forward = (event.key() == Qt.Key.Key_Tab
                           and mods == Qt.KeyboardModifier.NoModifier)
                if self.table_move_cell(forward=forward):
                    event.accept()
                    return
            cursor = self.textCursor()
            if cursor.hasSelection():
                # Block indentation
                start_block = self.document().findBlock(cursor.selectionStart()).blockNumber()
                end_block = self.document().findBlock(cursor.selectionEnd()).blockNumber()
                
                # if selection ends exactly at the start of a block, don't indent that block
                if cursor.selectionEnd() == self.document().findBlockByNumber(end_block).position() and end_block > start_block:
                    end_block -= 1
                
                edit_cursor = QTextCursor(self.document())
                edit_cursor.beginEditBlock()
                for b in range(start_block, end_block + 1):
                    edit_cursor.setPosition(self.document().findBlockByNumber(b).position())
                    if event.key() == Qt.Key.Key_Tab and mods == Qt.KeyboardModifier.NoModifier:
                        edit_cursor.insertText("    ")
                    elif event.key() == Qt.Key.Key_Backtab or mods == Qt.KeyboardModifier.ShiftModifier:
                        edit_cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
                        text = edit_cursor.selectedText()
                        if text.startswith("    "):
                            edit_cursor.insertText(text[4:])
                        elif text.startswith("\t"):
                            edit_cursor.insertText(text[1:])
                edit_cursor.endEditBlock()
                event.accept()
                return
            else:
                # Single line Tab handling: "shift the cursor with the • accordingly"
                block = cursor.block()
                text = block.text()
                pos = cursor.positionInBlock()
                if text.lstrip().startswith("• "):
                    indent = len(text) - len(text.lstrip())
                    if pos <= indent + 2:
                        edit_cursor = QTextCursor(self.document())
                        edit_cursor.beginEditBlock()
                        edit_cursor.setPosition(block.position())
                        if event.key() == Qt.Key.Key_Tab and mods == Qt.KeyboardModifier.NoModifier:
                            edit_cursor.insertText("    ")
                        elif event.key() == Qt.Key.Key_Backtab or mods == Qt.KeyboardModifier.ShiftModifier:
                            if text.startswith("    "):
                                edit_cursor.movePosition(QTextCursor.MoveOperation.Right, QTextCursor.MoveMode.KeepAnchor, 4)
                                edit_cursor.removeSelectedText()
                            elif text.startswith("\t"):
                                edit_cursor.movePosition(QTextCursor.MoveOperation.Right, QTextCursor.MoveMode.KeepAnchor, 1)
                                edit_cursor.removeSelectedText()
                        edit_cursor.endEditBlock()
                        event.accept()
                        return


        if event.key() == Qt.Key.Key_Backspace and (mods & Qt.KeyboardModifier.AltModifier):
            try:
                cursor = self.textCursor()
                if cursor.hasSelection():
                    cursor.removeSelectedText()
                else:
                    cursor.movePosition(QTextCursor.MoveOperation.PreviousWord, QTextCursor.MoveMode.KeepAnchor)
                    cursor.removeSelectedText()
                self.setTextCursor(cursor)
            except Exception:
                pass
            event.accept()
            return

        if event.key() == Qt.Key.Key_Space and mods == Qt.KeyboardModifier.NoModifier:
            if self.main_win.data.get("auto_bullet", "False") == "True":
                cursor = self.textCursor()
                if not cursor.hasSelection():
                    block = cursor.block()
                    text_in_block = block.text()
                    pos_in_block = cursor.positionInBlock()
                    text_before = text_in_block[:pos_in_block]
                    stripped = text_before.lstrip()
                    if stripped in ("-", "*", "+"):
                        cursor.movePosition(QTextCursor.MoveOperation.Left,
                                            QTextCursor.MoveMode.KeepAnchor, len(text_before))
                        cursor.insertText(text_before[:len(text_before) - len(stripped)] + "\u2022 ")
                        self.setTextCursor(cursor)
                        event.accept()
                        return

        # Auto-bullet continuation: Enter on a bullet line starts the next
        # line with the same bullet (blank line between them if
        # bullet_double_line is on); Enter on an empty bullet removes it.
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and mods == Qt.KeyboardModifier.NoModifier:
            cursor = self.textCursor()
            if not cursor.hasSelection():
                # Enter in a table adds a ROW rather than splitting the row in
                # half, which is what a bare newline does to markdown.
                if self.table_at_caret() and self.table_new_row():
                    event.accept()
                    return
                block_text = cursor.block().text()
                stripped = block_text.lstrip()

                if stripped == "---":
                    before, after = self.main_win.divider_counts()
                    cursor.beginEditBlock()
                    cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock)
                    cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
                    cursor.insertText("\n" * before + "---" + "\n" * after + "\u2022 ")
                    cursor.endEditBlock()
                    self.setTextCursor(cursor)
                    self.ensureCursorVisible()
                    event.accept()
                    return

                indent = block_text[:len(block_text) - len(stripped)]
                m = re.match(r'^([\u2022\-\*\+])[ \t]+(.*)$', stripped)

                # The user requested double line to work independently of the 'auto_bullet' check if toggled,
                # or just ensure double lines append correctly. We will allow auto-continuation if either
                # auto_bullet is True OR bullet_double_line is True.
                wants_auto_bullet = self.main_win.data.get("auto_bullet", "False") == "True"
                double = self.main_win.data.get("bullet_double_line", "False") == "True"

                if m and cursor.positionInBlock() >= len(block_text) - len(m.group(2)) and (wants_auto_bullet or double):
                    if m.group(2).strip():
                        sep = "\n\n" if double else "\n"
                        cursor.insertText(sep + indent + m.group(1) + " ")
                        self.setTextCursor(cursor)
                        self.ensureCursorVisible()
                        event.accept()
                        return
                    # Empty bullet: Enter clears the marker instead of continuing
                    cursor.beginEditBlock()
                    cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock)
                    cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock,
                                        QTextCursor.MoveMode.KeepAnchor)
                    cursor.removeSelectedText()
                    cursor.endEditBlock()
                    self.setTextCursor(cursor)
                    event.accept()
                    return

        pre_key = event.key()
        pre_cursor = self.textCursor()
        pre_had_selection = pre_cursor.hasSelection()
        pre_revision = self.document().revision()

        try:
            # Swallow native Ctrl+B/I/U so user rebinding works fully
            if mods == Qt.KeyboardModifier.ControlModifier and event.key() in (Qt.Key.Key_B, Qt.Key.Key_I, Qt.Key.Key_U):
                event.accept()
                return

            if getattr(self, "_undo_boundary_pending", False) and event.text():
                # First keystroke after a formatting command. Qt would merge
                # this insertion into that command's undo entry, so one
                # Ctrl+Z would revert BOTH — wrap it in its own edit block to
                # force a separate undo step. Only the first keystroke needs
                # it; the rest coalesce into normal typing as usual.
                self._undo_boundary_pending = False
                guard = self.textCursor()
                guard.beginEditBlock()
                try:
                    super().keyPressEvent(event)
                finally:
                    guard.endEditBlock()
            else:
                super().keyPressEvent(event)
        except Exception:
            logger.exception("keyPressEvent handling failed")
            event.accept()
            return

        # Typewriter / delete sounds (T-709, T-1242 append D1-D8).  The
        # selection was captured in pre_* BEFORE super() ran, so a Delete over a
        # selection is still classified as delete_selection (D3).  A keystroke
        # that edits nothing (caret at doc start/end, read-only) leaves the
        # document revision unchanged, so no sound is emitted (D4).
        txt = event.text()
        if txt and txt.isprintable() and not (
            mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier)
        ):
            try:
                self.main_win.play_sound("type")
            except Exception:
                pass
        elif pre_key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
            # Family semantics (D5/D6): Backspace stays its own event even over
            # a selection; Delete splits into forward vs selected-text.
            if pre_key == Qt.Key.Key_Backspace:
                event_name = "backspace"
            elif pre_had_selection:
                event_name = "delete_selection"
            else:
                event_name = "delete_forward"
            if self.document().revision() != pre_revision:
                try:
                    self.main_win.play_sound(event_name)
                except Exception:
                    pass

    @staticmethod
    def _whole_block_cursor(block):
        """Cursor spanning the ENTIRE block, wrapped lines included.

        A bare caret plus FullWidthSelection only tints the visual line the
        caret sits on, so a long wrapped paragraph got one stripe and the
        continuation lines stayed untinted. Selecting the block makes the
        tint cover every visual row it occupies.
        """
        return QTextCursor(block)

    def _theme_accent(self, fallback):
        """Accent colour of the active theme, for 'auto' colour settings."""
        try:
            cache = getattr(self.main_win, "_theme_cache", None)
            if cache and cache.get("raw_colors"):
                return cache["raw_colors"].get("accent", fallback)
        except Exception:
            pass
        return fallback

    # ---- line temperature: show where you have recently been -----------
    def _heat_enabled(self):
        try:
            return self.main_win.data.get("line_heat", "False") == "True"
        except Exception:
            return False

    def invalidate_word_count(self):
        self._words_dirty = True
        self._aggregate_word_count = None
        self._arm_word_count_settle()

    def _arm_word_count_settle(self):
        """Coalesce structural edits only when the word estimate is visible."""
        settings = getattr(self.main_win, "data", {})
        if (settings.get("show_token_count") != "True"
                or settings.get("token_mode") != "words"):
            return
        timer = getattr(self, "_word_count_settle_timer", None)
        if timer is None or sip.isdeleted(timer):
            return
        timer.start()

    def word_count_if_known(self):
        """The cached total, or None while the aggregate is untrustworthy.

        PERF-004: a caller that only wants to DISPLAY a number must use this.
        ``document_word_count`` is exact but may pay a full traversal; asking
        it from a per-keystroke label refresh is what made structural edits
        expensive. None means "no honest answer cached yet" — the settle timer
        will publish one shortly.
        """
        if (getattr(self, "_words_dirty", True)
                or self.document().revision() != self._word_count_revision):
            # Switching from character estimates to words can be the first
            # request since an edit. Do not postpone an already pending count.
            self._words_dirty = True
            if not self._word_count_settle_timer.isActive():
                self._arm_word_count_settle()
            return None
        return self._aggregate_word_count

    def document_word_count(self):
        """One Qt snapshot per stale aggregate, without touching block metadata."""
        doc = self.document()
        if not doc:
            return 0
        if (getattr(self, "_words_dirty", True)
                or doc.revision() != self._word_count_revision):
            # Plain text maps Qt frame/table boundaries to whitespace. Raw
            # text leaves U+FDD0/U+FDD1 between cells, merging adjacent words.
            text = None
            if getattr(self.main_win, "text_area", None) is self:
                snapshot = getattr(self.main_win, "_editor_text_snapshot", None)
                if callable(snapshot):
                    text = snapshot()
            total = word_count(doc.toPlainText() if text is None else text)
            self._word_count_revision = doc.revision()
            self._word_count_units = doc.characterCount()
            self._aggregate_word_count = total
            self._words_dirty = False
            timer = getattr(self, "_word_count_settle_timer", None)
            if timer is not None and not sip.isdeleted(timer):
                timer.stop()   # the recount already happened
            return total
        return self._aggregate_word_count

    def _settle_word_count(self):
        """Timer body: recount once, then tell the top bar the real number."""
        if _sip_deleted(self):
            return
        if not getattr(self, "_words_dirty", False):
            return
        self.document_word_count()
        self._publish_word_count()

    def _publish_word_count(self):
        """Hand the freshly reconciled count to whoever paints it."""
        mw = getattr(self, "main_win", None)
        if mw is None or _sip_deleted(mw):
            return
        update = getattr(mw, "_update_token_count_label", None)
        if update is None:
            return
        try:
            update()
        except Exception:
            logger.debug("word count label refresh failed")

    def _on_contents_change(self, position, removed, added):
        """Document changed — rebuild the background tints and word count."""
        if sip.isdeleted(self):
            return
        doc = self.document()
        if doc and not sip.isdeleted(doc):
            mw = getattr(self, "main_win", None)
            in_undo_redo = (
                getattr(self, "_suppress_interaction_recording", False)
                or (mw and (getattr(mw, "_in_smart_undo", False) or getattr(mw, "_in_smart_redo", False)))
            )
            if not in_undo_redo and (removed > 0 or added > 0):
                history = getattr(doc, "_fastprompter_interaction_history", None)
                if history is not None:
                    history.clear_redo()
                if mw and hasattr(mw, "_undo_kinds"):
                    kinds = mw._undo_kinds()
                    if kinds and "interaction" in kinds:
                        mw._undo_kinds()[:] = [k for k in kinds if k != "interaction"]
            # A pure insertion can only change runs touching its two edges.
            # Qt offsets stay in UTF-16 units. Even a single surrogate from
            # a neighbouring emoji is enough to classify it as non-space.
            if (removed == 0 and 0 < added <= 4096
                    and not getattr(self, "_words_dirty", True)
                    and self._word_count_units + added == doc.characterCount()
                    and doc.findBlock(position) == doc.findBlock(position + added)):
                self._aggregate_word_count += self._inserted_word_delta(doc, position, added)
                self._word_count_units = doc.characterCount()
                self._word_count_revision = doc.revision()
            else:
                self._mark_words_dirty()
        self.refresh_extra_selections()

    @staticmethod
    def _inserted_word_delta(doc, position, added):
        block = doc.findBlock(position)
        end = position + added
        left = doc.characterAt(position - 1) if position > block.position() else ""
        right = doc.characterAt(end) if end < block.position() + block.length() - 1 else ""
        if added == 1:
            inserted = doc.characterAt(position)
        else:
            cursor = QTextCursor(doc)
            cursor.setPosition(position)
            cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            inserted = cursor.selectedText()
        return len((left + inserted + right).split()) - len((left + right).split())

    def _mark_words_dirty(self):
        """Defer one exact recount after a deletion, structural edit or large paste."""
        self._words_dirty = True
        self._aggregate_word_count = None
        self._arm_word_count_settle()

    def _stamp_edited_blocks(self, position, removed, added):
        """Timestamp every block the change touched."""
        # same reason as _on_contents_change: the document can outlive us, and
        # self.document() on a dead editor is an access violation
        if sip.isdeleted(self):
            return
        if not self._heat_enabled():
            return
        doc = self.document()
        if doc is None or sip.isdeleted(doc):
            return
        if doc.blockCount() > 2000:      # same ceiling as the other per-block work
            return
        import time as _t

        now = _t.time()
        try:
            first = doc.findBlock(position)
            last = doc.findBlock(max(position, position + added))
            block = first
            while block.isValid():
                stamp_heat(block, now)
                if block.blockNumber() >= last.blockNumber():
                    break
                block = block.next()
        except Exception:
            logger.debug("line heat stamp failed")

    # age -> (settings key, fallback colour). Same buckets and the same
    # custom-colour keys the silo recency tint uses, so the two read as one
    # system rather than two unrelated colour schemes.
    _HEAT_BUCKETS = (
        (60, "overlay_new", "#6a5555"),
        (3600, "overlay_recent", "#6a5a40"),
        (86400, "overlay_day", "#5a5a30"),
    )

    def _heat_window(self):
        """How long a line stays warm, in minutes (user-settable)."""
        try:
            minutes = int(self.main_win.data.get("line_heat_minutes", "1440"))
        except (TypeError, ValueError):
            minutes = 1440
        return max(1, min(60 * 24 * 30, minutes)) * 60

    def _heat_colour_for(self, age, span, custom):
        """Colour for a line of this age, over the user's chosen window.

        Rescales the shared overlay palette onto whatever window length the
        user picked, so a 10-minute window still runs the full spectrum
        rather than sitting on one colour.
        """
        ratio = max(0.0, min(1.0, age / span if span else 1.0))
        mode = (self.main_win.data.get("line_heat_palette", "warm") or "warm").lower()
        if mode == "accent":
            return QColor(self._theme_accent("#6a5555"))
        stops = [custom.get(key, fallback) for _lim, key, fallback in self._HEAT_BUCKETS]
        if mode == "cool":
            stops = list(reversed(stops))
        pos = ratio * (len(stops) - 1)
        low = int(pos)
        high = min(low + 1, len(stops) - 1)
        from fastprompter.theme.themes import blend_hex
        return QColor(blend_hex(stops[low], stops[high], pos - low))

    def _line_heat_selections(self, doc):
        if not self._heat_enabled():
            return []
        import time as _t

        now = _t.time()
        try:
            strength = int(self.main_win.data.get("line_heat_strength", "18"))
        except (TypeError, ValueError):
            strength = 18
        strength = max(2, min(60, strength))

        try:
            custom = self.main_win._get_custom_colors()
        except Exception:
            custom = {}

        out = []
        block = self._first_visible_block() or doc.firstBlock()
        vp_bottom = self.viewport().height()
        doc_layout = doc.documentLayout()
        y_off = -self.verticalScrollBar().value()
        while block.isValid():
            # only paint what's on screen; heat is decoration, not data
            top = doc_layout.blockBoundingRect(block).translated(0, y_off).top()
            if top > vp_bottom:
                break
            data = block.userData()
            ts = getattr(data, "ts", None)
            if ts is not None:
                age = now - ts
                span = self._heat_window()
                if age < span:
                    colour = self._heat_colour_for(age, span, custom)
                    if colour.isValid():
                        # fade across the whole window so it cools gradually
                        fade = 1.0 - (age / span) * 0.75
                        colour.setAlpha(round(255 * strength / 100 * fade))
                        sel = QTextEdit.ExtraSelection()
                        sel.format.setBackground(colour)
                        sel.format.setProperty(
                            QTextFormat.Property.FullWidthSelection, True)
                        sel.cursor = self._whole_block_cursor(block)
                        out.append(sel)
            block = block.next()
        return out

    def _hover_line_selection(self, doc):
        """A faint wash over the line under the mouse.

        Just enough to say "this is the line you're pointing at" without
        competing with the caret's own line or the text itself.
        """
        if self.main_win.data.get("hover_line", "True") != "True":
            return []
        num = getattr(self, "_hover_block", None)
        if num is None:
            return []
        block = doc.findBlockByNumber(num)
        if not block.isValid() or not block.isVisible():
            return []
        try:
            pct = int(self.main_win.data.get("hover_line_opacity", "10"))
        except (TypeError, ValueError):
            pct = 10
        pct = max(1, min(60, pct))
        # "auto" (the default) tracks the active theme's accent, so the
        # highlight belongs to whatever skin the user is on; an explicit
        # colour overrides it.
        chosen = (self.main_win.data.get("hover_line_color", "auto") or "auto").strip()
        if chosen.lower() in ("", "auto", "theme"):
            chosen = self._theme_accent("#6aa9ff")
        color = QColor(chosen)
        if not color.isValid():
            color = QColor(self._theme_accent("#6aa9ff"))
        color.setAlpha(round(255 * pct / 100))
        sel = QTextEdit.ExtraSelection()
        sel.format.setBackground(color)
        sel.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
        sel.cursor = self._whole_block_cursor(block)
        return [sel]

    def _code_block_selections(self, doc):
        """Full-width backgrounds for code fence/content lines, drawn behind
        the text by Qt itself (a manual fillRect in paintEvent would land
        after the text is drawn and hide it)."""
        selections = []
        block = doc.firstBlock()
        while block.isValid():
            stripped = block.text().lstrip()
            is_code = (max(0, block.userState()) & 256) or stripped.startswith("```")
            if is_code:
                sel = QTextEdit.ExtraSelection()
                sel.format.setBackground(QColor("#161616"))
                sel.format.setProperty(QTextFormat.Property.FullWidthSelection, True)
                sel.cursor = self._whole_block_cursor(block)
                selections.append(sel)
            block = block.next()
        return selections

    def _paint_line_tints(self, painter, doc, doc_layout, y_off, vp_rect):
        """Hover highlight and edit-heat, drawn over whole block rectangles.

        blockBoundingRect covers every visual row a wrapped paragraph
        occupies, so the tint no longer stops after the first line. Drawn
        translucent (like the zebra stripes) so the text stays readable even
        though this lands after the text is painted.
        """
        import time as _t

        heat_on = self._heat_enabled()
        hover_on = self.main_win.data.get("hover_line", "True") == "True"
        hover_block = getattr(self, "_hover_block", None)
        if not heat_on and not (hover_on and hover_block is not None):
            return

        now = _t.time()
        span = self._heat_window() if heat_on else 0
        try:
            heat_pct = int(self.main_win.data.get("line_heat_strength", "18"))
        except (TypeError, ValueError):
            heat_pct = 18
        heat_pct = max(2, min(60, heat_pct))
        try:
            custom = self.main_win._get_custom_colors()
        except Exception:
            custom = {}

        hover_colour = None
        if hover_on and hover_block is not None:
            try:
                pct = int(self.main_win.data.get("hover_line_opacity", "10"))
            except (TypeError, ValueError):
                pct = 10
            chosen = (self.main_win.data.get("hover_line_color", "auto") or "auto").strip()
            if chosen.lower() in ("", "auto", "theme"):
                chosen = self._theme_accent("#6aa9ff")
            hover_colour = QColor(chosen)
            if not hover_colour.isValid():
                hover_colour = QColor(self._theme_accent("#6aa9ff"))
            hover_colour.setAlpha(round(255 * max(1, min(60, pct)) / 100))

        block = self._first_visible_block() or doc.firstBlock()
        while block.isValid():
            rect = doc_layout.blockBoundingRect(block).translated(0, y_off)
            if rect.top() > vp_rect.height():
                break
            if rect.bottom() >= 0 and block.isVisible():
                full = QRectF(0, rect.top(), vp_rect.width(), rect.height())
                if heat_on:
                    ts = getattr(block.userData(), "ts", None)
                    if ts is not None:
                        age = now - ts
                        if age < span:
                            colour = self._heat_colour_for(age, span, custom)
                            if colour.isValid():
                                fade = 1.0 - (age / span) * 0.75
                                colour.setAlpha(round(255 * heat_pct / 100 * fade))
                                painter.fillRect(full, colour)
                if hover_colour is not None and block.blockNumber() == hover_block:
                    painter.fillRect(full, hover_colour)
            block = block.next()

    def _live_pinned(self):
        """Prune pins whose document is gone, then return the survivors.

        A QTextCursor is a value type, so it is never "deleted" — when its
        document dies it simply goes null and reports -1 positions. Left in
        the list those would render nothing forever and grow without bound.
        """
        pins = getattr(self, "_pinned_cursors", None)
        if pins is None:
            pins = self._pinned_cursors = []
        alive = [c for c in pins if not c.isNull() and c.document() is not None]
        if len(alive) != len(pins):
            pins[:] = alive
        return pins

    def _pinned_extra_selections(self, doc):
        """ExtraSelections for the persistent Ctrl+click word highlights."""
        sels = []
        accent = QColor(self._theme_accent("#D9B340"))
        accent.setAlpha(110)
        for c in self._live_pinned():
            if c.document() is not doc:
                continue        # another silo's pin — not painted here
            start, end = c.selectionStart(), c.selectionEnd()
            if start >= end:
                continue
            cur = QTextCursor(doc)
            cur.setPosition(start)
            cur.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
            sel = QTextEdit.ExtraSelection()
            sel.format.setBackground(accent)
            sel.cursor = cur
            sels.append(sel)
        return sels

    @property
    def _pinned_selections(self):
        """(start, end) of every live pin — a read-only view."""
        return [(c.selectionStart(), c.selectionEnd())
                for c in self._live_pinned()]

    def _toggle_pinned_selection(self, pos):
        """Pin/unpin the word under a Ctrl+click.

        Unpinning matches by OVERLAP, not by exact range: the pin is a live
        cursor that moves with edits, so the word's offsets are no longer the
        ones it was created with and an equality test would never release it.
        """
        cur = self.cursorForPosition(pos)
        if cur is None or cur.isNull():
            return
        if not cur.hasSelection():
            cur.select(QTextCursor.SelectionType.WordUnderCursor)
        if not cur.hasSelection():
            return
        start, end = cur.selectionStart(), cur.selectionEnd()
        pins = self._live_pinned()
        for c in list(pins):
            if c.document() is not cur.document():
                continue
            if start < c.selectionEnd() and c.selectionStart() < end:
                pins.remove(c)
                self.refresh_extra_selections()
                return
        pins.append(QTextCursor(cur))
        self.refresh_extra_selections()

    def _clear_pinned_selections(self):
        """Release every pin (Ctrl+triple-click)."""
        if not getattr(self, "_pinned_cursors", None):
            return
        self._pinned_cursors.clear()
        self.refresh_extra_selections()

    def _ctrl_click_bump(self, pos):
        """Count consecutive Ctrl+left clicks within the double-click
        interval and near the same position. Returns the running count;
        3 means a triple-click, which clears every pin."""
        import time as _t
        now = _t.monotonic()
        last_ts = getattr(self, "_ctrl_click_ts", None)
        last_pos = getattr(self, "_ctrl_click_pos", None)
        if (last_ts is not None
                and (now - last_ts) * 1000 <= QApplication.doubleClickInterval()
                and last_pos is not None
                and (last_pos - QPointF(pos)).manhattanLength() < 20):
            count = getattr(self, "_ctrl_click_count", 0) + 1
        else:
            count = 1
        self._ctrl_click_ts = now
        self._ctrl_click_pos = QPointF(pos)
        self._ctrl_click_count = count
        return count

    def refresh_extra_selections(self):
        """Ask for the background tints (code panels, heat, hover) to be rebuilt.

        Always DEFERRED to the event loop, never run inline, because
        setExtraSelections() schedules a layout pass and a repaint. Running
        that while Qt is mid-paint or mid-document-swap is re-entrant and
        faults inside Qt — an access violation with no Python traceback,
        and the bigger the document the likelier it is. Deferring also
        coalesces the burst of calls a single edit produces.
        """
        if sip.isdeleted(self):
            return
        if getattr(self, "_sel_refresh_pending", False):
            return
        self._sel_refresh_pending = True
        QTimer.singleShot(0, weak_qt_callback(
            self, type(self)._apply_extra_selections))

    def _apply_extra_selections(self):
        self._sel_refresh_pending = False
        if sip.isdeleted(self):
            return
        doc = self.document()
        if doc is None or sip.isdeleted(doc) or doc.blockCount() > 2000:
            return
        try:
            # T-815: the code-panel scan walks every block. It only needs to
            # run when code-region membership actually changed (a fence edit
            # or a document (re)attach) — `_reconcile_edits` and
            # `set_active_document` set the dirty flag for exactly those
            # moments. An ordinary keystroke leaves the flag clear, so a
            # 2000-line plain document never rescan. Pinned Ctrl+click
            # highlights are cheap and always rebuilt; code panels reuse the
            # last build until the dirty flag is set again.
            if getattr(self, "_code_sel_dirty", True):
                self._code_selections_cache = self._code_block_selections(doc)
            selections = self._pinned_extra_selections(doc)
            selections.extend(getattr(self, "_code_selections_cache", ()))
            self.setExtraSelections(selections)
        except Exception:
            logger.debug("failed to refresh extra selections")
        finally:
            self._code_sel_dirty = False

    def paintEvent(self, event):
        doc = self.document()
        super().paintEvent(event)
        if not doc:
            return
        block_count = doc.blockCount()
        is_large = block_count > 2000
        vp_rect = self.viewport().rect()
        painter = QPainter(self.viewport())
        try:
            # Zebra striping: skip for large docs (>2000 blocks)
            zebra_enabled = not is_large and self.main_win.data.get("zebra_lines", "False") == "True"
            try:
                zebra_alpha = min(90, max(2, int(self.main_win.data.get("zebra_opacity", "32"))))
            except Exception:
                zebra_alpha = 32
            zebra_odd = QColor(self.main_win.data.get("zebra_stripe_color", "#000000"))
            if not zebra_odd.isValid():
                zebra_odd = QColor(0, 0, 0)
            zebra_odd.setAlpha(zebra_alpha)

            # --- visual lines color
            try:
                hr_color = QColor(self.main_win.data.get("zebra_color", "#5a4a2a"))
            except Exception:
                hr_color = QColor("#5a4a2a")
            hr_drawn = set()

            # PERF-001: one theme resolution for every coverage marker this pass
            cov_theme = (
                self._coverage_theme_colors())

            # Checkbox rendering bg
            bg_color = self.viewport().palette().window().color()

            doc_layout = doc.documentLayout()
            y_off = -self.verticalScrollBar().value()
            self._rendered_images = []
            # T-1337: shared per-frame decision -- pills paint only while the
            # highlighter conceals the raw image markup (Live Preview, attached).
            pills_ok = self._image_pills_enabled()
            block = self._first_visible_block()
            if block:
                while block.isValid():
                    if not block.isVisible():  # folded away
                        block = block.next()
                        continue
                    # Full block geometry (covers wrapped lines), viewport coords
                    br = doc_layout.blockBoundingRect(block).translated(0, y_off)
                    block_layout = block.layout()
                    if block_layout.lineCount() > 0:
                        first_line = block_layout.lineAt(0)
                        r = first_line.rect().translated(br.topLeft())
                    else:
                        r = br
                    if br.top() > vp_rect.height():
                        break
                    if br.bottom() >= 0:
                        bnum = block.blockNumber()
                        text = block.text()
                        stripped = text.lstrip()

                        # Code fence / code content background is drawn behind the
                        # text via setExtraSelections() in paintEvent (a fillRect
                        # here lands AFTER super().paintEvent() has already drawn
                        # the text, hiding it completely).
                        is_code_block = not is_large and (
                            (max(0, block.userState()) & 256)  # CODE_BIT = 1 << 8
                            or stripped.startswith("```")
                        )

                        # Zebra background — skip for code blocks (have own bg)
                        if zebra_enabled and bnum % 2 == 1 and not is_code_block:
                            line_rect = QRectF(0, br.top(), vp_rect.width(), br.height())
                            painter.fillRect(line_rect, zebra_odd)

                        # T-1415: Viewport edge pack coverage marker when gutter is inactive
                        if not self._gutter_active() and self.is_pack_coverage_visible() and self._coverage_map:
                            self._paint_coverage_marker(painter, bnum + 1, int(br.top()), int(br.height()),
                                                        is_hovered=False, cov_x=1, theme=cov_theme)

                        # Inline copy button on opening code fences:
                        # click copies the block's content to the clipboard
                        if not is_large and stripped.startswith("```") and self._fence_is_opener(block):
                            gc = QRectF(self._code_copy_rect(block))
                            pressed_c = getattr(self, "_copy_pressed_block", -1) == bnum
                            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
                            painter.fillRect(gc, QColor("#1e1e1e"))
                            light = QColor("#3a3a3a")
                            dark = QColor("#0a0a0a")
                            painter.setPen(dark if pressed_c else light)
                            painter.drawLine(gc.topLeft(), gc.topRight())
                            painter.drawLine(gc.topLeft(), gc.bottomLeft())
                            painter.setPen(light if pressed_c else dark)
                            painter.drawLine(gc.bottomLeft(), gc.bottomRight())
                            painter.drawLine(gc.topRight(), gc.bottomRight())
                            painter.setPen(QColor("#D9B340"))
                            gfc = self.font()
                            gfc.setPointSizeF(max(8.0, gfc.pointSizeF() * 0.95))
                            painter.setFont(gfc)
                            tgc = gc.adjusted(2, 2, 2, 2) if pressed_c else gc
                            painter.drawText(tgc, Qt.AlignmentFlag.AlignCenter, "\u2398")
                            painter.setFont(self.font())

                        # T-1337: the permanent per-link Copy squares are gone.
                        # A single hover-only Copy control is painted once,
                        # after the block loop, from the pointer-derived hover
                        # state (see the inline-hover block below).

                        # Fold toggle box on headers and code fences:
                        # ▾ expanded, ▸ collapsed (hides the section)
                        if not is_large and self._is_fold_anchor(block):
                            fr = QRectF(self._fold_rect(block))
                            collapsed = bool(max(0, block.userState()) & self.FOLD_BIT)
                            pressed_f = getattr(self, "_fold_pressed_block", -1) == bnum
                            painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
                            painter.fillRect(fr, QColor("#1e1e1e"))
                            light = QColor("#3a3a3a")
                            dark = QColor("#0a0a0a")
                            painter.setPen(dark if pressed_f else light)
                            painter.drawLine(fr.topLeft(), fr.topRight())
                            painter.drawLine(fr.topLeft(), fr.bottomLeft())
                            painter.setPen(light if pressed_f else dark)
                            painter.drawLine(fr.bottomLeft(), fr.bottomRight())
                            painter.drawLine(fr.topRight(), fr.bottomRight())
                            painter.setPen(QColor("#D9B340"))
                            ff = self.font()
                            ff.setPointSizeF(max(8.0, ff.pointSizeF() * 0.9))
                            painter.setFont(ff)
                            tf = fr.adjusted(2, 2, 2, 2) if pressed_f else fr
                            painter.drawText(tf, Qt.AlignmentFlag.AlignCenter,
                                             "▸" if collapsed else "▾")
                            painter.setFont(self.font())
                            if collapsed:
                                painter.setPen(QColor("#808080"))
                                painter.drawText(
                                    int(fr.right()) + 6, int(fr.bottom()) - 2, "…")

                        # Inline refresh button after lines ending with a
                        # Ctrl+E timestamp: a small 3D box (pushes when
                        # clicked) that re-stamps the line to now
                        m_ts = TS_STAMP_LINE_RE.search(text)
                        if m_ts:
                            g_rect = self._ts_glyph_rect(block)
                            if g_rect is not None:
                                g = QRectF(g_rect)
                                pressed = getattr(self, "_ts_pressed_block", -1) == bnum
                                painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

                                painter.fillRect(g, QColor("#1e1e1e"))

                                light = QColor("#3a3a3a")
                                dark = QColor("#0a0a0a")
                                top_left = dark if pressed else light
                                bottom_right = light if pressed else dark

                                painter.setPen(top_left)
                                painter.drawLine(g.topLeft(), g.topRight())
                                painter.drawLine(g.topLeft(), g.bottomLeft())

                                painter.setPen(bottom_right)
                                painter.drawLine(g.bottomLeft(), g.bottomRight())
                                painter.drawLine(g.topRight(), g.bottomRight())

                                painter.setPen(QColor("#a0a0a0"))
                                gf = self.font()
                                gf.setPointSizeF(max(8.0, gf.pointSizeF() * 1.1))
                                painter.setFont(gf)
                                tg = g.adjusted(2, 2, 2, 2) if pressed else g
                                painter.drawText(tg, Qt.AlignmentFlag.AlignCenter, "\u27f3")
                                painter.setFont(self.font())

                        # T-1409: Pack, the THIRD inline header control, drawn
                        # after the fold box with the identical bevel so it
                        # belongs to the row instead of looking bolted on.
                        # Only the primary header ever has one.
                        if not is_large:
                            pack_rect = self._silo_bundle_rect(block)
                            if pack_rect is not None:
                                pb = QRectF(pack_rect)
                                pressed_b = (getattr(
                                    self, "_silo_bundle_pressed_block", -1) == bnum)
                                painter.setRenderHint(
                                    QPainter.RenderHint.Antialiasing, False)
                                painter.fillRect(pb, QColor("#1e1e1e"))
                                light_b = QColor("#3a3a3a")
                                dark_b = QColor("#0a0a0a")
                                painter.setPen(dark_b if pressed_b else light_b)
                                painter.drawLine(pb.topLeft(), pb.topRight())
                                painter.drawLine(pb.topLeft(), pb.bottomLeft())
                                painter.setPen(light_b if pressed_b else dark_b)
                                painter.drawLine(pb.bottomLeft(), pb.bottomRight())
                                painter.drawLine(pb.topRight(), pb.bottomRight())
                                painter.setPen(QColor("#a0a0a0"))
                                bfont = self.font()
                                bfont.setPointSizeF(
                                    max(8.0, bfont.pointSizeF() * 1.1))
                                painter.setFont(bfont)
                                tbox = pb.adjusted(2, 2, 2, 2) if pressed_b else pb
                                painter.drawText(tbox, Qt.AlignmentFlag.AlignCenter,
                                                 SILO_BUNDLE_GLYPH)
                                painter.setFont(self.font())

                        # --- horizontal rule visual line (skip for large docs)
                        hr_visual = getattr(self.main_win, "data", {}).get("hr_visual_line", "True") == "True"
                        if not is_large and hr_visual and re.match(r'^[-*_]{3,}$', text.strip()):
                            mid_y = int(r.top() + r.height() // 2)
                            if mid_y not in hr_drawn:
                                hr_drawn.add(mid_y)
                                _draw_horizontal_rule(painter, hr_color, mid_y, vp_rect.width())

                        # Render collapsed markdown image stubs. T-1337: gate
                        # on the SHARED capability decision -- paint a pill
                        # ONLY while the highlighter is concealing the raw
                        # markup, so a pill can never sit over a visible
                        # file:/// path. The permanent per-image Copy square is
                        # gone; Copy is the one hover-only control below.
                        if pills_ok:
                            for m_img in MD_IMAGE_RE.finditer(text):
                                img_path = m_img.group(1)

                                # ONE geometry for paint AND hit test. Painting
                                # forced a 150 px minimum width that
                                # ``_image_pill_rect`` never applied, so the
                                # drawn pill ran over whatever followed the
                                # markup on that line while the clickable pill
                                # stayed narrow -- pointer and pixels disagreed
                                # about where the button was. Asking the hit
                                # test for its own rect is the whole fix.
                                pill = self._image_pill_rect(block, m_img)
                                btn_rect = QRectF(pill)

                                painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
                                painter.setBrush(QColor("#1e1e1e"))
                                painter.setPen(QColor("#5a4a2a"))
                                painter.drawRoundedRect(btn_rect, 4, 4)

                                # Draw icon and text. T-1403: the filename area
                                # reserves the Copy lane permanently, so the
                                # label is already elided before the lane and
                                # cannot jump when hover reveals the icon.
                                painter.setPen(QColor("#D9B340"))
                                btn_text_rect = QRectF(self._image_pill_text_rect(pill))
                                painter.setFont(self.font())

                                # Get the basename or fallback
                                display_name = os.path.basename(img_path)
                                if not display_name:
                                    display_name = img_path
                                # if file:/// protocol, decode it for display
                                if display_name.startswith("file:///"):
                                    display_name = display_name[8:]

                                fm = painter.fontMetrics()
                                elided = fm.elidedText("🖼️ " + display_name, Qt.TextElideMode.ElideRight, int(btn_text_rect.width()))
                                painter.drawText(btn_text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, elided)
                                painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)

                                self._rendered_images.append((btn_rect, img_path))

                        # Checkbox rendering
                        if self._doc_has_checkbox:
                            indent = len(text) - len(stripped)
                            if stripped.startswith("[ ] "):
                                checked = False
                            elif stripped.startswith("[x] ") or stripped.startswith("[X] "):
                                checked = True
                            else:
                                block = block.next()
                                continue

                            cursor = QTextCursor(block)
                            cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock)
                            cursor.movePosition(QTextCursor.MoveOperation.Right,
                                                QTextCursor.MoveMode.MoveAnchor, indent)
                            r_start = self.cursorRect(cursor)
                            cursor.movePosition(QTextCursor.MoveOperation.Right,
                                                QTextCursor.MoveMode.MoveAnchor, 4)
                            r_end = self.cursorRect(cursor)
                            bg_left = int(r_start.x())
                            bg_top = int(r_start.top())
                            bg_w = int(r_end.x() - r_start.x())
                            bg_h = int(r_start.height())

                            marker_rect = QRect(bg_left, bg_top, bg_w, bg_h)
                            painter.fillRect(marker_rect, bg_color)
                            _paint_task_checkbox(
                                painter,
                                _task_checkbox_rect(marker_rect),
                                checked,
                            )
                    block = block.next()

            self._paint_inline_hover_copy(painter)

            self._paint_typo_underlines(painter, doc, y_off)

            self._paint_line_tints(painter, doc, doc_layout, y_off, vp_rect)

            # Line-blocking drag: translucent box over the candidate drop
            # target so the interaction reads as interactive (PureRef-style).
            hover_num = getattr(self, "_line_drag_hover_block", None)
            if hover_num is not None:
                hover_block = doc.findBlockByNumber(hover_num)
                if hover_block.isValid():
                    hbr = doc_layout.blockBoundingRect(hover_block).translated(0, y_off)
                    accent = "#D9B340"
                    try:
                        cached = getattr(self.main_win, "_theme_cache", None)
                        if cached and cached.get("raw_colors"):
                            accent = cached["raw_colors"].get("accent", accent)
                    except Exception:
                        pass
                    hover_color = QColor(accent)
                    hover_color.setAlpha(128)  # 50% — translucent, never hides text
                    painter.fillRect(
                        QRectF(0, hbr.top(), vp_rect.width(), hbr.height()), hover_color)

        finally:
            painter.end()

    def _paint_inline_hover_copy(self, painter):
        """T-1337: paint the ONE hover-only inline Copy control, if armed.

        A single 3D box glyph (⎘) drawn from ``_hover_inline_copy_rect``, which
        the pointer resolver placed beside the hovered link/image and clear of
        its glyphs. Nothing is painted at idle, so normal reading has no
        permanent Copy squares.
        """
        cr = self._hover_inline_copy_rect
        if self._hover_inline_kind is None or cr is None:
            return
        rect = QRectF(cr)
        pressed = (self._hover_inline_kind == "link"
                   and getattr(self, "_link_copy_pressed", None)
                   == self._hover_inline_target) or (
                   self._hover_inline_kind == "image"
                   and getattr(self, "_image_copy_pressed", None)
                   == self._hover_inline_target)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.fillRect(rect, QColor("#1e1e1e"))
        light = QColor("#3a3a3a")
        dark = QColor("#0a0a0a")
        painter.setPen(dark if pressed else light)
        painter.drawLine(rect.topLeft(), rect.topRight())
        painter.drawLine(rect.topLeft(), rect.bottomLeft())
        painter.setPen(light if pressed else dark)
        painter.drawLine(rect.bottomLeft(), rect.bottomRight())
        painter.drawLine(rect.topRight(), rect.bottomRight())
        painter.setPen(QColor("#D9B340"))
        f = self.font()
        f.setPointSizeF(max(8.0, f.pointSizeF() * 0.95))
        painter.setFont(f)
        trect = rect.adjusted(2, 2, 2, 2) if pressed else rect
        painter.drawText(trect, Qt.AlignmentFlag.AlignCenter, "\u2398")
        painter.setFont(self.font())

    def _paint_typo_underlines(self, painter, doc, y_off):
        """Wavy underlines under flagged words (painted directly).

        Deliberately NOT routed through setExtraSelections: that channel is
        owned by the code-panel tinting path (``_apply_extra_selections``),
        which skips its pass unless the fence membership changed. Sharing it
        would couple the two features and re-enter the layout pass from the
        checker. Drawing here is independent — no recursion, no conflicts
        (this is the checker's "never recursive" contract, kept on the paint
        side as well).

        ``_typo_spans`` is ``[(start, end)]`` in ABSOLUTE document offsets,
        set by main.py after each debounced check; ``_typo_color`` is the
        user-chosen underline colour.

        PERF-005: the absolute->block-local grouping is cached and reused
        across paints of an unchanged document. Rebuilding it on every
        paintEvent would re-run up to 2,000 findBlock lookups per repaint
        (scrolling, hover, selection) for analysis that did not change.
        """
        spans = getattr(self, "_typo_spans", None)
        if not spans:
            self._typo_blocks_cache = None
            return
        color = getattr(self, "_typo_color", None)
        if not color:
            return
        qcolor = QColor(color)
        if not qcolor.isValid():
            return
        rev = doc.revision()
        cache_key = (id(spans), tuple(spans), rev)
        cached = getattr(self, "_typo_blocks_cache", None)
        if cached and cached[0] == cache_key:
            by_block = cached[1]
        else:
            by_block: dict[int, list[tuple[int, int]]] = {}
            for start, end in spans:
                block = doc.findBlock(start)
                if block.isValid():
                    by_block.setdefault(block.blockNumber(), []).append(
                        (start - block.position(), end - block.position()))
            self._typo_blocks_cache = (cache_key, by_block)
        block = self._first_visible_block()
        if not block:
            return
        painter.save()
        painter.setPen(QPen(qcolor, 1))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        doc_layout = doc.documentLayout()
        vp_h = self.viewport().height()
        while block.isValid():
            br = doc_layout.blockBoundingRect(block).translated(0, y_off)
            if br.top() > vp_h:
                break
            spans_b = by_block.get(block.blockNumber())
            if spans_b and br.bottom() >= 0:
                layout = block.layout()
                for local_s, local_e in spans_b:
                    line = layout.lineForTextPosition(local_s)
                    if not line.isValid():
                        continue
                    ts = line.textStart()
                    ls = max(local_s, ts)
                    le = min(local_e, ts + line.textLength())
                    if le <= ls:
                        continue
                    x = br.left() + line.x() + line.cursorToX(ls - ts)[0]
                    w = line.cursorToX(le - ts)[0] - line.cursorToX(ls - ts)[0]
                    y = br.top() + line.y() + line.ascent() + 1
                    segs = max(2, int(w / 5))
                    for k in range(segs):
                        sx = x + w * k / segs
                        ex = x + w * (k + 1) / segs
                        if k % 2 == 0:
                            painter.drawLine(QPointF(sx, y - 1), QPointF(ex, y + 1))
                        else:
                            painter.drawLine(QPointF(sx, y + 1), QPointF(ex, y - 1))
            block = block.next()
        painter.restore()

    def _toggle_checkboxes(self):
        toggle_checkboxes(self)

    def _toggle_checkbox_run(self, block, end_block):
        while True:
            text = block.text()
            stripped = text.lstrip()
            if not stripped:
                # empty lines never become checkboxes
                if block == end_block:
                    break
                block = block.next()
                continue
            indent = text[:len(text) - len(stripped)]
            if stripped.startswith("[x] ") or stripped.startswith("[X] "):
                new_text = f"{indent}{self.strip_strike(stripped[4:])}"
            elif stripped.startswith("[ ] "):
                new_text = f"{indent}[x] {self.wrap_strike(stripped[4:])}"
            else:
                new_text = f"{indent}[ ] {stripped}"
            if new_text != text:
                bcursor = QTextCursor(block)
                bcursor.movePosition(QTextCursor.MoveOperation.StartOfBlock)
                bcursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
                bcursor.insertText(new_text)
            if block == end_block:
                break
            block = block.next()
