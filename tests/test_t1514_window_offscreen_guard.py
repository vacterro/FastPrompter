"""T-1514: a window remembered on a monitor that is no longer attached must
come back on the next placement.

The operator's instance kept running with its window at x=-4801 while the
leftmost display started at -1920. The process was healthy, so a second
launch only handed off to the invisible instance and the app looked like it
never started. Placement now clamps the restored frame onto a real screen,
persistence refuses to remember an unreachable position, and a topology
guard re-homes the live window when displays are unplugged or rearranged.
"""

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from PyQt6.QtCore import QRect  # noqa: E402
from PyQt6.QtWidgets import QApplication, QWidget  # noqa: E402

import fastprompter.ui.window_mixin as wm  # noqa: E402


class _TestWindow(wm.WindowMixin):
    """The geometry paths only need a rect, a screen list and mark_dirty."""

    def __init__(self, rect: QRect | None = None):
        self._rect = rect or QRect(0, 0, 960, 600)
        self.data = {}
        self.is_locked = False
        self.dirty = 0

    def geometry(self) -> QRect:
        return self._rect

    def frameGeometry(self) -> QRect:
        return self._rect

    def isVisible(self) -> bool:
        return True

    def isMinimized(self) -> bool:
        return False

    def mark_dirty(self, *args, **kwargs) -> None:
        self.dirty += 1

    def move(self, x: int, y: int) -> None:
        self._rect.moveTo(x, y)


class _RealWindow(wm.WindowMixin, QWidget):
    """A real widget for the paths that resize/move and own a QTimer."""

    def __init__(self, geometry: str = ""):
        super().__init__()
        self.data = {"last_geometry": geometry}
        self.is_locked = False

    def mark_dirty(self, *args, **kwargs) -> None:
        pass


def _unreachable_rect() -> QRect:
    """Far left of every screen, as saved by the operator's instance."""
    left = min(s.availableGeometry().left() for s in QApplication.screens())
    return QRect(left - 4000, 56, 960, 1025)


def test_clamp_position_brings_negative_offscreen_rect_back(qapp):
    target = _unreachable_rect()
    left = min(s.availableGeometry().left() for s in QApplication.screens())
    x, y = wm._clamp_position(target.x(), target.y(), target.width(), target.height())
    assert x >= left
    assert y >= 0
    assert wm._is_reachably_visible(QRect(x, y, target.width(), target.height()))


def test_clamp_position_keeps_onscreen_rect_untouched(qapp):
    screen = QApplication.primaryScreen().availableGeometry()
    x = screen.left() + 10
    y = screen.top() + 10
    assert wm._clamp_position(x, y, 400, 300) == (x, y)


def test_sliver_intersection_is_not_reachable(qapp):
    screen = QApplication.primaryScreen().availableGeometry()
    # 2 px of the frame peek onto the screen; that is not grabbable
    sliver = QRect(screen.left() - 958, screen.top(), 960, 600)
    assert not wm._is_reachably_visible(sliver)


def test_update_last_geometry_refuses_unreachable_position(qapp):
    win = _TestWindow(_unreachable_rect())
    win.data["last_geometry"] = "10,20,30,40"
    win._update_last_geometry()
    assert win.data["last_geometry"] == "10,20,30,40"
    assert win.dirty == 0


def test_update_last_geometry_saves_reachable_position(qapp):
    win = _TestWindow(QRect(40, 50, 960, 600))
    win.data["last_geometry"] = ""
    win._update_last_geometry()
    assert win.data["last_geometry"].startswith("40,50,")
    assert win.dirty == 1


def test_ensure_window_on_screen_moves_only_when_unreachable(qapp):
    win = _TestWindow(_unreachable_rect())
    assert win.ensure_window_on_screen() is True
    assert wm._is_reachably_visible(win.geometry())
    assert win.ensure_window_on_screen() is False

    onscreen = _TestWindow(QRect(20, 30, 400, 300))
    assert onscreen.ensure_window_on_screen() is False
    assert onscreen.geometry() == QRect(20, 30, 400, 300)


def test_install_screen_guard_is_idempotent(qapp):
    win = _RealWindow()
    win.install_screen_guard()
    timer = win._screen_guard_timer
    win.install_screen_guard()
    assert win._screen_guard_timer is timer


def test_place_window_restores_unreachable_geometry_onto_a_screen(qapp):
    target = _unreachable_rect()
    win = _RealWindow(
        f"{target.x()},{target.y()},{target.width()},{target.height()}"
    )
    win.place_window()
    placed = win.frameGeometry()
    assert wm._is_reachably_visible(placed)
    assert placed.x() != target.x()
