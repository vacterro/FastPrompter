"""Backup & Recovery Center.

One settings surface for five things that must never be confused:

  A  authoritative SQLite storage        the live ``local_data_v15.db``
  B  versioned disaster-recovery backup  integrity-verified DB generations
  C  human-readable Markdown export      ``portable_backup`` trees
  D  one-way disk synchronisation        the operator's mirror root
  E  Silo bundle retention              packed ZIP history

Only B is a database generation and only B can restore one note, one profile or
everything. An operator who loses a note must not have to guess whether it is
in C, D or E.

Restore is deliberately never silent: a full-store restore first publishes a
protected pre-restore generation, refuses if it cannot, and then asks for a
restart rather than pretending to hot-reload a database underneath the running
window. Per-note recovery is additive — the recovered text arrives as a new
Silo, so no other note and no setting is rolled back.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import threading

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from fastprompter.core.translations import tr
from fastprompter.utils.paths import sqlite_read_uri


def _fmt_bytes(n: int | None) -> str:
    if not n:
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} TB"


class _BackupWorker(QThread):
    """One backup set, off the GUI thread.

    Hashing, SQLite backup and mirroring are all I/O; running them on the GUI
    thread is what made a 70 MB manual backup freeze the window.
    """

    done = pyqtSignal(object)

    def __init__(self, db_path: str, cfg, protected: bool, reason: str,
                 cancel: threading.Event, parent=None):
        super().__init__(parent)
        self._db_path = db_path
        self._cfg = cfg
        self._protected = protected
        self._reason = reason
        self._cancel = cancel
        self.result: dict = {}

    def run(self) -> None:                              # noqa: D102
        from fastprompter.utils import db_backup

        try:
            self.result = db_backup.publish_set(
                self._db_path, self._cfg, protected=self._protected,
                reason=self._reason, cancel=self._cancel.is_set)
        except Exception as e:                          # noqa: BLE001
            self.result = {"state": "FAILED", "error": str(e),
                           "failures": [], "generations": [], "mirror": {}}
        self.done.emit(self.result)


class _VerifyWorker(QThread):
    """Deep package verification off the GUI thread, cancellable."""

    done = pyqtSignal(object)

    def __init__(self, root: str, secondary_root: str, parent=None,
                 cancel: threading.Event | None = None):
        super().__init__(parent)
        self._root = root
        self._secondary = secondary_root
        self._cancel = cancel or threading.Event()
        self.result: dict = {}

    def run(self) -> None:                              # noqa: D102
        from fastprompter.utils import db_backup

        try:
            primary = db_backup.package_status(self._root, deep=True,
                                               cancel=self._cancel.is_set)
            secondary = (db_backup.package_status(
                self._secondary, deep=True, cancel=self._cancel.is_set)
                if self._secondary else None)
            self.result = {"primary": primary, "secondary": secondary}
        except db_backup.VerificationCancelled:
            self.result = {"cancelled": True}
        except Exception as e:                          # noqa: BLE001
            self.result = {"error": str(e)}
        self.done.emit(self.result)


class _BackupProgress(QDialog):
    """Bounded progress surface: the operator can cancel between components."""

    def __init__(self, parent, lang: str, cancel: threading.Event,
                 message: str | None = None, allow_cancel: bool = True):
        super().__init__(parent)
        self.setWindowTitle(tr("Backup in progress", lang))
        self.setModal(True)
        self.setMinimumWidth(380)
        self._cancel = cancel
        self._finished = False
        layout = QVBoxLayout(self)
        label = QLabel(message or tr(
            "Publishing verified generations and halving attachment bodies. "
            "Closing this window requests a safe stop at the next boundary.",
            lang))
        label.setWordWrap(True)
        layout.addWidget(label)
        bar = QProgressBar()
        bar.setRange(0, 0)
        layout.addWidget(bar)
        row = QHBoxLayout()
        row.addStretch(1)
        if allow_cancel:
            btn = QPushButton(tr("Cancel", lang))
            btn.clicked.connect(self._request_cancel)
            row.addWidget(btn)
        layout.addLayout(row)

    def _request_cancel(self) -> None:
        self._cancel.set()
        self._finished = True
        self.accept()

    def finish(self) -> None:
        self._finished = True
        self.accept()

    def closeEvent(self, event) -> None:                # noqa: N802
        if not self._finished:
            self._cancel.set()
            self._finished = True
        super().closeEvent(event)


class BackupHistoryDialog(QDialog):
    """Browse, verify and preview published database generations."""

    def __init__(self, center):
        super().__init__(center)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.center = center
        self.lang = center.lang
        self.setWindowTitle(tr("Backup history", self.lang))
        self.setMinimumSize(720, 420)

        from fastprompter.utils import db_backup

        layout = QVBoxLayout(self)
        self.root = self.center.generation_root()
        self.generations = db_backup.list_generations(self.root)

        if not self.generations:
            layout.addWidget(QLabel(
                tr("No database generations yet. Use \"Backup now\" above.",
                   self.lang)))
        else:
            header = QLabel(
                tr("{n} generation(s) in {root}", self.lang).format(
                    n=len(self.generations), root=self.root))
            header.setWordWrap(True)
            layout.addWidget(header)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        rows = QVBoxLayout(body)
        rows.setSpacing(2)
        for gen in self.generations:
            rows.addWidget(self._row(gen))
        rows.addStretch(1)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)

        footer = QHBoxLayout()
        btn_close = QPushButton(tr("Close", self.lang))
        btn_close.clicked.connect(self.close)
        footer.addWidget(btn_close)
        layout.addLayout(footer)

        self.setStyleSheet(self.center.styleSheet())

    def _row(self, gen: dict) -> QWidget:
        row = QWidget()
        line = QHBoxLayout(row)
        line.setContentsMargins(0, 0, 0, 0)

        stamp = gen["stamp"]
        human = (f"{stamp[0:4]}-{stamp[4:6]}-{stamp[6:8]} "
                 f"{stamp[9:11]}:{stamp[11:13]}:{stamp[13:15]}Z")
        # §12: the row must answer timestamp, profile, notes, size, integrity,
        # protected status and whether recovery is available -- without opening
        # the file. Everything here comes from the manifest written at publish.
        bits = [human]
        if gen.get("profile_id") is not None:
            bits.append(tr("profile {p}", self.lang).format(
                p=gen["profile_id"]))
        if gen.get("silo_count") is not None:
            bits.append(tr("{n} notes", self.lang).format(
                n=gen["silo_count"]))
        if gen.get("archive_count"):
            bits.append(tr("+{n} archived", self.lang).format(
                n=gen["archive_count"]))
        bits.append(_fmt_bytes(gen["size"]))
        if not gen.get("has_manifest"):
            bits.append(tr("NO MANIFEST", self.lang))
        elif gen.get("verified"):
            bits.append(tr("verified at publish", self.lang))
        if gen["protected"]:
            bits.append(tr("protected", self.lang))
        if gen.get("reason"):
            bits.append(str(gen["reason"]))
        label = QLabel("  ·  ".join(bits))
        label.setWordWrap(True)
        label.setToolTip(gen["path"])
        line.addWidget(label, 1)

        btn_verify = QPushButton(tr("Verify", self.lang))
        btn_verify.clicked.connect(lambda _=False, g=gen: self.verify(g))
        line.addWidget(btn_verify)

        btn_preview = QPushButton(tr("Preview", self.lang))
        btn_preview.clicked.connect(lambda _=False, g=gen: self.preview(g))
        line.addWidget(btn_preview)

        btn_note = QPushButton(tr("Recover a note…", self.lang))
        btn_note.clicked.connect(lambda _=False, g=gen: self.recover_note(g))
        line.addWidget(btn_note)

        btn_export = QPushButton(tr("Export…", self.lang))
        btn_export.setToolTip(tr(
            "Copy this generation somewhere else, re-verified against its "
            "recorded hash.", self.lang))
        btn_export.clicked.connect(lambda _=False, g=gen: self.export(g))
        line.addWidget(btn_export)

        btn_restore = QPushButton(tr("Restore…", self.lang))
        btn_restore.clicked.connect(lambda _=False, g=gen: self.restore(g))
        line.addWidget(btn_restore)

        line.addStretch(1)
        return row

    def export(self, gen: dict) -> None:
        """Export one verified generation. Never modifies the original."""
        from fastprompter.utils import db_backup

        suggested = os.path.basename(gen["path"])
        dest, _ = QFileDialog.getSaveFileName(
            self, tr("Export a recovery candidate", self.lang), suggested,
            "SQLite DB (*.db);;All Files (*)")
        if not dest:
            return
        try:
            digest = db_backup.export_generation(gen["path"], dest)
        except Exception as e:                            # noqa: BLE001
            QMessageBox.critical(
                self, tr("Export failed", self.lang),
                tr("The copy was not accepted:\n{e}", self.lang).format(e=e))
            return
        QMessageBox.information(
            self, tr("Exported", self.lang),
            tr("Written and hash-verified:\n{path}\n{sha}", self.lang).format(
                path=dest, sha=digest))

    # ---- actions -------------------------------------------------------
    def verify(self, gen: dict) -> None:
        from fastprompter.utils import db_backup

        ok, detail = db_backup.verify(gen["path"])
        if ok:
            QMessageBox.information(
                self, tr("Backup integrity", self.lang),
                tr("This generation verifies:\n{detail}", self.lang).format(
                    detail=detail))
        else:
            QMessageBox.critical(
                self, tr("Backup integrity", self.lang),
                tr("This generation FAILED verification:\n{detail}",
                   self.lang).format(detail=detail))

    def preview(self, gen: dict) -> None:
        """Show what a generation contains without touching the live store."""
        try:
            con = sqlite3.connect(sqlite_read_uri(gen["path"]), uri=True)
            try:
                cats = con.execute(
                    "SELECT category, COUNT(*) FROM temp_presets_v2 "
                    "WHERE TRIM(content)<>'' GROUP BY category").fetchall()
                arch = con.execute(
                    "SELECT category, COUNT(*) FROM archive_temp_presets_v2 "
                    "WHERE TRIM(content)<>'' GROUP BY category").fetchall()
            finally:
                con.close()
        except sqlite3.Error as e:
            QMessageBox.critical(self, tr("Preview", self.lang),
                                 tr("Cannot read this generation:\n{e}",
                                    self.lang).format(e=e))
            return
        total = sum(n for _c, n in cats)
        total_arch = sum(n for _c, n in arch)
        lines = [tr("Notes: {n} active, {a} archived", self.lang).format(
            n=total, a=total_arch), ""]
        for cat, n in cats:
            lines.append(f"  {cat}: {n}")
        QMessageBox.information(self, tr("Recovery preview", self.lang),
                               "\n".join(lines))

    def recover_note(self, gen: dict) -> None:
        """Additive per-note recovery: one note arrives as a new Silo.

        No other note and no setting is rolled back, which is the difference
        between this and a full-store restore.
        """
        try:
            con = sqlite3.connect(sqlite_read_uri(gen["path"]), uri=True)
            try:
                rows = con.execute(
                    "SELECT category, slot, content FROM temp_presets_v2 "
                    "WHERE TRIM(content)<>'' ORDER BY category, slot"
                ).fetchall()
                arch = con.execute(
                    "SELECT category, slot, content FROM archive_temp_presets_v2 "
                    "WHERE TRIM(content)<>'' ORDER BY category, slot").fetchall()
            finally:
                con.close()
        except sqlite3.Error as e:
            QMessageBox.critical(self, tr("Recover a note", self.lang),
                                 tr("Cannot read this generation:\n{e}",
                                    self.lang).format(e=e))
            return
        if not rows and not arch:
            QMessageBox.information(self, tr("Recover a note", self.lang),
                                    tr("This generation holds no notes.",
                                       self.lang))
            return

        from fastprompter.ui.backup_note_picker import BackupNotePicker

        picker = BackupNotePicker(self, rows, arch, self.lang)
        try:
            picker.exec()
            chosen = getattr(picker, "chosen", None)
        finally:
            try:
                picker.deleteLater()
            except RuntimeError:
                chosen = None
        if not chosen:
            return
        self.center.restore_single_note(chosen["category"], chosen["text"],
                                        chosen.get("archive", False))

    def restore(self, gen: dict) -> None:
        self.center.restore_full(gen, parent=self)


class BackupDialog(QDialog):
    """The Backup & Recovery Center surface itself."""

    def __init__(self, main_win):
        super().__init__(main_win)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.main_win = main_win
        self.lang = getattr(self.main_win, "_current_lang", "EN")
        self.setWindowTitle(tr("Backup & Recovery Center", self.lang))
        self.setMinimumSize(620, 700)

        from fastprompter.utils import backup_config

        self.cfg = backup_config.load()

        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setSpacing(8)
        scroll.setWidget(body)
        outer.addWidget(scroll, 1)

        layout.addWidget(self._storage_group())
        layout.addWidget(self._versioned_group())
        layout.addWidget(self._markdown_group())
        layout.addWidget(self._sync_group())
        layout.addWidget(self._bundle_group())

        footer = QHBoxLayout()
        btn_close = QPushButton(tr("Close", self.lang))
        btn_close.clicked.connect(self._close)
        footer.addStretch(1)
        footer.addWidget(btn_close)
        outer.addLayout(footer)

        self.refresh_status()
        self.setStyleSheet(self.main_win.styleSheet())

    # ---- A: authoritative storage ---------------------------------------
    def _storage_group(self) -> QGroupBox:
        group = QGroupBox(tr("A · Authoritative storage", self.lang))
        box = QVBoxLayout(group)
        self.lbl_db = QLabel("")
        self.lbl_db.setWordWrap(True)
        self.lbl_db.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        box.addWidget(self.lbl_db)
        row = QHBoxLayout()
        btn = QPushButton(tr("Verify integrity", self.lang))
        btn.clicked.connect(self.verify_live)
        row.addWidget(btn)
        btn_copy = QPushButton(tr("Save a copy…", self.lang))
        btn_copy.setToolTip(tr(
            "Write one exact copy of the database wherever you choose. For "
            "handing a copy to someone; the versioned backups below are for "
            "recovery.", self.lang))
        btn_copy.clicked.connect(self.backup_database)
        row.addWidget(btn_copy)
        row.addStretch(1)
        box.addLayout(row)
        note = QLabel(tr(
            "This one file is the application's truth. Backups below are "
            "copies of it; nothing else is.", self.lang))
        note.setWordWrap(True)
        box.addWidget(note)
        return group

    # ---- B: versioned backup --------------------------------------------
    def _versioned_group(self) -> QGroupBox:
        group = QGroupBox(tr("B · Versioned disaster-recovery backups", self.lang))
        box = QVBoxLayout(group)

        self.cb_auto = QCheckBox(tr("Automatic backups", self.lang))
        self.cb_auto.setChecked(self.cfg.enabled)
        self.cb_auto.toggled.connect(self._on_auto_toggled)
        box.addWidget(self.cb_auto)

        self.lbl_primary = QLabel("")
        self.lbl_primary.setWordWrap(True)
        box.addWidget(self.lbl_primary)
        row1 = QHBoxLayout()
        btn_primary = QPushButton(tr("Change primary folder…", self.lang))
        btn_primary.clicked.connect(lambda: self._choose_dir("primary"))
        row1.addWidget(btn_primary)
        row1.addStretch(1)
        box.addLayout(row1)

        self.lbl_secondary = QLabel("")
        self.lbl_secondary.setWordWrap(True)
        box.addWidget(self.lbl_secondary)
        row2 = QHBoxLayout()
        btn_secondary = QPushButton(tr("Choose secondary folder…", self.lang))
        btn_secondary.clicked.connect(lambda: self._choose_dir("secondary"))
        row2.addWidget(btn_secondary)
        btn_secondary_clear = QPushButton(tr("Clear", self.lang))
        btn_secondary_clear.clicked.connect(self._clear_secondary)
        row2.addWidget(btn_secondary_clear)
        row2.addStretch(1)
        box.addLayout(row2)

        row3 = QHBoxLayout()
        row3.addWidget(QLabel(tr("Interval:", self.lang)))
        self.spin_interval = QSpinBox()
        self.spin_interval.setRange(1, 240)
        self.spin_interval.setSuffix(tr(" min", self.lang))
        self.spin_interval.setValue(max(1, self.cfg.interval_seconds // 60))
        self.spin_interval.valueChanged.connect(self._on_interval_changed)
        row3.addWidget(self.spin_interval)
        row3.addSpacing(12)
        row3.addWidget(QLabel(tr("Keep daily:", self.lang)))
        self.spin_daily = QSpinBox()
        self.spin_daily.setRange(1, 3650)
        self.spin_daily.setSuffix(tr(" days", self.lang))
        self.spin_daily.setValue(max(1, int(round(self.cfg.keep_daily_days))))
        self.spin_daily.valueChanged.connect(self._on_retention_changed)
        row3.addWidget(self.spin_daily)
        row3.addStretch(1)
        box.addLayout(row3)

        actions = QHBoxLayout()
        btn_now = QPushButton(tr("Backup now", self.lang))
        btn_now.clicked.connect(self.backup_now)
        actions.addWidget(btn_now)
        btn_open = QPushButton(tr("Open folder", self.lang))
        btn_open.clicked.connect(self.open_backup_folder)
        actions.addWidget(btn_open)
        btn_hist = QPushButton(tr("Browse history…", self.lang))
        btn_hist.clicked.connect(self.browse_history)
        actions.addWidget(btn_hist)
        btn_verify = QPushButton(tr("Verify backups", self.lang))
        btn_verify.setToolTip(tr(
            "Hash every database and attachment body and verify SQLite "
            "integrity. Runs off the GUI thread.", self.lang))
        btn_verify.clicked.connect(self.verify_backups)
        actions.addWidget(btn_verify)
        actions.addStretch(1)
        box.addLayout(actions)

        self.lbl_status = QLabel("")
        self.lbl_status.setWordWrap(True)
        box.addWidget(self.lbl_status)
        return group

    # ---- C: markdown export ---------------------------------------------
    def _markdown_group(self) -> QGroupBox:
        group = QGroupBox(tr("C · Human-readable Markdown export", self.lang))
        box = QVBoxLayout(group)
        note = QLabel(tr(
            "A browsable copy of every Silo as plain files. Convenient for "
            "reading and searching — NOT a database backup, and not used to "
            "restore settings or identities.", self.lang))
        note.setWordWrap(True)
        box.addWidget(note)
        row = QHBoxLayout()
        row.addWidget(QLabel(tr("Format:", self.lang)))
        self.combo_format = QComboBox()
        self.combo_format.addItems([".txt", ".md"])
        row.addWidget(self.combo_format)
        btn_export = QPushButton(tr("Export All Silos", self.lang))
        btn_export.clicked.connect(self.export_silos)
        row.addWidget(btn_export)
        row.addStretch(1)
        box.addLayout(row)
        return group

    # ---- D: disk sync ----------------------------------------------------
    def _sync_group(self) -> QGroupBox:
        group = QGroupBox(tr("D · One-way disk sync", self.lang))
        box = QVBoxLayout(group)
        data = self.main_win.data
        mode = data.get("sync_mode", "Off")
        path = data.get("sync_path", "") or tr("no folder chosen", self.lang)
        label = QLabel(tr("Current: {mode} → {path}", self.lang).format(
            mode=mode, path=path))
        label.setWordWrap(True)
        box.addWidget(label)

        # Truthful state (handoff §11): what actually happened, not what the
        # configuration says should happen.
        status = getattr(self.main_win, "_sync_status", None) or {}
        state = status.get("state", "idle")
        _WORDS = {
            "idle": tr("no sync yet this session", self.lang),
            "pending": tr("sync pending", self.lang),
            "ok": tr("sync successful", self.lang),
            "failed": tr("sync FAILED", self.lang),
        }
        when = status.get("at") or 0.0
        last_ok = status.get("last_ok") or 0.0
        status_label = QLabel(
            tr("Status: {s}", self.lang).format(
                s=_WORDS.get(state, state))
            + ("" if not when else " · " + __import__("time").strftime(
                "%H:%M:%S", __import__("time").localtime(when)))
            + ("" if not last_ok else " · " + tr(
                "last successful sync {t}", self.lang).format(
                    t=__import__("time").strftime(
                        "%Y-%m-%d %H:%M",
                        __import__("time").localtime(last_ok))))
            + ("" if not status.get("detail")
               else "\n" + str(status["detail"])[:300]))
        status_label.setWordWrap(True)
        box.addWidget(status_label)
        note = QLabel(tr(
            "A mirror, not a backup: files are written out and never read "
            "back, and nothing here can be restored from.", self.lang))
        note.setWordWrap(True)
        box.addWidget(note)
        hint = QLabel(tr("Change the scope and folder in Settings → Sync.",
                         self.lang))
        hint.setWordWrap(True)
        box.addWidget(hint)
        return group

    # ---- E: bundle retention --------------------------------------------
    def _bundle_group(self) -> QGroupBox:
        group = QGroupBox(tr("E · Silo package retention", self.lang))
        box = QVBoxLayout(group)
        keep = self.main_win.data.get("silo_bundle_keep_versions", 20)
        label = QLabel(tr("Keep {n} packed Silo bundles per Silo.", self.lang)
                       .format(n=keep))
        label.setWordWrap(True)
        box.addWidget(label)
        note = QLabel(tr(
            "Packed ZIP bundles are exports you created on purpose. This "
            "retention has nothing to do with database backups above.",
            self.lang))
        note.setWordWrap(True)
        box.addWidget(note)
        return group

    # ---- configuration ---------------------------------------------------
    def _persist(self) -> bool:
        """Persist the config; report only a real durable save as saved."""
        from fastprompter.utils import backup_config

        try:
            backup_config.save(self.cfg)
            return True
        except OSError as e:
            QMessageBox.critical(
                self, tr("Backup settings", self.lang),
                tr("The backup settings could not be saved:\n{e}", self.lang)
                .format(e=e))
            self.cfg = backup_config.load()
            return False

    def _on_auto_toggled(self, checked: bool) -> None:
        self.cfg.enabled = bool(checked)
        self._persist()
        self.refresh_status()

    def _on_interval_changed(self, value: int) -> None:
        self.cfg.interval_seconds = max(60, int(value) * 60)
        self._persist()
        self.refresh_status()

    def _on_retention_changed(self, value: int) -> None:
        self.cfg.keep_daily_days = float(value)
        self._persist()
        self.refresh_status()

    def _choose_dir(self, which: str) -> None:
        start = (self.cfg.primary_dir if which == "primary"
                 else self.cfg.secondary_dir) or ""
        picked = QFileDialog.getExistingDirectory(
            self, tr("Choose a backup folder", self.lang), start)
        if not picked:
            return
        if which == "primary":
            self.cfg.primary_dir = picked
        else:
            self.cfg.secondary_dir = picked
        if self._persist():
            self.refresh_status()

    def _clear_secondary(self) -> None:
        self.cfg.secondary_dir = ""
        if self._persist():
            self.refresh_status()

    # ---- generation root --------------------------------------------------
    def generation_root(self) -> str:
        from fastprompter.utils import db_backup

        return db_backup.root_for(self.cfg)

    def refresh_status(self) -> None:
        from fastprompter.utils import db_backup

        db_path = getattr(getattr(self.main_win, "state", None), "db_path", "")
        try:
            size = os.path.getsize(db_path) if db_path else 0
        except OSError:
            size = 0
        self.lbl_db.setText(tr("Database: {path}\nSize: {size}", self.lang)
                            .format(path=db_path or "-",
                                    size=_fmt_bytes(size)))

        self.lbl_primary.setText(tr("Primary folder: {p}", self.lang).format(
            p=self.cfg.primary_dir or tr("(default, next to the database)",
                                         self.lang)))
        self.lbl_secondary.setText(tr("Secondary folder: {p}", self.lang).format(
            p=self.cfg.secondary_dir or tr("(none)", self.lang)))

        root = self.generation_root()
        gens = db_backup.list_generations(root)
        # "Last backup" may only be evidence the producer owns and verified; a
        # foreign GEN_RE-shaped file must never look like a successful backup.
        latest = db_backup.latest_good(root)
        last_ok = (self.cfg.last_success_utc
                   or (latest["mtime"] if latest else 0.0))
        when = ("never" if not last_ok else
                __import__("time").strftime("%Y-%m-%d %H:%M",
                                            __import__("time").localtime(last_ok)))
        free = db_backup.free_space(os.path.dirname(root) or root)
        lines = [
            tr("Last successful backup: {w}", self.lang).format(w=when),
            tr("Next scheduled: every {n} min while there are changes", self.lang)
            .format(n=max(1, self.cfg.interval_seconds // 60)),
            tr("Generations kept: {n} · {size}", self.lang).format(
                n=len(gens), size=_fmt_bytes(db_backup.total_size(root))),
            tr("Free space at destination: {s}", self.lang).format(
                s=_fmt_bytes(free) if free is not None else tr("unknown",
                                                               self.lang)),
        ]
        if self.cfg.last_error:
            lines.append(tr("Last error: {e}", self.lang).format(
                e=self.cfg.last_error))
        # Independent primary and secondary health. A lightweight refresh
        # reports STRUCTURE only: it never claims a deep verification ran.
        try:
            health = db_backup.package_status(root)
            primary = (tr("structure OK", self.lang)
                       if health["structurally_healthy"]
                       else tr("INCOMPLETE", self.lang))
            lines.append(tr("Primary package: {s} · {n} owned generation(s) · "
                            "{k} set(s) · deep verification: {d}",
                            self.lang).format(
                                s=primary, n=health["owned_count"],
                                k=health["set_count"],
                                d=(health["last_deep_verification"] or
                                   tr("not recorded", self.lang))))
            if self.cfg.secondary_dir:
                sec_root = db_backup.secondary_root(self.cfg)
                sec = db_backup.package_status(sec_root)
                sec_word = (tr("structure OK", self.lang)
                            if sec["structurally_healthy"]
                            else tr("DEGRADED", self.lang))
                lines.append(tr("Secondary package: {s} · {n} owned "
                                "generation(s) · deep verification: {d}",
                                self.lang).format(
                                    s=sec_word, n=sec["owned_count"],
                                    d=(sec["last_deep_verification"] or
                                       tr("not recorded", self.lang))))
        except Exception:                                # noqa: BLE001
            pass
        self.lbl_status.setText("\n".join(lines))

    def verify_backups(self) -> None:
        """Deep-verify primary and secondary packages off the GUI thread."""
        from fastprompter.utils import db_backup

        root = self.generation_root()
        try:
            sec_root = (db_backup.secondary_root(self.cfg)
                        if self.cfg.secondary_dir else "")
        except Exception:                                # noqa: BLE001
            sec_root = ""
        cancel = threading.Event()
        progress = _BackupProgress(
            self, self.lang, cancel, allow_cancel=True,
            message=tr("Deep-verifying every database, inventory and "
                       "attachment body.", self.lang))
        worker = _VerifyWorker(root, sec_root, self, cancel=cancel)
        worker.done.connect(progress.finish)
        worker.start()
        try:
            progress.exec()
        finally:
            # A cancellation must not freeze the GUI for ten minutes, and a
            # still-running QThread must never be deleteLater()'d out from
            # under itself. Retain ownership until its own finished signal.
            finished = worker.wait(5000)
            progress.deleteLater()
        if not finished:
            lingering = getattr(self, "_lingering_verify_workers", None)
            if lingering is None:
                lingering = []
                self._lingering_verify_workers = lingering
            lingering.append(worker)

            def retire(w=worker):
                try:
                    lingering.remove(w)
                except ValueError:
                    pass
                w.deleteLater()

            worker.finished.connect(retire)
            self.refresh_status()
            return
        worker.deleteLater()
        result = worker.result or {}
        if result.get("cancelled"):
            self.refresh_status()
            return
        if result.get("error"):
            QMessageBox.critical(self, tr("Deep verification", self.lang),
                                 str(result["error"]))
            return
        primary = result.get("primary") or {}
        lines = [tr("Deep verification: {s}", self.lang).format(
            s=primary.get("state", "?"))]
        lines.extend(str(p) for p in (primary.get("problems") or [])[:8])
        secondary = result.get("secondary")
        if secondary:
            lines.append(tr("Secondary deep verification: {s}",
                            self.lang).format(s=secondary.get("state", "?")))
            lines.extend(str(p) for p in (secondary.get("problems") or [])[:5])
        text = "\n".join(lines)
        if primary.get("healthy") and (secondary is None
                                       or secondary.get("healthy")):
            QMessageBox.information(self, tr("Deep verification", self.lang),
                                    text)
        else:
            QMessageBox.critical(self, tr("Deep verification", self.lang),
                                 text)
        self.refresh_status()

    # ---- actions ---------------------------------------------------------
    def verify_live(self) -> None:
        from fastprompter.utils import db_backup

        db_path = getattr(getattr(self.main_win, "state", None), "db_path", "")
        if not db_path:
            return
        ok, detail = db_backup.verify(db_path)
        box = QMessageBox.information if ok else QMessageBox.critical
        box(self, tr("Database integrity", self.lang), detail)

    def backup_now(self) -> None:
        from fastprompter.utils import backup_config, db_backup

        # the generation must capture the AUTHORITATIVE state: an unsaved edit
        # would otherwise be missing from a backup that reports success
        if not self.main_win.save_data_to_db(force=True):
            QMessageBox.critical(
                self, tr("Backup failed", self.lang),
                tr("Cannot back up: the current state could not be saved.",
                   self.lang))
            return
        db_path = getattr(getattr(self.main_win, "state", None), "db_path", "")
        if not db_path:
            QMessageBox.critical(self, tr("Backup failed", self.lang),
                                 tr("No database to back up.", self.lang))
            return

        # Read the policy ONCE, here, and never write it back from the worker:
        # a slow backup must not resurrect an obsolete interval or destination.
        cfg = backup_config.load()
        self.cfg = cfg
        cancel = threading.Event()
        progress = _BackupProgress(self, self.lang, cancel)
        worker = _BackupWorker(db_path, cfg, True, "manual", cancel, self)
        worker.done.connect(progress.finish)
        worker.start()
        try:
            progress.exec()
        finally:
            finished = worker.wait(30000)
            if not finished:
                cancel.set()
                finished = worker.wait(5000)
            if finished:
                worker.deleteLater()
            else:
                # Never destroy a running QThread. Keep it referenced and let
                # it retire itself once the in-flight component completes.
                self._lingering_backup_worker = worker
                worker.finished.connect(worker.deleteLater)
            progress.deleteLater()

        info = worker.result or {}
        state = str(info.get("state") or "FAILED")
        mirror = info.get("mirror") or {}
        try:
            if state == db_backup.VERIFIED:
                # Retention uses the CURRENT policy: the operator may have
                # loosened it while the worker ran.
                current = backup_config.load()
                db_backup.prune(db_backup.root_for(cfg), current)
                backup_config.note_success(set_id=str(info.get("set_id") or ""))
            else:
                error = info.get("error") or "; ".join(
                    f"profile {f.get('profile_id')}: {f.get('error')}"
                    for f in info.get("failures") or []) or \
                    "the backup set did not verify"
                backup_config.update_status(last_status=state, last_error=error)
        except OSError:
            pass

        if state == db_backup.VERIFIED:
            total = sum(g["size"] for g in info.get("generations") or [])
            note = ""
            if mirror.get("state") == "degraded":
                note = "\n\n" + tr(
                    "Secondary copy FAILED ({e}). The primary generations are "
                    "complete and verified; the secondary folder is "
                    "unavailable.", self.lang).format(e=mirror.get("error", ""))
            elif mirror.get("state") == "ok":
                note = "\n\n" + tr("Secondary copy written and verified: "
                                   "{n} generation(s).", self.lang).format(
                                       n=mirror.get("copied", 0))
            QMessageBox.information(
                self, tr("Backup complete", self.lang),
                tr("Published and verified {n} profile store(s) · {size}\n{path}",
                   self.lang).format(n=len(info.get("generations") or []),
                                     size=_fmt_bytes(total),
                                     path=info.get("manifest", "")) + note)
        else:
            problems = []
            for failure in info.get("failures") or []:
                problems.append(f"profile {failure.get('profile_id')}: "
                                f"{failure.get('error')}")
            coverage = info.get("coverage") or {}
            for missing in coverage.get("mandatory_missing") or []:
                problems.append(f"missing mandatory component: {missing}")
            if info.get("error"):
                problems.append(str(info["error"]))
            detail = "\n".join(problems) or tr("the package did not verify",
                                               self.lang)
            QMessageBox.critical(
                self, tr("Backup incomplete", self.lang),
                tr("The backup is {state}, not complete. No complete-backup "
                   "success was recorded and retention was NOT run.\n\n"
                   "{detail}\n\nAny previously verified generation is "
                   "unchanged.", self.lang).format(state=state, detail=detail))
        self.refresh_status()

    def open_backup_folder(self) -> None:
        from fastprompter.utils import db_backup

        root = db_backup.root_for(self.cfg)
        os.makedirs(root, exist_ok=True)
        try:
            os.startfile(root)                    # noqa: S606 (Windows shell)
        except (AttributeError, OSError) as e:
            QMessageBox.information(
                self, tr("Backup folder", self.lang),
                f"{root}\n\n{e}")

    def browse_history(self) -> None:
        dlg = BackupHistoryDialog(self)
        try:
            dlg.exec()
        finally:
            try:
                dlg.deleteLater()
            except RuntimeError:
                pass

    # ---- restore ---------------------------------------------------------
    def restore_full(self, gen: dict, parent=None) -> None:
        """Replace the live database through the ONE authoritative transaction.

        Candidate identity is admitted before anything is promised; a
        protected pre-restore checkpoint is published; background writers are
        drained; the live connection is closed; and the swap is performed by
        ``state.restore_database`` (atomic build-validate-replace), never by
        copying a historical file over an open database.
        """
        from fastprompter.utils import db_backup

        try:
            db_backup.admit_generation(gen["path"])
        except Exception as e:                            # noqa: BLE001
            QMessageBox.critical(self, tr("Restore refused", self.lang),
                                 str(e))
            return
        answer = QMessageBox.question(
            self, tr("Restore this generation?", self.lang),
            tr("Every note and setting in the live database will be replaced "
               "by this generation.\n\nA protected pre-restore copy is taken "
               "first, every background writer is stopped, and FastPrompter "
               "restarts afterwards.\n\nContinue?", self.lang),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return

        if not self.main_win.save_data_to_db(force=True):
            QMessageBox.critical(
                self, tr("Restore refused", self.lang),
                tr("The current state could not be saved, so it cannot be "
                   "protected before a restore.", self.lang))
            return

        state_obj = getattr(self.main_win, "state", None)
        db_path = getattr(state_obj, "db_path", "")
        if not db_path:
            QMessageBox.critical(self, tr("Restore refused", self.lang),
                                 tr("The live database is not known.",
                                    self.lang))
            return
        closed = {"done": False}

        def quiesce() -> None:
            from fastprompter.core import state as state_mod
            from fastprompter.core.logging import logger

            try:
                state_mod._drain_db_backup(db_path, timeout=5.0)
            except Exception:                            # noqa: BLE001
                logger.warning("restore: backup worker drain failed",
                               exc_info=True)
            try:
                barrier = getattr(self.main_win,
                                  "_establish_sync_writer_barrier", None)
                if barrier is not None:
                    barrier()
            except Exception:                            # noqa: BLE001
                logger.warning("restore: sync writer barrier failed",
                               exc_info=True)
            conn = getattr(state_obj, "conn", None)
            if conn is not None:
                try:
                    conn.close()
                except Exception:                        # noqa: BLE001
                    logger.warning("restore: live connection close failed",
                                   exc_info=True)
                state_obj.conn = None
            if getattr(self.main_win, "conn", None) is not None:
                self.main_win.conn = None
            closed["done"] = True

        try:
            result = db_backup.restore_generation(
                gen["path"], db_path, self.cfg, quiesce=quiesce)
        except Exception as e:                            # noqa: BLE001
            if closed["done"]:
                reopen = getattr(self.main_win, "_reopen_live_connection", None)
                if reopen is not None and not reopen():
                    QMessageBox.critical(
                        self, tr("Restore failed", self.lang),
                        tr("The restore failed and the database connection "
                           "could not be reopened. FastPrompter must be "
                           "restarted; the pre-restore safety copy is on "
                           "disk.", self.lang))
                    return
            QMessageBox.critical(
                self, tr("Restore failed", self.lang),
                tr("The restore was refused or failed and the live database "
                   "is unchanged:\n{e}", self.lang).format(e=e))
            return

        # A successful restore is a terminal transition: the on-disk database
        # is now authoritative and the in-memory state is stale. Never write
        # the old RAM back over it.
        for attr, value in (("_restore_stale_memory", True),
                            ("_logical_finalized", True)):
            try:
                setattr(self.main_win, attr, value)
            except Exception:                            # noqa: BLE001
                pass
        try:
            from fastprompter.main import _sync_revoke_all
            _sync_revoke_all()
        except Exception:                                # noqa: BLE001
            pass
        try:
            commit_quiesce = getattr(self.main_win,
                                     "_watcher_commit_quiesce", None)
            if commit_quiesce is not None:
                commit_quiesce()
        except Exception:                                # noqa: BLE001
            pass
        QMessageBox.information(
            self, tr("Restore complete", self.lang),
            tr("Restored and verified.\n\nPre-restore copy:\n{p}\n\n"
               "FastPrompter will close now so it reopens the restored data.",
               self.lang).format(p=result.get("checkpoint") or ""))
        self.refresh_status()
        quit_fn = getattr(self.main_win, "quit_app", None)
        if quit_fn is not None:
            try:
                quit_fn()
            except Exception:                            # noqa: BLE001
                pass

    def restore_single_note(self, category: str, text: str,
                            archive: bool = False) -> None:
        """Additive per-note recovery: the note arrives as a new Silo."""
        win = self.main_win
        try:
            win.save_data_to_db(force=True)
            presets = win.data.get("archive_temp_presets" if archive
                                   else "temp_presets") or []
            target = next((i for i, t in enumerate(presets)
                           if not (t or "").strip()), None)
            if target is None:
                QMessageBox.warning(
                    self, tr("Recover a note", self.lang),
                    tr("No empty Silo slot is available in {cat}.",
                       self.lang).format(cat=category))
                return
            presets[target] = text
            win.mark_dirty()
            if not win.save_data_to_db(force=True):
                QMessageBox.critical(
                    self, tr("Recover a note", self.lang),
                    tr("The recovered note could not be saved.", self.lang))
                return
            QMessageBox.information(
                self, tr("Recovered", self.lang),
                tr("The note was added to {cat}, slot {slot}. No other note "
                   "or setting was changed.", self.lang).format(
                       cat=category, slot=target + 1))
        except Exception as e:                            # noqa: BLE001
            QMessageBox.critical(
                self, tr("Recover a note", self.lang),
                tr("Recovery failed:\n{e}", self.lang).format(e=e))

    # ---- legacy actions (kept verbatim: battle-tested) --------------------
    def _close(self) -> None:
        self.close()

    def backup_database(self):
        # P0: the manual backup must capture the AUTHORITATIVE current state.
        # If the SQLite save fails, abort before opening/publishing any
        # destination — otherwise the backup would omit the visible unsaved
        # edits while the UI reports success. No destination is created.
        if not self.main_win.save_data_to_db(force=True):
            QMessageBox.critical(
                self, tr("Error", self.lang),
                tr("Cannot back up: the current state could not be saved to "
                   "the database.", self.lang))
            return
        path, _ = QFileDialog.getSaveFileName(self, tr("Backup Database", self.lang), "prompts_backup.db", "SQLite DB (*.db)")
        if not path:
            return
        try:
            from fastprompter.utils.storage_context import (
                StorageViolation,
                current_context,
            )

            current_context().admit(path, "backup copy destination")
        except StorageViolation as e:
            QMessageBox.critical(self, tr("Error", self.lang),
                                 tr("Failed to backup:\n{}", self.lang).format(e))
            return
        try:
            from fastprompter.core.state import (
                RestoreError,
                _backup_atomically,
                _same_file,
            )

            db_path = self.main_win.state.db_path
            if _same_file(db_path, path):
                QMessageBox.warning(self, tr("Error", self.lang),
                                    tr("Source and destination are the same file.", self.lang))
                return
            import sqlite3
            src = sqlite3.connect(db_path)
            try:
                # the shared safe primitive: SQLite backup API into a temp
                # sibling, the candidate VALIDATED before the swap, then
                # atomically published — a partial or corrupt backup is never
                # exposed under the requested name
                _backup_atomically(src, path)
            finally:
                src.close()
            QMessageBox.information(self, tr("Success", self.lang),
                                    tr("Database backed up to:\n{}", self.lang).format(path))
        except RestoreError as e:
            from fastprompter.core.logging import logger
            logger.exception("manual database backup failed validation: %s", e)
            # The candidate is a *.tmp sibling; _backup_atomically already
            # removes it on validation failure and never touches the requested
            # `path`. The previous destination is therefore intact and must
            # stay that way — deleting it here would destroy a good backup
            # because a NEW candidate failed validation. Report only.
            QMessageBox.critical(self, tr("Error", self.lang),
                                 tr("Backup failed validation; the previous "
                                    "backup is unchanged:\n{}", self.lang).format(e))
        except Exception as e:
            QMessageBox.critical(self, tr("Error", self.lang),
                                 tr("Failed to backup:\n{}", self.lang).format(e))

    def export_silos(self):
        fmt = self.combo_format.currentText()
        path = QFileDialog.getExistingDirectory(self, tr("Select Export Directory", self.lang))
        if not path:
            return

        try:
            from fastprompter.utils.storage_context import (
                StorageViolation,
                current_context,
            )

            current_context().admit(path, "Markdown export destination")
        except StorageViolation as e:
            QMessageBox.critical(self, tr("Error", self.lang),
                                 tr("Failed to export silos:\n{}",
                                    self.lang).format(e))
            return

        try:
            self.main_win.save_data_to_db(force=True)
            from fastprompter.utils.path_safety import alloc_fs_names

            data = self.main_win.data
            # Allocate one collision-free filesystem component from EVERY
            # logical category actually exported — not only cats_order. DB
            # recovery intentionally preserves unknown categories in the
            # per-category stores, so a category absent from cats_order (e.g. an
            # orphan "Foo." or "Foo ") would otherwise fall back to its raw
            # name and collide with another that sanitises to the same string,
            # silently dropping one category's export.
            export_cat_names = set()
            for store in (data.get("temp_presets_all", {}),
                          data.get("archive_temp_presets_all", {})):
                if isinstance(store, dict):
                    export_cat_names.update(store.keys())
            all_cats = [c for c in (list(data.get("cats_order", [])) + list(export_cat_names))
                        if isinstance(c, str)]
            comps = alloc_fs_names(all_cats)

            def comp_for(cat):
                return comps.get(cat, self.main_win.state._sanitize_cat_name(cat))

            # Precompute the ENTIRE export plan before touching anything on
            # disk (T-813). A destination is opened for write only AFTER the
            # plan and any collision are resolved, so we never start mutating
            # and then discover a problem partway.
            plan = []  # (dest_path, content)
            for cat, slots in data.get("temp_presets_all", {}).items():
                cat_dir = os.path.join(path, comp_for(cat))
                for i, text in enumerate(slots):
                    if text.strip():
                        plan.append((os.path.join(cat_dir, f"Silo_{i+1}{fmt}"), text))
            for cat, slots in data.get("archive_temp_presets_all", {}).items():
                cat_dir = os.path.join(path, comp_for(cat))
                for i, text in enumerate(slots):
                    if text.strip():
                        plan.append((os.path.join(cat_dir, f"Archive_Silo_{i+1}{fmt}"), text))

            # Reject duplicate planned destinations BEFORE any write: two
            # distinct logical categories must never map to the same file —
            # that would silently drop one category's export.
            seen_dst = set()
            for dst, _ in plan:
                if dst in seen_dst:
                    QMessageBox.critical(
                        self, tr("Error", self.lang),
                        tr("Export would overwrite itself at:\n{}", self.lang).format(dst))
                    return
                seen_dst.add(dst)

            if not plan:
                QMessageBox.information(self, tr("Success", self.lang),
                                         tr("Nothing to export.", self.lang))
                return

            # Collision check BEFORE the first mutation. Existing files are
            # only ever overwritten when the user explicitly consents, so a
            # pre-existing user file is never truncated by surprise.
            collisions = [dst for dst, _ in plan if os.path.exists(dst)]
            if collisions:
                ans = QMessageBox.question(
                    self, tr("Overwrite existing files?", self.lang),
                    tr("{n} file(s) already exist in the export directory. "
                       "Overwrite them?", self.lang).format(n=len(collisions)),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
                if ans != QMessageBox.StandardButton.Yes:
                    # No consent: leave every existing file exactly as it is.
                    QMessageBox.information(
                        self, tr("Export cancelled", self.lang),
                        tr("No files were changed.", self.lang))
                    return

            # Publish atomically: each file is written to a temp sibling and
            # only moved into place once it is COMPLETE, so a failure mid-
            # export never truncates an existing file (its old bytes survive)
            # and a partially written temp is discarded — the export is never
            # left half-published with truncated targets.
            #
            # W2-003: per-file atomicity was not EXPORT atomicity. If the
            # third of ten files failed, the first two stayed new and the rest
            # stayed old -- a mixed generation that is neither the previous
            # export nor the requested one. The publish is now a rollback
            # transaction: an existing destination is SNAPSHOT-COPIED before it
            # is replaced, and any failure restores every file the loop had
            # already republished, so the directory is exactly as it was found.
            #
            # The snapshot is a copy, not a rename. A rename would take the old
            # bytes out of the destination, so a failure right after the rename
            # (or a failing restore) would leave the user with no file at all.
            # Copying keeps the original in place until the atomic replace
            # supersedes it, which means an unpublished destination needs no
            # restoration in the first place.
            created_dirs = set()
            published: list[str] = []          # destinations written this run
            backups: dict[str, str] = {}       # dest -> saved copy of old bytes
            try:
                for dst, text in plan:
                    cat_dir = os.path.dirname(dst)
                    if cat_dir not in created_dirs:
                        os.makedirs(cat_dir, exist_ok=True)
                        created_dirs.add(cat_dir)
                    from fastprompter.utils.path_safety import unique_temp_path
                    tmp = unique_temp_path(dst, "export")
                    try:
                        with open(tmp, 'w', encoding='utf-8') as f:
                            f.write(text)
                        if os.path.exists(dst) and dst not in backups:
                            saved = unique_temp_path(dst, "exportbak")
                            shutil.copy2(dst, saved)
                            backups[dst] = saved
                        os.replace(tmp, dst)
                        published.append(dst)
                    except OSError:
                        try:
                            os.remove(tmp)
                        except OSError:
                            pass
                        raise
            except BaseException:
                # Roll back in reverse order so a destination restored from a
                # backup is the last thing that happened to it.
                for dst in reversed(published):
                    saved = backups.get(dst)
                    try:
                        if saved is not None:
                            os.replace(saved, dst)
                            backups.pop(dst, None)
                        else:
                            os.remove(dst)
                    except OSError:
                        # Keep the snapshot: it is the only copy of the old
                        # bytes for a destination we failed to restore.
                        pass
                for dst, saved in list(backups.items()):
                    try:
                        os.remove(saved)
                    except OSError:
                        pass
                    backups.pop(dst, None)
                raise
            # Success: the snapshots are no longer needed.
            for saved in backups.values():
                try:
                    os.remove(saved)
                except OSError:
                    pass
            backups.clear()
            QMessageBox.information(self, tr("Success", self.lang), tr("Silos exported to:\n{}", self.lang).format(path))
        except Exception as e:
            QMessageBox.critical(self, tr("Error", self.lang), tr("Failed to export:\n{}", self.lang).format(e))
