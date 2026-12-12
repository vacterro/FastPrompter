"""Durable Silo-conflict review: two versions, explicit choice (T-1499/T-1503).

The dialog displays immutable :class:`ConflictReviewSnapshot` values and
returns the SAME snapshot the user saw. It never reads the mutable registry
after it closes.
"""

from __future__ import annotations

import difflib

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
)

from fastprompter.core.conflict_snapshot import (
    ConflictReviewSnapshot,
    snapshot_from_record,
)
from fastprompter.core.translations import tr
from fastprompter.utils.fonts import no_aa, resolve_family

_DIFF_CHAR_LIMIT = 20000


class ConflictReviewDialog(QDialog):
    """Shows accepted and recovered versions; never edits either by itself."""

    def __init__(self, main_win, records, parent=None):
        super().__init__(parent or main_win)
        self.main_win = main_win
        self.snapshots = self._normalize(main_win, records)
        self.lang = getattr(main_win, "_current_lang", "EN")
        self.choice = None
        self.chosen_text = None
        self.snapshot = None
        self.key = None
        font = no_aa(QFont(resolve_family("Verdana"), 10))
        self.setFont(font)
        self.setStyleSheet(getattr(main_win, "styleSheet", lambda: "")() or "")
        self.setWindowTitle(tr("Sync conflict", self.lang))
        self.setMinimumSize(620, 540)
        layout = QVBoxLayout(self)
        self.selector = QComboBox()
        self.selector.setFont(font)
        for snapshot in self.snapshots:
            self.selector.addItem(self._label_for(snapshot), snapshot.key)
        self.selector.currentIndexChanged.connect(self._on_index)
        layout.addWidget(self.selector)
        self.info = QLabel()
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        layout.addWidget(QLabel(tr("Keep app version", self.lang)))
        self.remote_view = self._view(font)
        layout.addWidget(self.remote_view)
        layout.addWidget(QLabel(tr("Unsaved changes", self.lang)))
        self.local_view = self._view(font)
        layout.addWidget(self.local_view)
        layout.addWidget(QLabel(tr("Status", self.lang)))
        self.diff_view = self._view(font)
        layout.addWidget(self.diff_view)
        self.artifact_label = QLabel()
        self.artifact_label.setWordWrap(True)
        self.artifact_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self.artifact_label)
        buttons = QHBoxLayout()
        keep_app = QPushButton(tr("Keep app version", self.lang))
        use_local = QPushButton(tr("Keep file version", self.lang))
        copy_both = QPushButton(tr("Copy", self.lang))
        close = QPushButton(tr("Close", self.lang))
        keep_app.clicked.connect(self._keep_remote)
        use_local.clicked.connect(self._use_local)
        copy_both.clicked.connect(self._copy_both)
        close.clicked.connect(self.reject)
        for button in (keep_app, use_local, copy_both, close):
            button.setFont(font)
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self._on_index(0)

    @staticmethod
    def _normalize(main_win, records):
        snapshots = []
        for item in records:
            if isinstance(item, ConflictReviewSnapshot):
                snapshots.append(item)
                continue
            if isinstance(item, (tuple, list)) and len(item) == 2:
                key, record = item
                if isinstance(record, dict):
                    coords = record.get("coords")
                    title = str(coords[0]) if (
                        isinstance(coords, (list, tuple)) and coords) else ""
                    snapshot = snapshot_from_record(
                        key, record,
                        profile_id=int(getattr(
                            getattr(main_win, "state", None), "profile_id", 1)
                            or 1),
                        title=title)
                    if snapshot is not None:
                        snapshots.append(snapshot)
        return snapshots

    def _label_for(self, snapshot):
        title = snapshot.title or snapshot.key
        scope = f"{snapshot.category} #{snapshot.slot}"
        if snapshot.is_archive:
            scope += f" ({tr('Archive', self.lang)})"
        return f"{title} — {scope}"

    def _view(self, font):
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setFont(font)
        return view

    def _record(self):
        index = self.selector.currentIndex()
        if not (0 <= index < len(self.snapshots)):
            return None
        return self.snapshots[index]

    def _on_index(self, _index):
        snapshot = self._record()
        if snapshot is None:
            return
        self.remote_view.setPlainText(snapshot.remote_text)
        self.local_view.setPlainText(snapshot.local_text)
        scope = f"{snapshot.category} #{snapshot.slot}"
        if snapshot.is_archive:
            scope += f" ({tr('Archive', self.lang)})"
        self.info.setText(
            f"{tr('Silo', self.lang)}: {snapshot.title or snapshot.key}\n"
            f"{scope}\n"
            f"{tr('Status', self.lang)}: {tr('Sync conflict', self.lang)} "
            f"({tr('Unsaved changes', self.lang)})")
        self.artifact_label.setText(snapshot.artifact or "")
        if len(snapshot.remote_text) + len(snapshot.local_text) <= (
                _DIFF_CHAR_LIMIT):
            diff = difflib.unified_diff(
                snapshot.remote_text.splitlines(),
                snapshot.local_text.splitlines(),
                fromfile="remote", tofile="local", lineterm="")
            self.diff_view.setPlainText("\n".join(diff))
        else:
            self.diff_view.setPlainText(
                tr("Sync conflict", self.lang) + ": "
                + tr("Status", self.lang))

    def _keep_remote(self):
        snapshot = self._record()
        if snapshot is None:
            return
        self.snapshot = snapshot
        self.key = snapshot.key
        self.choice = "remote"
        self.chosen_text = snapshot.remote_text
        self.accept()

    def _use_local(self):
        snapshot = self._record()
        if snapshot is None:
            return
        question = (
            tr("Keep file version", self.lang) + "?\n"
            + tr("Sync conflict", self.lang) + "\n"
            + f"{snapshot.title or snapshot.key} — "
            + f"{snapshot.category} #{snapshot.slot}")
        answer = QMessageBox.question(
            self, tr("Sync conflict", self.lang), question,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.snapshot = snapshot
        self.key = snapshot.key
        self.choice = "local"
        self.chosen_text = snapshot.local_text
        self.accept()

    def _copy_both(self):
        snapshot = self._record()
        if snapshot is None:
            return
        text = (
            f"=== {tr('Keep app version', self.lang)} ===\n"
            + snapshot.remote_text
            + f"\n=== {tr('Unsaved changes', self.lang)} ===\n"
            + snapshot.local_text)
        QApplication.clipboard().setText(text)
