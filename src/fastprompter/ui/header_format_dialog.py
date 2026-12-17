"""Ctrl+E header settings.

Was a one-line template box: the title's wording was configurable and
nothing else. The rule under it, the gap below that, the bullet left ready
and the alignment were all hardcoded in main.py, so the only way to change
the shape of a header was to edit the source.

Laid out like the Ctrl+W page now - switches on the left, a live
before/after underneath, explanations in tooltips - and every part of the
block is a setting. The preview is built by core/header.py, the same
function the editor inserts with.

The template is a plain string with placeholders:
    {text}  — the line's own text
    {time}  — the date/time stamp (honouring the date settings)
    {state} — the time-of-day word (Morning / Day / Evening / Night)
Everything else is kept verbatim.
"""

import datetime
import html

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from fastprompter.core import header as header_core
from fastprompter.core.ctrlw import render_preview
from fastprompter.core.profile_flags import profile_flag
from fastprompter.core.translations import tr
from fastprompter.ui.ui_scale import scale_qss
from fastprompter.ui.flow_layout import FlowLayout

DEFAULT_TEMPLATE = header_core.DEFAULTS["ctrl_e_format"]

# A Ctrl+E line always starts with "# ", which the editor already renders
# bold + gold + larger. Wrapping the title in **__ __** on top of that only
# prints literal ** __ markers over an already-bold header — pure clutter.
# So every preset is markerless: the header IS the bold.
_PRESETS = [
    ("Title + time", "{text} ({time})"),
    ("Day + time", "{text} — {state} {time}"),
    ("Dotted", "{text}  ·  {time}"),
    ("Dash + time", "{text} — {time}"),
    ("Title only", "{text}"),
]

# Old marker-heavy templates -> their clean equivalents; used to migrate a
# format the user saved before this cleanup so their asterisks disappear too.
LEGACY_TEMPLATE_MIGRATION = {
    "**__{text}__** ({time})": "{text} ({time})",
    "**{text}** — {state} {time}": "{text} — {state} {time}",
    "__{text}__ ({time})": "{text} ({time})",
    "**{text}** ({time})": "{text} ({time})",
}

_PREVIEW_CSS = (
    "QLabel{background:#1b1b1b;border:1px solid #3a3a3a;padding:4px 6px;"
    "color:#c8c8c8;font-family:Consolas,'Courier New',monospace;font-size:11px;}"
)
_DIM = "color:#888;font-size:11px;"

_ALIGN_ITEMS = [
    ("Left", "left"),
    ("Centered", "center"),
    ("Right", "right"),
    ("Justified", "justify"),
]


class HeaderFormatDialog(QDialog):
    def __init__(self, main_win):
        super().__init__(main_win)
        self.main_win = main_win
        self._lang = getattr(main_win, "_current_lang", "EN")
        self.setWindowTitle(tr("Ctrl+E — Header", self._lang))
        self.setModal(True)
        self.setMinimumWidth(560)
        try:
            self.setStyleSheet(main_win.styleSheet())
        except Exception:
            pass

        cfg = header_core.read_settings(main_win.data)

        root = QVBoxLayout(self)
        root.setSpacing(8)

        # ── the title line ──
        head = QLabel("<b>" + tr("Title line", self._lang) + "</b>")
        head.setToolTip(tr(
            "How Ctrl+E rewrites the line it is pressed on.\n"
            "{text} is the line's own words, {time} the stamp, {state} the\n"
            "time-of-day word. Everything else is kept exactly as typed.",
            self._lang))
        root.addWidget(head)

        template = cfg["format"]
        if template in LEGACY_TEMPLATE_MIGRATION:
            template = LEGACY_TEMPLATE_MIGRATION[template]
            self.main_win.data["ctrl_e_format"] = template
            self.main_win.mark_dirty()

        self.edit = QLineEdit(template)
        self.edit.setToolTip(head.toolTip())
        self.edit.textChanged.connect(self._refresh)
        root.addWidget(self.edit)

        ins = QHBoxLayout()
        ins.setSpacing(4)
        for label, token in (("{text}", "{text}"), ("{time}", "{time}"),
                             ("{state}", "{state}")):
            b = QPushButton(label)
            b.setToolTip(tr("Insert this placeholder at the cursor", self._lang))
            b.clicked.connect(lambda _c, t=token: self._insert(t))
            ins.addWidget(b)
        for label, wrap in (("B", "**"), ("I", "*"), ("U", "__"), ("S", "~~")):
            b = QPushButton(label)
            b.setFixedWidth(28)
            b.setToolTip(tr(
                "Wrap the selection in this markdown marker. The header is "
                "already bold on its own, so these are usually clutter.",
                self._lang))
            b.clicked.connect(lambda _c, m=wrap: self._wrap(m))
            ins.addWidget(b)
        ins.addStretch(1)
        root.addLayout(ins)

        # a flow, not a row: five translated preset names do not fit on one
        # line at the dialog's minimum width, and the last one was clipped
        prow = FlowLayout(margin=0, h_spacing=4, v_spacing=4)
        lbl_pre = QLabel(tr("Presets:", self._lang))
        lbl_pre.setToolTip(tr("Ready-made title lines. Click one, then edit it.", self._lang))
        prow.addWidget(lbl_pre)
        for name, tmpl in _PRESETS:
            b = QPushButton(tr(name, self._lang))
            b.setToolTip(tmpl)
            b.clicked.connect(lambda _c, t=tmpl: self.edit.setText(t))
            prow.addWidget(b)
        root.addLayout(prow)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        root.addWidget(sep)

        # ── the block under the title ──
        head2 = QLabel("<b>" + tr("What goes under it", self._lang) + "</b>")
        head2.setToolTip(tr(
            "Ctrl+E does not only rewrite the line - it lays out a whole "
            "block:\nthe title, an optional --- rule, a gap, and a bullet "
            "left ready to type on.", self._lang))
        root.addWidget(head2)

        row = QHBoxLayout()
        row.setSpacing(6)

        self.cb_rule = QCheckBox(tr("rule ———", self._lang))
        self.cb_rule.setToolTip(tr(
            "Draw a --- line straight under the title. Off leaves the title "
            "on its own.", self._lang))
        self.cb_rule.setChecked(cfg["rule"])
        self.cb_rule.toggled.connect(self._refresh)
        row.addWidget(self.cb_rule)

        lbl_gap = QLabel(tr("gap:", self._lang))
        lbl_gap.setToolTip(tr(
            "Empty lines between the rule and the bullet - the room you get "
            "to write in. 0 puts the bullet straight underneath.", self._lang))
        row.addWidget(lbl_gap)
        self.sb_gap = QSpinBox()
        self.sb_gap.setRange(0, 6)
        self.sb_gap.setMaximumWidth(48)
        self.sb_gap.setToolTip(lbl_gap.toolTip())
        self.sb_gap.setValue(cfg["gap_after"])
        self.sb_gap.valueChanged.connect(self._refresh)
        row.addWidget(self.sb_gap)

        row.addSpacing(8)
        self.cb_bullet = QCheckBox(tr("bullet", self._lang))
        self.cb_bullet.setToolTip(tr(
            "Leave a fresh point below and put the caret on it. Off leaves "
            "the caret on the title.", self._lang))
        self.cb_bullet.setChecked(cfg["bullet"])
        self.cb_bullet.toggled.connect(self._on_bullet_toggled)
        row.addWidget(self.cb_bullet)

        self.cb_bullet_char = QComboBox()
        self.cb_bullet_char.setEditable(True)
        self.cb_bullet_char.setMinimumWidth(70)
        self.cb_bullet_char.setToolTip(tr(
            "The character that point starts with. Type your own if none of "
            "these fit.", self._lang))
        for ch in ("•", "-", "*", "+", "▸", "◦", "→"):
            self.cb_bullet_char.addItem(ch, ch)
        self.cb_bullet_char.setCurrentText(cfg["bullet_char"])
        self.cb_bullet_char.setEnabled(cfg["bullet"])
        self.cb_bullet_char.currentTextChanged.connect(self._refresh)
        row.addWidget(self.cb_bullet_char)
        row.addStretch(1)
        root.addLayout(row)

        # ── below the caret ──
        rowb = QHBoxLayout()
        rowb.setSpacing(6)
        lbl_below = QLabel(tr("Below the caret:", self._lang))
        lbl_below.setToolTip(tr(
            "Ctrl+E can leave room under the line you land on, and close the "
            "section off with a second --- so the next note starts clean.\n"
            "All zero and off means the block ends at the bullet, as before.",
            self._lang))
        rowb.addWidget(lbl_below)

        lbl_gb = QLabel(tr("gap:", self._lang))
        lbl_gb.setToolTip(tr(
            "Empty lines left under the bullet - room to keep writing "
            "without pushing the text below you around.", self._lang))
        rowb.addWidget(lbl_gb)
        self.sb_gap_below = QSpinBox()
        self.sb_gap_below.setRange(0, 6)
        self.sb_gap_below.setMaximumWidth(48)
        self.sb_gap_below.setToolTip(lbl_gb.toolTip())
        self.sb_gap_below.setValue(cfg["gap_below"])
        self.sb_gap_below.valueChanged.connect(self._refresh)
        rowb.addWidget(self.sb_gap_below)

        rowb.addSpacing(8)
        self.cb_rule_below = QCheckBox(tr("closing rule ———", self._lang))
        self.cb_rule_below.setToolTip(tr(
            "A second --- at the bottom, shutting this section off from "
            "whatever comes after it.", self._lang))
        self.cb_rule_below.setChecked(cfg["rule_below"])
        self.cb_rule_below.toggled.connect(self._on_rule_below_toggled)
        rowb.addWidget(self.cb_rule_below)

        lbl_gbot = QLabel(tr("then:", self._lang))
        lbl_gbot.setToolTip(tr(
            "Empty lines under the closing rule, before whatever follows.",
            self._lang))
        rowb.addWidget(lbl_gbot)
        self.sb_gap_bottom = QSpinBox()
        self.sb_gap_bottom.setRange(0, 6)
        self.sb_gap_bottom.setMaximumWidth(48)
        self.sb_gap_bottom.setToolTip(lbl_gbot.toolTip())
        self.sb_gap_bottom.setValue(cfg["gap_bottom"])
        self.sb_gap_bottom.setEnabled(cfg["rule_below"])
        self.sb_gap_bottom.valueChanged.connect(self._refresh)
        rowb.addWidget(self.sb_gap_bottom)
        rowb.addStretch(1)
        root.addLayout(rowb)

        # Alignment per line of the block: the user asked to say which lines
        # are centred and which stay left, rather than one setting for all.
        row2 = FlowLayout(margin=0, h_spacing=6, v_spacing=4)
        lbl_align = QLabel(tr("Align:", self._lang))
        lbl_align.setToolTip(tr(
            "Each line of the block is placed on its own. Centred titles "
            "are remembered across a reload; the other directions are "
            "applied as the header is written.\n"
            "Empty gap lines are never aligned - an alignment there would "
            "leak into whatever you type next.", self._lang))
        row2.addWidget(lbl_align)

        self.cb_align = QComboBox()
        self.cb_align.setToolTip(tr("Where the title line sits.", self._lang))
        for name, val in _ALIGN_ITEMS:
            self.cb_align.addItem(tr(name, self._lang), val)
        idx = self.cb_align.findData(cfg["align"])
        if idx >= 0:
            self.cb_align.setCurrentIndex(idx)
        self.cb_align.currentIndexChanged.connect(self._refresh)
        row2.addWidget(QLabel(tr("title", self._lang)))
        row2.addWidget(self.cb_align)

        self.cb_align_rule = QComboBox()
        self.cb_align_rule.setToolTip(tr(
            "Where the --- line sits. \"same as title\" is the default, so "
            "a centred title carries its rule with it.", self._lang))
        self.cb_align_rule.addItem(tr("same as title", self._lang), "")
        for name, val in _ALIGN_ITEMS:
            self.cb_align_rule.addItem(tr(name, self._lang), val)
        idx = self.cb_align_rule.findData(cfg["align_rule"])
        if idx >= 0:
            self.cb_align_rule.setCurrentIndex(idx)
        self.cb_align_rule.currentIndexChanged.connect(self._refresh)
        row2.addWidget(QLabel(tr("rule", self._lang)))
        row2.addWidget(self.cb_align_rule)

        self.cb_align_bullet = QComboBox()
        self.cb_align_bullet.setToolTip(tr(
            "Where the bullet - and everything you then type on that line - "
            "sits. Left is almost always what you want here.", self._lang))
        self.cb_align_bullet.addItem(tr("same as title", self._lang), "")
        for name, val in _ALIGN_ITEMS:
            self.cb_align_bullet.addItem(tr(name, self._lang), val)
        idx = self.cb_align_bullet.findData(cfg["align_bullet"])
        if idx >= 0:
            self.cb_align_bullet.setCurrentIndex(idx)
        self.cb_align_bullet.currentIndexChanged.connect(self._refresh)
        row2.addWidget(QLabel(tr("bullet", self._lang)))
        row2.addWidget(self.cb_align_bullet)
        root.addLayout(row2)

        row3 = QHBoxLayout()
        row3.setSpacing(6)
        self.cb_stamp_every = QCheckBox(tr("stamp every header", self._lang))
        self.cb_stamp_every.setToolTip(tr(
            "Off (default): only the first header in a silo carries the "
            "timestamp - it dates the note, and the ones below are section "
            "markers.\nOn: every header gets the full title line.",
            self._lang))
        self.cb_stamp_every.setChecked(cfg["stamp_every"])
        self.cb_stamp_every.toggled.connect(self._refresh)
        row3.addWidget(self.cb_stamp_every)
        self.cb_follow_edit = QCheckBox(tr("follow last edit", self._lang))
        self.cb_follow_edit.setToolTip(tr(
            "Off (default): the stamp stays where Ctrl+E put it.\n"
            "On: the date and time move to the silo's last edit, so the "
            "header keeps dating the note it belongs to.",
            self._lang))
        self.cb_follow_edit.setChecked(cfg["follow_edit"])
        self.cb_follow_edit.toggled.connect(self._refresh)
        row3.addWidget(self.cb_follow_edit)
        row3.addStretch(1)
        root.addLayout(row3)

        # ── before / after ──
        hint = QLabel(tr(
            "· marks an empty line, │ the caret. Press Ctrl+E on the left, "
            "get the right.", self._lang))
        hint.setStyleSheet(scale_qss(_DIM))
        hint.setWordWrap(True)
        root.addWidget(hint)

        grid = QGridLayout()
        grid.setSpacing(4)
        cap_b = QLabel(tr("before", self._lang))
        cap_b.setStyleSheet(scale_qss(_DIM))
        cap_a = QLabel(tr("after Ctrl+E", self._lang))
        cap_a.setStyleSheet(scale_qss(_DIM))
        grid.addWidget(cap_b, 0, 0)
        grid.addWidget(cap_a, 0, 2)
        self.pv_before = QLabel()
        self.pv_before.setStyleSheet(scale_qss(_PREVIEW_CSS))
        self.pv_before.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.pv_before.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        arrow = QLabel("→")
        arrow.setStyleSheet(scale_qss(_DIM))
        self.pv_after = QLabel()
        self.pv_after.setStyleSheet(scale_qss(_PREVIEW_CSS))
        self.pv_after.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.pv_after.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        # the old single-pane name; kept so callers/tests that ask for "the
        # preview" get the meaningful half rather than an AttributeError
        self.preview = self.pv_after
        grid.addWidget(self.pv_before, 1, 0)
        grid.addWidget(arrow, 1, 1)
        grid.addWidget(self.pv_after, 1, 2)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(2, 1)
        root.addLayout(grid)

        # ── buttons ──
        brow = QHBoxLayout()
        reset = QPushButton(tr("Reset to Default", self._lang))
        reset.setToolTip(tr("Put every setting on this page back to the shipped default.", self._lang))
        reset.clicked.connect(self._reset)
        brow.addWidget(reset)
        brow.addStretch(1)
        cancel = QPushButton(tr("Cancel", self._lang))
        cancel.clicked.connect(self.reject)
        ok = QPushButton(tr("OK", self._lang))
        ok.setDefault(True)
        ok.clicked.connect(self._accept)
        brow.addWidget(cancel)
        brow.addWidget(ok)
        root.addLayout(brow)

        self._refresh()

    # ── template field helpers ──
    def _insert(self, token):
        self.edit.insert(token)
        self.edit.setFocus()

    def _wrap(self, marker):
        if self.edit.hasSelectedText():
            sel = self.edit.selectedText()
            start = self.edit.selectionStart()
            full = self.edit.text()
            self.edit.setText(full[:start] + marker + sel + marker + full[start + len(sel):])
        else:
            self.edit.insert(marker + marker)
        self.edit.setFocus()

    def _on_rule_below_toggled(self, checked):
        # the bottom gap only means anything when there is a rule to sit under
        self.sb_gap_bottom.setEnabled(checked)
        self._refresh()

    def _on_bullet_toggled(self, checked):
        self.cb_bullet_char.setEnabled(checked)
        self._refresh()

    # ── live preview ──
    def _cfg(self):
        """The settings as the widgets currently stand."""
        bullet_char = self.cb_bullet_char.currentText()
        return {
            "format": self.edit.text() or DEFAULT_TEMPLATE,
            "rule": self.cb_rule.isChecked(),
            "gap_after": self.sb_gap.value(),
            "gap_below": self.sb_gap_below.value(),
            "rule_below": self.cb_rule_below.isChecked(),
            "gap_bottom": self.sb_gap_bottom.value(),
            "bullet": self.cb_bullet.isChecked(),
            "bullet_char": bullet_char if bullet_char.strip() else "•",
            "align": self.cb_align.currentData() or "left",
            "align_rule": self.cb_align_rule.currentData() or "",
            "align_bullet": self.cb_align_bullet.currentData() or "",
            "stamp_every": self.cb_stamp_every.isChecked(),
            "follow_edit": self.cb_follow_edit.isChecked(),
        }

    def _stamp(self):
        """The same stamp the editor would write, from the date settings."""
        from fastprompter.core import header as header_core

        now = datetime.datetime.now()
        d = self.main_win.data
        try:
            t_fmt = self.main_win._clock_time_fmt()
        except Exception:
            t_fmt = "%H:%M"
        time_str = header_core.stamp_time_text(
            now, t_fmt,
            text_month=d.get("date_text_month", "False") == "True",
            daypart=("{state}" not in self.edit.text())
            and profile_flag(d, "date_daypart"))
        return time_str, header_core.day_part(now.hour)

    def sample_line(self, template):
        """Render the template with sample values — matches the editor."""
        time_str, state = self._stamp()
        return header_core.header_line(
            template, tr("Sample title", self._lang), time_str, state)

    def _refresh(self, *_):
        cfg = self._cfg()
        time_str, state = self._stamp()
        before, after = header_core.simulate(
            cfg, title=tr("Sample title", self._lang),
            time_str=time_str, state=state)
        self.pv_before.setText(render_preview(before))
        self.pv_after.setText(render_preview(after))
        self._paint_alignment(cfg, time_str, state)

    def _paint_alignment(self, cfg, time_str, state):
        """Redraw the after-pane with each line where it will actually sit.

        A monospace label cannot show a centred line, and "which lines are
        centred" is the thing being chosen — so the pane is rebuilt as one
        div per line carrying that line's own text-align. Markers stay
        literal: the text is escaped, never rendered as markdown.
        """
        roles = header_core.build_block_roles(
            cfg, header_core.header_line(
                cfg["format"], tr("Sample title", self._lang), time_str, state))
        if header_core.SAMPLE_TAIL:
            roles = roles + [(header_core.SAMPLE_TAIL, "gap")]
        caret = header_core.caret_line(cfg)
        rows = []
        for i, (line, role) in enumerate(roles):
            shown = line + (header_core.CURSOR if i == caret else "")
            if not shown.strip():
                shown = "·"
            rows.append(
                f'<div style="text-align:{header_core.align_of(cfg, role)};'
                f'white-space:pre">{html.escape(shown)}</div>')
        self.pv_after.setTextFormat(Qt.TextFormat.RichText)
        self.pv_after.setText("".join(rows))

    def _reset(self):
        d = header_core.DEFAULTS
        self.edit.setText(d["ctrl_e_format"])
        self.cb_rule.setChecked(d["ctrl_e_rule"] == "True")
        self.sb_gap.setValue(int(d["ctrl_e_gap_after"]))
        self.sb_gap_below.setValue(int(d["ctrl_e_gap_below"]))
        self.cb_rule_below.setChecked(d["ctrl_e_rule_below"] == "True")
        self.sb_gap_bottom.setValue(int(d["ctrl_e_gap_bottom"]))
        self.cb_bullet.setChecked(d["ctrl_e_bullet"] == "True")
        self.cb_bullet_char.setCurrentText(d["ctrl_e_bullet_char"])
        for combo, key in ((self.cb_align, "ctrl_e_align"),
                           (self.cb_align_rule, "ctrl_e_align_rule"),
                           (self.cb_align_bullet, "ctrl_e_align_bullet")):
            idx = combo.findData(d[key])
            if idx >= 0:
                combo.setCurrentIndex(idx)
        self.cb_stamp_every.setChecked(d["ctrl_e_stamp_every"] == "True")
        self.cb_follow_edit.setChecked(d["ctrl_e_follow_edit"] == "True")
        self._refresh()

    def _accept(self):
        cfg = self._cfg()
        d = self.main_win.data
        d["ctrl_e_format"] = cfg["format"]
        d["ctrl_e_rule"] = "True" if cfg["rule"] else "False"
        d["ctrl_e_gap_after"] = str(cfg["gap_after"])
        d["ctrl_e_gap_below"] = str(cfg["gap_below"])
        d["ctrl_e_rule_below"] = "True" if cfg["rule_below"] else "False"
        d["ctrl_e_gap_bottom"] = str(cfg["gap_bottom"])
        d["ctrl_e_bullet"] = "True" if cfg["bullet"] else "False"
        d["ctrl_e_bullet_char"] = cfg["bullet_char"]
        d["ctrl_e_align"] = cfg["align"]
        d["ctrl_e_align_rule"] = cfg["align_rule"]
        d["ctrl_e_align_bullet"] = cfg["align_bullet"]
        d["ctrl_e_stamp_every"] = "True" if cfg["stamp_every"] else "False"
        d["ctrl_e_follow_edit"] = "True" if cfg["follow_edit"] else "False"
        # the old boolean is what the settings checkbox still shows; keep it
        # agreeing with the alignment instead of letting the two contradict
        d["ctrl_e_center"] = "True" if cfg["align"] == "center" else "False"
        self.main_win.mark_dirty()
        if hasattr(self.main_win, "le_hdr_fmt"):
            self.main_win.le_hdr_fmt.setText(cfg["format"])
        cb_follow = getattr(self.main_win, "cb_header_follow", None)
        if cb_follow is not None:
            cb_follow.blockSignals(True)
            cb_follow.setChecked(cfg["follow_edit"])
            cb_follow.blockSignals(False)
        self.accept()
