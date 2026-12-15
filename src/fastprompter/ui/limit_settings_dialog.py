"""Dedicated settings window for AI quota gauges, sources, and alerts."""

from __future__ import annotations

from PyQt6 import sip
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from fastprompter.core import sound_library
from fastprompter.core.translations import tr
from fastprompter.core.usage_limits.cli_tools import (
    INSTALLERS,
    install_status,
    launch_installer,
)
from fastprompter.core.usage_limits.model import (
    FIVE_HOUR,
    MONTHLY,
    WEEKLY,
    base_key,
)
from fastprompter.core.usage_limits.notifications import (
    normalized_rule,
    notification_key,
)
from fastprompter.ui.limit_account_selector import (
    LimitAccountSelector,
    account_display_name,
    visible_quota_accounts,
)
from fastprompter.ui.limit_colors import (
    ROLES,
    resolve_hex,
)
from fastprompter.ui.limit_colors import (
    SETTING_KEY as COLOR_SETTING_KEY,
)
from fastprompter.ui.limit_colors import (
    overrides as color_overrides,
)
from fastprompter.ui.limit_overview import LimitOverview


def literal_label(text: str) -> str:
    """A label string whose ``&`` is punctuation, not an accelerator.

    Qt reads ``&x`` in a button, checkbox or tab title as a mnemonic and
    underlines the ``x``, so a translated conjunction such as "Gauges &
    accounts" renders as a broken Alt accelerator. Doubling is Qt's own
    spelling for a literal ampersand and costs nothing at paint time.

    ponytail: doubles a pre-escaped ``&&`` as well. No shipped translation
    contains one; widen to a regex if a locale ever needs a real mnemonic.
    """
    return text.replace("&", "&&")


def plain_text_label(label) -> None:
    """Make a label render data literally instead of as markup.

    The account summaries interpolate names, badges and home paths that the
    operator — or a control plane running on another machine — chose. Under
    QLabel's default AutoText a ``<`` in one of those opens rich text and an
    ``&`` becomes a mnemonic underline. PlainText is the native answer: the
    string is drawn exactly as given.
    """
    if label is not None:
        label.setTextFormat(Qt.TextFormat.PlainText)


def _request_limit_sound(manager, kind, key, ref, volume, *, preview=False):
    """One attributable AI-limit request through the existing sound owner."""
    from fastprompter.core.logging import logger
    from fastprompter.core.sound_manager import get_sound_file_for_event

    resolved_ref = ref[len("file:"):] if str(ref).startswith("file:") else None
    sounds_dir = getattr(manager, "_sounds_dir", None)
    if resolved_ref is None and sounds_dir:
        try:
            resolved_ref = get_sound_file_for_event(ref, manager._data, sounds_dir)
        except Exception:
            resolved_ref = None
    outcome = "ERROR"
    try:
        result = (manager.preview_sound_ref(ref, volume) if preview
                  else manager.play_sound_ref(ref, volume))
        outcome = "REQUEST_ACCEPTED" if result else "NOT_STARTED"
        return result
    finally:
        # One line per alert/Test request, never per UI refresh. The existing
        # SoundManager diagnostic ring carries the transport outcome when a
        # request reached it; this line also covers missing refs and errors.
        logger.info(
            "ai_limit_audio domain=%s rule_key=%s stored_ref=%r "
            "resolved_ref=%r volume=%r playback_outcome=%s",
            kind, key, ref, resolved_ref, volume, outcome,
        )


def _window_name(window) -> str:
    """Human window name, prefixed by its quota pool when there is one.

    An account with several independent pools (Antigravity bills Gemini models
    and Claude/GPT models separately) reports two windows that are both "7
    days"; without the pool name the alert sections would be indistinguishable.
    """
    key = base_key(window.key)
    pool = getattr(window, "group_label", "") or ""
    if pool.strip().lower() in ("pool 1", "pool1") and "antigravity" in str(getattr(window, "key", "")).lower():
        pool = "Gemini Models"
    elif pool.strip().lower() in ("pool 2", "pool2") and "antigravity" in str(getattr(window, "key", "")).lower():
        pool = "Claude and GPT models"
    prefix = f"{pool} · " if pool else ""
    if key == FIVE_HOUR:
        return f"{prefix}" + tr("5 hours")
    if key == WEEKLY:
        return f"{prefix}" + tr("7 days")
    if key == MONTHLY:
        return f"{prefix}" + tr("30 days")
    if key == "spend_limit":
        return f"{prefix}" + tr("spend limit")
    if key == "quota":
        return f"{prefix}" + tr("quota")
    if key == "daily_amount":
        return f"{prefix}{tr('Daily')} {tr('hours')}"
    if key in ("plan_day", "free_day"):
        return f"{prefix}" + tr("Daily")
    if key == "plan_five_day":
        return f"{prefix}5 " + tr("days")
    if key == "free_week":
        return f"{prefix}" + tr("7 days")
    if key in ("plan_month", "free_month"):
        return f"{prefix}" + tr("30 days")
    mins = window.duration_minutes
    if isinstance(mins, (int, float)) and mins > 0:
        if mins < 1440:
            return f"{prefix}{int(mins / 60)} " + tr("hours")
        return f"{prefix}{int(mins / 1440)} " + tr("days")
    return f"{prefix}{key}"


def _desktop_window_name(key: str) -> str:
    """Window label from a bare key (no UsageWindow to read a duration from)."""
    return {FIVE_HOUR: "5h", WEEKLY: "7d", MONTHLY: "30d",
            "daily_amount": "Daily Hours",
            "plan_day": "Daily", "free_day": "Daily",
            "plan_five_day": "5d", "free_week": "7d",
            "plan_month": "30d", "free_month": "30d",
            "spend_limit": tr("spend"), "quota": tr("quota")}.get(
                base_key(key), tr("window"))


def _home_kind_label(kind: str) -> str:
    """How a Claude home was found, as a word rather than a source_kind.

    `AccountRef.source_kind` is an identifier -- "auto_sibling",
    "desktop_only". The settings rows painted it straight into the label, so a
    non-English user read an internal token where a description belonged. Same
    reasoning as `_win_label`: a kind this table does not know must not leak.
    """
    return {"config_dir": tr("config folder"), "config_file": tr("config file"),
            "desktop_only": tr("desktop only"), "configured": tr("configured"),
            "auto_sibling": tr("auto sibling")}.get(kind, tr("home"))


class LazySoundCombo(QComboBox):
    """A sound picker that fills its popup when it is first opened.

    Every alert row has a sound picker, and the inventory is ~530 entries.
    Filling them all while the dialog is constructed cost ~8 ms each across
    38 rows — measured as most of the 7 s "AI Limit Settings opens slowly"
    report. The row needs only the CURRENT selection up front; the rest of
    the list is only ever looked at by a user who opens the popup.

    Behaviour contract preserved: ``currentData()``/``findData()`` answer for
    the selected rule ref before the popup was ever opened, and a test or a
    caller can call ``ensure_populated()`` to force the full list.
    """

    def __init__(self, items_provider, selected_ref="", parent=None):
        super().__init__(parent)
        self._items_provider = items_provider
        self._populated = False
        self._selected_ref = selected_ref
        self._show_placeholder()

    def _show_placeholder(self) -> None:
        """The one entry the row displays until the full list is needed."""
        label = self._label_for(self._selected_ref)
        self.blockSignals(True)
        try:
            self.clear()
            self.addItem(label, self._selected_ref)
            self.setCurrentIndex(0)
        finally:
            self.blockSignals(False)

    def _label_for(self, ref: str) -> str:
        try:
            for text, value in self._items_provider():
                if value == ref:
                    return text
        except Exception:
            pass
        return ref or ""

    def ensure_populated(self) -> None:
        """Fill the full inventory once, keeping the current selection."""
        if self._populated:
            return
        current = self.currentData()
        if current is None:
            current = self._selected_ref
        try:
            items = list(self._items_provider())
        except Exception:
            items = []
        self.blockSignals(True)
        try:
            self.clear()
            for text, ref in items:
                self.addItem(text, ref)
            index = self.findData(current)
            if index < 0:
                self.addItem(str(current or ""), current)
                index = self.count() - 1
            self.setCurrentIndex(index)
        finally:
            self.blockSignals(False)
        self._populated = True

    def showPopup(self) -> None:                       # noqa: N802 (Qt name)
        self.ensure_populated()
        super().showPopup()


class LimitSettingsDialog(QDialog):
    def __init__(self, main_win):
        super().__init__(main_win)
        self.main_win = main_win
        self.data = main_win.data
        self.service = main_win.limit_service
        self._suppress_preview = True
        self.setWindowTitle(tr('AI Limit Settings'))
        self.setWindowFlags(
            self.windowFlags() | Qt.WindowType.WindowMinMaxButtonsHint
        )
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setSizeGripEnabled(True)
        self.setMinimumSize(560, 360)

        saved_geom = self.data.get("limit_settings_geometry") if isinstance(self.data, dict) else None
        restored = False
        if saved_geom and isinstance(saved_geom, str):
            try:
                restored = bool(self.restoreGeometry(bytes.fromhex(saved_geom)))
            except Exception:
                restored = False
        if not restored:
            self.resize(740, 520)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(3, 3, 3, 3)
        outer.setSpacing(3)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs)
        # T-1639: only the visible Limits page is constructed up front. The
        # other four pages (the alert rows in particular, which create 20+
        # widgets per account/window and used to dominate the open cost) are
        # built on first activation. Tab titles exist from the start so the
        # tab bar never jumps or reorders.
        self._tab_titles = (
            tr('Limits'),
            literal_label(tr('Gauges & accounts')),
            tr('Notifications'),
            tr('Colours'),
            tr('Sources'),
        )
        self._tab_builders = (
            self._build_overview_tab,
            self._build_gauges_tab,
            self._build_alerts_tab,
            self._build_colors_tab,
            self._build_sources_tab,
        )
        self._built_tabs: set = set()
        for _title in self._tab_titles:
            self.tabs.addTab(QWidget(), _title)
        self.tabs.currentChanged.connect(self._ensure_tab_built)
        self._ensure_tab_built(0)

        # Unified bottom action bar: refresh, banked reset activation, status, and Close
        bottom_bar = QHBoxLayout()
        bottom_bar.setContentsMargins(4, 2, 14, 2)
        bottom_bar.setSpacing(6)

        self.btn_refresh = QPushButton(tr('Refresh limits now'))
        self.btn_refresh.setToolTip(tr('Probe every account again (same as a sweep)'))
        self.btn_refresh.clicked.connect(self._refresh_now)
        bottom_bar.addWidget(self.btn_refresh)

        self.btn_activate_reset = QPushButton(tr('Activate reset'))
        self.btn_activate_reset.setToolTip(tr('Consume 1 banked reset credit to refill quota'))
        self.btn_activate_reset.clicked.connect(self._activate_first_banked_reset)
        self.btn_activate_reset.hide()
        bottom_bar.addWidget(self.btn_activate_reset)

        self.lbl_overview_status = QLabel("")
        self._hint_style(self.lbl_overview_status)
        bottom_bar.addWidget(self.lbl_overview_status)

        self.lbl_hidden_banked = QLabel("")
        self.lbl_hidden_banked.setStyleSheet(
            "color: #4FB6A8; font-size: 10px; font-weight: bold;")
        self.lbl_hidden_banked.setWordWrap(True)
        self.lbl_hidden_banked.hide()
        bottom_bar.addWidget(self.lbl_hidden_banked)

        bottom_bar.addStretch(1)

        self.btn_close = QPushButton(tr('Close'))
        self.btn_close.setFixedWidth(70)
        self.btn_close.clicked.connect(self.reject)
        bottom_bar.addWidget(self.btn_close)

        outer.addLayout(bottom_bar)
        self._refresh_overview_status()

        # A manual/automatic sweep can discover a plan-specific window (for
        # example Codex Free monthly). Rebuild alert rows on the GUI thread.
        main_win.limit_gauges._result_ready.connect(self._limits_updated)
        # Periodic sync timer to keep reset countdowns, status, and overview live
        self._sync_timer = QTimer(self)
        self._sync_timer.setInterval(1000)
        self._sync_timer.timeout.connect(self._tick_sync)
        self._sync_timer.start()
        # Combos are populated above; arm live preview only once that is done,
        # so a rebuild's programmatic setCurrentIndex never plays a sound.
        self._suppress_preview = False

    def _ensure_tab_built(self, index):
        """Build one settings page the first time it becomes visible."""
        if index < 0 or index >= len(self._tab_builders):
            return
        if index in self._built_tabs or sip.isdeleted(self):
            return
        self._built_tabs.add(index)
        main_win = getattr(self, "main_win", None)
        suspend = getattr(main_win, "_suspend_app_event_filters", None)
        removed = suspend() if callable(suspend) else None
        try:
            self._tab_builders[index]()
        except Exception:
            self._built_tabs.discard(index)
            raise
        finally:
            restore = getattr(main_win, "_restore_app_event_filters", None)
            if removed is not None and callable(restore):
                restore(removed)

    def _install_tab_page(self, index, page):
        """Swap the placeholder at ``index`` for the real page."""
        current = self.tabs.currentIndex()
        self.tabs.blockSignals(True)
        try:
            self.tabs.removeTab(index)
            self.tabs.insertTab(index, page, self._tab_titles[index])
            if current >= 0:
                self.tabs.setCurrentIndex(current)
        finally:
            self.tabs.blockSignals(False)

    def _preview_sound(self, ref, volume):
        """Hear a sound as you browse it in the rule combos."""
        if self._suppress_preview:
            return
        try:
            self.main_win.sound_manager.preview_sound_ref(ref, volume)
        except Exception:
            pass

    def _rule_volume(self, key, reset=False):
        """Live volume of a rule — read at fire time so preview honours it."""
        try:
            rule = normalized_rule(self._rules().get(key))
            return rule["reset_volume" if reset else "volume"]
        except Exception:
            return 1.0

    def _tick_sync(self):
        overview = getattr(self, "overview", None)
        if overview is not None and overview.isVisible():
            overview.update()
        self._refresh_overview_status()

    def _limits_updated(self):
        # A queued/late _result_ready can arrive while teardown has already
        # deleted the dialog's C++ children (the QScrollArea below was seen
        # deleted while account_selector still lived). Touching a deleted
        # wrapper raises RuntimeError on the GUI thread, so bail out here.
        if sip.isdeleted(self):
            return
        selector = getattr(self, "account_selector", None)
        if selector is not None and not sip.isdeleted(selector):
            selector.sync()
        if "alert_scroll" in self.__dict__:
            self._rebuild_alert_rows()
        self._refresh_claude_status()
        self._refresh_antigravity_status()
        self._refresh_zcode_status()
        self._refresh_freebuff_status()
        overview = getattr(self, "overview", None)
        if overview is not None and not sip.isdeleted(overview):
            overview.refresh()
        self._refresh_overview_status()
        if hasattr(self, "btn_refresh"):
            self.btn_refresh.setEnabled(True)
            self.btn_refresh.setText(tr('Refresh limits now'))

    def _save_geometry(self):
        try:
            if isinstance(self.data, dict):
                self.data["limit_settings_geometry"] = bytes(self.saveGeometry()).hex()
                self._commit()
        except Exception:
            pass

    def done(self, r):
        if hasattr(self, "_sync_timer"):
            self._sync_timer.stop()
        try:
            self.main_win.limit_gauges._result_ready.disconnect(self._limits_updated)
        except Exception:
            pass
        self._save_geometry()
        super().done(r)

    def closeEvent(self, event):
        if hasattr(self, "_sync_timer"):
            self._sync_timer.stop()
        try:
            self.main_win.limit_gauges._result_ready.disconnect(self._limits_updated)
        except Exception:
            pass
        self._save_geometry()
        super().closeEvent(event)

    def _commit(self):
        mark = getattr(self.main_win, "mark_dirty", None)
        if callable(mark):
            mark("settings")

    def _hint_style(self, label):
        """Small caption colour — one settable role, not four hex constants."""
        if label is None:
            return
        label.setStyleSheet(f"color: {resolve_hex(self.main_win, 'hint')}; "
                            "font-size: 10px;")

    # -- overview --------------------------------------------------------
    def _build_overview_tab(self):
        """Full-size horizontal bars: every vendor, every window, one screen.

        The header gauge is deliberately 3 px wide; this is where the same
        facts get room to be read as numbers instead of glanced at.
        """
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)

        from fastprompter.ui.flow_layout import FlowLayout
        fill_row = FlowLayout(h_spacing=8, v_spacing=4)
        fill_row.setContentsMargins(0, 0, 0, 0)
        fill_row.setSpacing(6)
        fill_row.addWidget(QLabel(tr('Bars show')))
        self.cmb_fill = QComboBox()
        self.cmb_fill.addItem(tr('Remaining left (drains like fuel)'), 'remaining')
        self.cmb_fill.addItem(tr('Used up (grows like progress)'), 'used')
        fill_index = self.cmb_fill.findData(
            str(self.data.get("limit_gauges_fill", "remaining")))
        self.cmb_fill.setCurrentIndex(max(0, fill_index))
        self.cmb_fill.setToolTip(
            tr('Remaining: a full bar means quota is available, the bar empties as you spend it, and the caption reads "24% left".\nUsed: an empty bar means nothing is spent, the bar fills up, and the same window reads "76% used".\nApplies to these bars, their captions, and the header gauge.'))
        self.cmb_fill.currentIndexChanged.connect(self._set_fill_mode)
        fill_row.addWidget(self.cmb_fill)
        self.cb_overview_hide_zero = QCheckBox(
            tr('Hide exhausted accounts (0% left)'))
        self.cb_overview_hide_zero.setChecked(
            self.data.get("limit_gauges_hide_zero_usage", "False") == "True")
        self.cb_overview_hide_zero.setToolTip(
            tr('Keep accounts that still have spendable capacity. A full, untouched quota (0% used, 100% left) is healthy and stays visible; only a genuinely exhausted quota (0% left) is hidden.\nA positive wallet balance also counts as capacity. Unknown or reset-pending readings are never treated as zero.'))
        self.cb_overview_hide_zero.toggled.connect(self._set_hide_zero_usage)
        fill_row.addWidget(self.cb_overview_hide_zero)
        self.cb_overview_hide_unusable = QCheckBox(
            tr('Only currently available accounts'))
        self.cb_overview_hide_unusable.setChecked(
            self.data.get("limit_gauges_hide_unusable_5h", "False") == "True")
        self.cb_overview_hide_unusable.setToolTip(
            tr('Show accounts with evidence of spendable capacity right now. Where a 5-hour window is reported it governs immediate work; plans without one are judged by their real governing window (weekly, monthly or other).\nAn exhausted longer window still blocks its shorter windows. An unreadable optional window never hides an otherwise live pool.'))
        self.cb_overview_hide_unusable.toggled.connect(
            self._set_hide_unusable_5h)
        fill_row.addWidget(self.cb_overview_hide_unusable)
        intro = QLabel(
            tr('Gold healthy, olive < 50%, red < 20%. Numbers reported by providers.'))
        self._hint_style(intro)
        fill_row.addWidget(intro)
        lay.addLayout(fill_row)

        self.overview_scroll = QScrollArea()
        self.overview_scroll.setWidgetResizable(True)
        self.overview = LimitOverview(self.main_win, self.service)
        self.overview_scroll.setWidget(self.overview)
        lay.addWidget(self.overview_scroll, 1)

        # Onboarding / auto-connect card (shown when 0 accounts discovered)
        self.card_onboarding = QFrame()
        self.card_onboarding.setFrameShape(QFrame.Shape.StyledPanel)
        card_lay = QVBoxLayout(self.card_onboarding)
        card_lay.setContentsMargins(10, 8, 10, 8)
        card_lay.setSpacing(4)

        title_lbl = QLabel(tr('Connect AI Limit Metrics'))
        title_lbl.setStyleSheet("font-weight: bold; font-size: 12px;")
        card_lay.addWidget(title_lbl)

        desc_lbl = QLabel(
            tr('FastPrompter monitors live quota and reset countdowns for Codex (OpenAI), Claude Code, Antigravity (Google), and ZCode (GLM Coding Plan). Click below to automatically diagnose, repair, and connect your AI limits.')
        )
        desc_lbl.setWordWrap(True)
        self._hint_style(desc_lbl)
        card_lay.addWidget(desc_lbl)

        btn_row = QHBoxLayout()
        self.btn_auto_connect = QPushButton(
            literal_label(tr('⚡ Auto-Detect & Connect All AI Limits')))
        self.btn_auto_connect.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_auto_connect.setStyleSheet(
            "QPushButton { font-weight: bold; padding: 4px 10px; }"
        )
        self.btn_auto_connect.clicked.connect(self._run_auto_troubleshoot)
        btn_row.addWidget(self.btn_auto_connect)

        self.btn_open_sources = QPushButton(tr('Configure Sources…'))
        self.btn_open_sources.clicked.connect(
            lambda: self.tabs.setCurrentIndex(
                self.tabs.indexOf(getattr(self, "sources_page", None))
                if hasattr(self, "sources_page") else (self.tabs.count() - 1)
            )
        )
        btn_row.addWidget(self.btn_open_sources)
        btn_row.addStretch(1)
        card_lay.addLayout(btn_row)

        self.lbl_onboarding_status = QLabel("")
        self.lbl_onboarding_status.setWordWrap(True)
        self._hint_style(self.lbl_onboarding_status)
        card_lay.addWidget(self.lbl_onboarding_status)

        lay.addWidget(self.card_onboarding)

        self._install_tab_page(0, page)

    def _activate_first_banked_reset(self):
        """One button, dispatched by PROVIDER CAPABILITY (T-1360).

        The first account whose offers FastPrompter can redeem directly gets
        the real Activate flow; an offer that must be redeemed at the vendor
        (Claude, ZCode until a route is proven) opens the vendor's usage page
        instead of faking an activation.
        """
        from fastprompter.core.usage_limits.model import reset_offer_rows
        from fastprompter.ui.limit_account_selector import hidden_account_keys
        snap = self.service.state_copy
        rows = reset_offer_rows(snap.snapshots,
                                hidden_keys=hidden_account_keys(self.data))
        if not rows:
            return
        direct = next((r for r in rows
                       if any(o.redeemable_in_fastprompter for o in r.offers)),
                      None)
        if direct is not None:
            overview = getattr(self, "overview", None)
            if overview is not None:
                overview._prompt_activate_reset(direct.snapshot)
            return
        from fastprompter.ui.limit_gauges import _RESET_OPEN_URLS
        url = _RESET_OPEN_URLS.get(rows[0].account.provider_id, "")
        if url:
            from PyQt6.QtCore import QUrl
            from PyQt6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl(url))

    def _set_fill_mode(self, _index):
        """One setting for both the overview bars and the header gauge."""
        self.data["limit_gauges_fill"] = self.cmb_fill.currentData()
        overview = getattr(self, "overview", None)
        if overview is not None:
            overview.update()
        self.main_win.limit_gauges.refresh_view()
        self._commit()

    def _update_onboarding_status(self):
        label = getattr(self, "lbl_onboarding_status", None)
        if label is None:
            return
        try:
            from fastprompter.core.usage_limits.troubleshooter import diagnose_all
            diag = diagnose_all(self.data)
            parts = []
            for k in ("codex", "claude", "antigravity", "zcode"):
                rep = diag.get(k, {})
                parts.append(f"{rep.get('title', k)}: "
                             f"{rep.get('summary', tr('unknown'))}")
            label.setText(tr("Detection scan:\n• ") + "\n• ".join(parts))
        except Exception:
            pass

    def _refresh_overview_status(self):
        label = getattr(self, "lbl_overview_status", None)
        if label is None:
            return
        snap = self.service.state_copy
        total = len(snap.accounts)
        ok = sum(1 for s in snap.snapshots.values()
                 if getattr(s, "status", None) == "OK")
        stale = sum(1 for s in snap.snapshots.values()
                    if getattr(s, "status", None) == "STALE")
        # Manual reset offers, provider-agnostic (T-1360): the button label
        # and its very action derive from CAPABILITY — a proven direct
        # redemption ("Activate") versus a vendor-page hop ("Open Usage").
        from fastprompter.core.usage_limits.model import (
            banked_reset_count,
            reset_offer_rows,
        )
        from fastprompter.ui.limit_account_selector import (
            hidden_account_keys as _hidden_keys,
        )
        offer_rows = reset_offer_rows(snap.snapshots,
                                      hidden_keys=_hidden_keys(self.data))
        banked_total = sum(banked_reset_count(r.snapshot) for r in offer_rows)
        can_activate = any(o.redeemable_in_fastprompter
                           for r in offer_rows for o in r.offers)
        btn = getattr(self, "btn_activate_reset", None)
        if btn is not None:
            # The counted noun is chosen per language rather than by pasting an
            # English "s" onto a translated template: that glued a Latin "s"
            # to a Cyrillic or inflected noun, which is wrong in every language
            # that does not plural by suffix. Same shape as
            # limit_gauges._prompt_activate_reset.
            res_word = tr("reset") if banked_total == 1 else tr("resets")
            if banked_total > 0 and can_activate:
                btn.setText(tr("Activate reset ({n} {res_word})").format(
                    n=banked_total, res_word=res_word))
                btn.show()
            elif banked_total > 0:
                btn.setText(tr("Open Usage ({n} {res_word})").format(
                    n=banked_total, res_word=res_word))
                btn.show()
            else:
                btn.hide()
        if not total:
            if hasattr(self, "card_onboarding"):
                self.card_onboarding.show()
                self._update_onboarding_status()
            if hasattr(self, "overview_scroll"):
                self.overview_scroll.hide()
            label.setText(tr('no accounts discovered · click Auto-Detect above'))
            return
        else:
            if hasattr(self, "card_onboarding"):
                self.card_onboarding.hide()
            if hasattr(self, "overview_scroll"):
                self.overview_scroll.show()
        parts = [tr("{ok}/{total} accounts reporting").format(ok=ok, total=total)]
        if stale:
            parts.append(tr("{n} stale").format(n=stale))
        if snap.status in ("PROBING", "DISCOVERING"):
            parts.append(snap.status.lower())
        label.setText(" · ".join(parts))

        # Surface hidden accounts that have banked resets available. Use the
        # SAME filtering authority as gauges/overview/hover (T-1462): a
        # duplicate predicate list here would drift the moment the visibility
        # rules change, and would otherwise call a diagnostic account "hidden"
        # although the shared filter deliberately keeps it discoverable.
        hb_label = getattr(self, "lbl_hidden_banked", None)
        if hb_label is not None:
            shown_keys = {a.key for a in visible_quota_accounts(
                self.data, self.service,
                str(self.data.get("limit_gauges_hide_unusable_5h", "False"))
                == "True")}
            hidden_banked: list[str] = []
            for a in snap.accounts:
                if a.key in shown_keys:
                    continue
                s = snap.snapshots.get(a.key)
                from fastprompter.core.usage_limits.model import (
                    banked_reset_count,
                )
                br = banked_reset_count(s)
                if br > 0:
                    name = account_display_name(a, self.data)
                    res_w = tr("reset") if br == 1 else tr("resets")
                    hidden_banked.append(
                        tr("{name} ({n} {res_word})").format(
                            name=name, n=br, res_word=res_w))
            if hidden_banked:
                hb_label.setText(
                    tr("⚠ Hidden: ") + ", ".join(hidden_banked)
                    + tr(" — unhide or activate"))
                hb_label.show()
            else:
                hb_label.hide()

    # -- gauges/accounts -------------------------------------------------
    def _build_gauges_tab(self):
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)

        options_v = QVBoxLayout()
        options_v.setSpacing(3)

        row1 = QHBoxLayout()
        self.cb_enabled = QCheckBox(tr('Show AI limit gauges in the header'))
        self.cb_enabled.setChecked(
            self.data.get("limit_gauges", "False") == "True")
        self.cb_enabled.toggled.connect(self._set_master_enabled)
        row1.addWidget(self.cb_enabled)
        row1.addStretch(1)
        options_v.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(6)
        row2.addWidget(QLabel(tr('Style')))
        self.cmb_style = QComboBox()
        self.cmb_style.addItem(tr('Bars'), 'bars')
        self.cmb_style.addItem(tr('Dots'), 'dots')
        self.cmb_style.addItem(tr('Stacked'), 'stack')
        self.cmb_style.setToolTip(
            tr('Bars: one thin vertical bar per quota window, side by side.\nDots: the same windows as pie-filled dots.\nStacked: one horizontal bar per window, stacked bottom-up in a single column (up to 4 tall), so an account takes one bar of width however many windows it reports.'))
        index = self.cmb_style.findData(
            str(self.data.get("limit_gauges_style", "bars")))
        self.cmb_style.setCurrentIndex(max(0, index))
        self.cmb_style.currentIndexChanged.connect(self._set_style)
        row2.addWidget(self.cmb_style)

        self.cb_vendor_tint = QCheckBox(tr('Vendor tint'))
        self.cb_vendor_tint.setChecked(
            self.data.get("limit_gauges_vendor_tint", "True") == "True")
        self.cb_vendor_tint.setToolTip(
            tr("Nudge each bar towards its vendor's own colour — the same hue the reset countdown uses (Claude terracotta, Codex blue, Antigravity violet), muted so the quota level still reads first."))
        self.cb_vendor_tint.toggled.connect(self._set_vendor_tint)
        row2.addWidget(self.cb_vendor_tint)

        self.cb_labels = QCheckBox(tr('Show account badges in header'))
        self.cb_labels.setChecked(
            self.data.get("limit_gauges_show_labels", "False") == "True")
        self.cb_labels.setToolTip(
            tr('Badges still disappear automatically in ultra-narrow windows'))
        self.cb_labels.toggled.connect(self._set_show_labels)
        row2.addWidget(self.cb_labels)
        row2.addStretch(1)
        options_v.addLayout(row2)

        row3 = QHBoxLayout()
        self.cb_hide_zero = QCheckBox(
            literal_label(tr('Hide exhausted accounts (0% left)')))
        self.cb_hide_zero.setChecked(
            self.data.get("limit_gauges_hide_zero_usage", "False") == "True")
        self.cb_hide_zero.setToolTip(
            tr('Keep accounts that still have spendable capacity. A full, untouched quota (0% used, 100% left) is healthy and stays visible; only a genuinely exhausted quota (0% left) is hidden.\nA positive wallet balance also counts as capacity. Unknown or reset-pending readings are never treated as zero.'))
        self.cb_hide_zero.toggled.connect(self._set_hide_zero_usage)
        row3.addWidget(self.cb_hide_zero)
        row3.addStretch(1)
        options_v.addLayout(row3)

        row3b = QHBoxLayout()
        self.cb_hide_unusable = QCheckBox(
            tr('Only currently available accounts'))
        self.cb_hide_unusable.setChecked(
            self.data.get("limit_gauges_hide_unusable_5h", "False") == "True")
        self.cb_hide_unusable.setToolTip(
            tr('Show accounts with evidence of spendable capacity right now. Where a 5-hour window is reported it governs immediate work; plans without one are judged by their real governing window (weekly, monthly or other).\nAn exhausted longer window still blocks its shorter windows. An unreadable optional window never hides an otherwise live pool.'))
        self.cb_hide_unusable.toggled.connect(self._set_hide_unusable_5h)
        row3b.addWidget(self.cb_hide_unusable)
        row3b.addStretch(1)
        options_v.addLayout(row3b)
        lay.addLayout(options_v)

        help_label = QLabel(
            tr("Choose accounts, give them optional names, and edit the short header badge. An empty Header field hides only that account's badge; the quota marks remain visible."))
        help_label.setWordWrap(True)
        lay.addWidget(help_label)
        self.account_selector = LimitAccountSelector(
            self.main_win, self.service)
        lay.addWidget(self.account_selector)
        lay.addStretch(1)
        self._install_tab_page(1, page)

    def _set_master_enabled(self, checked):
        self.data["limit_gauges"] = "True" if checked else "False"
        master = getattr(self.main_win, "cb_limit_gauges", None)
        if master is not None and master.isChecked() != checked:
            master.blockSignals(True)
            master.setChecked(checked)
            master.blockSignals(False)
        self.main_win.limit_gauges.sync()
        self._commit()

    def _set_style(self, _index):
        self.data["limit_gauges_style"] = self.cmb_style.currentData()
        self.main_win.limit_gauges.refresh_view()
        self._commit()

    def _set_vendor_tint(self, checked):
        self.data["limit_gauges_vendor_tint"] = "True" if checked else "False"
        self.main_win.limit_gauges.refresh_view()
        overview = getattr(self, "overview", None)
        if overview is not None:
            overview.update()
        self._commit()

    def _set_show_labels(self, checked):
        self.data["limit_gauges_show_labels"] = "True" if checked else "False"
        self.main_win.limit_gauges.refresh_view()
        self._commit()

    def _set_hide_zero_usage(self, checked):
        val = "True" if checked else "False"
        self.data["limit_gauges_hide_zero_usage"] = val
        if hasattr(self, "cb_hide_zero") and self.cb_hide_zero.isChecked() != bool(checked):
            self.cb_hide_zero.blockSignals(True)
            self.cb_hide_zero.setChecked(bool(checked))
            self.cb_hide_zero.blockSignals(False)
        if hasattr(self, "cb_overview_hide_zero") and self.cb_overview_hide_zero.isChecked() != bool(checked):
            self.cb_overview_hide_zero.blockSignals(True)
            self.cb_overview_hide_zero.setChecked(bool(checked))
            self.cb_overview_hide_zero.blockSignals(False)
        overview = getattr(self, "overview", None)
        if overview is not None:
            overview.refresh()
        self.main_win.limit_gauges.refresh_view()
        if hasattr(self, "account_selector"):
            self.account_selector.sync()
        if hasattr(self.main_win, "_update_limit_timer_label"):
            self.main_win._update_limit_timer_label()
        self._refresh_overview_status()
        self._commit()

    def _set_hide_unusable_5h(self, checked):
        """Show only accounts whose 5h window is currently available.

        One toggle for both surfaces (overview bars and header gauge), the
        same way the 0%-usage rule is shared. Also drops the windows of an
        Antigravity quota pool in which every window is spent — those cannot
        do work right now either.
        """
        val = "True" if checked else "False"
        self.data["limit_gauges_hide_unusable_5h"] = val
        if hasattr(self, "cb_hide_unusable") and self.cb_hide_unusable.isChecked() != bool(checked):
            self.cb_hide_unusable.blockSignals(True)
            self.cb_hide_unusable.setChecked(bool(checked))
            self.cb_hide_unusable.blockSignals(False)
        if hasattr(self, "cb_overview_hide_unusable") and self.cb_overview_hide_unusable.isChecked() != bool(checked):
            self.cb_overview_hide_unusable.blockSignals(True)
            self.cb_overview_hide_unusable.setChecked(bool(checked))
            self.cb_overview_hide_unusable.blockSignals(False)
        overview = getattr(self, "overview", None)
        if overview is not None:
            overview.refresh()
        self.main_win.limit_gauges.refresh_view()
        if hasattr(self, "account_selector"):
            self.account_selector.sync()
        if hasattr(self.main_win, "_update_limit_timer_label"):
            self.main_win._update_limit_timer_label()
        self._refresh_overview_status()
        self._commit()

    # -- notifications ---------------------------------------------------
    def _build_alerts_tab(self):
        self.alert_page = QWidget()
        page_lay = QVBoxLayout(self.alert_page)
        page_lay.setContentsMargins(2, 2, 2, 2)
        page_lay.setSpacing(3)
        intro = QLabel(
            tr('Per account/window: threshold, popup, sound and volume. An alert fires once per reset window and re-arms when quota rises above its threshold.'))
        intro.setWordWrap(True)
        page_lay.addWidget(intro)

        # --- Notification Appearance & Behavior Box ---
        notif_box = QGroupBox(tr('Notification appearance'))
        notif_box_lay = QGridLayout(notif_box)
        notif_box_lay.setContentsMargins(6, 4, 6, 4)
        notif_box_lay.setHorizontalSpacing(8)
        notif_box_lay.setVerticalSpacing(4)

        # Duration
        notif_box_lay.addWidget(QLabel(tr('Duration:')), 0, 0)
        self.cmb_notif_duration = QComboBox()
        self.cmb_notif_duration.addItem(tr('5 seconds'), 5)
        self.cmb_notif_duration.addItem(tr('8 seconds'), 8)
        self.cmb_notif_duration.addItem(tr('10 seconds'), 10)
        self.cmb_notif_duration.addItem(tr('15 seconds'), 15)
        self.cmb_notif_duration.addItem(tr('30 seconds'), 30)
        self.cmb_notif_duration.addItem(tr('60 seconds'), 60)
        self.cmb_notif_duration.addItem(tr('Until dismissed'), 0)
        try:
            cur_dur = int(self.data.get("limit_notif_duration_sec", 10))
        except (TypeError, ValueError):
            cur_dur = 10
        dur_idx = self.cmb_notif_duration.findData(cur_dur)
        if dur_idx >= 0:
            self.cmb_notif_duration.setCurrentIndex(dur_idx)
        else:
            self.cmb_notif_duration.addItem(tr("{n} seconds").format(n=cur_dur),
                                            cur_dur)
            self.cmb_notif_duration.setCurrentIndex(self.cmb_notif_duration.count() - 1)
        self.cmb_notif_duration.currentIndexChanged.connect(self._set_notif_duration)
        notif_box_lay.addWidget(self.cmb_notif_duration, 0, 1)

        # Symbol / Emoji
        notif_box_lay.addWidget(QLabel(tr('Symbol:')), 0, 2)
        self.cmb_notif_symbol = QComboBox()
        self.cmb_notif_symbol.setEditable(True)
        symbol_presets = [
            ("⚡ Lightning", "⚡"),
            ("⚠️ Warning", "⚠️"),
            ("🔔 Bell", "🔔"),
            ("🤖 AI", "🤖"),
            ("⏳ Hourglass", "⏳"),
            ("🚨 Siren", "🚨"),
            ("★ Star", "★"),
            ("↻ Reset", "↻"),
            ("(none)", ""),
        ]
        cur_sym = str(self.data.get("limit_notif_symbol", "⚡"))
        found_sym = False
        for lbl, sym in symbol_presets:
            self.cmb_notif_symbol.addItem(tr(lbl), sym)
            if sym == cur_sym:
                self.cmb_notif_symbol.setCurrentIndex(self.cmb_notif_symbol.count() - 1)
                found_sym = True
        if not found_sym:
            self.cmb_notif_symbol.setEditText(cur_sym)
        self.cmb_notif_symbol.currentTextChanged.connect(self._set_notif_symbol)
        notif_box_lay.addWidget(self.cmb_notif_symbol, 0, 3)

        # Color / Accent
        notif_box_lay.addWidget(QLabel(tr('Color:')), 1, 0)
        color_h = QHBoxLayout()
        color_h.setSpacing(4)
        self.cmb_notif_color = QComboBox()
        color_presets = [
            ("Theme accent", ""),
            ("Golden Yellow", "#D9B340"),
            ("Amber Warning", "#E69500"),
            ("Crimson Red", "#C0392B"),
            ("Emerald Green", "#27AE60"),
            ("Sky Blue", "#2980B9"),
            ("Purple Violet", "#8E44AD"),
        ]
        cur_col = str(self.data.get("limit_notif_color", ""))
        found_col = False
        for lbl, col in color_presets:
            self.cmb_notif_color.addItem(tr(lbl), col)
            if col == cur_col:
                self.cmb_notif_color.setCurrentIndex(self.cmb_notif_color.count() - 1)
                found_col = True
        if not found_col and cur_col:
            self.cmb_notif_color.addItem(
                tr("Custom ({col})").format(col=cur_col), cur_col)
            self.cmb_notif_color.setCurrentIndex(self.cmb_notif_color.count() - 1)
        self.cmb_notif_color.currentIndexChanged.connect(self._set_notif_color)
        color_h.addWidget(self.cmb_notif_color, 1)

        self.btn_pick_notif_color = QPushButton(tr('Pick…'))
        self.btn_pick_notif_color.setFixedWidth(52)
        self.btn_pick_notif_color.setToolTip(tr('Pick custom notification accent color'))
        self.btn_pick_notif_color.clicked.connect(self._pick_custom_notif_color)
        color_h.addWidget(self.btn_pick_notif_color)
        notif_box_lay.addLayout(color_h, 1, 1)

        # Test popup button
        self.btn_test_notif = QPushButton(tr('Test popup'))
        self.btn_test_notif.setToolTip(tr('Show sample notification with current appearance settings'))
        self.btn_test_notif.clicked.connect(self._test_notification_appearance)
        notif_box_lay.addWidget(self.btn_test_notif, 1, 2, 1, 2)

        page_lay.addWidget(notif_box)

        # Copy one configured section onto the rest. Configuring five windows
        # by hand is the same eight fields five times, and the sections almost
        # always want to be identical.
        copy_row = QHBoxLayout()
        copy_row.setSpacing(4)
        copy_row.addWidget(QLabel(tr('Copy alert settings from:')))
        self.cmb_copy_from = QComboBox()
        self.cmb_copy_from.setMinimumWidth(230)
        self.cmb_copy_from.setToolTip(
            tr('The section whose settings are the template'))
        copy_row.addWidget(self.cmb_copy_from, 1)
        self.btn_copy_to_all = QPushButton(tr('Apply to all'))
        self.btn_copy_to_all.setToolTip(
            tr('Overwrite every other section with this one, field for field'))
        self.btn_copy_to_all.clicked.connect(self._copy_rule_to_all)
        copy_row.addWidget(self.btn_copy_to_all)
        page_lay.addLayout(copy_row)
        self.lbl_copy_hint = QLabel("")
        self.lbl_copy_hint.setWordWrap(True)
        self._hint_style(self.lbl_copy_hint)
        page_lay.addWidget(self.lbl_copy_hint)

        self.alert_scroll = QScrollArea()
        self.alert_scroll.setWidgetResizable(True)
        page_lay.addWidget(self.alert_scroll)
        self._install_tab_page(2, self.alert_page)
        self._rebuild_alert_rows()

    def _get_current_notif_duration(self) -> int:
        data = self.cmb_notif_duration.currentData()
        return int(data) if data is not None else 10

    def _get_current_notif_symbol(self) -> str:
        text = self.cmb_notif_symbol.currentText().strip()
        idx = self.cmb_notif_symbol.currentIndex()
        if idx >= 0 and self.cmb_notif_symbol.itemText(idx) == text:
            data = self.cmb_notif_symbol.itemData(idx)
            if data is not None:
                return str(data)
        data_idx = self.cmb_notif_symbol.findData(text)
        if data_idx >= 0:
            return str(self.cmb_notif_symbol.itemData(data_idx))
        if " " in text:
            parts = text.split(" ")
            if len(parts[0]) <= 3:
                return parts[0]
        return text

    def _get_current_notif_color(self) -> str:
        return str(self.cmb_notif_color.currentData() or "")

    def _set_notif_duration(self, _idx):
        dur = self._get_current_notif_duration()
        self.data["limit_notif_duration_sec"] = dur
        self._commit()

    def _set_notif_symbol(self, _text):
        sym = self._get_current_notif_symbol()
        self.data["limit_notif_symbol"] = sym
        self._commit()

    def _set_notif_color(self, _idx):
        col = self._get_current_notif_color()
        self.data["limit_notif_color"] = col
        self._commit()

    def _pick_custom_notif_color(self):
        from PyQt6.QtWidgets import QColorDialog
        cur = self.data.get("limit_notif_color", "") or "#D9B340"
        col = QColorDialog.getColor(QColor(cur), self, tr("Select Notification Accent Color"))
        if col.isValid():
            hex_val = col.name()
            self.data["limit_notif_color"] = hex_val
            idx = self.cmb_notif_color.findData(hex_val)
            if idx < 0:
                self.cmb_notif_color.addItem(
                    tr("Custom ({col})").format(col=hex_val), hex_val)
                idx = self.cmb_notif_color.count() - 1
            self.cmb_notif_color.setCurrentIndex(idx)
            self._commit()

    def _test_notification_appearance(self):
        sym = self._get_current_notif_symbol()
        dur = self._get_current_notif_duration()
        col = self._get_current_notif_color()
        self.main_win._show_limit_popup(
            tr("AI limit test"),
            tr("Sample notification: duration, color, and symbol preview."),
            duration_sec=dur,
            color=col,
            symbol=sym,
        )

    def _account_windows(self, account):
        snap = self.service.state_copy.snapshots.get(account.key)
        windows = list(getattr(snap, "windows", ()) or ())
        windows = [window for window in windows if window.available]
        if windows:
            return windows
        from fastprompter.core.usage_limits.model import UsageWindow
        # An unprobed account still needs alert rows, but they must be the
        # windows that provider CAN report: offering Antigravity a "7 days"
        # rule would create a rule key no sweep ever fills.
        if account.provider_id == "antigravity":
            return [UsageWindow.unavailable("quota")]
        return [
            UsageWindow.unavailable(FIVE_HOUR),
            UsageWindow.unavailable(WEEKLY),
        ]

    def _rebuild_alert_rows(self):
        scroll = getattr(self, "alert_scroll", None)
        if scroll is None or sip.isdeleted(self) or sip.isdeleted(scroll):
            return
        old = scroll.takeWidget()
        if old is not None:
            old.deleteLater()
        self._suppress_preview = True
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(3)
        accounts = self.service.state_copy.accounts
        # (label, key) of every rule section on screen, in draw order. Built
        # here because this is the only place that knows what was rendered —
        # the copy controls below must never offer a section that is not there.
        self._alert_sections = []
        if not accounts:
            lay.addWidget(QLabel(tr('No accounts detected. Use Sources → Refresh now.')))
        for account in accounts:
            for window in self._account_windows(account):
                self._add_alert_rule(lay, account, window)
        lay.addStretch(1)
        self.alert_scroll.setWidget(host)
        self._suppress_preview = False
        self._refresh_copy_controls()

    # -- copy one section's settings onto others --------------------------
    def _refresh_copy_controls(self):
        """Repopulate the source combo from the sections actually rendered."""
        combo = getattr(self, "cmb_copy_from", None)
        if combo is None:
            return
        sections = getattr(self, "_alert_sections", [])
        previous = combo.currentData()
        combo.blockSignals(True)
        combo.clear()
        for label, key in sections:
            combo.addItem(label, key)
        if previous is not None:
            index = combo.findData(previous)
            if index >= 0:
                combo.setCurrentIndex(index)
        combo.blockSignals(False)
        enabled = len(sections) > 1
        combo.setEnabled(enabled)
        self.btn_copy_to_all.setEnabled(enabled)
        if not enabled:
            self.lbl_copy_hint.setText(
                tr("Nothing to copy: fewer than two alert sections exist.")
                if not sections else
                tr("Only one alert section exists — nothing to copy it onto."))
        else:
            self.lbl_copy_hint.setText(
                tr("{n} sections. Copying overwrites every field: "
                   "on/off, threshold, popup, sound, volume, and the reset half."
                   ).format(n=len(sections)))

    def _copy_rule_to_all(self):
        """Make every other section identical to the chosen one.

        Copies the WHOLE rule (both halves, every toggle and volume), because
        "exactly" is the request. The suppression state is reset for each target
        so the copied threshold gets one honest chance to fire against the
        current quota. Any resulting alerts are safely coalesced by
        _check_limit_notifications to prevent sound/toast flooding.
        """
        combo = getattr(self, "cmb_copy_from", None)
        if combo is None:
            return
        source_key = combo.currentData()
        sections = getattr(self, "_alert_sections", [])
        targets = [key for _label, key in sections if key != source_key]
        if not source_key or not targets:
            return
        rules = self._rules()
        template = normalized_rule(rules.get(source_key))
        state = self.data.get("limit_notification_state")
        for key in targets:
            rules[key] = dict(template)
            if isinstance(state, dict):
                state.pop(key, None)
        self.main_win.limit_gauges.sync()
        self._commit()
        self._rebuild_alert_rows()
        source_label = combo.currentText()
        self.lbl_copy_hint.setText(
            tr("Copied \"{source}\" onto {n} other section(s).").format(
                source=source_label, n=len(targets)))
        self.main_win._check_limit_notifications()

    def _sound_inventory(self):
        """The ONE inventory the AI-limit rule combos offer (T-1510).

        The packaged snapshot, the managed library and the addon folder -- the
        same set Sound Settings and the timer offer, so a sound imported into
        the library can be picked for a limit rule too. The ``file:`` prefix
        is the storage form ``SoundManager.play_sound_ref`` plays back; the
        namespace inside it is kept, so ``file:user:imported/x.wav`` resolves
        to the managed root.
        """
        if hasattr(self, "_sound_inventory_cache"):
            return self._sound_inventory_cache
        items = [(tr("Notification event"), "notify")]
        try:
            files = self.main_win.sound_manager.get_available_sounds() or ()
        except Exception:
            files = ()
        for rel in sound_library.list_selectable_sounds(list(files)):
            items.append((rel, f"file:{rel}"))
        self._sound_inventory_cache = items
        return items

    def _rules(self):
        rules = self.data.get("limit_notifications")
        if not isinstance(rules, dict):
            rules = {}
            self.data["limit_notifications"] = rules
        return rules

    def _add_alert_rule(self, parent_lay, account, window):
        key = notification_key(account.key, window.key)
        rule = normalized_rule(self._rules().get(key))
        title = (f"{account_display_name(account, self.data)} — "
                 f"{_window_name(window)}")
        # Registered for the copy controls: same label, same order, same keys.
        self._alert_sections.append((title, key))
        box = QGroupBox(title)
        box_lay = QVBoxLayout(box)
        box_lay.setContentsMargins(3, 2, 3, 2)
        box_lay.setSpacing(1)
        row = QHBoxLayout()
        row.setSpacing(3)

        enabled = QCheckBox(tr('Alert'))
        enabled.setChecked(rule["enabled"] == "True")
        enabled.toggled.connect(
            lambda value, k=key: self._set_rule(k, "enabled", value))
        row.addWidget(enabled)

        row.addWidget(QLabel(tr('Remaining ≤')))
        threshold = QDoubleSpinBox()
        threshold.setRange(0.0, 100.0)
        threshold.setDecimals(1)
        threshold.setSingleStep(5.0)
        threshold.setSuffix(" %")
        threshold.setValue(rule["threshold"])
        threshold.valueChanged.connect(
            lambda value, k=key: self._set_rule(k, "threshold", value))
        row.addWidget(threshold)

        popup = QCheckBox(tr('Popup'))
        popup.setChecked(rule["show_notification"] == "True")
        popup.toggled.connect(
            lambda value, k=key: self._set_rule(
                k, "show_notification", value))
        row.addWidget(popup)

        sound_enabled = QCheckBox(tr('Sound'))
        sound_enabled.setChecked(rule["sound_enabled"] == "True")
        sound_enabled.toggled.connect(
            lambda value, k=key: self._set_rule(k, "sound_enabled", value))
        row.addWidget(sound_enabled)

        # T-1625: one LazySoundCombo per row instead of ~530 items each.
        # The row shows the selected rule's sound immediately; the full
        # inventory loads on the first popup.
        sound = LazySoundCombo(self._sound_inventory, rule["sound"])
        sound.setMinimumWidth(170)
        sound.currentIndexChanged.connect(
            lambda _i, k=key, combo=sound: self._set_rule(
                k, "sound", combo.currentData()))
        sound.currentIndexChanged.connect(
            lambda _i, k=key, combo=sound: self._preview_sound(
                combo.currentData(), self._rule_volume(k)))
        row.addWidget(sound, 1)

        row.addWidget(QLabel(tr('Vol')))
        volume = QDoubleSpinBox()
        volume.setRange(0.0, 1.0)
        volume.setDecimals(2)
        volume.setSingleStep(0.05)
        volume.setValue(rule["volume"])
        volume.valueChanged.connect(
            lambda value, k=key: self._set_rule(k, "volume", value))
        row.addWidget(volume)

        test = QPushButton(tr('Test'))
        test.clicked.connect(
            lambda _checked=False, k=key: self._test_rule(k, "low"))
        row.addWidget(test)
        box_lay.addLayout(row)

        reset_row = QHBoxLayout()
        reset_row.setSpacing(3)
        reset_enabled = QCheckBox(tr('Alert when limit resets — time to work'))
        reset_enabled.setChecked(rule["reset_enabled"] == "True")
        reset_enabled.toggled.connect(
            lambda value, k=key: self._set_rule(
                k, "reset_enabled", value))
        reset_row.addWidget(reset_enabled)

        reset_popup = QCheckBox(tr('Popup'))
        reset_popup.setChecked(rule["reset_show_notification"] == "True")
        reset_popup.toggled.connect(
            lambda value, k=key: self._set_rule(
                k, "reset_show_notification", value))
        reset_row.addWidget(reset_popup)

        reset_sound_enabled = QCheckBox(tr('Sound'))
        reset_sound_enabled.setChecked(rule["reset_sound_enabled"] == "True")
        reset_sound_enabled.toggled.connect(
            lambda value, k=key: self._set_rule(
                k, "reset_sound_enabled", value))
        reset_row.addWidget(reset_sound_enabled)

        reset_sound = LazySoundCombo(self._sound_inventory, rule["reset_sound"])
        reset_sound.setMinimumWidth(170)
        reset_sound.currentIndexChanged.connect(
            lambda _i, k=key, combo=reset_sound: self._set_rule(
                k, "reset_sound", combo.currentData()))
        reset_sound.currentIndexChanged.connect(
            lambda _i, k=key, combo=reset_sound: self._preview_sound(
                combo.currentData(), self._rule_volume(k, reset=True)))
        reset_row.addWidget(reset_sound, 1)

        reset_row.addWidget(QLabel(tr('Vol')))
        reset_volume = QDoubleSpinBox()
        reset_volume.setRange(0.0, 1.0)
        reset_volume.setDecimals(2)
        reset_volume.setSingleStep(0.05)
        reset_volume.setValue(rule["reset_volume"])
        reset_volume.valueChanged.connect(
            lambda value, k=key: self._set_rule(
                k, "reset_volume", value))
        reset_row.addWidget(reset_volume)

        reset_test = QPushButton(tr('Test reset'))
        reset_test.clicked.connect(
            lambda _checked=False, k=key: self._test_rule(k, "reset"))
        reset_row.addWidget(reset_test)
        box_lay.addLayout(reset_row)
        parent_lay.addWidget(box)

    def _set_rule(self, key, field, value):
        rules = self._rules()
        rule = normalized_rule(rules.get(key))
        if field in (
                "enabled", "sound_enabled", "show_notification",
                "reset_enabled", "reset_sound_enabled",
                "reset_show_notification"):
            value = "True" if value else "False"
        rule[field] = value
        rules[key] = normalized_rule(rule)
        # A changed threshold/policy is a new user decision; let it alert once
        # against the current quota instead of being suppressed by old state.
        state = self.data.get("limit_notification_state")
        if isinstance(state, dict) and field in ("enabled", "threshold"):
            entry = state.get(key)
            if isinstance(entry, dict):
                entry.pop("low_alerted", None)
                entry.pop("low_threshold", None)
        self.main_win.limit_gauges.sync()
        self._commit()
        if field in ("enabled", "reset_enabled") and value == "True":
            self.main_win._check_limit_notifications()
            if not self.service.state_copy.snapshots:
                self.service.refresh()

    def _test_rule(self, key, kind="low"):
        rule = normalized_rule(self._rules().get(key))
        prefix = "reset_" if kind == "reset" else ""
        if rule[f"{prefix}sound_enabled"] == "True":
            _request_limit_sound(
                self.main_win.sound_manager, kind, key,
                rule[f"{prefix}sound"], rule[f"{prefix}volume"], preview=True,
            )
        if rule[f"{prefix}show_notification"] == "True":
            message = (tr("Limit reset — quota is available again. Time to work.")
                       if kind == "reset"
                       else tr("Remaining quota crossed the configured threshold."))
            self.main_win._show_limit_popup(
                tr("AI limit reset test") if kind == "reset" else tr("AI limit test"),
                message)

    # -- colours ---------------------------------------------------------
    def _build_colors_tab(self):
        """Every colour the AI-limit surfaces paint, one swatch each.

        The gauge, the bars above, the reset countdown and these captions used
        to carry their own hex constants in three source files; this tab is the
        single place that owns them, and a role left untouched still follows the
        active theme rather than a frozen default.
        """
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        intro = QLabel(
            tr('Colours for every AI-limit surface: the header gauge, the bars on the Limits tab, the reset countdown and the captions here. A colour you never touch follows the active theme; "Reset" on a row returns it to that.'))
        intro.setWordWrap(True)
        lay.addWidget(intro)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        host = QWidget()
        grid = QGridLayout(host)
        grid.setContentsMargins(2, 2, 2, 2)
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(2)
        self._color_buttons = {}
        for row, role in enumerate(ROLES):
            name = QLabel(tr(role.label))
            name.setToolTip(tr(role.tooltip))
            grid.addWidget(name, row, 0)

            swatch = QPushButton()
            swatch.setFixedWidth(96)
            swatch.setToolTip(tr(role.tooltip))
            swatch.clicked.connect(
                lambda _checked=False, key=role.key: self._pick_color(key))
            grid.addWidget(swatch, row, 1)
            self._color_buttons[role.key] = swatch

            reset = QPushButton(tr('Reset'))
            reset.setFixedWidth(52)
            reset.setToolTip(tr('Follow the theme / built-in default again'))
            reset.clicked.connect(
                lambda _checked=False, key=role.key: self._reset_color(key))
            grid.addWidget(reset, row, 2)
        grid.setColumnStretch(0, 1)
        scroll.setWidget(host)
        lay.addWidget(scroll, 1)

        row = QHBoxLayout()
        reset_all = QPushButton(tr('Reset every colour'))
        reset_all.setToolTip(
            tr('Drop all AI-limit colour overrides and follow the theme again'))
        reset_all.clicked.connect(self._reset_all_colors)
        row.addWidget(reset_all)
        self.lbl_color_hint = QLabel("")
        self._hint_style(self.lbl_color_hint)
        row.addWidget(self.lbl_color_hint, 1)
        lay.addLayout(row)
        self._install_tab_page(3, page)
        self._refresh_color_buttons()

    def _refresh_color_buttons(self):
        """Paint each swatch in the colour it currently resolves to."""
        buttons = getattr(self, "_color_buttons", {})
        if not buttons:
            return
        active = color_overrides(self.data)
        for key, button in buttons.items():
            value = resolve_hex(self.main_win, key)
            # Readable label on any swatch: the text follows the colour's own
            # luminance instead of a fixed black or white that vanishes on half
            # the palette.
            ink = "#000000" if QColor(value).lightness() > 140 else "#ffffff"
            button.setStyleSheet(
                f"background-color: {value}; color: {ink}; "
                "border: 1px solid #000000; padding: 1px 2px;")
            button.setText(value + ("" if key in active else " *"))
        hint = getattr(self, "lbl_color_hint", None)
        if hint is not None:
            hint.setText(tr('* follows the active theme'))

    def _pick_color(self, key):
        from PyQt6.QtWidgets import QColorDialog
        current = QColor(resolve_hex(self.main_win, key))
        chosen = QColorDialog.getColor(current, self, "Pick Color")
        if not chosen.isValid():
            return
        overrides = dict(color_overrides(self.data))
        overrides[key] = chosen.name()
        self.data[COLOR_SETTING_KEY] = overrides
        self._colors_changed()

    def _reset_color(self, key):
        overrides = dict(color_overrides(self.data))
        if overrides.pop(key, None) is None:
            return
        self.data[COLOR_SETTING_KEY] = overrides
        self._colors_changed()

    def _reset_all_colors(self):
        if not color_overrides(self.data):
            return
        self.data[COLOR_SETTING_KEY] = {}
        self._colors_changed()

    def _colors_changed(self):
        """Repaint every surface that reads the palette, not just this tab."""
        self._refresh_color_buttons()
        self._apply_hint_colors()
        overview = getattr(self, "overview", None)
        if overview is not None:
            overview.update()
        gauges = getattr(self.main_win, "limit_gauges", None)
        if gauges is not None:
            gauges.refresh_view()
        timer_label = getattr(self.main_win, "_update_limit_timer_label", None)
        if callable(timer_label):
            timer_label()
        status = getattr(self.main_win, "_apply_limit_hint_style", None)
        if callable(status):
            status(getattr(self.main_win, "lbl_limit_status", None))
        self._commit()

    def _apply_hint_colors(self):
        """Recolour this window's own caption labels."""
        for name in ("lbl_overview_status", "lbl_copy_hint",
                     "lbl_codex_sources", "lbl_claude_sources",
                     "lbl_claude_accounts",
                     "lbl_antigravity_sources", "lbl_zcode_sources",
                     "lbl_troubleshoot_status", "lbl_onboarding_status",
                     "lbl_color_hint"):
            self._hint_style(getattr(self, name, None))

    # -- agent CLIs (the most reliable source) ----------------------------
    def _build_cli_group(self, parent_lay):
        """Install/repair the vendor CLIs, one row each.

        A CLI is the best source there is: it authenticates the way the vendor
        intends and the numbers come from the vendor's own server instead of a
        file whose meaning had to be inferred. Claude's ``/usage`` is the only
        Claude source carrying percentages AND reset times; Antigravity's is the
        only one carrying a percentage at all.

        The command is shown before it runs, and running it is one explicit
        confirmation away — piping a remote script into a shell is never
        something this dialog does on its own.
        """
        box = QGroupBox(tr('Agent CLIs'))
        lay = QVBoxLayout(box)
        lay.setContentsMargins(3, 2, 3, 2)
        lay.setSpacing(2)
        intro = QLabel(
            tr("FastPrompter reads quota by asking each vendor's own CLI. Where a CLI is missing it falls back to whatever that vendor writes to disk, which is less exact — or, for Antigravity, only its refusals."))
        intro.setWordWrap(True)
        lay.addWidget(intro)

        grid = QGridLayout()
        grid.setHorizontalSpacing(6)
        grid.setVerticalSpacing(2)
        self._cli_rows = {}
        for row, tool in enumerate(INSTALLERS):
            name = QLabel(tool.label)
            grid.addWidget(name, row, 0)
            state = QLabel("")
            state.setWordWrap(True)
            self._hint_style(state)
            grid.addWidget(state, row, 1)
            button = QPushButton("")
            button.setFixedWidth(120)
            button.clicked.connect(
                lambda _checked=False, key=tool.key: self._install_cli(key))
            grid.addWidget(button, row, 2)
            self._cli_rows[tool.key] = (state, button)
        grid.setColumnStretch(1, 1)
        lay.addLayout(grid)
        self.lbl_cli_hint = QLabel("")
        self.lbl_cli_hint.setWordWrap(True)
        self._hint_style(self.lbl_cli_hint)
        lay.addWidget(self.lbl_cli_hint)
        parent_lay.addWidget(box)
        self._refresh_cli_rows()

    def _refresh_cli_rows(self):
        rows = getattr(self, "_cli_rows", {})
        for key, (state, button) in rows.items():
            info = install_status(key)
            if info["installed"]:
                state.setText(tr("installed · {path}").format(path=info['path']))
                button.setText(tr('Reinstall / update'))
            else:
                state.setText(tr("not installed · lands in {target}").format(
                    target=info['target']))
                button.setText(tr('Install…'))

    def _install_cli(self, key):
        """Ask, then run the vendor's official installer in a console window."""
        info = install_status(key)
        if not info.get("known"):
            return
        verb = "Reinstall" if info["installed"] else "Install"
        answer = QMessageBox.question(
            self, f"{verb} {info['label']}",
            tr("{verb} {label} by running the official installer from {source}?\n\n"
              "Command:\n{command}\n\n"
              "Installs to: {target}\n\n"
              "A console window opens so you can watch it and answer any prompt. "
              "FastPrompter does not modify the command."
              ).format(verb=verb, label=info['label'], source=info['source'],
                       command=info['command'], target=info['target']),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            launch_installer(key)
        except Exception as exc:
            QMessageBox.warning(
                self, f"{verb} {info['label']}",
                tr("Could not start the installer:\n\n{exc}").format(exc=exc))
            return
        self.lbl_cli_hint.setText(
            tr("{label}: installer started in a separate window. When it "
               "finishes, press \"Refresh accounts and limits now\" — a new CLI "
               "is picked up without restarting FastPrompter."
               ).format(label=info['label']))

    # -- sources ---------------------------------------------------------
    def _build_sources_tab(self):
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(2, 2, 2, 2)
        outer.setSpacing(2)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll, 1)
        host = QWidget()
        scroll.setWidget(host)
        lay = QVBoxLayout(host)
        lay.setContentsMargins(2, 2, 2, 2)
        lay.setSpacing(2)
        form = QFormLayout()

        self.spin_refresh = QSpinBox()
        self.spin_refresh.setRange(30, 3600)
        self.spin_refresh.setSuffix(" s")
        try:
            value = int(self.data.get("limit_gauges_refresh_sec", 180))
        except (TypeError, ValueError):
            value = 180
        self.spin_refresh.setValue(value)
        self.spin_refresh.valueChanged.connect(self._set_refresh)
        form.addRow("Refresh every", self.spin_refresh)

        self.extra_homes = QLineEdit(
            str(self.data.get("limit_codex_homes", "") or ""))
        self.extra_homes.setPlaceholderText(tr('D:\\codex-work, E:\\codex-personal'))
        self.extra_homes.editingFinished.connect(self._set_extra_homes)
        form.addRow(tr("Extra Codex homes"), self.extra_homes)

        self.claude_homes = QLineEdit(
            str(self.data.get("limit_claude_homes", "") or ""))
        self.claude_homes.setPlaceholderText(
            tr('empty = ~/.claude plus any ~/.claude-* home'))
        self.claude_homes.setToolTip(
            tr('One CLAUDE_CONFIG_DIR per extra Claude account. Homes named ~/.claude-<name> are found on their own; list a path here only when the account lives somewhere else. Each becomes its own gauge, read with its own credentials.'))
        self.claude_homes.editingFinished.connect(self._set_claude_homes)
        form.addRow(tr("Extra Claude homes"), self.claude_homes)

        self.antigravity_dir = QLineEdit(
            str(self.data.get("limit_antigravity_dir", "") or ""))
        self.antigravity_dir.setPlaceholderText(
            tr('empty = detected ~/.gemini/antigravity'))
        self.antigravity_dir.setToolTip(
            tr('Only for a relocated or portable Antigravity install. Its data lives under ~/.gemini/antigravity, not ~/.antigravity.'))
        self.antigravity_dir.editingFinished.connect(self._set_antigravity_dir)
        form.addRow("Antigravity folder", self.antigravity_dir)

        self.zcode_config = QLineEdit(
            str(self.data.get("limit_zcode_config", "") or ""))
        self.zcode_config.setPlaceholderText(
            tr('empty = detected ~/.zcode/v2/config.json'))
        self.zcode_config.setToolTip(
            tr("Only for a relocated or portable ZCode install. FastPrompter reads the plan's API key from this file and never stores or logs it."))
        self.zcode_config.editingFinished.connect(self._set_zcode_config)
        form.addRow(tr("ZCode config file"), self.zcode_config)
        lay.addLayout(form)

        top_bar = QHBoxLayout()
        self.btn_auto_troubleshoot = QPushButton(
            literal_label(tr('⚡ Auto-Troubleshoot & Auto-Repair All')))
        self.btn_auto_troubleshoot.setToolTip(
            tr('Scan all AI sources, repair stale bridges, adopt candidate paths, and automatically enable detected coding plans.'))
        self.btn_auto_troubleshoot.clicked.connect(self._run_auto_troubleshoot)
        top_bar.addWidget(self.btn_auto_troubleshoot)

        refresh = QPushButton(tr('Refresh accounts and limits now'))
        refresh.clicked.connect(self._refresh_now)
        top_bar.addWidget(refresh)
        lay.addLayout(top_bar)

        self.lbl_troubleshoot_status = QLabel("")
        self._hint_style(self.lbl_troubleshoot_status)
        lay.addWidget(self.lbl_troubleshoot_status)

        self._build_cli_group(lay)

        # Codex section
        codex_box = QGroupBox(tr('Codex (ChatGPT / OpenAI)'))
        codex_lay = QVBoxLayout(codex_box)
        codex_lay.setContentsMargins(3, 2, 3, 2)
        codex_lay.setSpacing(2)
        codex_note = QLabel(
            tr('Codex quota is probed directly from the CLI via `codex app-server`. It authenticates via ~/.codex/auth.json (or sibling homes) and spends no quota.'))
        codex_note.setWordWrap(True)
        codex_lay.addWidget(codex_note)

        codex_btn_row = QHBoxLayout()
        self.btn_codex_login = QPushButton(tr('Log in to Codex…'))
        self.btn_codex_login.setToolTip(tr("Opens a console window to run 'codex login'"))
        self.btn_codex_login.clicked.connect(lambda: self._launch_login("codex"))
        codex_btn_row.addWidget(self.btn_codex_login)
        codex_btn_row.addStretch(1)
        codex_lay.addLayout(codex_btn_row)

        self.lbl_codex_sources = QLabel()
        self.lbl_codex_sources.setWordWrap(True)
        self._hint_style(self.lbl_codex_sources)
        codex_lay.addWidget(self.lbl_codex_sources)
        lay.addWidget(codex_box)

        claude_row = QHBoxLayout()
        self.btn_claude = QPushButton()
        self.btn_claude.clicked.connect(self._toggle_claude)
        claude_row.addWidget(self.btn_claude)
        self.btn_claude_login = QPushButton(tr('Log in to Claude…'))
        self.btn_claude_login.clicked.connect(lambda: self._launch_login("claude"))
        claude_row.addWidget(self.btn_claude_login)
        self.lbl_claude = QLabel()
        self.lbl_claude.setWordWrap(True)
        claude_row.addWidget(self.lbl_claude, 1)
        lay.addLayout(claude_row)
        # T-1267: with two or more Claude accounts the single aggregate row
        # is REPLACED by one bridge row per account, each carrying its own
        # Connect/Disconnect/Reconnect action bound to that account's exact
        # home. Empty and hidden until a refresh finds a multi-account
        # roster; the single-account case keeps the historical row above.
        self.claude_bridge_rows_box = QWidget()
        self.claude_bridge_rows_lay = QVBoxLayout(self.claude_bridge_rows_box)
        self.claude_bridge_rows_lay.setContentsMargins(0, 0, 0, 0)
        self.claude_bridge_rows_lay.setSpacing(2)
        self._claude_bridge_rows: dict[str, dict] = {}
        self.claude_bridge_rows_box.hide()
        lay.addWidget(self.claude_bridge_rows_box)
        explanation = QLabel(
            tr("Claude limits come from four read-only sources: the Claude Code CLI's own /usage answer (exact percentages AND reset times, the best of them), its status line, Claude Desktop's usage sampler (keeps the gauges alive when Claude Code is not running), and the refusals Claude Code journals when the API blocks a window. Nothing is estimated, and the existing status-line configuration is preserved and restored on disconnect. A second account is a second CLAUDE_CONFIG_DIR: ~/.claude-<name> homes are detected automatically, others go in 'Extra Claude homes' above. Each account row below connects or disconnects THAT account's own home only; the single row shown for one account acts on the default ~/.claude home."))
        explanation.setWordWrap(True)
        lay.addWidget(explanation)
        # T-1266 C6: the detection answer comes FIRST and is always shown --
        # including at one account. "How many Claude accounts does
        # FastPrompter think I have, and where did each come from?" used to be
        # answerable only by counting gauges, and the per-home diagnostic
        # lines appeared only once a second home existed, so a second account
        # that failed to be detected explained itself with silence.
        self.lbl_claude_accounts = QLabel()
        self.lbl_claude_accounts.setWordWrap(True)
        self._hint_style(self.lbl_claude_accounts)
        plain_text_label(self.lbl_claude_accounts)
        lay.addWidget(self.lbl_claude_accounts)
        self.lbl_claude_sources = QLabel()
        self.lbl_claude_sources.setWordWrap(True)
        self._hint_style(self.lbl_claude_sources)
        plain_text_label(self.lbl_claude_sources)
        lay.addWidget(self.lbl_claude_sources)

        antigravity_note = QLabel(
            tr("Antigravity's CLI (agy) reports exact percentages for every quota pool it bills — its own Gemini models and the Claude/GPT models it hosts are separate pools with separate weekly and 5-hour limits. Without the CLI only its own 429 refusals are readable: the window reads 0% until that reset and then reports unknown again, never an invented number."))
        antigravity_note.setWordWrap(True)
        lay.addWidget(antigravity_note)

        agy_row = QHBoxLayout()
        self.btn_antigravity_login = QPushButton(tr('Log in to Antigravity…'))
        self.btn_antigravity_login.clicked.connect(lambda: self._launch_login("antigravity"))
        agy_row.addWidget(self.btn_antigravity_login)
        agy_row.addStretch(1)
        lay.addLayout(agy_row)

        self.lbl_antigravity_sources = QLabel()
        self.lbl_antigravity_sources.setWordWrap(True)
        self._hint_style(self.lbl_antigravity_sources)
        lay.addWidget(self.lbl_antigravity_sources)

        self._build_zcode_group(lay)
        self._build_freebuff_group(lay)
        lay.addStretch(1)
        self.sources_page = page
        self._install_tab_page(4, page)
        # T-1639: these probes stat/scan vendor homes and the process table.
        # Run them after the tab switch paints so the Sources tab itself
        # opens within the 100 ms switching budget; labels fill in on the
        # next event-loop turn.
        QTimer.singleShot(0, lambda: self._refresh_sources_status())

    def _refresh_sources_status(self):
        if sip.isdeleted(self):
            return
        self._refresh_codex_status()
        self._refresh_claude_status()
        self._refresh_antigravity_status()
        self._refresh_zcode_status()
        self._refresh_freebuff_status()

    # -- ZCode: the one source that goes over the network ------------------
    def _build_zcode_group(self, parent_lay):
        """Opt-in switch, plan list, and exactly what enabling it will do.

        Every other source is a local file or a local CLI. ZCode has neither —
        no ``/usage`` command exists and its cached quota sits in a LevelDB the
        running app holds open — so the only way to read it is the endpoint its
        own client calls. That is a credentialed outbound request, which is
        never something to switch on quietly, so the consent lives here with the
        exact destination written out.
        """
        self.cb_zcode = QCheckBox(tr('Read ZCode (GLM Coding Plan) limits'))
        self.cb_zcode.setChecked(
            str(self.data.get("limit_zcode_enabled", "False")) == "True")
        self.cb_zcode.setToolTip(
            tr('One HTTPS GET per sweep to https://api.z.ai/api/monitor/usage/quota/limit, authenticated with the API key already in your ZCode config. It is a billing monitor, not a model call, so it spends no tokens and no quota.'))
        self.cb_zcode.toggled.connect(self._toggle_zcode)
        parent_lay.addWidget(self.cb_zcode)

        note = QLabel(
            tr("ZCode is the only limit source that leaves this machine: it ships no /usage command, and its own cached numbers sit in a database the running app keeps locked. When enabled, FastPrompter asks the same monitor endpoint the ZCode app asks, reading the API key from ZCode's config for one Authorization header — never logged, never stored, never shown. Only Z.ai and BigModel hosts are accepted, over verified HTTPS. Reported: the 5-hour prompt pool and the weekly quota, both from the plan's own credit meter."))
        note.setWordWrap(True)
        parent_lay.addWidget(note)

        self.lbl_zcode_sources = QLabel()
        self.lbl_zcode_sources.setWordWrap(True)
        self._hint_style(self.lbl_zcode_sources)
        parent_lay.addWidget(self.lbl_zcode_sources)

        self.btn_zcode_quick_enable = QPushButton(tr('Enable detected ZCode Plan'))
        self.btn_zcode_quick_enable.setToolTip(tr('Turn on ZCode limit monitoring for detected plans'))
        self.btn_zcode_quick_enable.clicked.connect(lambda: self.cb_zcode.setChecked(True))
        self.btn_zcode_quick_enable.hide()
        parent_lay.addWidget(self.btn_zcode_quick_enable)

    def _set_zcode_config(self):
        self.data["limit_zcode_config"] = self.zcode_config.text().strip()
        self._commit()
        self.service.reconfigure_async(self.data)
        self._refresh_zcode_status()

    def _toggle_zcode(self, checked):
        self.data["limit_zcode_enabled"] = "True" if checked else "False"
        self._commit()
        self.service.reconfigure_async(self.data)
        selector = getattr(self, "account_selector", None)
        if selector is not None and not sip.isdeleted(selector):
            selector.sync(force=True)
        self._refresh_zcode_status()

    def _refresh_zcode_status(self):
        """One line per configured plan, so a silent gauge is explainable."""
        label = getattr(self, "lbl_zcode_sources", None)
        if label is None:
            return
        try:
            from fastprompter.core.usage_limits.providers.zcode import (
                source_status,
            )
            state = source_status(
                str(self.data.get("limit_zcode_config", "") or "") or None)
        except Exception as exc:
            label.setText(tr("ZCode sources unavailable: {exc}").format(exc=exc))
            return
        btn_quick = getattr(self, "btn_zcode_quick_enable", None)
        usable = [p for p in state.get("plans", []) if p.get("has_key")]
        if btn_quick is not None:
            if usable and str(self.data.get("limit_zcode_enabled", "False")) != "True":
                btn_quick.show()
            else:
                btn_quick.hide()
        if not state["config_found"]:
            label.setText(tr("ZCode: config not found at {path}").format(
                path=state['config_path'] or '?'))
            return
        lines = [f"Config: {state['config_path']}"]
        if not state["plans"]:
            lines.append(tr("Plans: none usable — log in to a Coding Plan in "
                            "ZCode, or the entry is disabled there"))
        for plan in state["plans"]:
            if not plan["endpoint"]:
                detail = tr("configured host is not a known Z.ai / BigModel "
                            "endpoint — refusing to send credentials there")
            elif plan["has_key"]:
                detail = tr("key present · {endpoint}").format(
                    endpoint=plan['endpoint'])
            else:
                detail = tr("no API key in ZCode's config")
            lines.append(f"{plan['label']}: {detail}")
        if str(self.data.get("limit_zcode_enabled", "False")) != "True":
            lines.append(tr("Currently off — nothing is requested."))
        label.setText("\n".join(lines))

    def _build_freebuff_group(self, parent_lay):
        """Opt-in switch and exactly what enabling it will do.

        Freebuff is the second limit source that leaves this machine: its
        desktop app keeps quota in memory only, so the only truthful read is
        the same session endpoint the app itself polls — a read-only GET that
        admits no session and spends no Freebucks. The token comes from
        Freebuff's own state file, never from FastPrompter.
        """
        self.cb_freebuff = QCheckBox(tr('Read Freebuff (Freebucks) limits'))
        self.cb_freebuff.setChecked(
            str(self.data.get("limit_freebuff_enabled", "False")) == "True")
        self.cb_freebuff.setToolTip(
            tr('One read-only HTTPS GET per sweep to www.codebuff.com/api/v1/freebuff/session — the same call Freebuff Desktop itself makes to refresh its header. It creates no session and spends no Freebucks.'))
        self.cb_freebuff.toggled.connect(self._toggle_freebuff)
        parent_lay.addWidget(self.cb_freebuff)

        note = QLabel(
            tr("Freebuff Desktop shows its Freebucks balance in memory only, so FastPrompter asks the same session endpoint the app itself polls — a read-only GET (no session is created, nothing is spent). The sign-in token is read from Freebuff's own state file for one Authorization header — never logged, never stored, never shown. Only the vendor's own host is accepted, over verified HTTPS. Reported: the daily Freebucks pool, the wallet balance, and per-model prices in the tooltip."))
        note.setWordWrap(True)
        parent_lay.addWidget(note)

        self.lbl_freebuff_sources = QLabel()
        self.lbl_freebuff_sources.setWordWrap(True)
        self._hint_style(self.lbl_freebuff_sources)
        parent_lay.addWidget(self.lbl_freebuff_sources)

        self.btn_freebuff_quick_enable = QPushButton(tr('Enable detected Freebuff account'))
        self.btn_freebuff_quick_enable.setToolTip(
            tr('Turn on Freebuff limit monitoring for the signed-in account'))
        self.btn_freebuff_quick_enable.clicked.connect(
            lambda: self.cb_freebuff.setChecked(True))
        self.btn_freebuff_quick_enable.hide()
        parent_lay.addWidget(self.btn_freebuff_quick_enable)

        # T-1243 spec 27: the FULL model-price table lives here, compact and
        # sorted by price then model -- the hover panel only shows a bounded
        # subset and points at this view.
        self.lbl_freebuff_prices_title = QLabel(tr('Freebuff model prices'))
        self._hint_style(self.lbl_freebuff_prices_title)
        self.lbl_freebuff_prices_title.hide()
        parent_lay.addWidget(self.lbl_freebuff_prices_title)
        self.tbl_freebuff_prices = QTableWidget(0, 2)
        self.tbl_freebuff_prices.setHorizontalHeaderLabels(["Model", "FB/hour"])
        self.tbl_freebuff_prices.verticalHeader().setVisible(False)
        self.tbl_freebuff_prices.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers)
        self.tbl_freebuff_prices.setSelectionMode(
            QTableWidget.SelectionMode.NoSelection)
        self.tbl_freebuff_prices.setShowGrid(False)
        self.tbl_freebuff_prices.setAlternatingRowColors(True)
        self.tbl_freebuff_prices.setMaximumHeight(190)
        self.tbl_freebuff_prices.hide()
        parent_lay.addWidget(self.tbl_freebuff_prices)

    def _toggle_freebuff(self, checked):
        self.data["limit_freebuff_enabled"] = "True" if checked else "False"
        self._commit()
        self.service.reconfigure_async(self.data)
        selector = getattr(self, "account_selector", None)
        if selector is not None and not sip.isdeleted(selector):
            selector.sync(force=True)
        self._refresh_freebuff_status()

    def _refresh_freebuff_status(self):
        """One line: is Freebuff signed in, and what would enabling read."""
        label = getattr(self, "lbl_freebuff_sources", None)
        if label is None:
            return
        try:
            from fastprompter.core.usage_limits.providers.freebuff import (
                source_status,
            )
            state = source_status(
                str(self.data.get("limit_freebuff_state", "") or "") or None,
                enabled=str(self.data.get("limit_freebuff_enabled", "False")) == "True")
        except Exception as exc:
            label.setText(tr("Freebuff sources unavailable: {exc}").format(exc=exc))
            return
        btn_quick = getattr(self, "btn_freebuff_quick_enable", None)
        signed_in = bool(state.get("signed_in"))
        if btn_quick is not None:
            if signed_in and not state.get("enabled"):
                btn_quick.show()
            else:
                btn_quick.hide()
        account = state.get("account") or {}
        who = (account.get("name") or account.get("email")
               or tr("signed in"))
        if not state.get("state_found"):
            label.setText(tr("Freebuff: Desktop state not found at {path}").format(
                path=state.get('state_path') or '?'))
            return
        if not signed_in:
            label.setText(tr('Freebuff: not signed in — sign in inside Freebuff Desktop first'))
            return
        lines = [tr("Freebuff: signed in as {who} · read-only GET {ep}").format(
            who=who, ep=state.get('endpoint', ''))]
        if not state.get("enabled"):
            lines.append(tr("Currently off — nothing is requested."))
        label.setText("\n".join(lines))
        self._refresh_freebuff_prices()

    def _freebuff_prices(self) -> dict:
        """The newest model-price map from the service snapshot ({} if none)."""
        try:
            snapshot = self.service.state_copy
        except Exception:
            return {}
        for account in getattr(snapshot, "accounts", ()) or ():
            if getattr(account, "provider_id", "") != "freebuff":
                continue
            shot = (getattr(snapshot, "snapshots", {}) or {}).get(account.key)
            meta = getattr(shot, "provider_metadata", None) or {}
            prices = meta.get("model_prices")
            if isinstance(prices, dict) and prices:
                return prices
        return {}

    def _refresh_freebuff_prices(self):
        """Fill the compact Model / FB-hour table; hide it when unknown."""
        table = getattr(self, "tbl_freebuff_prices", None)
        title = getattr(self, "lbl_freebuff_prices_title", None)
        if table is None:
            return
        from fastprompter.core.usage_limits.freebuff_format import (
            full_price_rows,
        )

        rows = full_price_rows(self._freebuff_prices())
        table.setRowCount(len(rows))
        for index, (name, price) in enumerate(rows):
            table.setItem(index, 0, QTableWidgetItem(name))
            item = QTableWidgetItem(price)
            item.setTextAlignment(Qt.AlignmentFlag.AlignRight
                                  | Qt.AlignmentFlag.AlignVCenter)
            table.setItem(index, 1, item)
        table.resizeColumnsToContents()
        table.setVisible(bool(rows))
        if title is not None:
            title.setVisible(bool(rows))

    def _set_antigravity_dir(self):
        self.data["limit_antigravity_dir"] = self.antigravity_dir.text().strip()
        self._commit()
        self.service.reconfigure_async(self.data)

    def _refresh_antigravity_status(self):
        label = getattr(self, "lbl_antigravity_sources", None)
        if label is None:
            return
        try:
            from fastprompter.core.usage_limits.providers.antigravity import (
                source_status,
            )
            state = source_status(
                str(self.data.get("limit_antigravity_dir", "") or "") or None)
        except Exception as exc:
            label.setText(tr("Antigravity sources unavailable: {exc}").format(exc=exc))
            return
        if not state["installed"]:
            label.setText(tr("Antigravity: not found at {path}").format(
                path=state['data_dir'] or '?'))
            return
        lines = []
        if state.get("cli_installed"):
            if state.get("cli_authenticated", True):
                lines.append(tr("CLI: {path} · exact percentages per quota pool"
                                ).format(path=state['cli_path']))
            else:
                lines.append(tr("CLI: {path} · not logged in (click "
                                "'Log in to Antigravity…' below to authenticate)"
                                ).format(path=state['cli_path']))
        else:
            lines.append(tr("CLI: not installed — install it above; without it "
                            "only Antigravity's own refusals are readable"))
        if state["blocked_until"]:
            import datetime
            until = datetime.datetime.fromtimestamp(
                state["blocked_until"]).strftime("%a %H:%M")
            lines.append(tr("Refusal journal: quota blocked until {until}").format(until=until))
        elif state["observed_at"]:
            import datetime
            seen = datetime.datetime.fromtimestamp(
                state["observed_at"]).strftime("%d.%m %H:%M")
            lines.append(tr("Refusal journal: no active block · last refusal {seen}").format(seen=seen))
        else:
            lines.append(tr("Refusal journal: no refusal recorded"))
        label.setText("\n".join(lines))

    def _set_refresh(self, value):
        self.data["limit_gauges_refresh_sec"] = int(value)
        self.main_win.limit_gauges.sync()
        self._commit()

    def _set_extra_homes(self):
        self.data["limit_codex_homes"] = self.extra_homes.text().strip()
        self._commit()
        self.service.reconfigure_async(self.data)

    def _set_claude_homes(self):
        self.data["limit_claude_homes"] = self.claude_homes.text().strip()
        self._commit()
        self.service.reconfigure_async(self.data)
        self._refresh_claude_accounts()
        self._refresh_claude_sources()

    def _refresh_codex_status(self):
        label = getattr(self, "lbl_codex_sources", None)
        if label is None:
            return
        try:
            from fastprompter.core.usage_limits.providers.codex import source_status
            extra = [h.strip() for h in str(self.data.get("limit_codex_homes", "") or "").split(",") if h.strip()]
            status = source_status(extra)
        except Exception as exc:
            label.setText(tr("Codex sources unavailable: {exc}").format(exc=exc))
            return
        lines = []
        if status.get("cli_installed"):
            lines.append(tr("CLI: {path} · ready for JSON-RPC probe").format(
                path=status['cli_path']))
            if hasattr(self, "btn_codex_login"):
                self.btn_codex_login.setEnabled(True)
        else:
            lines.append(tr("CLI: not installed — install it above under Agent CLIs"))
            if hasattr(self, "btn_codex_login"):
                self.btn_codex_login.setEnabled(False)
        homes = status.get("homes", [])
        if status.get("auth_found"):
            active = [h["path"] for h in homes if h.get("has_auth")]
            lines.append(tr("Authentication: active ({n} home(s) with auth.json)").format(
                n=len(active)))
        else:
            if homes:
                lines.append(tr("Authentication: not logged in (~/.codex/auth.json missing) · click 'Log in to Codex…'"))
            else:
                lines.append(tr("Authentication: no Codex home directory found · click 'Log in to Codex…' to authenticate"))
        label.setText("\n".join(lines))

    def _refresh_now(self):
        if hasattr(self, "btn_refresh"):
            self.btn_refresh.setEnabled(False)
            self.btn_refresh.setText(tr('Refreshing...'))
        self.service.discover()
        self.service.refresh()
        selector = getattr(self, "account_selector", None)
        if selector is not None and not sip.isdeleted(selector):
            selector.sync(force=True)
        overview = getattr(self, "overview", None)
        if overview is not None:
            overview.refresh()
        self._refresh_overview_status()
        self._refresh_cli_rows()
        self._refresh_codex_status()
        self._refresh_claude_status()
        self._refresh_antigravity_status()
        self._refresh_zcode_status()
        self._refresh_freebuff_status()
        if hasattr(self.main_win, "limit_gauges"):
            self.main_win.limit_gauges.refresh_view()
        if hasattr(self.main_win, "_update_limit_timer_label"):
            self.main_win._update_limit_timer_label()

    def _claude_accounts(self) -> list:
        """The service's discovered Claude accounts (empty when unknown)."""
        try:
            state = self.service.state_copy
            return [a for a in state.accounts
                    if getattr(a, "provider_id", "") == "claude"]
        except Exception:
            return []

    @staticmethod
    def claude_bridge_row_state(home) -> tuple[str, str]:
        """(status text, button label) for ONE Claude home. Qt-free.

        Raises nothing: an unreadable home reports a configuration error for
        ITSELF and never for its siblings.
        """
        from fastprompter.core.usage_limits.claude_statusline import bridge_status
        try:
            status = bridge_status(home)
        except Exception as exc:
            return tr("Configuration error: {exc}").format(exc=exc), tr("Connect Claude Code")
        if status.get("stale"):
            # The command records absolute interpreter/launcher paths, so a
            # moved checkout or a switch to the frozen build leaves Claude
            # Code running a path that no longer exists — silently.
            return tr("Connected to an OLD FastPrompter path · press "
                      "Reconnect to repair"), tr("Reconnect Claude Code")
        if status["connected"] and status["has_cache"]:
            return tr("Connected · structured limits received"), tr("Disconnect Claude Code")
        if status["connected"]:
            return tr("Connected · waiting for first Claude API response"), tr("Disconnect Claude Code")
        return tr("Not connected"), tr("Connect Claude Code")

    def _sync_claude_bridge_rows(self, accounts) -> None:
        """Rebuild per-account bridge rows only when the roster changes.

        Each row's button is bound to the account's EXACT home at creation
        and never rebound in place (T-1267): a home that disappears takes
        its row and its binding with it, a new home gets a fresh row, and a
        plain status refresh can never silently re-target an action at a
        different account.
        """
        box = getattr(self, "claude_bridge_rows_box", None)
        if box is None:
            return
        homes = {account.source_path: account for account in accounts}
        for home in list(self._claude_bridge_rows):
            if home not in homes:
                row = self._claude_bridge_rows.pop(home)
                row["widget"].setParent(None)
                row["widget"].deleteLater()
        for home, account in homes.items():
            row = self._claude_bridge_rows.get(home)
            if row is None:
                widget = QWidget()
                row_lay = QHBoxLayout(widget)
                row_lay.setContentsMargins(0, 0, 0, 0)
                label = QLabel()
                label.setWordWrap(True)
                button = QPushButton()
                button.clicked.connect(
                    lambda _checked=False, bound=home:
                        self._toggle_claude_for_home(bound))
                row_lay.addWidget(label, 1)
                row_lay.addWidget(button)
                self.claude_bridge_rows_lay.addWidget(widget)
                row = {"widget": widget, "label": label, "button": button}
                self._claude_bridge_rows[home] = row
            text, button_text = self.claude_bridge_row_state(home)
            row["label"].setText(f"{account.display_name} · {home}\n{text}")
            row["button"].setText(button_text)
        box.setVisible(bool(self._claude_bridge_rows))

    def _toggle_claude_for_home(self, home) -> None:
        """Connect, disconnect, or repair ONE Claude home's status-line bridge.

        The action carries the EXACT account home that initiated it (T-1267):
        no default-home fallback, and no other home's settings, sidecar
        backup or rate-limit cache is touched. A STALE bridge needs a
        reinstall, not a disconnect: disconnecting would hand the user back
        their old status line and leave the feed off, when what they asked
        for is the feed working again.
        """
        from fastprompter.core.usage_limits.claude_statusline import (
            bridge_status,
            install_bridge,
            uninstall_bridge,
        )
        try:
            status = bridge_status(home)
            if status.get("stale"):
                install_bridge(home)
            elif status.get("connected"):
                uninstall_bridge(home)
            else:
                install_bridge(home)
        except Exception as exc:
            QMessageBox.warning(
                self, tr('Claude Code limits'),
                tr("Could not update the Claude statusLine for\n{home}:\n\n{exc}").format(
                    home=home, exc=exc))
        self._refresh_claude_status()
        service = getattr(self, "service", None)
        reconfigure = getattr(service, "reconfigure_async", None)
        if reconfigure is not None:
            reconfigure(self.data)

    def _refresh_claude_status(self):
        if "lbl_claude" not in self.__dict__:
            # Sources page not built yet (lazy tab, T-1639): nothing to fill.
            return
        accounts = self._claude_accounts()
        button = getattr(self, "btn_claude", None)
        label = getattr(self, "lbl_claude", None)
        if len(accounts) > 1:
            # T-1267: a multi-account roster gets one control row per
            # account; the aggregate row would act on the default
            # ~/.claude home no matter which account the user meant.
            if button is not None:
                button.hide()
            if label is not None:
                label.hide()
            self._sync_claude_bridge_rows(accounts)
            self._refresh_claude_accounts()
            self._refresh_claude_sources()
            return
        if button is not None:
            button.show()
        if label is not None:
            label.show()
        self._sync_claude_bridge_rows([])
        default_home = None
        if accounts:
            default_home = accounts[0].source_path
        try:
            from fastprompter.core.usage_limits.claude_statusline import bridge_status
            status = bridge_status(default_home)
            if status.get("stale"):
                # The command records absolute interpreter/launcher paths, so a
                # moved checkout or a switch to the frozen build leaves Claude
                # Code running a path that no longer exists — silently.
                text = tr("Connected to an OLD FastPrompter path · press "
                          "Reconnect to repair")
            elif status["connected"] and status["has_cache"]:
                text = tr("Connected · structured limits received")
            elif status["connected"]:
                text = tr("Connected · waiting for first Claude API response")
            else:
                text = tr("Not connected")
            if button is not None:
                if status.get("stale"):
                    button.setText(tr('Reconnect Claude Code'))
                else:
                    button.setText(
                        tr("Disconnect Claude Code") if status["connected"]
                        else tr("Connect Claude Code"))
            if label is not None:
                label.setText(text)
        except Exception as exc:
            if button is not None:
                button.setText(tr('Connect Claude Code'))
            if label is not None:
                label.setText(tr("Configuration error: {exc}").format(exc=exc))
        self._refresh_claude_accounts()
        self._refresh_claude_sources()

    def claude_accounts_lines(self) -> list[str]:
        """The detection summary, as plain lines. One row per account.

        Deliberately Qt-free so the CONTENT can be asserted directly: the
        count sentence, then name / badge / home / credentials / status line /
        current quota-data state for every discovered Claude account. The data
        state is read from the service snapshots the gauges draw, so this row
        and the header can never disagree, and nothing here is invented when a
        source is silent.
        """
        from fastprompter.core.usage_limits.providers.claude import (
            accounts_report,
            detected_summary,
        )
        from fastprompter.ui.limit_account_selector import short_account_label
        try:
            state = self.service.state_copy
            accounts = [a for a in state.accounts
                        if getattr(a, "provider_id", "") == "claude"]
            rows = accounts_report(accounts, state.snapshots)
        except Exception as exc:
            return [tr("Claude accounts unavailable: {exc}").format(exc=exc)]
        badges = {}
        for account in accounts:
            try:
                badges[account.key] = short_account_label(account, self.data)
            except Exception:
                badges[account.key] = ""
        lines = [detected_summary(len(rows))]
        for row in rows:
            badge = badges.get(row["key"], "")
            origin = (tr("default home") if row["is_default"]
                      else _home_kind_label(row["kind"]))
            creds = tr("yes") if row["has_credentials"] else tr("no")
            if not row["bridge_connected"]:
                bridge = tr("no")
            elif row["bridge_has_cache"]:
                bridge = tr("yes (cache present)")
            else:
                bridge = tr("yes (no cache yet)")
            badge_text = f" [{badge}]" if badge else ""
            name = row["name"]
            path = row["path"]
            # `quota data:` takes the provider's own "fresh"/"stale"/
            # "unavailable" token, so it needs the same treatment as the kinds.
            data = tr(row["data_state"] or "unavailable")
            # Not a tr() key: this line carries no words, only the three
            # already-translated values and their separators. A key here
            # would earn 29 byte-identical allowlist verdicts and translate
            # nothing.
            lines.append(f"  {name}{badge_text} · {origin} · {path}")
            lines.append(tr("      credentials: {creds} · status line: {bridge}"
                         " · quota data: {state}").format(
                             creds=creds, bridge=bridge, state=data))
        return lines

    def _refresh_claude_accounts(self):
        label = getattr(self, "lbl_claude_accounts", None)
        if label is None:
            return
        label.setText("\n".join(self.claude_accounts_lines()))

    def _refresh_claude_sources(self):
        """One line per Claude source, so a silent gauge is explainable."""
        label = getattr(self, "lbl_claude_sources", None)
        if label is None:
            return
        try:
            from fastprompter.core.usage_limits.providers.claude import (
                homes_status,
                source_status,
            )
            state = source_status()
        except Exception as exc:
            label.setText(tr("Claude sources unavailable: {exc}").format(exc=exc))
            return
        lines = []
        try:
            from fastprompter.core.usage_limits.service import parse_home_list
            homes = homes_status(parse_home_list(
                self.data.get("limit_claude_homes", "")))
        except Exception:
            homes = []
        if len(homes) > 1:
            # Only worth the two extra lines once a second account exists; on a
            # single-account machine this block stays invisible.
            for home in homes:
                role = (tr("default home") if home["is_default"]
                        else _home_kind_label(home["kind"]))
                bridge = (tr("status line connected") if home["bridge_connected"]
                          else tr("status line not connected \u00b7 read via CLI"))
                lines.append(tr("Home ({role}): {path} \u00b7 {bridge}").format(
                    role=role, path=home['path'], bridge=bridge))
        if state.get("cli_installed"):
            lines.append(tr("CLI: {path} · exact percentages and reset times"
                            ).format(path=state['cli_path']))
        else:
            lines.append(tr("CLI: not installed — install it above for exact "
                            "percentages and reset times"))
        if state["bridge_connected"]:
            lines.append(tr("Status line (default home): connected · ")
                         + (tr("cache present") if state["bridge_has_cache"]
                            else tr("no cache yet (Claude Code must render it)")))
        else:
            lines.append(tr("Status line (default home): not connected"))
        windows = state["desktop_windows"]
        if windows:
            age = state["desktop_age_s"] or 0
            detail = ", ".join(
                f"{_desktop_window_name(key)} "
                + tr("{n}% used").format(n=int(round(value)))
                for key, value in sorted(windows.items()))
            freshness = (tr("live") if state["desktop_fresh"]
                         else tr("stale"))
            lines.append(tr("Claude Desktop sampler: {detail} · "
                         "{mins} min old ({fresh})").format(
                             detail=detail, mins=int(age // 60),
                             fresh=freshness))
        else:
            lines.append(tr("Claude Desktop sampler: no samples found"))
        blocked = state["blocked_windows"]
        if blocked:
            import datetime
            detail = ", ".join(
                tr("{name} until {when}").format(
                    name=_desktop_window_name(key),
                    when=datetime.datetime.fromtimestamp(
                        block["resets_at"]).strftime("%H:%M"))
                for key, block in sorted(blocked.items()))
            lines.append(tr("Claude Code refusals: blocked {detail}").format(detail=detail))
        label.setText("\n".join(lines))

    def _toggle_claude(self):
        """The single-account row: act on the DEFAULT account's own home.

        Historical default-account behaviour (T-1267), now carrying the
        discovered default home explicitly instead of relying on the
        ambient ~/.claude; with no discovered account the bridge layer's
        own default resolution applies, exactly as before.
        """
        accounts = self._claude_accounts()
        home = None
        for account in accounts:
            if (getattr(account, "metadata", None) or {}).get("is_default"):
                home = account.source_path
                break
        if home is None and accounts:
            home = accounts[0].source_path
        self._toggle_claude_for_home(home)

    def _run_auto_troubleshoot(self):
        """Perform automated safe repairs and scan all providers."""
        try:
            from fastprompter.core.usage_limits.troubleshooter import auto_heal_all
            result = auto_heal_all(self.data, self.service)
        except Exception as exc:
            QMessageBox.warning(
                self, tr('Auto-Troubleshoot'),
                tr("Auto-troubleshoot failed:\n\n{exc}").format(exc=exc))
            return

        self._commit()
        selector = getattr(self, "account_selector", None)
        if selector is not None and not sip.isdeleted(selector):
            selector.sync(force=True)
        overview = getattr(self, "overview", None)
        if overview is not None:
            overview.refresh()
        self._refresh_overview_status()
        self._refresh_cli_rows()
        self._refresh_codex_status()
        self._refresh_claude_status()
        self._refresh_antigravity_status()
        self._refresh_zcode_status()
        self._refresh_freebuff_status()
        if hasattr(self.main_win, "limit_gauges"):
            self.main_win.limit_gauges.sync()
            self.main_win.limit_gauges.refresh_view()

        healed = result.get("healed", [])
        remaining = result.get("remaining_issues", [])
        accounts_count = result.get("accounts_count", 0)

        status_text = tr("Auto-heal: {n} fix(es) · {accounts} account(s) "
                         "reporting").format(n=len(healed), accounts=accounts_count)
        if hasattr(self, "lbl_troubleshoot_status"):
            self.lbl_troubleshoot_status.setText(status_text)

        if not getattr(self, "_suppress_dialogs_for_tests", False):
            self._show_troubleshoot_summary(healed, remaining, accounts_count, result.get("diagnostics", {}))

    def _show_troubleshoot_summary(self, healed, remaining, accounts_count, diagnostics):
        dialog = QDialog(self)
        dialog.setWindowTitle(tr('AI Limits Auto-Troubleshoot'))
        dialog.setMinimumWidth(460)
        lay = QVBoxLayout(dialog)
        lay.setSpacing(8)

        if healed:
            box_h = QGroupBox(tr('Automated Repairs Completed'))
            box_h_lay = QVBoxLayout(box_h)
            for h in healed:
                lbl = QLabel(f"✓ {h}")
                lbl.setStyleSheet("color: #4caf50; font-weight: bold;")
                box_h_lay.addWidget(lbl)
            lay.addWidget(box_h)

        if accounts_count > 0:
            succ = QLabel(tr("★ {n} account(s) reporting quota live!").format(
                n=accounts_count))
            succ.setStyleSheet("font-weight: bold; font-size: 12px;")
            lay.addWidget(succ)

        if remaining:
            box_r = QGroupBox(tr('Remaining Setup Items'))
            box_r_lay = QVBoxLayout(box_r)
            for r in remaining:
                lbl = QLabel(f"• {r}")
                lbl.setWordWrap(True)
                box_r_lay.addWidget(lbl)
            lay.addWidget(box_r)

            act_box = QHBoxLayout()
            codex_diag = diagnostics.get("codex", {})
            if codex_diag.get("status_code") == "needs_login":
                btn = QPushButton(tr('Log in to Codex…'))
                btn.clicked.connect(lambda: [dialog.accept(), self._launch_login("codex")])
                act_box.addWidget(btn)
            elif codex_diag.get("status_code") == "needs_install":
                btn = QPushButton(tr('Install Codex CLI'))
                btn.clicked.connect(lambda: [dialog.accept(), self._install_cli("codex")])
                act_box.addWidget(btn)

            claude_diag = diagnostics.get("claude", {})
            if claude_diag.get("status_code") == "needs_install":
                btn = QPushButton(tr('Install Claude CLI'))
                btn.clicked.connect(lambda: [dialog.accept(), self._install_cli("claude")])
                act_box.addWidget(btn)

            agy_diag = diagnostics.get("antigravity", {})
            if not agy_diag.get("details", {}).get("cli_installed"):
                btn = QPushButton(tr('Install Antigravity CLI'))
                btn.clicked.connect(lambda: [dialog.accept(), self._install_cli("antigravity")])
                act_box.addWidget(btn)
            elif agy_diag.get("status_code") == "needs_login":
                # The CLI is present but has no stored session, so probing is
                # refused on purpose (no surprise browser). Offer the explicit
                # login here — auto-pressing it would be the popup we avoid.
                btn = QPushButton(tr('Log in to Antigravity…'))
                btn.clicked.connect(lambda: [dialog.accept(), self._launch_login("antigravity")])
                act_box.addWidget(btn)

            lay.addLayout(act_box)

        btn_box = QHBoxLayout()
        btn_box.addStretch(1)
        close_btn = QPushButton(tr('Close'))
        close_btn.clicked.connect(dialog.accept)
        btn_box.addWidget(close_btn)
        lay.addLayout(btn_box)
        dialog.exec()

    def _launch_login(self, vendor: str):
        try:
            from fastprompter.core.usage_limits.troubleshooter import launch_vendor_login
            if vendor == "antigravity":
                msg = tr(
                    "FastPrompter is about to open a console named "
                    "'FastPrompter - Antigravity sign-in'. A Google sign-in page may "
                    "then open in your browser.\n\n"
                    "1. Sign in with your Google account in the browser.\n"
                    "2. Copy the authorization code shown there.\n"
                    "3. Paste that code into the named console window and press Enter.\n\n"
                    "Do not paste the code into the Antigravity editor or the "
                    "FastPrompter text area. A code from an earlier sign-in cannot be "
                    "reused.\n\n"
                    "Dismiss this message to start sign-in. When it finishes, return here "
                    "and click 'Refresh limits now'."
                )
                # Explain the otherwise alarming browser/code flow BEFORE it
                # starts.  The visible console repeats the destination while
                # the browser is open, so the instruction cannot disappear at
                # the exact moment it is needed.
                QMessageBox.information(
                    self, tr('Antigravity sign-in instructions'), msg)
                launch_vendor_login(vendor)
            else:
                launch_vendor_login(vendor)
                msg = tr(
                    "A console window opened for {vendor} login.\n\n"
                    "Complete the login in that window, then return here and click "
                    "'Refresh accounts and limits now'."
                ).format(vendor=vendor.title())
                QMessageBox.information(
                    self, tr("Log in to {vendor}").format(vendor=vendor.title()), msg)
        except Exception as exc:
            QMessageBox.warning(self, tr("Log in to {vendor}").format(vendor=vendor.title()), tr("Could not launch login:\n\n{exc}").format(exc=exc))
