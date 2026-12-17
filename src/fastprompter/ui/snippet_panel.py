from PyQt6.QtCore import QEvent, QMimeData, QObject, Qt, QTimer, QUrl
from PyQt6.QtGui import QCursor, QDrag, QFontMetrics
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from fastprompter.core.config import extract_bg, extract_border_color, extract_color
from fastprompter.core.translations import tr
from fastprompter.theme.themes import THEMES, blend_hex
from fastprompter.ui.ui_scale import sidebar_font_px, ui_px
from fastprompter.utils.fonts import no_aa


def _sidebar_row_px(main_win, scale=1.0):
    """Effective sidebar row font pixel size (preference x global scale)."""
    data = getattr(main_win, "data", None) or {}
    return sidebar_font_px(data.get("sidebar_font_size", 10), scale)

# One custom MIME type for internal silo/snippet reordering. The old protocol
# sent "<category>:<slot>" as plain text and parsed it with an unrestricted
# str.split(':') + int(), which broke on category names containing ':' and let
# arbitrary external text raise ValueError in the drop handler. Internal moves
# are now carried ONLY through this validated payload; URLs/plain text remain
# available for genuine external export (e.g. dragging a silo into Explorer).
FP_INTERNAL_DRAG_MIME = "application/x-fastprompter-internal"


def _encode_internal_drag(kind, category, slot):
    import json
    return json.dumps(
        {"kind": kind, "category": category, "slot": int(slot)}
    ).encode("utf-8")


def _decode_internal_drag(mime):
    """Validate and parse an internal drag payload.

    Returns (kind, category, slot) or None when the MIME is absent or the
    payload is malformed (wrong kind, non-int/negative slot, unknown
    category). Never raises, never mutates — malformed input is simply
    ignored so external drags and junk payloads cannot crash the drop.
    """
    import json
    if mime is None or not mime.hasFormat(FP_INTERNAL_DRAG_MIME):
        return None
    try:
        data = json.loads(bytes(mime.data(FP_INTERNAL_DRAG_MIME)).decode("utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    kind = data.get("kind")
    category = data.get("category")
    slot = data.get("slot")
    if kind not in ("snippet", "silo", "arcsilo"):
        return None
    if not isinstance(category, str) or not isinstance(slot, int):
        return None
    if slot < 0 or slot > 100000:
        return None
    return kind, category, slot


class WheelPager(QObject):
    """Maps mouse-wheel over a widget (and its wheel-ignoring children) to
    a paging callback: wheel up → callback(-1), wheel down → callback(1).

    An optional ``ctrl_callback`` handles Ctrl+wheel separately (e.g. plain
    wheel flips pages, Ctrl+wheel walks the selection item by item).

    Usage::

        WheelPager(section_widget, main_win.change_silo_page,
                   ctrl_callback=main_win.navigate_silo)
    """

    def __init__(self, widget, callback, ctrl_callback=None):
        super().__init__(widget)
        self._cb = callback
        self._ctrl_cb = ctrl_callback
        # WheelGuard blocks the wheel on unfocused value widgets (a combo must
        # not step itself while the pointer scrolls past it). A widget with a
        # pager has an explicit, deliberate wheel meaning instead, so it is
        # marked as its own wheel owner and the guard leaves it alone.
        widget.setProperty("fp_wheel_owner", True)
        widget.installEventFilter(self)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Type.Wheel:
            delta = event.angleDelta().y()
            if delta:
                direction = -1 if delta > 0 else 1
                if self._ctrl_cb and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                    self._ctrl_cb(direction)
                else:
                    self._cb(direction)
            return True
        return False


def _word_wrap_text(font_metrics: QFontMetrics, text: str, avail_width: int) -> str:
    """Insert newlines into text at word boundaries so it can be displayed multi-line."""
    words = text.split()
    if not words:
        return text
    lines = []
    cur_line = words[0]
    for word in words[1:]:
        if font_metrics.horizontalAdvance(cur_line + " " + word) <= avail_width:
            cur_line += " " + word
        else:
            lines.append(cur_line)
            cur_line = word
    lines.append(cur_line)
    return "\n".join(lines)


class DraggableButton(QPushButton):
    def __init__(self, main_win, parent=None):
        super().__init__("", parent)
        self.cat, self.global_idx, self.full_text = "", -1, ""
        self.full_name = ""
        self.main_win, self.drag_start, self._dragging = main_win, None, False
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self.show_menu)

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        if not self.full_name:
            return super().heightForWidth(width)
        from PyQt6.QtCore import QRect, Qt
        from PyQt6.QtGui import QFontMetrics
        fm = QFontMetrics(getattr(self, "_row_font", self.font()))
        scale = getattr(self, "_row_scale", 1.0)
        pad = ui_px(8, scale)
        available_width = max(0, width - ui_px(10, scale))
        if available_width <= 0:
            available_width = ui_px(150, scale)
        wrapped = _word_wrap_text(fm, self.full_name, available_width)
        bounding = fm.boundingRect(QRect(0, 0, available_width, 0), int(Qt.TextFlag.TextWordWrap), wrapped)
        needed_height = bounding.height() + pad
        min_h = fm.height() + pad
        return max(min_h, needed_height)

    def sizeHint(self):
        from PyQt6.QtCore import QSize
        # Allow the button to be narrow/compact, but height depends on heightForWidth
        return QSize(10, self.heightForWidth(100))

    def minimumSizeHint(self):
        return self.sizeHint()

    def update_data(self, text_label, cat, global_idx, full_text, color, font_family, scale=1.0,
                    title_bold=False):
        is_editing = getattr(self.main_win, 'editing_snippet', None) == (cat, global_idx)
        sidebar_pref = (getattr(self.main_win, "data", None) or {}).get(
            "sidebar_font_size", 10)
        current_state = (text_label, cat, global_idx, full_text, color, font_family, scale,
                         is_editing, title_bold, sidebar_pref)
        self._row_scale = scale

        # MEASURED: update_data ran with title_bold=True and the button came
        # back not bold. The cause is ordering, not the cache — this method
        # ends with setStyleSheet(), and applying a sheet makes Qt re-resolve
        # the widget's font from the QSS cascade (every theme sets
        # `QWidget { font-size: ... }`), which throws away a setFont() made
        # before it. So the font is applied on the cache-hit path here AND
        # again after the sheet below; neither alone is enough.
        self._apply_title_font(font_family, scale, title_bold)

        if getattr(self, '_last_state', None) == current_state:
            self.show()
            return
        self._last_state = current_state

        self.full_name = text_label
        self.cat, self.global_idx, self.full_text = cat, global_idx, full_text

        self._last_width = -1
        self._update_text()

        theme_name = self.main_win.data.get("theme", "Default")
        theme = THEMES.get(theme_name, THEMES["Default"])
        raw = theme.get("raw_colors", {})
        bd = raw.get("border_dark", "#0a0a0a")
        bl = raw.get("border_light", "#4d4d4d")

        if is_editing:
            border_norm = f"border: {ui_px(2, scale)}px solid; border-top-color: {bd}; border-left-color: {bd}; border-right-color: {bl}; border-bottom-color: {bl};"
            padding_norm = (f"padding: {ui_px(3, scale)}px {ui_px(3, scale)}px "
                            f"{ui_px(1, scale)}px {ui_px(5, scale)}px;")
            custom_colors = self.main_win.data.get("custom_colors", {})
            if isinstance(custom_colors, str):
                import ast
                try: custom_colors = ast.literal_eval(custom_colors)
                except Exception: custom_colors = {}
            if isinstance(custom_colors, dict) and "edit_bg" in custom_colors:
                color = custom_colors["edit_bg"]
            else:
                color = "#363b40"
        else:
            border_norm = f"border: {ui_px(2, scale)}px solid; border-top-color: {bl}; border-left-color: {bl}; border-right-color: {bd}; border-bottom-color: {bd};"
            padding_norm = f"padding: {ui_px(2, scale)}px {ui_px(4, scale)}px;"

        border_press = f"border: {ui_px(2, scale)}px solid; border-top-color: {bd}; border-left-color: {bd}; border-right-color: {bl}; border-bottom-color: {bl};"
        pressed_bg = raw.get("btn_pressed", "#141414")
        pressed_fg = raw.get("accent", "#5a7a96")
        row_px = _sidebar_row_px(self.main_win, scale)

        style = f"""
        QPushButton {{
            background-color: {color};
            {padding_norm}
            text-align: left;
            font-size: {row_px}px;
            {border_norm}
            outline: none;
        }}
        QPushButton:pressed {{
            background-color: {pressed_bg};
            padding: {ui_px(3, scale)}px {ui_px(3, scale)}px {ui_px(1, scale)}px {ui_px(5, scale)}px;
            color: {pressed_fg};
            {border_press}
            outline: none;
        }}
        """
        self.setStyleSheet(style)
        # After the sheet, never before: see the note at the top of this
        # method. Re-applying is cheap and it is the only application that
        # actually survives.
        self._apply_title_font(font_family, scale, title_bold)

    def _apply_title_font(self, font_family, scale, title_bold):
        from PyQt6.QtGui import QFont
        f = no_aa(QFont(font_family))
        f.setPixelSize(_sidebar_row_px(self.main_win, scale))
        f.setBold(title_bold)
        self._row_font = f
        self._row_scale = scale
        self.setFont(f)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._update_text()

    def _update_text(self):
        if not self.full_name:
            self.setText("")
            return

        from PyQt6.QtCore import QRect, Qt
        scale = getattr(self, "_row_scale", 1.0)
        fm = QFontMetrics(getattr(self, "_row_font", self.font()))
        available_width = max(0, self.width() - ui_px(10, scale))
        wrapped = _word_wrap_text(fm, self.full_name, available_width)
        bounding = fm.boundingRect(QRect(0, 0, available_width, 0), int(Qt.TextFlag.TextWordWrap), wrapped)
        pad = ui_px(8, scale)
        needed_height = bounding.height() + pad
        self.setText(wrapped)
        min_h = fm.height() + pad
        new_height = max(min_h, needed_height)
        if self.height() != new_height or self.minimumHeight() != new_height:
            self.setFixedHeight(new_height)
            self.updateGeometry()
            p = self.parentWidget()
            if p:
                p.updateGeometry()
                if p.parentWidget():
                    p.parentWidget().updateGeometry()

    def show_menu(self, pos):
        from PyQt6.QtWidgets import QMenu
        menu = QMenu(self)
        menu.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        menu.setFont(QApplication.font())
        le = getattr(self.main_win, "_current_lang", "EN")
        if self.cat == "Trash":
            menu.addAction(tr("♻ Restore", le), lambda: self.main_win.restore_snippet(self.global_idx))
            menu.addSeparator()
            menu.addAction(tr("🗑 Delete Permanently", le), lambda: self.main_win.prompt_delete_snippet(self.cat, self.global_idx))
        else:
            menu.addAction(tr("📋 Copy", le), lambda: self.main_win.copy_snippet_to_clipboard(self.full_text))
            menu.addAction(tr("✏ Rename", le), lambda: self.main_win.rename_snippet(self.cat, self.global_idx))
            # W2-003: snippets have NO File Container attachment ownership.
            # The numeric index would alias an unrelated normal silo's files;
            # never expose Files on a snippet.
            menu.addSeparator()
            menu.addAction(tr("🗑 Delete", le), lambda: self.main_win.prompt_delete_snippet(self.cat, self.global_idx))
        self.main_win.ignore_focus_loss = True
        try:
            menu.exec(self.mapToGlobal(pos))
        finally:
            self.main_win.ignore_focus_loss = False
        self.main_win.activateWindow()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.RightButton and e.modifiers() & Qt.KeyboardModifier.ControlModifier:
            super().mousePressEvent(e)
            self.main_win.prompt_delete_snippet(self.cat, self.global_idx)
            e.accept()
            return
        if e.button() == Qt.MouseButton.LeftButton:
            super().mousePressEvent(e)
            self.drag_start, self._dragging = e.pos(), False
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if getattr(self.main_win, 'is_locked', False) or not (e.buttons() & Qt.MouseButton.LeftButton) or not self.drag_start: return
        if (e.pos() - self.drag_start).manhattanLength() < QApplication.startDragDistance(): return
        self._dragging = True
        try:
            drag, mime = QDrag(self), QMimeData()
            mime.setData(
                FP_INTERNAL_DRAG_MIME,
                _encode_internal_drag("snippet", self.cat, self.global_idx),
            )
            drag.setMimeData(mime)
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            self._dragging = False

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and not self._dragging:
            # 2-sided button logic: left half = open at start, right half = open at end
            half = self.width() // 2
            if e.pos().x() < half:
                # LEFT side: open snippet and place cursor at start
                self.main_win.load_snippet_for_edit(self.cat, self.global_idx, cursor_pos="start")
            else:
                # RIGHT side: open snippet and place cursor at end
                self.main_win.load_snippet_for_edit(self.cat, self.global_idx, cursor_pos="end")
            super().mouseReleaseEvent(e)
            e.accept()
            return
        super().mouseReleaseEvent(e)

class SnippetWidget(QWidget):
    def __init__(self, main_win, parent=None):
        super().__init__(parent)
        self.main_win = main_win
        self.layout = QHBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(1)

        self.main_btn = DraggableButton(main_win, self)
        from PyQt6.QtWidgets import QSizePolicy
        self.main_btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)

        self.btn_top = QPushButton("▲")
        self.btn_ins = QPushButton("▶")
        self.btn_bot = QPushButton("▼")

        self.layout.addWidget(self.main_btn)
        for btn in (self.btn_top, self.btn_ins, self.btn_bot):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(self.on_action_clicked)
            # A size from the start, not only once update_data runs. A widget
            # that has never held a snippet was left at the layout's own idea
            # of small — measured 13x13, which is 9px of room for an 11px
            # mark once a 2px-border theme takes its cut.
            btn.setProperty("fp_icon_button", True)
            btn.setFixedSize(ui_px(18), ui_px(18))
            self.layout.addWidget(btn)

    def update_data(self, text_label, cat, global_idx, full_text, color, font_family, scale,
                    title_bold=False):
        self.main_btn.update_data(text_label, cat, global_idx, full_text, color, font_family,
                                  scale, title_bold=title_bold)

        sidebar_pref = (getattr(self.main_win, "data", None) or {}).get(
            "sidebar_font_size", 10)
        current_state = (text_label, cat, global_idx, full_text, color, font_family, scale, self.main_win.data.get("theme", "Default"), sidebar_pref, self.main_win.data.get("snippet_arrows", "False"))
        if getattr(self, '_last_state', None) == current_state:
            self.show()
            return
        self._last_state = current_state

        theme_name = self.main_win.data.get("theme", "Default")
        theme = THEMES.get(theme_name, THEMES["Default"])
        bg = extract_bg(theme.get('mini_settings', '')) or '#2b2b2b'
        fg = extract_color(theme.get('lbl_title', '')) or '#bfa65e'
        border = extract_border_color(theme.get('btn_save', '')) or '#4a4a4a'

        from PyQt6.QtGui import QFont
        arrow_px = max(8, int(round(_sidebar_row_px(self.main_win, scale) * 0.9)))
        btn_font = no_aa(QFont(font_family))
        btn_font.setPixelSize(arrow_px)
        btn_font.setBold(True)

        btn_style = (f"background-color:{bg}; color:{fg}; border: 1px solid {border}; "
                     f"padding:0; font-size:{arrow_px}px;")

        arrows_on = self.main_win.data.get("snippet_arrows", "False") == "True"
        from PyQt6.QtGui import QFontMetrics
        fm = QFontMetrics(btn_font)
        glyph = max(fm.height(), max(fm.horizontalAdvance(g) for g in "▲▶▼"))
        act_size = max(ui_px(16, scale), glyph + ui_px(4, scale))
        self.layout.setSpacing(max(1, ui_px(1, scale, minimum=0)))
        for btn in (self.btn_top, self.btn_ins, self.btn_bot):
            btn.setVisible(arrows_on)
            btn.setFont(btn_font)
            btn.setStyleSheet(btn_style)
            btn.setProperty("fp_icon_button", True)
            btn.setFixedSize(act_size, act_size)

    def on_action_clicked(self):
        sender = self.sender()
        if sender == self.btn_top: self.main_win.insert_snippet_text(self.main_btn.full_text, "top")
        elif sender == self.btn_ins: self.main_win.insert_snippet_text(self.main_btn.full_text, "ins")
        elif sender == self.btn_bot: self.main_win.insert_snippet_text(self.main_btn.full_text, "bot")

class DropVerticalWidget(QWidget):
    def __init__(self, main_win, target_category=None):
        super().__init__()
        self.setAcceptDrops(True)
        from PyQt6.QtWidgets import QSizePolicy
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.main_win = main_win
        self.target_category = target_category
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(2)
        self.layout.setAlignment(Qt.AlignmentFlag.AlignTop)

    def dragEnterEvent(self, e):
        if _decode_internal_drag(e.mimeData()) is not None: e.acceptProposedAction()

    def dragMoveEvent(self, e):
        pos = e.position().toPoint()
        target_view_idx = -1
        for i in range(self.layout.count()):
            btn = self.layout.itemAt(i).widget()
            if btn and btn.isVisible():
                if pos.y() < btn.geometry().center().y():
                    target_view_idx = i
                    break
        if target_view_idx == -1:
            target_view_idx = sum(1 for i in range(self.layout.count()) if self.layout.itemAt(i).widget().isVisible())

        if getattr(self, '_drop_indicator_index', -1) != target_view_idx:
            self._drop_indicator_index = target_view_idx
            self.update()
        e.acceptProposedAction()

    def dragLeaveEvent(self, e):
        self._drop_indicator_index = -1
        self.update()

    def paintEvent(self, e):
        super().paintEvent(e)
        idx = getattr(self, '_drop_indicator_index', -1)
        if idx >= 0:
            from PyQt6.QtCore import Qt
            from PyQt6.QtGui import QColor, QPainter, QPen
            painter = QPainter(self)
            try:
                accent = "#bfa65e"
                if hasattr(self.main_win, 'data') and "theme" in self.main_win.data:
                    theme_name = self.main_win.data.get("theme", "Default")
                    theme = THEMES.get(theme_name, THEMES.get("Default", {}))
                    accent = extract_color(theme.get('lbl_title', '')) or accent

                painter.setPen(QPen(QColor(accent), 2, Qt.PenStyle.SolidLine))

                y = 0
                visible_btns = [self.layout.itemAt(i).widget() for i in range(self.layout.count()) if self.layout.itemAt(i).widget().isVisible()]
                if idx == 0:
                    y = visible_btns[0].geometry().top() - 1 if visible_btns else 0
                elif idx < len(visible_btns):
                    y = visible_btns[idx].geometry().top() - 1
                elif visible_btns:
                    y = visible_btns[-1].geometry().bottom() + 1

                painter.drawLine(0, y, self.width(), y)
            finally:
                painter.end()

    def dropEvent(self, e):
        self._drop_indicator_index = -1
        self.update()
        payload = _decode_internal_drag(e.mimeData())
        if payload is None:
            e.ignore()
            return
        source_cat, source_idx = payload[1], payload[2]
        my_cat = self.target_category or self.main_win.get_current_category()
        pos = e.position().toPoint()

        page = self.main_win.arc_page if my_cat == "__Archive__" else self.main_win.current_pages.get(my_cat, 0)

        # Compute drop target properly based on half-height
        target_view_idx = -1
        for i in range(self.layout.count()):
            btn = self.layout.itemAt(i).widget()
            if btn and btn.isVisible():
                if pos.y() < btn.geometry().center().y():
                    target_view_idx = i
                    break
        if target_view_idx == -1:
            target_view_idx = sum(1 for i in range(self.layout.count()) if self.layout.itemAt(i).widget().isVisible())

        target_global_idx = page * 10 + max(0, min(9, target_view_idx))

        if source_cat == my_cat:
            self.main_win.move_preset_to_index(my_cat, source_idx, target_global_idx)
        else:
            self.main_win.move_preset_cross_category(source_cat, source_idx, my_cat, target_global_idx)
        e.acceptProposedAction()


class DraggableSiloButton(QWidget):
    """QWidget-based silo button with left-aligned text, right-aligned line count, and hover pin/archive buttons."""

    # The empty colour swatch: a dashed outline while the row is hovered, and
    # nothing at all at rest. The column stays reserved either way, so titles
    # still line up down the sidebar (that is what the placeholder is for).
    _SWATCH_HINT = "background: transparent; border: 1px dashed #777; border-radius: 2px;"
    _SWATCH_BLANK = "background: transparent; border: none;"

    # T-1270: the reveal delay guards the DESTRUCTIVE hover affordance
    # (archive) only. The done/tick control and the non-destructive hover
    # state are immediate -- the operator must never have to hunt for a
    # checkbox, and the tick column is already reserved on every row that can
    # show one, so revealing it moves nothing.
    _HOVER_ACTION_DELAY_MS = 80
    # None = decide from the Qt platform (see _stationary_pointer_probe_enabled);
    # a test may pin it either way to exercise the stationary-cursor rule.
    _STATIONARY_POINTER_PROBE = None

    def __init__(self, main_win, parent=None, is_archive=False):
        super().__init__(parent)
        from PyQt6.QtWidgets import QSizePolicy
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.setObjectName("DraggableSiloButton")
        # Plain QWidget subclasses ignore stylesheet background/border unless
        # WA_StyledBackground is set — without it the 3D bevel doesn't render.
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.is_archive = is_archive
        self.full_name = ""
        self._line_count_str = ""
        self.global_idx = -1
        self.main_win = main_win
        self.drag_start = None
        self._dragging = False
        self._hover_timer = None
        self._hover_showing = False
        self._hover_delay_elapsed = False
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self.show_menu)

        # Use QHBoxLayout for left-aligned text + stretch + action buttons + line count
        self._silo_layout = QHBoxLayout(self)
        self._silo_layout.setContentsMargins(3, 1, 3, 1)
        self._silo_layout.setSpacing(1)
        self._btn_collapse = QPushButton("▾")
        self._btn_collapse.setFixedSize(14, 16)
        self._btn_collapse.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_collapse.setStyleSheet("background: transparent; border: none; padding: 0;")
        self._btn_collapse.clicked.connect(self._on_collapse_clicked)
        self._btn_collapse.hide()

        self._lbl_text = QLabel()
        self._lbl_text.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._lbl_text.setWordWrap(False)

        self._lbl_count = QLabel()
        self._lbl_count.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._lbl_count.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        # Hover-only action buttons: pin and archive
        self._btn_pin = QPushButton("📌")
        self._btn_pin.setFixedSize(14, 16)
        self._btn_pin.setToolTip(tr("Pin/Unpin this silo to top", getattr(self.main_win, "_current_lang", "EN")))
        self._btn_pin.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_pin.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self._btn_pin.setStyleSheet("background: transparent; border: none; padding: 0; font-size: 11px;")
        self._btn_pin.clicked.connect(self._on_pin_clicked)

        self._btn_archive = QPushButton("📥")
        self._btn_archive.setFixedSize(14, 16)
        self._btn_archive.setToolTip(tr("Archive this silo", getattr(self.main_win, "_current_lang", "EN")))
        self._btn_archive.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_archive.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self._btn_archive.setStyleSheet("background: transparent; border: none; padding: 0; font-size: 11px;")
        self._btn_archive.clicked.connect(self._on_archive_clicked)

        self._btn_files = QPushButton("📁")
        self._btn_files.setFixedSize(16, 16)
        self._btn_files.setToolTip(tr("Files: drop/drag/preview assets for this silo\n(Shift+Click: Project Config)", getattr(self.main_win, "_current_lang", "EN")))
        self._btn_files.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_files.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        self._btn_files.setStyleSheet("background: transparent; border: none; padding: 0; font-size: 11px;")
        self._btn_files.clicked.connect(self._on_files_clicked)

        self._btn_tick = QPushButton("✅")
        self._btn_tick.setFixedSize(14, 16)
        self._btn_tick.setToolTip(tr("Mark this silo as done (click again to unmark)", getattr(self.main_win, "_current_lang", "EN")))
        self._btn_tick.setCursor(Qt.CursorShape.PointingHandCursor)
        # Verdana (forced app-wide) has no color emoji — pin the tick to an
        # emoji font so ✅ stays green instead of a monochrome fallback,
        # including while the row is hovered.
        from PyQt6.QtGui import QFont
        _emoji_font = QFont("Segoe UI Emoji")
        _emoji_font.setPointSize(9)
        self._btn_tick.setFont(_emoji_font)
        self._btn_tick.setStyleSheet(
            "background: transparent; border: none; padding: 0;"
            " font-family: 'Segoe UI Emoji';")
        self._btn_tick.clicked.connect(self._on_tick_clicked)
        
        self._btn_color_box = QPushButton()
        self._btn_color_box.setFixedSize(12, 12)
        self._btn_color_box.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_color_box.setStyleSheet("background: transparent; border: 1px inset #555; border-radius: 2px;")
        self._btn_color_box.clicked.connect(self._cycle_color)
        self._btn_color_box.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._btn_color_box.customContextMenuRequested.connect(self._show_color_menu)
        self._btn_color_box.hide()

        # tick sits leftmost — before the order number in the title;
        # files button rightmost: with files it doubles as the 📁N counter
        # The colour box owns the leftmost column and never moves: it used to
        # sit after the collapse/tick buttons (each shown conditionally) and
        # inside the row's child indent, so its x drifted per row and the
        # boxes zig-zagged down the sidebar. Indent now comes from a spacer
        # AFTER the box, so nesting shifts the text and not the swatch.
        self._silo_layout.addWidget(self._btn_color_box)
        self._indent = QWidget()
        self._indent.setFixedWidth(0)
        # A bare QWidget is painted by the theme's `QWidget { background-color }`
        # rule, so on a CHILD row this 17px spacer drew a solid dark block over
        # the row's own colour — the "strange rectangle that only appears when
        # a silo has children". It is a layout gap, not a surface.
        self._indent.setStyleSheet("background: transparent; border: none;")
        self._indent.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._silo_layout.addWidget(self._indent)
        self._silo_layout.addWidget(self._btn_collapse)
        self._silo_layout.addWidget(self._btn_tick)
        # T-1469: compact per-pane association chips — a separate visual
        # layer that never overwrites the user's own Silo colour swatch.
        self._pane_chips = QWidget()
        self._pane_chips_layout = QHBoxLayout(self._pane_chips)
        self._pane_chips_layout.setContentsMargins(0, 0, 0, 0)
        self._pane_chips_layout.setSpacing(1)
        self._pane_chips.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._silo_layout.addWidget(self._pane_chips)
        self._pane_chip_labels = []
        self._silo_layout.addWidget(self._lbl_text)
        self._silo_layout.addStretch()
        self._silo_layout.addWidget(self._btn_pin)
        self._silo_layout.addWidget(self._btn_archive)
        self._silo_layout.addWidget(self._lbl_count)
        self._silo_layout.addWidget(self._btn_files)

        # Start with buttons hidden
        self._btn_pin.hide()
        self._btn_archive.hide()
        self._btn_files.hide()
        self._btn_tick.hide()
        # Set mouse tracking so we get hover events
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def _on_collapse_clicked(self):
        if hasattr(self.main_win, 'toggle_silo_collapse'):
            self.main_win.toggle_silo_collapse(self.global_idx)

    def _cycle_color(self):
        if not hasattr(self.main_win, "data"): return
        colors = self.main_win.data.get("silo_color_palette", ["#ff4444", "#ffaa00", "#ffff00", "#00ff00", "#00ffff", "#0000ff", "#ff00ff", "#ffffff", "#000000", "#808080", ""])
        colors = [c for c in colors if c] + [""]
        current = self.main_win.data.get("silo_colors", {}).get(str(self.global_idx), "")
        try:
            idx = colors.index(current)
            next_color = colors[(idx + 1) % len(colors)]
        except ValueError:
            next_color = colors[0]
            
        # setdefault, not get({}): data["silo_colors"] is an alias into
        # silo_colors_all[tab], so a fresh dict written back over it would
        # detach the tab's colours - the colour showed until the next tab
        # switch and then vanished. Same trap as temp_presets.
        colors_dict = self.main_win.data.setdefault("silo_colors", {})
        colors_dict[str(self.global_idx)] = next_color
        self.main_win.mark_dirty()
        if hasattr(self.main_win, "refresh_temp_presets"):
            self.main_win.refresh_temp_presets()

    def _show_color_menu(self, pos):
        if not hasattr(self.main_win, "data"): return
        from PyQt6.QtGui import QColor, QIcon, QPixmap
        from PyQt6.QtWidgets import QMenu
        menu = QMenu(self)
        colors = self.main_win.data.get("silo_color_palette", ["#ff4444", "#ffaa00", "#ffff00", "#00ff00", "#00ffff", "#0000ff", "#ff00ff", "#ffffff", "#000000", "#808080"])
        
        def _set_color(c):
            colors_dict = self.main_win.data.setdefault("silo_colors", {})
            colors_dict[str(self.global_idx)] = c
            self.main_win.mark_dirty()
            if hasattr(self.main_win, "refresh_temp_presets"):
                self.main_win.refresh_temp_presets()

        for c in colors:
            if not c: continue
            pix = QPixmap(16, 16)
            pix.fill(QColor(c))
            act = menu.addAction(QIcon(pix), c)
            act.triggered.connect(lambda checked, col=c: _set_color(col))
            
        act_none = menu.addAction("Remove Color")
        act_none.triggered.connect(lambda checked: _set_color(""))
        
        menu.exec(self._btn_color_box.mapToGlobal(pos))

    def _toggle_random_silo_color(self):
        """Toggle random silo color from palette (first click sets, second clears)."""
        if not hasattr(self.main_win, "data") or self.is_archive or self.global_idx < 0:
            return
        if self.main_win.data.get("silo_color_box", "True") != "True":
            self.main_win.data["silo_color_box"] = "True"
            cb = getattr(self.main_win, "cb_silo_color_box", None)
            if cb is not None:
                try:
                    cb.setChecked(True)
                except Exception:
                    pass
            settings_win = getattr(self.main_win, "settings_window", None)
            if settings_win is not None:
                cb2 = getattr(settings_win, "cb_silo_color_box", None)
                if cb2 is not None:
                    try:
                        cb2.setChecked(True)
                    except Exception:
                        pass

        palette = self.main_win.data.get(
            "silo_color_palette",
            ["#ff4444", "#ffaa00", "#ffff00", "#00ff00", "#00ffff",
             "#0000ff", "#ff00ff", "#ffffff", "#000000", "#808080"],
        )
        valid_palette = [c for c in palette if c]
        if not valid_palette:
            valid_palette = ["#ff4444", "#ffaa00", "#ffff00", "#00ff00",
                             "#00ffff", "#0000ff", "#ff00ff", "#ffffff",
                             "#000000", "#808080"]

        colors_dict = self.main_win.data.setdefault("silo_colors", {})
        current = colors_dict.get(str(self.global_idx), "")

        if current:
            colors_dict[str(self.global_idx)] = ""
        else:
            import random
            colors_dict[str(self.global_idx)] = random.choice(valid_palette)

        self.main_win.mark_dirty()
        if hasattr(self.main_win, "refresh_temp_presets"):
            self.main_win.refresh_temp_presets()

    def _on_pin_clicked(self):
        """Toggle pin state for this silo."""
        if hasattr(self.main_win, '_toggle_pin_silo'):
            self.main_win._toggle_pin_silo(self.global_idx)

    def _on_archive_clicked(self):
        """Archive this silo directly."""
        if hasattr(self.main_win, 'archive_single_silo'):
            self.main_win.archive_single_silo(self.global_idx)

    def _on_files_clicked(self):
        """Open the per-silo file container drawer or settings."""
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QApplication
        mods = QApplication.keyboardModifiers()
        if mods & Qt.KeyboardModifier.ControlModifier:
            if hasattr(self.main_win, 'backup_silo_to_files'):
                self.main_win.backup_silo_to_files(self.global_idx, is_archive=self.is_archive)
            return
        if mods & Qt.KeyboardModifier.ShiftModifier:
            if hasattr(self.main_win, 'open_silo_settings'):
                self.main_win.open_silo_settings(self.global_idx, is_archive=self.is_archive)
            return

        if hasattr(self.main_win, 'open_file_container'):
            self.main_win.open_file_container(self.global_idx, is_archive=self.is_archive)

    @staticmethod
    def _dim_color(hex_color):
        """Return a dimmed/grayed version of hex_color for ticked silos."""
        from PyQt6.QtGui import QColor
        c = QColor(hex_color)
        if not c.isValid():
            return hex_color
        # Mix with gray: 60% original + 40% medium gray
        r = int(c.red() * 0.6 + 128 * 0.4)
        g = int(c.green() * 0.6 + 128 * 0.4)
        b = int(c.blue() * 0.6 + 128 * 0.4)
        return QColor(r, g, b).name()

    def _is_ticked(self):
        ticked = self.main_win.data.get("silo_ticked", [])
        return isinstance(ticked, list) and self.global_idx in ticked

    def _on_tick_clicked(self):
        if hasattr(self.main_win, '_toggle_tick_silo'):
            self.main_win._toggle_tick_silo(self.global_idx)

    def _tick_column_reserved(self):
        """Whether this row's tick can ever appear, so its width is held.

        The tick sits BEFORE the title, so showing it on hover used to push
        the whole title sideways — the text ran away from under the pointer.
        The column is now reserved for any row where the tick is reachable
        (ticks enabled, or the row is already ticked) and hover changes only
        what is painted in it. A row that can never show one keeps no gap:
        nothing there can move either way.
        """
        if self.is_archive:
            return False
        if self._is_ticked():
            return True
        data = getattr(self.main_win, "data", {}) or {}
        return data.get("silo_ticks_enabled", "False") == "True"

    def _apply_tick_state(self, show_mark, reserved=None):
        """Paint the tick or leave its space blank — never resize the row."""
        if reserved is None:
            reserved = self._tick_column_reserved()
        if not reserved:
            self._btn_tick.hide()
            return
        self._btn_tick.setText("✅" if show_mark else "")
        # NIGHT HUNT 7/10 (stranger's eyes): a blank reserved tick must
        # not read as a button to a keyboard user either. setEnabled
        # alone leaves it focusable-looking in tab order with a tooltip
        # that promises a click. Hold the column with a spacer-sized
        # OWNED placeholder instead: same 14x16 cell, inert, no focus,
        # no tooltip. The live tick swaps back in on hover/mark.
        if show_mark:
            self._btn_tick.setEnabled(True)
            self._btn_tick.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self._btn_tick.show()
            if getattr(self, "_tick_spacer", None) is not None:
                self._tick_spacer.hide()
        else:
            self._btn_tick.setEnabled(False)
            self._btn_tick.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self._btn_tick.hide()
            if getattr(self, "_tick_spacer", None) is None:
                spacer = QWidget(self)
                spacer.setFixedSize(ui_px(14, getattr(self, "_row_scale", 1.0)),
                                    ui_px(16, getattr(self, "_row_scale", 1.0)))
                spacer.setAttribute(
                    Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
                spacer.setStyleSheet("background: transparent; border: none;")
                spacer.setFocusPolicy(Qt.FocusPolicy.NoFocus)
                self._tick_spacer = spacer
                self._silo_layout.insertWidget(
                    self._silo_layout.indexOf(self._btn_tick), spacer)
            self._tick_spacer.show()

    def enterEvent(self, event):
        """Reveal this row's hover affordances.

        T-1270: the IMMEDIATE affordances -- including the done/tick control --
        are applied on entry with NO delay. Ticking a silo is not destructive,
        and the tick column is already reserved on every row that can show one,
        so revealing it moves nothing. Only the archive button keeps the short
        reveal delay, which is what the 80 ms was ever for.
        """
        if self.is_archive:
            super().enterEvent(event)
            return
        self._hover_showing = True
        self._hover_delay_elapsed = False
        self._apply_hover_affordances(destructive=False)
        if self._hover_timer is None:
            self._hover_timer = QTimer(self)
            self._hover_timer.setSingleShot(True)
            self._hover_timer.setInterval(self._HOVER_ACTION_DELAY_MS)
            self._hover_timer.timeout.connect(self._update_hover_buttons)
        self._hover_timer.start()
        # Play hover sound if CS style is enabled
        if hasattr(self.main_win, 'data') and self.main_win.data.get("cs_style", "False") == "True":
            if hasattr(self.main_win, 'sound_manager'):
                self.main_win.sound_manager.play_hover()
        super().enterEvent(event)

    def leaveEvent(self, event):
        """The pointer is gone: drop back to the rest presentation."""
        self._hover_showing = False
        self._hover_delay_elapsed = False
        if self._hover_timer:
            self._hover_timer.stop()
        self._apply_rest_state()
        super().leaveEvent(event)

    def setText(self, text):
        self.full_name = text
        self._update_text()

    def _update_hover_buttons(self):
        """Timer slot: reveal the DELAYED (destructive) hover affordance."""
        self._hover_delay_elapsed = True
        if self.global_idx >= 0 and self._pointer_is_over_row():
            self._apply_hover_affordances(destructive=True)
        else:
            self._apply_rest_state()

    # --- T-1270 hover contract -------------------------------------------
    def _stationary_pointer_probe_enabled(self):
        """May the pointer POSITION decide hover on this Qt platform?

        Qt synthesizes Enter/Leave only while the mouse MOVES, so a row that
        appears -- or whose state changes -- under a stationary cursor never
        receives a fresh enterEvent. On Windows that is exactly the operator's
        symptom ("the tick only shows up after I move the mouse away and
        back"), so the real cursor position is consulted there. Headless
        platforms are excluded on purpose: offscreen/minimal report a cursor
        position with no meaning, and deriving hover from it produced false
        hover states. The decision is a per-class attribute so a regression can
        pin either side instead of depending on the running platform.
        """
        flag = type(self)._STATIONARY_POINTER_PROBE
        if flag is None:
            try:
                name = QApplication.platformName() or ""
            except Exception:
                name = ""
            flag = name not in ("offscreen", "minimal", "minimalegl")
        return bool(flag)

    def _pointer_is_over_row(self):
        """Whether the pointer is over THIS row, right now."""
        if self.is_archive:
            return False
        if self._hover_showing:
            return True
        try:
            if self.underMouse():
                return True
        except Exception:
            pass
        if not self._stationary_pointer_probe_enabled():
            return False
        try:
            if not self.isVisible():
                return False
            window = self.window()
            if window is None or not window.isVisible():
                return False
            return self.rect().contains(self.mapFromGlobal(QCursor.pos()))
        except Exception:
            return False

    def _apply_hover_affordances(self, destructive=False):
        """Show the hover controls for a row the pointer is over."""
        if getattr(self, "_swatch_empty", False):
            self._btn_color_box.setStyleSheet(self._SWATCH_HINT)
        self._btn_pin.show()
        # empty silos get the plain files button on hover
        self._btn_files.show()
        if self._tick_column_reserved():
            # The tick column is reserved on every row that can show one, so
            # revealing the done/tick control changes no row geometry.
            self._apply_tick_state(True)
        self._lbl_count.hide()
        self._btn_files.setToolTip(tr("Files: drop/drag/preview assets for this silo\n(Shift+Click: Project Config)", getattr(self.main_win, "_current_lang", "EN")))
        if destructive:
            self._btn_archive.show()

    def _apply_rest_state(self):
        """Everything this row shows when the pointer is NOT over it."""
        if getattr(self, "_swatch_empty", False):
            self._btn_color_box.setStyleSheet(self._SWATCH_BLANK)
        # pinned silos keep the pin visible (it is the unpin control)
        self._btn_pin.setVisible(getattr(self, "_is_pinned", False) and not self.is_archive)
        self._btn_archive.hide()
        # with files the count doubles as the counter -- it never hides
        self._btn_files.setVisible(getattr(self, "_fcount", 0) > 0 and not self.is_archive)
        # a ticked silo ALWAYS shows its mark ( Ctrl+Shift+click can set one
        # while the feature is off); the setting only gates the hover control
        self._apply_tick_state(self._is_ticked())
        self._lbl_count.show()

    def _sync_hover_presentation(self):
        """Make the visible affordances agree with the pointer RIGHT NOW.

        T-1270 contract: after EVERY refresh -- data rebind, reorder, setting
        toggle, selection/pin/tick change, child-hierarchy rebuild -- a row the
        pointer is currently over must show its current hover affordances
        without a leave/re-enter ritual, and ``underMouse()`` may never
        disagree with the visible hover state. Idempotent by construction, so
        callers may invoke it more often than strictly needed.
        """
        if self.global_idx >= 0 and self._pointer_is_over_row():
            self._apply_hover_affordances(
                destructive=bool(self._hover_delay_elapsed))
            return
        self._apply_rest_state()

    def sizeHint(self):
        from PyQt6.QtCore import QSize
        scale = getattr(self, "_row_scale", 1.0)
        return QSize(10, self._lbl_text.fontMetrics().height() + ui_px(10, scale))

    def minimumSizeHint(self):
        from PyQt6.QtCore import QSize
        scale = getattr(self, "_row_scale", 1.0)
        return QSize(10, self._lbl_text.fontMetrics().height() + ui_px(10, scale))

    def _refresh_pane_tint(self, bg_color):
        """Repaint only the pane-accent overlay when the active pane moves."""
        state = getattr(self, "_last_state", None)
        if not state:
            return
        active = int(getattr(getattr(self.main_win, "silo_workspace", None),
                             "active_pane", 1) or 1)
        self._pane_tint_state = active
        assoc = tuple(sorted(int(p) for p in getattr(self, "pane_association", ()) or ()))
        row_bg = self._pane_row_bg(bg_color, assoc,
                                   getattr(self, "pane_chip_colors", []))
        sheet = self.styleSheet()
        import re as _re
        updated = _re.sub(r"background-color:\s*[^;]+;",
                          f"background-color: {row_bg};", sheet, count=1)
        if updated != sheet:
            self.setStyleSheet(updated)

    def _pane_row_bg(self, bg_color, panes, colors):
        """Pane accent as a SUBTLE full-row overlay over the user colour.

        T-1470: the numbered chips alone did not satisfy the original request
        to tint the whole Silo row with its pane colour. The user's own colour
        stays the base; the association is a small blend on top. The ACTIVE
        pane gets a slightly stronger blend so a multi-pane row still reads
        unambiguously. Selection/tick/hover keep their own border logic and
        are applied after this in update_data().
        """
        if not panes or not colors:
            return bg_color
        try:
            active = getattr(getattr(self.main_win, "silo_workspace", None),
                             "active_pane", 1)
        except Exception:
            active = 1
        base = bg_color if str(bg_color).startswith("#") else (
            extract_bg(bg_color) or "")
        if not base.startswith("#"):
            return bg_color
        accent = None
        for p, color in zip(panes, colors):
            if p == active and color:
                accent = color
                break
        if accent is None:
            accent = next((c for c in colors if c), None)
        if not accent or not str(accent).startswith("#"):
            return bg_color
        return blend_hex(base, accent, 0.22 if active in panes else 0.14)

    def _render_pane_chips(self, panes, colors, scale=1.0):
        """Rebuild the tiny numbered pane-association chips.

        Each chip carries its pane NUMBER as well as its colour — colour is
        never the only signal (accessibility / Golden Default requirement).
        """
        from PyQt6.QtWidgets import QSizePolicy as _QSP
        layout = getattr(self, "_pane_chips_layout", None)
        holder = getattr(self, "_pane_chips", None)
        if layout is None or holder is None:
            return
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        labels = []
        chip_px = max(8, int(round(_sidebar_row_px(self.main_win, scale) * 0.65)))
        chip_pad = ui_px(4, scale)
        for pane, color in zip(panes, colors):
            lbl = QLabel(str(pane))
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            font = lbl.font()
            font.setPixelSize(chip_px)
            lbl.setFont(font)
            if color:
                lbl.setStyleSheet(
                    f"color: #101010; background: {color}; border-radius: 2px; font-size: {chip_px}px;")
            else:
                lbl.setStyleSheet(
                    f"color: #d4c89a; background: transparent; border: 1px solid #5a5040; font-size: {chip_px}px;")
            lbl.setFixedSize(max(ui_px(12, scale), chip_px + chip_pad),
                             chip_px + chip_pad)
            lbl.setSizePolicy(_QSP.Policy.Fixed, _QSP.Policy.Fixed)
            layout.addWidget(lbl)
            labels.append(lbl)
        self._pane_chip_labels = labels
        holder.setVisible(bool(panes))

    def update_data(self, text_label, global_idx, bg_color, font_family="Verdana", scale=1.0, line_count_str="", is_pushed=False, title_bold=False, is_child=False, fcount=0, has_children=False, is_collapsed=False, has_hash=False, color_hex="", is_pinned=False, pane_association=None, pane_accent=None, group_highlight=0):
        theme_name = self.main_win.data.get("theme", "Default")
        sidebar_pref = (getattr(self.main_win, "data", None) or {}).get(
            "sidebar_font_size", 10)
        self._row_scale = scale
        self._row_px = _sidebar_row_px(self.main_win, scale)
        ticked_list = self.main_win.data.get("silo_ticked", [])
        is_ticked = isinstance(ticked_list, list) and global_idx in ticked_list
        sel = None
        if not self.is_archive:
            # Ask the owner rather than reading the cached attribute: the set
            # is lazily (re)loaded from the per-category persisted list, so a
            # freshly bound project must repaint from ITS list, not from
            # whatever set the previous project left on the attribute.
            getter = getattr(self.main_win, "_silo_sel", None)
            sel = getter() if callable(getter) else None
        is_selected = bool(sel) and global_idx in sel and not self.is_archive
        # in the cache key because it decides whether the tick's COLUMN is
        # held open: flipping the setting has to repaint the row, and a state
        # tuple without it silently kept the old spacing until something else
        # changed on that row.
        tick_reserved = (not self.is_archive) and (
            is_ticked
            or self.main_win.data.get("silo_ticks_enabled", "False") == "True")
        assoc = tuple(sorted(int(p) for p in (pane_association or ())))
        try:
            active_pane = int(getattr(
                getattr(self.main_win, "silo_workspace", None),
                "active_pane", 1) or 1)
        except (TypeError, ValueError):
            active_pane = 1
        # group_highlight: 2 = selected/active parent row, 1 = descendant of
        # one. Kept as the trailing tuple field so callers that unpack the
        # earlier fixed positions keep working unchanged.
        try:
            group_highlight = int(group_highlight or 0)
        except (TypeError, ValueError):
            group_highlight = 0
        current_state = (text_label, global_idx, bg_color, font_family, scale, theme_name, line_count_str, is_pushed, title_bold, is_ticked, is_child, fcount, has_children, is_collapsed, has_hash, color_hex, is_pinned, is_selected, tick_reserved, assoc, sidebar_pref, group_highlight)
        if getattr(self, '_last_state', None) == current_state:
            # Only the active-pane emphasis can change without any row data
            # moving. Refresh just the accent overlay, not the whole row (and
            # never grow `_last_state`: other callers unpack its 19 fields).
            if getattr(self, "_pane_tint_state", None) != active_pane:
                self._refresh_pane_tint(bg_color)
            self.show()
            self._sync_hover_presentation()
            return
        self._last_state = current_state
        self._pane_tint_state = active_pane

        # T-1469: publish association state and render one compact numbered
        # chip per pane. Multiple assignments show ALL panes, never only the
        # last one; the user's own Silo colour swatch is untouched.
        self.pane_association = assoc
        self.pane_chip_colors = [
            (pane_accent[p - 1] if isinstance(pane_accent, (list, tuple))
             and 1 <= p <= len(pane_accent) else None) for p in assoc]
        self.pane_accent = (pane_accent[assoc[0] - 1]
                            if assoc and isinstance(pane_accent, (list, tuple))
                            and 1 <= assoc[0] <= len(pane_accent) else None)
        self._render_pane_chips(assoc, self.pane_chip_colors, scale)

        self.full_name = text_label
        self._line_count_str = line_count_str
        self.global_idx = global_idx
        # constant left margin so the colour column is identical on every row;
        # children get their shift from the spacer after the swatch instead
        self._silo_layout.setContentsMargins(ui_px(3, scale), ui_px(1, scale),
                                             ui_px(3, scale), ui_px(1, scale))
        self._silo_layout.setSpacing(ui_px(1, scale, minimum=0))
        self._indent.setFixedWidth(ui_px(17, scale) if is_child else 0)
        self._btn_collapse.setFixedSize(ui_px(14, scale), ui_px(16, scale))
        self._btn_pin.setFixedSize(ui_px(14, scale), ui_px(16, scale))
        self._btn_archive.setFixedSize(ui_px(14, scale), ui_px(16, scale))
        self._btn_tick.setFixedSize(ui_px(14, scale), ui_px(16, scale))
        if getattr(self, "_tick_spacer", None) is not None:
            self._tick_spacer.setFixedSize(ui_px(14, scale), ui_px(16, scale))
        self._btn_color_box.setFixedSize(ui_px(12, scale), ui_px(12, scale))
        icon_px = max(8, int(round(self._row_px * 0.85)))
        icon_style = (f"background: transparent; border: none; padding: 0; "
                      f"font-size: {icon_px}px;")
        self._btn_pin.setStyleSheet(icon_style)
        self._btn_archive.setStyleSheet(icon_style)
        self._btn_files.setStyleSheet(icon_style)
        self._btn_collapse.setStyleSheet(
            f"background: transparent; border: none; padding: 0; font-size: {icon_px}px;")
        from PyQt6.QtGui import QFont as _QFont
        tick_font = _QFont("Segoe UI Emoji")
        tick_font.setPixelSize(icon_px)
        self._btn_tick.setFont(tick_font)
        self._btn_tick.setStyleSheet(
            "background: transparent; border: none; padding: 0;"
            f" font-family: 'Segoe UI Emoji'; font-size: {icon_px}px;")

        if has_children:
            self._btn_collapse.setText("▸" if is_collapsed else "▾")
            self._btn_collapse.show()
        else:
            self._btn_collapse.hide()

        # A ticked silo ALWAYS shows its ✅ mark (even with ticks disabled —
        # Ctrl+Shift+click can still set it). The setting only controls the
        # convenience hover button, handled in _update_hover_buttons.
        # …and the column it lives in is reserved on every row that could ever
        # show one, exactly like the colour swatch below, so hovering paints a
        # tick instead of pushing the title sideways.
        self._apply_tick_state(is_ticked, reserved=tick_reserved)

        # Pinned silos keep the 📌 button visible as the UNPIN control
        # (clicking it unpins). Unpinned silos only reveal it on hover to pin.
        self._is_pinned = is_pinned
        if is_pinned and not self.is_archive:
            self._btn_pin.setToolTip(tr("Unpin this silo", getattr(self.main_win, "_current_lang", "EN")))
            self._btn_pin.show()
        else:
            self._btn_pin.setToolTip(tr("Pin this silo to top", getattr(self.main_win, "_current_lang", "EN")))
            self._btn_pin.hide()
        
        # While the feature is ON the swatch column is reserved on EVERY row,
        # even where there is nothing to show: hiding the button collapsed its
        # width and shunted that row's title left, so titles never lined up
        # down the list. A colourless row gets an invisible, click-dead
        # placeholder. Turning the feature off reclaims the column entirely.
        if self.main_win.data.get("silo_color_box", "True") != "True":
            self._btn_color_box.hide()
        else:
            self._btn_color_box.show()
        # An empty swatch is an INVITATION, not information, so it follows the
        # same rule as 📌 and 📁: visible on hover, invisible at rest. Drawn
        # permanently it read as a stray rectangle on every titled row that
        # had not been given a colour — which is most of them.
        self._swatch_empty = bool(has_hash and not color_hex)
        if color_hex:
            self._btn_color_box.setStyleSheet(f"background: {color_hex}; border: 1px solid #777; border-radius: 2px;")
            self._btn_color_box.setEnabled(True)
            self._btn_color_box.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self._btn_color_box.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
            self._btn_color_box.setCursor(Qt.CursorShape.PointingHandCursor)
        elif has_hash:
            self._btn_color_box.setStyleSheet(
                self._SWATCH_HINT if self._hover_showing else self._SWATCH_BLANK)
            self._btn_color_box.setEnabled(True)
            self._btn_color_box.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            self._btn_color_box.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
            self._btn_color_box.setCursor(Qt.CursorShape.PointingHandCursor)
        else:
            # NIGHT HUNT 7/10: same dead-control class as the tick —
            # an invisible yet StrongFocus 12x12 QPushButton reads as a
            # control to keyboard/AT users. The reserved column stays;
            # the placeholder becomes inert (no focus, mouse passes
            # through to the row). Coloured/hover swatches below
            # re-enable and re-focus it.
            self._btn_color_box.setStyleSheet("background: transparent; border: none;")
            self._btn_color_box.setEnabled(False)
            self._btn_color_box.setCursor(Qt.CursorShape.ArrowCursor)
            self._btn_color_box.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self._btn_color_box.setAttribute(
                Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            
        # one files control, far right: with files it IS the counter and
        # stays visible; empty silos only reveal a plain 📁 on hover
        self._fcount = fcount
        if fcount > 0 and not self.is_archive:
            self._btn_files.setText(f"📁{fcount}")
            from fastprompter.utils.textfit import clip_safe_width
            from PyQt6.QtGui import QFontMetrics as _QFM
            text_w = _QFM(tick_font).horizontalAdvance(f"📁{fcount}")
            self._btn_files.setFixedSize(
                max(ui_px(20, scale), int(text_w) + ui_px(8, scale)),
                ui_px(16, scale))
            self._btn_files.show()
        else:
            self._btn_files.setText("📁")
            self._btn_files.setFixedSize(ui_px(16, scale), ui_px(16, scale))
            self._btn_files.hide()

        # Apply font scaling safely
        from PyQt6.QtGui import QFont
        f = no_aa(QFont(font_family))
        f.setPixelSize(self._row_px)
        f.setBold(title_bold)
        f.setStrikeOut(is_ticked)
        self._row_font = f
        self._lbl_text.setFont(f)
        f2 = QFont(f)
        f2.setBold(False)
        self._lbl_count.setFont(f2)

        self._update_text()

        # Get theme colors using same pattern as SnippetWidget
        theme = THEMES.get(theme_name, THEMES["Default"])
        text_color = extract_color(theme.get('lbl_title', '')) or '#c4ba9f'
        raw = theme.get("raw_colors", {})
        bd = raw.get("border_dark", "#0a0a0a")
        bl = raw.get("border_light", "#4d4d4d")

        # Win95 3D bevel: raised = top/left light, bottom/right dark
        #               sunken = top/left dark, bottom/right light (pushed)
        if is_selected:
            # multi-selected: a flat golden outline overrides the 3D bevel so
            # the batch set reads at a glance
            border = "border: 3px solid #ffd54a;"
        elif is_pushed:
            border = f"border: 3px solid; border-top-color: {bd}; border-left-color: {bd}; border-right-color: {bl}; border-bottom-color: {bl};"
        else:
            border = f"border: 3px solid; border-top-color: {bl}; border-left-color: {bl}; border-right-color: {bd}; border-bottom-color: {bd};"

        # Style the container widget with background and borders. The pane
        # accent is a subtle overlay on the USER colour (never a replacement),
        # and selection/tick/push borders above still take priority.
        row_bg = self._pane_row_bg(bg_color, assoc, self.pane_chip_colors)
        # A selected/active parent and the children nested inside it get a
        # small shared tint so the group reads as one unit without competing
        # with the gold selection border or the Win95 bevel.
        if group_highlight and str(row_bg).startswith("#"):
            try:
                row_bg = blend_hex(row_bg, "#ffd54a",
                                   0.12 if group_highlight >= 2 else 0.06)
            except Exception:
                pass
        self.setStyleSheet(f"""
            #DraggableSiloButton {{
                background-color:{row_bg}; {border} outline: none;
            }}
        """)
        # Style the text labels transparent (inherits parent bg/border)
        tick_color = self._dim_color(text_color) if is_ticked else text_color
        self._lbl_text.setStyleSheet(
            f"background: transparent; color: {tick_color}; "
            f"padding: 0 {ui_px(2, scale)}px; border: none; "
            f"font-size: {self._row_px}px;")
        self._lbl_count.setStyleSheet(
            f"background: transparent; color: {text_color}; "
            f"padding: 0 {ui_px(2, scale)}px; border: none; "
            f"font-size: {self._row_px}px;")
        self.show()
        # T-1270: the row's state may have changed (tick, pin, selection, tick
        # column reservation, children) while it was ALREADY under a stationary
        # cursor, and changing row state does not synthesize a new enterEvent.
        # Reconciling here is the fix for "the tick only appears if you move
        # the mouse away and back over the silo".
        self._sync_hover_presentation()
        # T-1505: a widget's FIRST stylesheet makes Qt re-resolve fonts through
        # the QSS cascade, and every theme ships `QWidget { font-size: 11px; }`.
        # That replaced the scaled row font (measured: the same row read 8pt in
        # the window that existed before the theme went process-global and 10pt
        # in every window created after it). Per-row height then differed by
        # 3px per visible row, which changed the sidebar's layout MINIMUM and
        # moved the Settings splitter by 30px for the same window geometry.
        # Re-assert after the sheets — the order SnippetWidget documents — and
        # re-measure so the fixed row height follows the surviving font.
        self._lbl_text.setFont(f)
        self._lbl_count.setFont(f2)
        self._update_text()


    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._update_text()

    def _update_text(self):
        if not self.full_name:
            self._lbl_text.setText("")
            self._lbl_count.setText("")
            return

        self._lbl_text.setText(self.full_name)
        self._lbl_count.setText(self._line_count_str)
        from PyQt6.QtGui import QFontMetrics as _QFM
        scale = getattr(self, "_row_scale", 1.0)
        fm = _QFM(getattr(self, "_row_font", self._lbl_text.font()))
        new_height = fm.height() + ui_px(10, scale)
        if self.height() != new_height or self.minimumHeight() != new_height:
            self.setFixedHeight(new_height)
            self.updateGeometry()
            p = self.parentWidget()
            if p:
                p.updateGeometry()
                if p.parentWidget():
                    p.parentWidget().updateGeometry()

    def show_menu(self, pos):
        self.main_win.show_temp_menu(self.global_idx, self.mapToGlobal(pos), is_archive=self.is_archive)

    def _ctrl_click_bump(self, pos):
        """Count consecutive Ctrl+left clicks on this row within the system
        double-click interval. Returns the running count (3 = triple-click)."""
        import time as _t
        now = _t.monotonic()
        last = getattr(self, "_ctrl_click_ts", None)
        last_pos = getattr(self, "_ctrl_click_pos", None)
        interval = QApplication.doubleClickInterval() / 1000.0
        if (last is not None and now - last <= interval
                and last_pos is not None
                and (last_pos - pos).manhattanLength() < 10):
            count = getattr(self, "_ctrl_click_count", 0) + 1
        else:
            count = 1
        self._ctrl_click_ts = now
        self._ctrl_click_pos = pos
        self._ctrl_click_count = count
        return count

    def mouseDoubleClickEvent(self, e):
        """The middle press of a Ctrl+triple-click arrives here.

        Qt turns the second press of a rapid sequence into a double-click, so
        this press has to be counted here or the third one would read as
        "two". A fast second Ctrl+click still toggles (it is a second click,
        not a special gesture); the THIRD one clears the whole selection.
        """
        if e.button() == Qt.MouseButton.MiddleButton:
            self.mousePressEvent(e)
            return
        if (e.button() == Qt.MouseButton.LeftButton
                and e.modifiers() & Qt.KeyboardModifier.ControlModifier
                and not e.modifiers() & Qt.KeyboardModifier.ShiftModifier
                and not self.is_archive):
            if self._ctrl_click_bump(e.pos()) >= 3:
                self.main_win.clear_silo_selection()
            else:
                self.main_win.toggle_silo_selection(self.global_idx)
            self._press_action_consumed = True
            e.accept()
            return
        super().mouseDoubleClickEvent(e)

    def mousePressEvent(self, e):
        self._press_action_consumed = False
        if e.button() == Qt.MouseButton.LeftButton:
            # Ctrl+Shift+click toggles the done-tick — works even when the
            # ✅ hover button is disabled in Settings (ticks off by default)
            mods = e.modifiers()
            if (mods & Qt.KeyboardModifier.ControlModifier
                    and mods & Qt.KeyboardModifier.ShiftModifier
                    and not self.is_archive):
                if hasattr(self.main_win, "_toggle_tick_silo"):
                    self.main_win._toggle_tick_silo(self.global_idx)
                self._press_action_consumed = True
                e.accept()
                return
            # Ctrl+triple-click on a silo clears the whole multi-selection.
            # Third press of a triple lands here (the second arrives as a
            # double-click), so the running count is 3 exactly on that press.
            if (mods & Qt.KeyboardModifier.ControlModifier
                    and not mods & Qt.KeyboardModifier.ShiftModifier
                    and not self.is_archive
                    and self._ctrl_click_bump(e.pos()) >= 3):
                self.main_win.clear_silo_selection()
                self._press_action_consumed = True
                e.accept()
                return
            # Alt+click folds a parent's children away (T-714). The ▾ button
            # only exists on rows that have children and only while hovered;
            # this is the same action without hunting for it. On a childless
            # silo it does nothing rather than selecting it, so the modifier
            # never means two different things.
            if (mods & Qt.KeyboardModifier.AltModifier
                    and not self.is_archive
                    and hasattr(self.main_win, "toggle_silo_collapse")):
                kids = self.main_win._children_map().get(self.global_idx, [])
                if kids:
                    self.main_win.toggle_silo_collapse(self.global_idx)
                self._press_action_consumed = True
                e.accept()
                return
            # Play click sound if CS style is enabled
            if hasattr(self.main_win, 'data') and self.main_win.data.get("cs_style", "False") == "True":
                if hasattr(self.main_win, 'sound_manager'):
                    self.main_win.sound_manager.play_click()
            super().mousePressEvent(e)
            self.drag_start, self._dragging = e.pos(), False
            e.accept()
            return
        elif e.button() == Qt.MouseButton.MiddleButton:
            super().mousePressEvent(e)
            mods = e.modifiers()
            has_ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
            has_shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)

            # Ctrl+Shift+MiddleButton: safe no-op (no destructive action)
            if has_ctrl and has_shift:
                self._press_action_consumed = True
                e.accept()
                return

            # Ctrl+MiddleButton: toggle random silo color box (archive safe no-op)
            if has_ctrl:
                if not self.is_archive:
                    self._toggle_random_silo_color()
                self._press_action_consumed = True
                e.accept()
                return

            # Shift+middle-click only CLEARS the silo (empties its text) and
            # leaves the slot and its files completely untouched.
            if has_shift:
                self.main_win.clear_silo(self.global_idx, is_archive=self.is_archive)
                e.accept()
                return

            # plain middle-click retires the silo into the trash (text + files
            # both land in data/files/_trash — recoverable, not a wipe).
            self.main_win.trash_silo(self.global_idx, is_archive=self.is_archive)
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if getattr(self.main_win, 'is_locked', False) or not (e.buttons() & Qt.MouseButton.LeftButton) or not self.drag_start: return
        if (e.pos() - self.drag_start).manhattanLength() < QApplication.startDragDistance(): return
        self._dragging = True
        try:
            drag, mime = QDrag(self), QMimeData()
            prefix = "arcsilo" if self.is_archive else "silo"
            # Internal reorder carries a validated payload through the custom
            # MIME type; plain text is no longer parsed for moves.
            mime.setData(
                FP_INTERNAL_DRAG_MIME,
                _encode_internal_drag(prefix, "", self.global_idx),
            )
            # Also offer the silo as a real file, so the same drag can land in
            # Explorer / Total Commander as a named .md. The app's own drop
            # targets read the custom MIME above and never look at the urls, so
            # this adds an external exit without touching the internal reorder.
            self._attach_file_url(mime)
            drag.setMimeData(mime)
            drag.exec(Qt.DropAction.MoveAction | Qt.DropAction.CopyAction)
        finally:
            self._dragging = False

    def _silo_text(self):
        key = "archive_temp_presets" if self.is_archive else "temp_presets"
        items = self.main_win.data.get(key) or []
        idx = self.global_idx
        if isinstance(items, list) and isinstance(idx, int) and 0 <= idx < len(items):
            live = items[idx]
            # The OPEN silo's text lives in the editor until something flushes
            # it, so dragging out the silo you are typing in would otherwise
            # export a stale copy — the same trap T-716 fixed for undo.
            if (not self.is_archive
                    and idx == getattr(self.main_win, "active_temp_slot", -1)
                    and not getattr(self.main_win, "editing_snippet", None)):
                try:
                    return self.main_win.text_area.toPlainText()
                except (AttributeError, RuntimeError):
                    return live
            return live
        return ""

    def _attach_file_url(self, mime):
        from fastprompter.core.silo_export import write_drag_file

        text = self._silo_text()
        if not (text or "").strip():
            return          # an empty silo has nothing to hand over
        try:
            path = write_drag_file(text)
        except Exception:
            path = None
        if path:
            mime.setUrls([QUrl.fromLocalFile(path)])

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and not self._dragging:
            mods = e.modifiers()
            shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
            ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
            # If the press already consumed this gesture (Ctrl+Shift tick,
            # Alt collapse, Ctrl double/triple click), release must not
            # re-interpret it — that fired the toggle a second time and undid
            # what the gesture just did.
            if getattr(self, "_press_action_consumed", False):
                self._press_action_consumed = False
                super().mouseReleaseEvent(e)
                e.accept()
                return
            # Multi-select (silos only): Shift = contiguous range, Ctrl =
            # latch one. Ctrl+Shift stays the done-tick, so require exactly
            # one of the two modifiers here.
            if not self.is_archive and shift != ctrl:
                if shift:
                    self.main_win.range_select_silos(self.global_idx)
                else:
                    self.main_win.toggle_silo_selection(self.global_idx)
                super().mouseReleaseEvent(e)
                e.accept()
                return
            # Plain click switches to the silo but keeps any multi-selection.
            # T-1466: with a secondary Duo/Quadro pane active, the clicked
            # Silo opens THERE instead; pane 1 and Single mode keep the
            # exact legacy behavior.
            routed = getattr(self.main_win, "_workspace_route_silo_click", None)
            if (routed is None or not routed(self.global_idx, self.is_archive)):
                if not self.is_archive:
                    self.main_win._switch_to_slot(self.global_idx)
                else:
                    self.main_win._switch_to_arc_slot(self.global_idx)
            # Play button release sound if CS style is enabled
            if hasattr(self.main_win, 'data') and self.main_win.data.get("cs_style", "False") == "True":
                if hasattr(self.main_win, 'sound_manager'):
                    self.main_win.sound_manager.play_button_release()
            super().mouseReleaseEvent(e)
            e.accept()
            return
        super().mouseReleaseEvent(e)


class SiloGapBar(QLabel):
    """A user-placed separator in the silo list (T-590), draggable with
    Ctrl+LeftButton to re-park it under a different row (T-593).

    Ctrl is required so a stray click on a thin 8px strip cannot move the
    layout by accident. A gap BELONGS TO the silo it was placed under: its
    anchor is a slot index registered in ``_SILO_INDEX_STATE``, so a reorder
    or a delete remaps it together with its silo and the divider never
    migrates to an unrelated row (T-704). Dragging rewrites that anchor and
    nothing about the silos themselves."""

    GRAB_PX = 3

    def __init__(self, main_win, parent=None):
        super().__init__(parent)
        self.main_win = main_win
        self.slot_idx = -1
        self._press_pos = None
        self.setCursor(Qt.CursorShape.SizeVerCursor)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setToolTip(tr("Ctrl+drag to move this gap. Double-click to rename.",
                           getattr(main_win, "_current_lang", "EN")))

    def mouseDoubleClickEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            from PyQt6.QtWidgets import QInputDialog
            names = self.main_win.data.get("silo_gap_names") or {}
            old_name = names.get(str(self.slot_idx), "")
            
            self.main_win.ignore_focus_loss = True
            try:
                new_name, ok = QInputDialog.getText(
                    self.main_win,
                    tr("Gap Name", getattr(self.main_win, "_current_lang", "EN")),
                    tr("Name for this group:", getattr(self.main_win, "_current_lang", "EN")),
                    text=old_name
                )
            finally:
                self.main_win.ignore_focus_loss = False
            self.main_win.activateWindow()
            
            if ok:
                cat = self.main_win.get_current_category()
                if new_name.strip():
                    # PERF-002: one gap-name string flip is a compact undo
                    # record, never a whole-project snapshot.
                    rec = self.main_win.add_compact_meta_undo(
                        "gap_name", (cat, self.slot_idx), old_name or None)
                    names = self.main_win.data.setdefault("silo_gap_names_all", {}).setdefault(cat, {})
                    names[str(self.slot_idx)] = new_name.strip()
                    self.main_win.data["silo_gap_names"] = names
                    self.main_win._finish_compact_meta_undo(
                        rec, new_name.strip())
                    self.main_win.mark_dirty()
                    self.main_win.refresh_temp_presets()
                elif old_name:
                    rec = self.main_win.add_compact_meta_undo(
                        "gap_name", (cat, self.slot_idx), old_name)
                    names = self.main_win.data.setdefault("silo_gap_names_all", {}).setdefault(cat, {})
                    if str(self.slot_idx) in names:
                        del names[str(self.slot_idx)]
                    self.main_win.data["silo_gap_names"] = names
                    self.main_win._finish_compact_meta_undo(rec, None)
                    self.main_win.mark_dirty()
                    self.main_win.refresh_temp_presets()
            e.accept()
            return
        super().mouseDoubleClickEvent(e)
    def mousePressEvent(self, e):
        if (e.button() == Qt.MouseButton.LeftButton
                and e.modifiers() & Qt.KeyboardModifier.ControlModifier):
            self._press_pos = e.globalPosition().toPoint()
            e.accept()
            return
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        """Re-park the gap as the cursor crosses rows, so the divider follows
        the drag instead of jumping only on release."""
        if self._press_pos is None or not (e.buttons() & Qt.MouseButton.LeftButton):
            super().mouseMoveEvent(e)
            return
        here = e.globalPosition().toPoint()
        if (here - self._press_pos).manhattanLength() < self.GRAB_PX:
            e.accept()
            return
        target = self._slot_under(here)
        if target is not None and target != self.slot_idx:
            if self.main_win.move_silo_gap(self.slot_idx, target):
                # the refresh re-places this same pooled bar; keep dragging it
                self.slot_idx = target
        e.accept()

    def mouseReleaseEvent(self, e):
        if self._press_pos is None:
            super().mouseReleaseEvent(e)
            return
        start, self._press_pos = self._press_pos, None
        drop = e.globalPosition().toPoint()
        if (drop - start).manhattanLength() < self.GRAB_PX:
            e.accept()
            return                      # a click, not a drag
        target = self._slot_under(drop)
        if target is not None and target != self.slot_idx:
            self.main_win.move_silo_gap(self.slot_idx, target)
        e.accept()

    def _slot_under(self, global_pos):
        """Slot index of the silo button the cursor was released over."""
        best = None
        for btn in getattr(self.main_win, "silo_buttons", []):
            if btn.isHidden() or getattr(btn, "global_idx", -1) < 0:
                continue
            top = btn.mapToGlobal(btn.rect().topLeft()).y()
            if global_pos.y() >= top:
                # keep the lowest row whose top edge is above the cursor, so
                # the gap lands UNDER the row it was dropped on
                if best is None or top > best[0]:
                    best = (top, btn.global_idx)
        return None if best is None else best[1]


class _SiloDropOverlay(QWidget):
    """Transparent topmost layer that draws the silo drop preview.

    Silo rows are child widgets with opaque backgrounds, so a line painted by
    the container's own paintEvent disappears behind them. This overlay sits
    above the rows, ignores mouse input, and delegates drawing to its owner.
    """

    def __init__(self, owner):
        super().__init__(owner)
        self._owner = owner
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.hide()

    def paintEvent(self, event):
        from PyQt6.QtGui import QPainter
        painter = QPainter(self)
        try:
            self._owner._paint_drop_highlight(painter)
        finally:
            painter.end()


class SiloDropWidget(QWidget):
    """Drop target for silo drag-reorder and cross-container moves."""

    def __init__(self, main_win, is_archive=False):
        super().__init__()
        self.setAcceptDrops(True)
        from PyQt6.QtWidgets import QSizePolicy
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.main_win = main_win
        self.is_archive = is_archive
        self.horizontal = False
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(0, 0, 0, 0)
        self.layout.setSpacing(2)
        self.layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._drop_overlay = None

    def set_horizontal(self, horizontal):
        """Lay the silos out as a ROW of tabs instead of a column.

        Same button widgets, same order, same drag machinery — only the axis
        changes, so nothing downstream needs to know which mode it is in.
        """
        horizontal = bool(horizontal)
        want = QHBoxLayout if horizontal else QVBoxLayout
        if isinstance(self.layout, want):
            self.horizontal = horizontal
            return
        old = self.layout
        widgets = [old.itemAt(i).widget() for i in range(old.count())]
        widgets = [w for w in widgets if w is not None]
        for w in widgets:
            old.removeWidget(w)
        # A widget can own only one layout, and Qt refuses to attach a second
        # while the first is installed. Handing the old one to a throwaway
        # parent is the documented way to detach it.
        QWidget().setLayout(old)
        new = want()
        new.setContentsMargins(0, 0, 0, 0)
        new.setSpacing(2)
        new.setAlignment(Qt.AlignmentFlag.AlignLeft if horizontal
                         else Qt.AlignmentFlag.AlignTop)
        for w in widgets:
            new.addWidget(w)
        self.setLayout(new)
        self.layout = new
        self.horizontal = horizontal

    def _ensure_drop_overlay(self):
        overlay = getattr(self, "_drop_overlay", None)
        if overlay is None:
            overlay = self._drop_overlay = _SiloDropOverlay(self)
        return overlay

    def _sync_drop_overlay(self, visible):
        overlay = getattr(self, "_drop_overlay", None)
        if not visible:
            if overlay is not None:
                overlay.hide()
            return
        overlay = self._ensure_drop_overlay()
        overlay.setGeometry(self.rect())
        overlay.show()
        overlay.raise_()
        overlay.update()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        overlay = getattr(self, "_drop_overlay", None)
        if overlay is not None and not overlay.isHidden():
            overlay.setGeometry(self.rect())
            overlay.update()

    def _axis(self, rect):
        """(near edge, far edge, extent) along the layout's own axis."""
        if self.horizontal:
            return rect.left(), rect.right(), rect.width()
        return rect.top(), rect.bottom(), rect.height()

    def dragEnterEvent(self, e):
        payload = _decode_internal_drag(e.mimeData())
        if payload is not None and payload[0] in ("silo", "arcsilo"):
            self._sync_drop_overlay(True)
            e.acceptProposedAction()

    def _visible_buttons(self):
        # isVisibleTo(self), not isVisible(): the latter is False for every
        # child while the window itself is hidden, which made the drop
        # classifier see an empty list and answer "append at the end" for
        # every position.
        out = []
        for i in range(self.layout.count()):
            w = self.layout.itemAt(i).widget()
            if (w and w.isVisibleTo(self) and hasattr(w, "global_idx")
                    and type(w).__name__ == "DraggableSiloButton"):
                out.append(w)
        # Geometry is the user's truth. During axis/layout transitions Qt may
        # temporarily retain a widget insertion order different from the
        # painted order; classify gaps in visual order so the preview line and
        # final destination never jump to another row.
        out.sort(key=lambda w: (w.geometry().left() if self.horizontal
                                else w.geometry().top()))
        return out

    def _drop_target_at(self, pos):
        """Classify a drop position.

        Plain dragging always means placement: the leading half inserts before
        a row and the trailing half inserts after it. No invisible centre band
        changes the verb to nesting, so the insertion line is the exact result.
        """
        btns = self._visible_buttons()
        # One rule, both axes: in tab mode "above/below" is "left/right" and
        # the bands are measured across the button's width instead of its
        # height. Duplicating the maths per orientation is how the two
        # surfaces in T-702 drifted apart in the first place.
        coord = pos.x() if self.horizontal else pos.y()
        for i, btn in enumerate(btns):
            near, far, extent = self._axis(btn.geometry())
            if coord <= far:
                midpoint = near + ((extent - 1) // 2)
                return "move", i if coord < midpoint else i + 1
        return "move", len(btns)

    def _button_at(self, pos):
        """Visible silo physically under ``pos`` (for explicit modifiers)."""
        coord = pos.x() if self.horizontal else pos.y()
        for btn in self._visible_buttons():
            near, far, _extent = self._axis(btn.geometry())
            if near <= coord <= far:
                return btn
        return None

    def _drop_operation_at(self, pos, modifiers):
        """Resolve explicit verbs; unmodified input is always positional."""
        direct = self._button_at(pos)
        if direct is not None and modifiers & Qt.KeyboardModifier.ShiftModifier:
            return "swap", direct
        if (direct is not None and not self.is_archive
                and modifiers & Qt.KeyboardModifier.ControlModifier):
            return "nest", direct
        return self._drop_target_at(pos)

    def dragMoveEvent(self, e):
        payload = _decode_internal_drag(e.mimeData())
        mode, target = self._drop_operation_at(
            e.position().toPoint(), QApplication.keyboardModifiers())
        if (mode == "nest" and payload is not None
                and (payload[0] == "arcsilo") != self.is_archive):
            mode, target = self._drop_target_at(e.position().toPoint())
        if mode in ("swap", "nest"):
            new_state = (mode, target.geometry())
        else:
            new_state = ("move", target)
        if getattr(self, '_drop_state', None) != new_state:
            self._drop_state = new_state
            self.update()
        self._sync_drop_overlay(True)
        e.acceptProposedAction()

    def dragLeaveEvent(self, e):
        self._drop_state = None
        self._sync_drop_overlay(False)
        self.update()

    def _paint_drop_highlight(self, painter):
        state = getattr(self, '_drop_state', None)
        if not state:
            return
        from PyQt6.QtCore import QRect, Qt
        from PyQt6.QtGui import QColor, QPen
        accent = "#bfa65e"
        try:
            if hasattr(self.main_win, 'data') and "theme" in self.main_win.data:
                theme_name = self.main_win.data.get("theme", "Default")
                theme = THEMES.get(theme_name, THEMES.get("Default", {}))
                accent = extract_color(theme.get('lbl_title', '')) or accent
        except Exception:
            pass
        try:
            scale = float(self.main_win._effective_scale())
        except Exception:
            scale = 1.0
        if scale != scale or scale <= 0:
            scale = 1.0
        color = QColor(accent)
        if not color.isValid():
            color = QColor("#bfa65e")
        mode, target = state
        line_w = max(2, ui_px(2, scale))
        if mode in ("swap", "nest"):
            # Ctrl drop (nest) / Shift drop (swap): light fill + outline
            # around the row that will receive the dragged silo.
            pad = max(1, ui_px(1, scale))
            try:
                rect = target.adjusted(pad, pad, -pad, -pad)
            except Exception:
                return
            fill = QColor(color)
            fill.setAlpha(62 if mode == "nest" else 44)
            pen = QPen(color, line_w, Qt.PenStyle.DashLine
                       if mode == "swap" else Qt.PenStyle.SolidLine)
            painter.setPen(pen)
            painter.setBrush(fill)
            painter.drawRect(rect)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            return
        # Plain drop: insertion target. A soft band across the whole sidebar
        # plus a sharp center line makes the landing gap unmistakable.
        at = self._insert_line_coordinate(target)
        band = max(8, ui_px(12, scale))
        fill = QColor(color)
        fill.setAlpha(54)
        pen = QPen(color, line_w, Qt.PenStyle.SolidLine)
        if self.horizontal:
            x = max(0, min(self.width() - 1, at))
            painter.fillRect(QRect(max(0, x - band // 2), 0,
                                   band, self.height()), fill)
            painter.setPen(pen)
            painter.drawLine(x, 0, x, self.height())
        else:
            y = max(0, min(self.height() - 1, at))
            painter.fillRect(QRect(0, max(0, y - band // 2),
                                   self.width(), band), fill)
            painter.setPen(pen)
            painter.drawLine(0, y, self.width(), y)

    def paintEvent(self, e):
        super().paintEvent(e)
        if getattr(self, '_drop_state', None):
            from PyQt6.QtGui import QPainter
            painter = QPainter(self)
            try:
                self._paint_drop_highlight(painter)
            finally:
                painter.end()

    def _insert_line_coordinate(self, target):
        """Where the insertion line belongs for one target row.

        Past the last row the line belongs after that row's whole visual cell,
        INCLUDING a user gap parked under it. Drawing above the gap while the
        drop lands below it made the divider look like it moved on its own
        (T-1506).
        """
        btns = self._visible_buttons()
        if not btns:
            return 0
        if target <= 0:
            return self._axis(btns[0].geometry())[0] - 1
        if target < len(btns):
            return self._axis(btns[target].geometry())[0] - 1
        last = btns[-1]
        at = self._axis(last.geometry())[1] + 1
        for gap in self.findChildren(SiloGapBar):
            try:
                if not gap.isVisibleTo(self):
                    continue
                if gap.slot_idx == last.global_idx:
                    at = max(at, self._axis(gap.geometry())[1] + 1)
            except RuntimeError:
                continue
        return at

    def dropEvent(self, e):
        self._drop_state = None
        self._sync_drop_overlay(False)
        self.update()
        payload = _decode_internal_drag(e.mimeData())
        if payload is None or payload[0] not in ("silo", "arcsilo"):
            return
        source_is_archive = (payload[0] == "arcsilo")
        source_idx = payload[2]
        pos = e.position().toPoint()

        modifiers = QApplication.keyboardModifiers()
        mode, target = self._drop_operation_at(pos, modifiers)
        if mode == "nest" and source_is_archive != self.is_archive:
            mode, target = self._drop_target_at(pos)
        btns = self._visible_buttons()

        if mode in ("swap", "nest"):
            target_global_idx = target.global_idx
            if source_is_archive == self.is_archive:
                # Nesting and swapping are explicit gestures. Plain drop is
                # handled below as a midpoint-based insertion.
                if (mode == "nest" and not self.is_archive
                        and source_idx != target_global_idx
                        and hasattr(self.main_win, "make_silo_child")):
                    self.main_win.make_silo_child(source_idx, target_global_idx)
                    e.acceptProposedAction()
                    return
                if (mode == "swap" and not self.is_archive
                        and hasattr(self.main_win, "handle_pinned_drop")):
                    if self.main_win.handle_pinned_drop(source_idx, swap_idx=target_global_idx):
                        e.acceptProposedAction()
                        return
                if source_idx != target_global_idx:
                    self.main_win.swap_temp_slots(source_idx, target_global_idx, is_archive=self.is_archive)
            else:
                self.main_win.swap_cross_temp_slots(source_idx, target_global_idx, source_is_archive, self.is_archive)
        else:
            # Insertion gap → slot index: before the button below the gap,
            # or immediately after the last VISIBLE row when dropped past it.
            if source_is_archive != self.is_archive:
                # Cross-container: land on the boundary slot
                if target < len(btns):
                    target_global_idx = btns[target].global_idx
                elif btns:
                    # The preview line sits under the last visible row. Swapping
                    # with the global last slot instead teleported the result to
                    # a page the user was not looking at (T-1506).
                    target_global_idx = btns[-1].global_idx
                else:
                    presets = self.main_win.data["archive_temp_presets" if self.is_archive else "temp_presets"]
                    target_global_idx = max(0, len(presets) - 1)
                self.main_win.swap_cross_temp_slots(source_idx, target_global_idx, source_is_archive, self.is_archive)
            else:
                # A gap drop used to promote the dragged silo unconditionally,
                # so simply reordering two children threw them out of their
                # parent. Only leaving the parent's own run of children counts
                # as dragging it out; inside that run it is a sibling reorder.
                parent = (None if self.is_archive
                          else self.main_win.silo_parent_of(source_idx))
                if parent is not None:
                    # The parent's run on screen: the parent button itself,
                    # then its children. Gaps strictly inside that run (and the
                    # one right after the last child) reorder the siblings;
                    # anywhere else really is dragging the child out.
                    rows = [b.global_idx for b in btns]
                    parent_row = rows.index(parent) if parent in rows else -1
                    last_child_row = parent_row
                    for row in range(parent_row + 1, len(rows)):
                        if self.main_win.silo_parent_of(rows[row]) != parent:
                            break
                        last_child_row = row
                    if parent_row >= 0 and parent_row < target <= last_child_row + 1:
                        before = (rows[target]
                                  if target <= last_child_row
                                  else None)      # dropped past the last sibling
                        self.main_win.reorder_sibling(source_idx, before)
                        e.acceptProposedAction()
                        return
                    self.main_win.unnest_silo(source_idx)
                if target < len(btns):
                    boundary_idx = btns[target].global_idx
                    if not self.is_archive and hasattr(self.main_win, "handle_pinned_drop"):
                        if self.main_win.handle_pinned_drop(source_idx, boundary_idx=boundary_idx):
                            e.acceptProposedAction()
                            return
                    to_idx = boundary_idx - 1 if source_idx < boundary_idx else boundary_idx
                else:
                    if not self.is_archive and hasattr(self.main_win, "handle_pinned_drop"):
                        if self.main_win.handle_pinned_drop(source_idx, boundary_idx=None):
                            # It unpinned it, we still want it to move to the end!
                            pass
                    if btns:
                        # "Past the last row" means past the last row the user
                        # can SEE, not the end of the whole list. The old
                        # len(presets)-1 answer moved the Silo off-page while
                        # the insertion line stayed on this page (T-1506).
                        last_idx = btns[-1].global_idx
                        to_idx = (last_idx if source_idx <= last_idx
                                  else last_idx + 1)
                    else:
                        presets = self.main_win.data["archive_temp_presets" if self.is_archive else "temp_presets"]
                        to_idx = max(0, len(presets) - 1)
                self.main_win.move_temp_to_index(source_idx, to_idx, is_archive=self.is_archive)

        e.acceptProposedAction()
