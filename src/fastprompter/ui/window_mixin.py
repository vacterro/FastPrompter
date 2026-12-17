"""Window management mixin for FastPrompter — positioning, visibility, geometry,
AOT, sidebar layout, focus mode, and UI toggle callbacks.

Extracted from main.py Wave 4 of the modularization plan.
Provides WindowMixin class for use as a mixin with FastPrompter QMainWindow.
"""

import ctypes

from PyQt6 import sip
from PyQt6.QtCore import QRect, QTimer
from PyQt6.QtGui import QCursor
from PyQt6.QtWidgets import QApplication

from fastprompter.core.logging import logger
from fastprompter.core.translations import tr
from fastprompter.ui.qt_lifetime import weak_qt_callback

_is_deleted = sip.isdeleted


def _intersection_area(a: QRect, b: QRect) -> int:
    inter = a.intersected(b)
    if inter.isEmpty():
        return 0
    return inter.width() * inter.height()


def _screen_for_rect(rect: QRect):
    """The screen with the largest usable overlap with ``rect``.

    Falls back to the cursor's screen, then the primary screen: a rect that
    covers no display still has to land somewhere the user can see it.
    """
    best, best_area = None, 0
    for screen in QApplication.screens():
        area = _intersection_area(screen.availableGeometry(), rect)
        if area > best_area:
            best, best_area = screen, area
    if best is not None:
        return best
    return QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()


def _clamp_position(x: int, y: int, w: int, h: int) -> tuple[int, int]:
    """Clamp a window's top-left so its ``w x h`` frame sits on a real screen.

    Screen coordinates are signed and a secondary monitor may live at a
    negative x. Only the coordinates actually present are valid targets: a
    remembered position from a monitor that is no longer attached, or a
    cursor coordinate left behind by one, is moved onto the nearest screen.
    """
    screen = _screen_for_rect(QRect(x, y, w, h))
    if screen is None:
        return x, y
    g = screen.availableGeometry()
    max_x = max(g.left(), g.right() - w + 1)
    max_y = max(g.top(), g.bottom() - h + 1)
    return max(g.left(), min(x, max_x)), max(g.top(), min(y, max_y))


def _is_reachably_visible(rect: QRect) -> bool:
    """True when enough of ``rect`` is on a screen for the user to grab it."""
    total = max(1, rect.width() * rect.height())
    for screen in QApplication.screens():
        area = _intersection_area(screen.availableGeometry(), rect)
        # a one-pixel sliver is still invisible in practice
        if area * 4 >= total:
            return True
    return False


class WindowMixin:
    """Mixin providing window positioning, visibility, and always-on-top management.

    Type hints assume these attributes are provided by the FastPrompter
    QMainWindow instance at runtime:
        self.data, self._always_on_top, self._normal_window,
        self.cb_top, self.cb_lock_window, self.cb_lock_cursor,
        self.topmost_timer, self.text_area, self.snippets_section,
        self.is_locked, self._locked_geometry
    """

    def enforce_topmost(self) -> None:
        """Re-apply WS_EX_TOPMOST flag via Win32 SetWindowPos every 2 seconds."""
        if self._always_on_top and not self.isHidden():
            if self._normal_window:
                return
            try:
                HWND_TOPMOST = -1
                SWP_NOSIZE = 1
                SWP_NOMOVE = 2
                ctypes.windll.user32.SetWindowPos(
                    int(self.winId()), HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE
                )
            except Exception:
                logger.exception("Failed to enforce always-on-top")

    def toggle_visibility(self, force_sidebar: bool = False) -> None:
        """Toggle window visibility: show if hidden, bring to front if
        visible-but-unfocused, hide if already focused."""
        if (
            self.isHidden()
            or self.isMinimized()
            or not self.isVisible()
        ):
            if force_sidebar and not self.snippets_section.isVisible():
                self.toggle_sidebar_visibility()
            self.show_window()
        elif force_sidebar:
            self.toggle_sidebar_visibility()
        else:
            if not self.isActiveWindow():
                self.show_window(by_hotkey=True)
            else:
                if hasattr(self, "topmost_timer") and not _is_deleted(self.topmost_timer):
                    self.topmost_timer.stop()
                self.hide_and_save()

    def show_window(self, by_hotkey: bool = False) -> None:
        """Show the window, reposition if lock-to-cursor, re-register hotkeys."""
        # Every deliberate way in lands here: the global hotkey, the tray, a
        # second launch over IPC. It is sticky on purpose — once the user has
        # asked for the window even once, the launch flicker changeEvent
        # guards against is long behind us, and Hide on Click-Out must react
        # to the very next click away instead of sitting out a grace period.
        self._user_summoned = True
        if (
            by_hotkey
            and ((hasattr(self, "cb_lock_cursor") and not _is_deleted(self.cb_lock_cursor) and self.cb_lock_cursor.isChecked())
                 or (not hasattr(self, "cb_lock_cursor") and self.data.get("lock_to_cursor", "False") == "True"))
        ):
            self.place_window()
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.register_all_hotkeys()
        if (
            hasattr(self, "topmost_timer")
            and not _is_deleted(self.topmost_timer)
            and self._always_on_top
        ):
            self.topmost_timer.start(30000)
        self.raise_()
        self.activateWindow()
        self.text_area.setFocus()
        if by_hotkey:
            # activateWindow() is ASYNC on Windows: the window is not active
            # yet when the setFocus above runs, so the caret often did not
            # land in the silo and the first keystroke went nowhere. Re-apply
            # once activation has settled. Guarded because a deferred call
            # into a destroyed widget is an access violation, not an
            # exception (same class as H-406).
            QTimer.singleShot(0, weak_qt_callback(
                self, type(self)._focus_text_silo))

    def _focus_text_silo(self) -> None:
        """Put the caret in the editor. Safe to call from a deferred slot."""
        if _is_deleted(self):
            return
        ta = getattr(self, "text_area", None)
        if ta is None or _is_deleted(ta):
            return
        ta.setFocus()

    def place_window(self) -> None:
        """Restore or calculate window position and size from saved geometry."""
        geo_str = self.data.get("last_geometry", "")

        # 1. First, restore or calculate the size
        if geo_str:
            try:
                _, _, saved_w, saved_h = map(int, geo_str.split(","))
                w, h = max(saved_w, self.minimumWidth()), max(saved_h, self.minimumHeight())
                self.resize(w, h)
            except Exception:
                self.resize(960, 600)
        else:
            self.resize(960, 600)

        QApplication.processEvents()
        fw = self.frameGeometry().width()
        fh = self.frameGeometry().height()

        # 2. Then, determine and set the position
        lock_to_cursor = (
            self.cb_lock_cursor.isChecked()
            if hasattr(self, "cb_lock_cursor") and not _is_deleted(self.cb_lock_cursor)
            else (self.data.get("lock_to_cursor", "False") == "True")
        )
        if lock_to_cursor:
            cp = QCursor.pos()
            x, y = _clamp_position(cp.x() - fw // 2, cp.y() - fh // 2, fw, fh)
            self.move(x, y)
        elif geo_str:
            try:
                saved_x, saved_y, _, _ = map(int, geo_str.split(","))
            except Exception:
                cp = QCursor.pos()
                saved_x, saved_y = cp.x() - fw // 2, cp.y() - fh // 2
            x, y = _clamp_position(saved_x, saved_y, fw, fh)
            self.move(x, y)
        else:
            cp = QCursor.pos()
            x, y = _clamp_position(cp.x() - fw // 2, cp.y() - fh // 2, fw, fh)
            self.move(x, y)

    def ensure_window_on_screen(self) -> bool:
        """Re-home the window when the displays changed underneath it.

        Unplugging a monitor or rearranging them in Windows leaves a window
        at coordinates no current screen covers: the process keeps running
        and a second launch only hands off to it, so the app looks like it
        never starts. Returns True when the window had to be moved.
        """
        if isinstance(self, sip.simplewrapper) and _is_deleted(self):
            return False
        if self.isMinimized():
            return False
        fgeo = self.frameGeometry()
        if _is_reachably_visible(fgeo):
            return False
        x, y = _clamp_position(fgeo.x(), fgeo.y(), fgeo.width(), fgeo.height())
        if (x, y) == (fgeo.x(), fgeo.y()):
            return False
        self.move(x, y)
        if getattr(self, "is_locked", False):
            self._locked_geometry = self.geometry()
        return True

    def install_screen_guard(self) -> None:
        """Watch display topology and bring the window back after changes."""
        app = QApplication.instance()
        if app is None or getattr(self, "_screen_guard_installed", False):
            return
        self._screen_guard_installed = True
        timer = QTimer(self)
        timer.setSingleShot(True)
        timer.setInterval(300)
        timer.timeout.connect(weak_qt_callback(
            self, type(self).ensure_window_on_screen))
        self._screen_guard_timer = timer

        def kick(*_args):
            # Qt emits several signals for one rearrangement; coalesce them
            # so the window is moved once, after the new layout settles.
            if not _is_deleted(timer):
                timer.start()

        def watch(screen):
            try:
                screen.geometryChanged.connect(kick)
                screen.availableGeometryChanged.connect(kick)
            except (RuntimeError, TypeError):
                pass

        def on_screen_added(screen):
            watch(screen)
            kick()

        app.screenAdded.connect(on_screen_added)
        app.screenRemoved.connect(kick)
        for screen in app.screens():
            watch(screen)

    def toggle_aot(self, checked: bool) -> None:
        """Toggle always-on-top using Win32 SetWindowPos or window flags."""
        self.data["always_on_top"] = "True" if checked else "False"
        self.mark_dirty()

        if self._normal_window:
            self.apply_window_flags()
            return

        try:
            hwnd = int(self.winId())
            HWND_TOPMOST = -1
            HWND_NOTOPMOST = -2
            SWP_NOMOVE = 0x0002
            SWP_NOSIZE = 0x0001
            ctypes.windll.user32.SetWindowPos(
                hwnd,
                HWND_TOPMOST if checked else HWND_NOTOPMOST,
                0,
                0,
                0,
                0,
                SWP_NOMOVE | SWP_NOSIZE,
            )
        except Exception:
            logger.exception("Failed to toggle always-on-top")
        # Only poll when AOT is on
        if hasattr(self, "topmost_timer") and not _is_deleted(self.topmost_timer):
            if checked:
                self.topmost_timer.start(30000)
            else:
                self.topmost_timer.stop()

    def _update_last_geometry(self) -> None:
        """Save current window geometry to data for persistence."""
        if getattr(self, "is_locked", False):
            return
        if not self.isVisible() or self.isMinimized():
            return

        geo = self.geometry()
        fgeo = self.frameGeometry()
        # A position no screen covers must never become the remembered one:
        # it would restore into the same invisible spot on every launch.
        if not _is_reachably_visible(fgeo):
            return
        x, y, w, h = fgeo.x(), fgeo.y(), geo.width(), geo.height()

        if (
            (hasattr(self, "cb_lock_cursor") and not _is_deleted(self.cb_lock_cursor) and self.cb_lock_cursor.isChecked())
            or (not hasattr(self, "cb_lock_cursor") and self.data.get("lock_to_cursor", "False") == "True")
        ):
            old_geo = self.data.get("last_geometry", "")
            if old_geo:
                try:
                    ox, oy, _, _ = map(int, old_geo.split(","))
                    x, y = ox, oy
                except Exception:
                    logger.exception("Failed to parse last_geometry")

        new_geo = f"{x},{y},{w},{h}"
        if self.data.get("last_geometry", "") != new_geo:
            self.data["last_geometry"] = new_geo
            self.mark_dirty()

    def set_lock_state(self, checked: bool) -> None:
        """Lock/unlock window size by setting min and max size to current geometry."""
        self.is_locked = bool(checked)
        self.data["window_locked"] = "True" if checked else "False"
        self._locked_geometry = self.geometry()
        if checked:
            self.setMinimumSize(self.size())
            self.setMaximumSize(self.size())
        else:
            self.setMinimumSize(480, 320)
            self.setMaximumSize(16777215, 16777215)
        self.mark_dirty()

    def toggle_lock(self) -> None:
        """Toggle lock state via the lock checkbox."""
        cb = getattr(self, "cb_lock_window", None)
        if cb is not None and not _is_deleted(cb):
            cb.setChecked(not cb.isChecked())
        else:
            self.set_lock_state(self.data.get("window_locked", "False") != "True")

    def toggle_always_on_top(self) -> None:
        """Toggle always-on-top via the AOT checkbox."""
        cb = getattr(self, "cb_top", None)
        if cb is not None and not _is_deleted(cb):
            cb.setChecked(not cb.isChecked())
        else:
            self.toggle_aot(self.data.get("always_on_top", "True") != "True")

    # --- Sidebar / layout management ---

    def toggle_sidebar_visibility(self) -> None:
        """Toggle sidebar panel visibility.

        Panes are located by identity. This used to assume the sidebar was
        pane 1 when it sat on the right and pane 0 otherwise; the files dock
        added a third pane, so on the right that index pointed at the CENTRE
        and the hamburger grew the sidebar instead of hiding it.
        """
        # T-1469: collapse is an EXPLICIT command with its own persisted
        # state, not a zero written into the ordinary width setting. The
        # shared lifecycle keeps the last usable width for reopening.
        lifecycle = getattr(self, "_set_sidebar_collapsed", None)
        if lifecycle is None:
            return
        currently_visible = getattr(self, "sidebar_visible", True)
        self.play_sound("sidebar")
        # `sidebar_visible` is the EXPANDED state; the lifecycle takes the
        # requested COLLAPSED state. Passing its inverse made the first click
        # expand an already-expanded sidebar and the hamburger never hid it.
        lifecycle(bool(currently_visible))
        btn = getattr(self, "btn_sidebar_toggle", None)
        if btn is not None and btn.isCheckable():
            btn.setChecked(bool(getattr(self, "sidebar_visible", True)))

    def cycle_focus_mode(self) -> None:
        """What Ctrl+D does. Three stages:

        1st press  Zen: header, footer, search and sidebar go away.
        2nd press  Solo: every OTHER window on the desktop is minimised too.
        3rd press  back to normal — and so is anything that takes the window
                   away (click-out, minimise, tray, hotkey hide), because a
                   desktop left swept clean by an app you are no longer
                   looking at is the worst possible outcome here.

        Kept separate from toggle_focus_mode on purpose. That one is the
        plain two-state switch a dozen callers already use, and folding the
        stages into it made "toggle twice" mean "sweep the desktop" for every
        one of them.
        """
        if getattr(self, "zen_solo", False):
            self.exit_zen_solo()
            self.toggle_focus_mode()        # third press leaves Zen as well
            return
        if getattr(self, "focus_mode", False):
            self._enter_zen_solo()
            return
        self.toggle_focus_mode()

    def toggle_focus_mode(self) -> None:
        """Zen on/off: hide header, settings, sidebar and search."""
        if getattr(self, "zen_solo", False):
            self.exit_zen_solo()
        self.focus_mode = not getattr(self, "focus_mode", False)

        if self.focus_mode:
            self._pre_focus_header = self.header_widget.isVisible()
            self._pre_focus_mini = self.mini_settings_frame.isVisible()
            self._pre_focus_sizes = self.splitter.sizes()
            self._pre_focus_search = self.search_frame.isVisible()
            self._pre_focus_sidebar = getattr(self, "sidebar_visible", True)
            # A pane that is only sized to 0 is clamped back to its minimum by
            # a non-collapsible splitter, so Zen kept a 180px sidebar on
            # screen. Hide the side panes, then restore exactly the ones that
            # were not explicitly hidden before Zen.
            self._pre_focus_panels = []
            for panel in (getattr(self, "left_panel", None),
                          getattr(self, "files_dock", None)):
                if panel is None or self.splitter.indexOf(panel) < 0:
                    continue
                self._pre_focus_panels.append((panel, panel.isHidden()))
                panel.setVisible(False)

            self.header_widget.setVisible(False)
            self.mini_settings_frame.setVisible(False)
            self.search_frame.setVisible(False)
            # by identity, not by a 2-element list: with the files dock the
            # splitter has three panes and a short list left the extra one
            # untouched, so Zen mode kept a sidebar on screen
            zen = [0] * self.splitter.count()
            centre = self.splitter.indexOf(self.center_panel)
            if 0 <= centre < len(zen):
                zen[centre] = self.width()
            self.splitter.setSizes(zen)
            self.sidebar_visible = False
            self.btn_sidebar_toggle.setChecked(False)
            if hasattr(self, "btn_focus_toggle"):
                self.btn_focus_toggle.setChecked(True)
        else:
            self.header_widget.setVisible(self._pre_focus_header)
            self.mini_settings_frame.setVisible(self._pre_focus_mini)
            self.search_frame.setVisible(self._pre_focus_search)
            for panel, was_hidden in getattr(self, "_pre_focus_panels", []):
                panel.setVisible(not was_hidden)
            self._pre_focus_panels = []
            self.sidebar_visible = getattr(self, "_pre_focus_sidebar", True)
            self.btn_sidebar_toggle.setChecked(self.sidebar_visible)
            self.splitter.setSizes(self._pre_focus_sizes)

    def _own_hwnds(self):
        """Every window id this app owns, so Zen never minimises itself."""
        from PyQt6.QtWidgets import QApplication
        out = []
        for w in [self] + list(QApplication.topLevelWidgets()):
            try:
                wid = int(w.winId())
            except Exception:
                # a window being torn down has no id; skipping it is right,
                # but say so — this list decides what Zen solo may minimise
                logger.debug("zen: window without an id, skipped", exc_info=True)
                continue
            if wid:
                out.append(wid)
        return out

    def _enter_zen_solo(self) -> None:
        import time as _t

        from fastprompter.ui import zen_desktop
        self._zen_minimised = zen_desktop.minimise_others(self._own_hwnds())
        self.zen_solo = True
        # minimising other windows churns the foreground, and one of those
        # transient deactivations would otherwise undo solo the instant it
        # started. Ignore deactivations for a moment after entering.
        self._zen_solo_at = _t.time()
        # Windows hands the foreground to whatever it un-minimised last, so
        # take it back explicitly — the point of solo is being the only thing
        # in front of the user.
        self.raise_()
        self.activateWindow()

    def exit_zen_solo(self, grace: bool = False) -> None:
        """Put the desktop back. Safe to call when solo was never entered."""
        if not getattr(self, "zen_solo", False):
            return
        if grace:
            import time as _t
            if _t.time() - getattr(self, "_zen_solo_at", 0.0) < 1.0:
                return
        from fastprompter.ui import zen_desktop
        self.zen_solo = False
        zen_desktop.restore(getattr(self, "_zen_minimised", []))
        self._zen_minimised = []
        
        # Windows hands the foreground to whatever it un-minimised last, so
        # take it back explicitly — the user was just looking at FastPrompter.
        self.raise_()
        self.activateWindow()

    def toggle_sidebar_position(self, checked: bool) -> None:
        """Toggle sidebar between left and right."""
        self.data["sidebar_right"] = "True" if checked else "False"
        self.apply_sidebar_position()
        self.mark_dirty()

    def reset_ui_layout(self, confirm=True):
        """Put every layout choice back to its default."""
        self.play_sound("reset")
        if confirm:
            from PyQt6.QtWidgets import QMessageBox
            answer = QMessageBox.question(
                self, tr("Reset UI Layout", getattr(self, "_current_lang", "EN")),
                tr("Reset the toolbar, sidebar and window size to defaults?\n"
                   "Your text, snippets and silos are not touched.",
                   getattr(self, "_current_lang", "EN")),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return False

        # Deep-copy the shipped layout defaults instead of re-hardcoding them
        # (CORE-004): this keeps Reset in lockstep with DEFAULT_PROFILE and
        # never leaves the structured splitter keys as "" (which the splitter
        # restore cannot consume).
        import copy as _copy

        from fastprompter.core.default_profile import DEFAULT_PROFILE as _DP
        self.data["toolbar_order"] = _copy.deepcopy(_DP.get("toolbar_order", ""))
        self.data["topbar_visibility"] = _copy.deepcopy(
            _DP.get("topbar_visibility", {}))
        self.data["splitter_sizes_left"] = _copy.deepcopy(
            _DP.get("splitter_sizes_left") or [])
        self.data["splitter_sizes_right"] = _copy.deepcopy(
            _DP.get("splitter_sizes_right") or [])
        self.data["sidebar_right"] = str(_DP.get("sidebar_right", "False"))
        self.set_setting("sidebar_collapsed", str(_DP.get("sidebar_collapsed", "False")))
        self.set_setting("sidebar_last_expanded_width",
                         _DP.get("sidebar_last_expanded_width", 258))
        self.data["ui_scale"] = _DP.get("ui_scale", "1.00")
        self.data["button_scale"] = _DP.get("button_scale", "1.00")
        self.data["last_geometry"] = ""

        self.sidebar_visible = True
        if hasattr(self, "btn_sidebar_toggle"):
            self.btn_sidebar_toggle.setChecked(True)
        if hasattr(self, "apply_toolbar_order"):
            self.apply_toolbar_order()
        if hasattr(self, "_apply_topbar_visibility"):
            self._apply_topbar_visibility()
        self.apply_sidebar_position()
        self._sync_layout_controls()
        if hasattr(self, "apply_scaled_ui"):
            self.apply_scaled_ui()
        if not self.isMaximized():
            self.adjustSize()
        self.mark_dirty()
        return True

    def _sync_layout_controls(self) -> None:
        """Make the Settings controls agree with the layout data.

        Resetting the layout changed `data` and re-laid the window, but the
        checkboxes still showed the old choice - so "Sidebar Right" stayed
        ticked next to a sidebar that had moved left, and the next click on
        it toggled from the wrong state. Signals are blocked because these
        controls write back to the same keys when they change.
        """
        cb = getattr(self, "cb_sidebar", None)
        if cb is not None and not sip.isdeleted(cb):
            cb.blockSignals(True)
            cb.setChecked(self.data.get("sidebar_right", "False") == "True")
            cb.blockSignals(False)

        scale_spin = getattr(self, "scale_spin", None)
        if scale_spin is not None and not sip.isdeleted(scale_spin):
            pct = int(round(self._ui_scale * 100))
            if scale_spin.value() != pct:
                scale_spin.blockSignals(True)
                try:
                    scale_spin.setValue(pct)
                finally:
                    scale_spin.blockSignals(False)
        sidebar_spin = getattr(self, "sidebar_font_spin", None)
        if sidebar_spin is not None and not sip.isdeleted(sidebar_spin):
            size = int(getattr(self, "_sidebar_font_size", 10))
            if sidebar_spin.value() != size:
                sidebar_spin.blockSignals(True)
                try:
                    sidebar_spin.setValue(size)
                finally:
                    sidebar_spin.blockSignals(False)
        legacy_btn = getattr(self, "btn_button_scale", None)
        if (legacy_btn is not None and not sip.isdeleted(legacy_btn)
                and scale_spin is None):
            try:
                legacy_btn.setText(
                    f"UI Scale: {int(round(self._ui_scale * 100))}%")
            except Exception:
                pass

    def _place_sidebar_toggle(self, is_right: bool) -> None:
        """Keep the hamburger on the same side as the sidebar it opens.

        It used to be pinned to the far left of the header, so with the
        sidebar on the right the button sat at the opposite edge from the
        thing it toggles.
        """
        btn = getattr(self, "btn_sidebar_toggle", None)
        layout = getattr(self, "header_layout", None)
        if btn is None or layout is None:
            return
        layout.removeWidget(btn)
        if is_right:
            layout.addWidget(btn)
        else:
            layout.insertWidget(0, btn)

    def apply_sidebar_position(self) -> None:
        """Layout sidebar on the left or right based on _sidebar_right."""
        is_right = self._sidebar_right
        self._place_sidebar_toggle(is_right)
        # The files dock always takes the side the silo sidebar does not, so
        # the two never fight over an edge: sidebar right -> files left.
        dock = getattr(self, "files_dock", None)
        if is_right:
            if dock is not None:
                self.splitter.insertWidget(0, dock)
            self.splitter.insertWidget(1 if dock is not None else 0, self.center_panel)
            self.splitter.insertWidget(2 if dock is not None else 1, self.left_panel)
        else:
            self.splitter.insertWidget(0, self.left_panel)
            self.splitter.insertWidget(1, self.center_panel)
            if dock is not None:
                self.splitter.insertWidget(2, dock)
        # T-1470: collapsibility has ONE policy. The old per-child
        # `setCollapsible(sidebar, True)` overrode setChildrenCollapsible(False)
        # and let an ordinary drag hide the silo sidebar. Collapse is an
        # explicit command (_set_sidebar_collapsed) that HIDES the panel;
        # an ordinary drag can only shrink it down to the minimum width.
        for idx in range(self.splitter.count()):
            self.splitter.setCollapsible(idx, False)
        self.left_panel.setMinimumWidth(self._sidebar_min_width())

        key = "splitter_sizes_right" if is_right else "splitter_sizes_left"
        raw_sizes = self.data.get(key)
        if isinstance(raw_sizes, str):
            import ast
            try:
                raw_sizes = ast.literal_eval(raw_sizes)
            except Exception:
                logger.debug("unreadable splitter sizes %r, using defaults",
                             raw_sizes, exc_info=True)
                raw_sizes = [0, 0]

        # panes are read back by identity, not by a hardcoded index: the
        # files dock made "sidebar is pane 0 or 1" wrong in both directions
        sidebar_idx = self.splitter.indexOf(self.left_panel)
        center_idx = self.splitter.indexOf(self.center_panel)
        count = self.splitter.count()

        # T-1470: collapse is an explicit persisted boolean, NOT a zero-width
        # accident. Older builds stored the last width in `_last_sidebar_width`
        # and wrote the zero into the ordinary size list; migrate that once.
        last_width = self.data.get("sidebar_last_expanded_width")
        if last_width in (None, "", 0, "0", False):
            old = self.data.get("_last_sidebar_width")
            if old not in (None, "", 0, "0", False):
                last_width = old
                self.data["sidebar_last_expanded_width"] = old
        try:
            last_width = max(self._sidebar_min_width(), int(last_width))
        except (TypeError, ValueError):
            last_width = max(self._sidebar_min_width(), 130)
        collapsed = str(self.data.get("sidebar_collapsed", "False")).lower() in (
            "true", "1", "yes")

        try:
            sizes = [int(x) for x in raw_sizes] if raw_sizes else []
            if len(sizes) < count:
                sizes += [0] * (count - len(sizes))
            sizes = sizes[:count]
            if not collapsed and sizes[sidebar_idx] >= self._sidebar_min_width():
                self.data["sidebar_last_expanded_width"] = sizes[sidebar_idx]
            if sum(sizes) > 0:
                # If sidebar somehow captured >80% of space and center is tiny, reset to prevent getting stuck
                if sizes[sidebar_idx] > self.width() * 0.8 and sizes[center_idx] < 200:
                    sizes = [0] * count
        except (ValueError, TypeError):
            sizes = [0] * count

        if sum(sizes) == 0:
            sizes = [0] * count
            sizes[sidebar_idx] = last_width
            sizes[center_idx] = max(200, self.width() - last_width)
        # A collapsed sidebar is HIDDEN, not squeezed to a width Qt clamps to
        # the minimum. Hidden panes report zero in splitter.sizes() and their
        # space belongs to the centre; showing one restores its width.
        self.left_panel.setVisible(not collapsed)
        # A hidden pane must not reserve its visible minimum: on a restart
        # before the window is shown QSplitter would hand it minWidth and the
        # collapsed sidebar came back 120px wide until the first show/resize.
        self.left_panel.setMinimumWidth(0 if collapsed else self._sidebar_min_width())
        if collapsed:
            if sizes[sidebar_idx] < self._sidebar_min_width():
                sizes[sidebar_idx] = last_width
            sizes[center_idx] += sizes[sidebar_idx]
            sizes[sidebar_idx] = 0
        elif sizes[sidebar_idx] < self._sidebar_min_width():
            sizes[sidebar_idx] = last_width
        self.splitter.setSizes(sizes)

        # A saved size list predates the dock (or was saved for the other
        # side), so the dock lands at 0 width and looks like it vanished when
        # the sidebar is flipped. Give it its width back if it is open.
        if (dock is not None and not dock.isHidden()
                and hasattr(self, "_show_files_dock")):
            self._show_files_dock(True)

        # a sidebar the user collapsed stays collapsed across a restart, so
        # the toggle button has to agree with the PERSISTED INTENT, not with
        # a zero that a drag happened to write
        self.sidebar_visible = not collapsed
        btn = getattr(self, "btn_sidebar_toggle", None)
        if btn is not None and btn.isCheckable():
            btn.setChecked(self.sidebar_visible)
        try:
            self._saved_sidebar_size = max(
                60, int(self.data.get("saved_sidebar_size", 130)))
        except (TypeError, ValueError):
            self._saved_sidebar_size = 130

    def toggle_mini_settings(self) -> None:
        """Toggle the mini settings footer frame.

        The sound belongs to the ACTION, not to the key: the ⚙ header buttons
        connect straight to this method, so a sound attached only to the
        ``hk_settings`` shortcut left both buttons silent while Alt+` spoke.
        ``HOTKEY_SOUND_SELF`` carries the matching half — the shortcut must not
        add its own event on top of this one.
        """
        try:
            self.play_sound("settings")
        except Exception:
            logger.debug("settings toggle sound failed", exc_info=True)
        was_visible = self.mini_settings_frame.isVisible()
        if not was_visible and hasattr(self, "_ensure_settings_built"):
            self._ensure_settings_built()
        # Opening the panel lazy-builds a screenful of widgets and re-fits the
        # window; on Windows that transient can hand the foreground away for a
        # frame, and the main window's own hide-on-click-out (changeEvent) then
        # reads it as the user clicking away — the window drops to the back of
        # the z-order or hides outright the instant Settings opens. The ~30
        # dialog sites already fence this with a counted focus lock; the
        # embedded panel had none. Take one for the build/show transient and
        # re-assert the front, without permanently disabling click-out.
        if not was_visible and hasattr(self, "_increment_focus_lock"):
            self._increment_focus_lock()
            QTimer.singleShot(300, weak_qt_callback(
                self, lambda w: w._decrement_focus_lock()))
        self.mini_settings_frame.setVisible(not was_visible)
        if not was_visible and hasattr(self, "_fit_settings_tabs"):
            self._fit_settings_tabs()
            # _fit_settings_tabs already schedules its own deferred refit
            # once the frame is visible; do not schedule a second one.
            if hasattr(self, "_bring_to_front"):
                QTimer.singleShot(0, weak_qt_callback(
                    self, type(self)._bring_to_front))
        self.data["hide_extra"] = "True" if was_visible else "False"
        self.mark_dirty()

    # --- Simple toggle callbacks ---

    def on_hide_shortkeys_toggled(self, checked: bool) -> None:
        """Toggle display of shortcut key labels on snippet buttons."""
        self.data["hide_shortkeys"] = "True" if checked else "False"
        self.mark_dirty()
        self.refresh_snippets_panel()

    def on_lock_cursor_toggled(self, checked: bool) -> None:
        """Toggle lock-to-cursor (window opens at cursor on hotkey)."""
        self.data["lock_to_cursor"] = "True" if checked else "False"
        self.mark_dirty()
        self.refresh_snippets_panel()

    def on_silo_remember_scroll_toggled(self, checked: bool) -> None:
        """Toggle per-silo cursor/scroll memory across silo switches."""
        self.data["silo_remember_scroll"] = "True" if checked else "False"
        self.mark_dirty()
