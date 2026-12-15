"""Settings determinism and bounded layout (T-1639).

SAIHANDOFF XXI Wave A4 supersedes the T-1205 "no internal scrolling"
override: the embedded Settings panel is bounded against the real viewport,
the tab page scrolls when its content cannot fit, and the editor keeps a
usable area. The same window geometry + same tab must still produce the
same Settings geometry regardless of startup/open/close/resize history.

    uv run pytest tests_smoke/test_settings_compact.py -q
"""

import os
import tempfile
from pathlib import Path

import pytest
from PyQt6.QtCore import QPoint
from PyQt6.QtGui import QFontDatabase
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QScrollArea, QWidget

_tmpdir = tempfile.mkdtemp(prefix="fastprompter_determinism_")


GEOMS = [(1150, 700), (1033, 679), (960, 600), (857, 600)]
EDITOR = 1
TYPOS_TITLE = "Typos"


@pytest.fixture(scope="module", autouse=True)
def _native_fonts():
    # The offscreen Windows plugin has no system font discovery. Load the
    # actual shipped UI font so geometry and screenshots match the desktop.
    fonts = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    for name in ("verdana.ttf", "verdanab.ttf", "verdanai.ttf", "verdanaz.ttf",
                 "consola.ttf", "seguiemj.ttf"):
        path = fonts / name
        if path.exists():
            QFontDatabase.addApplicationFont(str(path))


def _settle(win, width=None, height=None):
    """Run the event loop + the fitter until the layout stops moving."""
    if width is not None:
        win.resize(width, height)
    for _ in range(4):
        QApplication.processEvents()
        win._fit_settings_tabs()
    QTest.qWait(30)
    QApplication.processEvents()
    win._fit_settings_tabs()
    QApplication.processEvents()


def _open_settings(win, width=None, height=None):
    win._ensure_settings_built()
    win.is_locked = False
    win._locked_geometry = None
    win.mini_settings_frame.setVisible(True)
    win.show()
    _settle(win, width, height)


def _close_settings(win):
    win.mini_settings_frame.setVisible(False)
    QApplication.processEvents()


def _unlock(win):
    win.is_locked = False
    win._locked_geometry = None


def _content(win):
    page = win.settings_tabs.currentWidget()
    if isinstance(page, QScrollArea):
        inner = page.widget()
        if inner is not None:
            return inner
    return page


def _capture(win):
    """The geometry contract: tabs, frame, content, deepest group, editor top."""
    content = _content(win)
    groups = content.findChildren(QWidget, "SettingsGroup")
    bottom = max((g.y() + g.height() for g in groups), default=0)
    return (win.settings_tabs.height(),
            win.mini_settings_frame.height(),
            content.height(),
            bottom,
            win.splitter.y())


def _assert_close(a, b, tol=2, ctx=""):
    assert len(a) == len(b) and len(a) == 5
    for i, (x, y) in enumerate(zip(a, b)):
        assert abs(x - y) <= tol, f"{ctx} metric[{i}]: {x} != {y} ({a} vs {b})"


def _assert_no_overlap(win):
    """The bounded panel never overlaps the editor; the editor stays usable."""
    frame = win.mini_settings_frame
    assert frame.geometry().bottom() < win.splitter.y(), (
        frame.geometry(), win.splitter.y())
    assert win.splitter.height() >= 100, (
        "editor area crushed", win.splitter.height())
    ml = win.main_layout
    margins = ml.contentsMargins()
    header_h = ml.itemAt(0).geometry().height()
    needed = (margins.top() + margins.bottom() + ml.spacing() * 2
              + header_h + frame.minimumHeight() + frame.minimumHeight())
    # The frame is always fixed to its bounded height; no unbounded growth.
    assert frame.minimumHeight() == frame.maximumHeight()
    assert frame.height() < win.height(), (frame.height(), win.height(), needed)


def _assert_scroll_contract(win):
    """Content is complete inside its page; overflow is reachable by scroll."""
    page = win.settings_tabs.currentWidget()
    assert isinstance(page, QScrollArea), "tab page must be a scroll viewport"
    content = page.widget()
    assert content is not None
    groups = content.findChildren(QWidget, "SettingsGroup")
    assert groups, "a tab without groups cannot be organised"
    bottom = max(g.y() + g.height() for g in groups)
    assert bottom <= content.height() + 1, (bottom, content.height())
    for g in groups:
        needed = g.heightForWidth(g.width())
        assert g.height() >= needed - 1, (g.text() if hasattr(g, "text") else g,
                                          g.height(), needed)
    sb = page.verticalScrollBar()
    viewport_h = page.viewport().height()
    if content.height() > viewport_h + 1:
        assert sb.maximum() > 0, (content.height(), viewport_h)
        assert sb.maximum() >= content.height() - viewport_h - 2
        # Scroll to the very bottom; the last group must become reachable.
        sb.setValue(sb.maximum())
        QApplication.processEvents()
        last = max(groups, key=lambda g: g.y() + g.height())
        vp = page.viewport()
        top_left = last.mapTo(vp, QPoint(0, 0))
        bottom_y = last.mapTo(vp, QPoint(0, last.height())).y()
        assert bottom_y <= vp.height() + 1 and top_left.y() + last.height() <= vp.height() + 1
        sb.setValue(0)
        QApplication.processEvents()


# ------------------------------------------- bounded panel + scroll viewport

def test_settings_has_scroll_viewports_not_fixed_tall_frame(win):
    _open_settings(win)
    try:
        page = win.settings_tabs.currentWidget()
        assert isinstance(page, QScrollArea)
        assert not hasattr(win, "settings_scroll"), "legacy wrapper back"
        assert win.settings_tabs.parentWidget() is win.mini_settings_frame
        _assert_no_overlap(win)
        _assert_scroll_contract(win)
    finally:
        _close_settings(win)


# ------------------------------------------- B/C/D: every tab fits, accessible

@pytest.mark.parametrize("size", GEOMS)
@pytest.mark.parametrize("tab", range(4))
def test_every_group_fits_inside_its_page(win, size, tab):
    _open_settings(win)
    try:
        win.resize(*size)
        win.settings_tabs.setCurrentIndex(tab)
        _settle(win)
        _assert_scroll_contract(win)
        content = _content(win)
        groups = content.findChildren(QWidget, "SettingsGroup")
        for g in groups:
            origin = g.mapTo(content, QPoint())
            assert origin.x() >= 0 and origin.y() >= 0, (tab, origin)
            assert origin.x() + g.width() <= content.width() + 1, (
                win.settings_tabs.tabText(tab), g)
            assert origin.y() + g.height() <= content.height() + 1, (
                win.settings_tabs.tabText(tab), origin.y() + g.height(),
                content.height())
        _assert_no_overlap(win)
    finally:
        win.mini_settings_frame.setVisible(False)


@pytest.mark.parametrize("tab", range(4))
def test_every_group_reachable_scrolling_at_1033x679(win, tab):
    """Every control is reachable: scroll to the bottom, the last group shows."""
    _open_settings(win, 1033, 679)
    try:
        win.settings_tabs.setCurrentIndex(tab)
        _settle(win)
        _assert_scroll_contract(win)
        _assert_no_overlap(win)
        if tab == EDITOR:
            content = _content(win)
            groups = content.findChildren(QWidget, "SettingsGroup")
            titles = []
            for g in groups:
                labels = g.findChildren(QWidget)
                texts = [w.text() for w in labels
                         if hasattr(w, "text") and w.text()]
                titles.append(" ".join(texts))
            assert any(TYPOS_TITLE in t for t in titles), titles
            typos = next(g for g, t in zip(groups, titles)
                         if TYPOS_TITLE in t)
            assert typos.y() + typos.height() <= content.height() + 1
    finally:
        win.mini_settings_frame.setVisible(False)
        win.resize(1400, 700)


# --------------------------------- determinism: same geometry, same layout

def _lifecycle_path_metrics(win, path):
    """Drive one lifecycle to a final 1033x679 Editor state and measure it."""
    _unlock(win)
    win.settings_tabs.setCurrentIndex(EDITOR)
    if path == "A":            # create/show -> open Settings -> select Editor
        _open_settings(win, 1033, 679)
        win.settings_tabs.setCurrentIndex(EDITOR)
        _settle(win)
    elif path == "B":          # start with Settings already open
        win.mini_settings_frame.setVisible(True)
        win.show()
        QApplication.processEvents()
        win.resize(1033, 679)
        win.settings_tabs.setCurrentIndex(EDITOR)
        _settle(win)
    elif path == "C":          # open -> close -> reopen
        _open_settings(win, 1033, 679)
        _close_settings(win)
        _open_settings(win)
        win.settings_tabs.setCurrentIndex(EDITOR)
        _settle(win)
    elif path == "D":          # tab wander ending back on Editor
        _open_settings(win, 1033, 679)
        for idx in (0, EDITOR, 2, 3, EDITOR):
            win.settings_tabs.setCurrentIndex(idx)
            _settle(win)
    elif path == "E":          # resize wide -> narrow -> target
        _open_settings(win, 1400, 679)
        _settle(win, 800, 679)
        _settle(win, 1033, 679)
        win.settings_tabs.setCurrentIndex(EDITOR)
        _settle(win)
    elif path == "F":          # resize narrow -> wide -> target
        _open_settings(win, 800, 679)
        _settle(win, 1400, 679)
        _settle(win, 1033, 679)
        win.settings_tabs.setCurrentIndex(EDITOR)
        _settle(win)
    else:
        raise AssertionError(f"unknown path {path}")
    metrics = _capture(win)
    _assert_scroll_contract(win)
    _assert_no_overlap(win)
    return metrics


def test_same_geometry_same_settings_layout_after_every_lifecycle(win, fresh_win):
    """The headline regression: history must not change the layout."""
    shared = win
    baselines = {}
    for path in ("A", "C", "D", "E", "F"):
        try:
            baselines[path] = _lifecycle_path_metrics(shared, path)
        finally:
            _close_settings(shared)
            shared.settings_tabs.setCurrentIndex(EDITOR)
            shared.resize(1400, 700)
    # B: a second, untouched window that opens with Settings already visible.
    baselines["B"] = _lifecycle_path_metrics(fresh_win, "B")
    reference = baselines["A"]
    for path in ("B", "C", "D", "E", "F"):
        _assert_close(baselines[path], reference, ctx=f"path {path}")


def test_repeated_open_close_layout_is_stable_and_unclipped(win):
    """20 open/close rounds at 1033x679: same bounded geometry every time."""
    _unlock(win)
    win.settings_tabs.setCurrentIndex(EDITOR)
    win.resize(1033, 679)
    QApplication.processEvents()
    baseline = None
    try:
        for i in range(20):
            _open_settings(win)
            win.settings_tabs.setCurrentIndex(EDITOR)
            _settle(win)
            metrics = _capture(win)
            _assert_scroll_contract(win)
            _assert_no_overlap(win)
            if baseline is None:
                baseline = metrics
            else:
                _assert_close(metrics, baseline, ctx=f"iteration {i}")
            _close_settings(win)
            QApplication.processEvents()
    finally:
        win.resize(1400, 700)


def test_tab_height_follows_content_within_viewport_budget(win):
    """Frame height = min(content at width, viewport budget); deterministic."""
    _open_settings(win, 1033, 679)
    try:
        win.settings_tabs.setCurrentIndex(EDITOR)
        _settle(win)
        editor_frame = win.mini_settings_frame.height()
        win.settings_tabs.setCurrentIndex(2)   # Clock: clearly less content
        _settle(win)
        clock_frame = win.mini_settings_frame.height()
        assert clock_frame < editor_frame, (clock_frame, editor_frame)
        win.settings_tabs.setCurrentIndex(EDITOR)
        _settle(win)
        assert win.mini_settings_frame.height() == editor_frame
        # width reflow: narrower -> FlowLayout wraps more -> frame never shrinks
        _settle(win, 857, 679)
        narrow_frame = win.mini_settings_frame.height()
        assert narrow_frame >= editor_frame, (narrow_frame, editor_frame)
        _settle(win, 1033, 679)
        assert win.mini_settings_frame.height() == editor_frame
    finally:
        _close_settings(win)
        win.resize(1400, 700)


def test_frame_is_bounded_at_small_window_height(win):
    """At 960x600 the Editor panel must stay inside the window (no clipping)."""
    _open_settings(win, 960, 600)
    try:
        win.settings_tabs.setCurrentIndex(EDITOR)
        _settle(win)
        frame = win.mini_settings_frame
        _assert_no_overlap(win)
        _assert_scroll_contract(win)
        assert frame.geometry().bottom() < 600
        assert win.splitter.y() + 100 <= 600
    finally:
        _close_settings(win)
        win.resize(1400, 700)


def test_empty_editor_does_not_leave_blank_header_counters(win):
    saved = win.text_area.toPlainText()
    tokens = win.data.get("show_token_count", "False")
    win.data["show_token_count"] = "True"
    win.resize(1400, 700)
    win.show()
    try:
        win.text_area.setPlainText("A readable line with enough words for tokens")
        win._update_line_count_label()
        win._apply_topbar_visibility()
        assert not win.lbl_line_count.isHidden()
        assert not win.lbl_token_count.isHidden()
        win.text_area.clear()
        win._update_line_count_label()
        win._apply_topbar_visibility()
        assert win.lbl_line_count.isHidden()
        assert win.lbl_token_count.isHidden()
        assert win._counter_sep.isHidden()
        win.text_area.setPlainText("Counters return when text returns")
        win._update_line_count_label()
        assert not win.lbl_line_count.isHidden()
        assert not win.lbl_token_count.isHidden()
    finally:
        win.data["show_token_count"] = tokens
        win.text_area.setPlainText(saved)
        win._update_line_count_label()
        win._apply_topbar_visibility()
