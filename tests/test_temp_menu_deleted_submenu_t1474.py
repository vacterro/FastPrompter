"""T-1474: a context menu torn down mid-build must not crash the window.

WA_DeleteOnClose let a re-entrant close destroy the menu tree between
``menu.addMenu(...)`` and the first ``addAction`` on the submenu, producing
``RuntimeError: wrapped C/C++ object of type QMenu has been deleted``.
The guarded builder must stop before touching a deleted submenu.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])


def test_show_temp_menu_survives_a_deleted_submenu(tmp_path, monkeypatch):
    """A deleted submenu makes show_temp_menu return cleanly, not raise."""
    from PyQt6.QtCore import QCoreApplication, QEvent, QPoint
    from PyQt6.QtWidgets import QMenu

    import fastprompter.core.state as state_mod
    import fastprompter.main as main_mod
    import fastprompter.utils.portable_backup as backup_mod

    original_db = state_mod.get_db_path
    original_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(tmp_path / "menu.db")
    backup_mod.run_portable_backup = lambda *a, **k: None
    originals = {
        n: getattr(main_mod.FastPrompter, n)
        for n in ("setup_single_instance_server", "register_all_hotkeys",
                  "unregister_all_hotkeys")
    }
    for n in originals:
        setattr(main_mod.FastPrompter, n, lambda self, *a, **k: None)

    class _Menu(QMenu):
        def addMenu(self, *args, **kwargs):
            sub = super().addMenu(*args, **kwargs)
            sub.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            return sub

        def exec(self, *args, **kwargs):
            return None

    monkeypatch.setattr(main_mod, "QMenu", _Menu)
    win = None
    try:
        win = main_mod.FastPrompter()
        for _ in range(3):
            _APP.processEvents()
        win._initializing_ui = False
        # Must not raise RuntimeError even though every submenu is deleted.
        win.show_temp_menu(0, QPoint(10, 10))
    finally:
        if win is not None:
            win.close()
        for n, original in originals.items():
            setattr(main_mod.FastPrompter, n, original)
        state_mod.get_db_path = original_db
        backup_mod.run_portable_backup = original_backup


def test_show_temp_menu_double_delete_guard(tmp_path, monkeypatch):
    """WA_DeleteOnClose + deleteLater() must not touch a freed QMenu."""
    from PyQt6.QtCore import QCoreApplication, QEvent, QPoint
    from PyQt6.QtWidgets import QMenu

    import fastprompter.core.state as state_mod
    import fastprompter.main as main_mod
    import fastprompter.utils.portable_backup as backup_mod

    original_db = state_mod.get_db_path
    original_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(tmp_path / "menu2.db")
    backup_mod.run_portable_backup = lambda *a, **k: None
    originals = {
        n: getattr(main_mod.FastPrompter, n)
        for n in ("setup_single_instance_server", "register_all_hotkeys",
                  "unregister_all_hotkeys")
    }
    for n in originals:
        setattr(main_mod.FastPrompter, n, lambda self, *a, **k: None)

    class _Menu(QMenu):
        def exec(self, *args, **kwargs):
            # WA_DeleteOnClose behaviour: the popup frees itself on close.
            from PyQt6.QtCore import Qt
            self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
            self.close()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            return None

    monkeypatch.setattr(main_mod, "QMenu", _Menu)
    win = None
    try:
        win = main_mod.FastPrompter()
        for _ in range(3):
            _APP.processEvents()
        win._initializing_ui = False
        win.show_temp_menu(0, QPoint(10, 10))
    finally:
        if win is not None:
            win.close()
        for n, original in originals.items():
            setattr(main_mod.FastPrompter, n, original)
        state_mod.get_db_path = original_db
        backup_mod.run_portable_backup = original_backup
