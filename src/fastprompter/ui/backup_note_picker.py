"""Pick one note out of a backup generation for additive recovery.

The picker shows what is available (project, slot, size, first line) and hands
back the chosen text. Nothing is written here: the caller inserts the note as a
new Silo, so recovering one note never rolls back any other note or setting.
"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
)

from fastprompter.core.translations import tr

_ROLE_TEXT = Qt.ItemDataRole.UserRole


class BackupNotePicker(QDialog):
    def __init__(self, parent, active_rows, archive_rows, lang="EN"):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.lang = lang
        self.chosen: dict | None = None
        self.setWindowTitle(tr("Recover a note", lang))
        self.setMinimumSize(640, 460)

        layout = QVBoxLayout(self)
        info = QLabel(tr(
            "Pick a note to bring back. It is added as a new Silo; no other "
            "note and no setting is changed.", lang))
        info.setWordWrap(True)
        layout.addWidget(info)

        self.filter_box = QLineEdit()
        self.filter_box.setPlaceholderText(tr("Filter by project or text…",
                                              lang))
        self.filter_box.textChanged.connect(self._apply_filter)
        layout.addWidget(self.filter_box)

        self.list = QListWidget()
        layout.addWidget(self.list, 1)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._entries = []
        for rows, is_archive in ((active_rows, False), (archive_rows, True)):
            for category, slot, text in rows:
                body = text or ""
                first = body.splitlines()[0][:70] if body.strip() else ""
                self._entries.append({
                    "category": category,
                    "slot": slot,
                    "archive": is_archive,
                    "text": body,
                    "label": f"{category} · slot {slot + 1} · {len(body)} chars · "
                             f"{first}",
                    "haystack": f"{category} {first}".lower(),
                })
        for entry in self._entries:
            item = QListWidgetItem(entry["label"])
            item.setData(_ROLE_TEXT, entry["text"])
            self.list.addItem(item)

        if self.list.count():
            self.list.setCurrentRow(0)

    def _apply_filter(self, text: str) -> None:
        needle = (text or "").strip().lower()
        for row in range(self.list.count()):
            item = self.list.item(row)
            haystack = self._entries[row]["haystack"] if row < len(self._entries) \
                else item.text().lower()
            item.setHidden(bool(needle) and needle not in haystack)

    def _accept(self) -> None:
        row = self.list.currentRow()
        if row < 0 or row >= len(self._entries):
            self.reject()
            return
        entry = self._entries[row]
        self.chosen = {"category": entry["category"], "text": entry["text"],
                       "archive": entry["archive"]}
        self.accept()
