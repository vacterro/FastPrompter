"""Qt quota surfaces: only authoritative absence leaves the quota UI.

A provider that explicitly reports no active subscription has no quota to
meter, so its row stays out of the header gauge, hover card and overview --
and remains discoverable in the account selector. Live accounts, auth
diagnostics, rate-limit backoffs, provider outages and positive wallets stay
visible, and recovery after refresh restores the account everywhere.
"""

from __future__ import annotations

from _qt_retire import retire
from PyQt6.QtGui import QImage
from PyQt6.QtWidgets import QLabel, QWidget

from fastprompter.core.usage_limits.model import (
    AUTH_REQUIRED,
    ERROR,
    FIVE_HOUR,
    OK,
    UNAVAILABLE,
    WEEKLY,
    AccountRef,
    UsageSnapshot,
    UsageWindow,
)
from fastprompter.ui.limit_account_selector import LimitAccountSelector
from fastprompter.ui.limit_gauges import LimitGauges
from fastprompter.ui.limit_hover_card import LimitHoverCard
from fastprompter.ui.limit_overview import LimitOverview


class _State:
    def __init__(self, accounts=(), snapshots=None, status="IDLE"):
        self.accounts = list(accounts)
        self.snapshots = dict(snapshots or {})
        self.status = status
        self.identity_report = {}


class _Service:
    def __init__(self, accounts=(), snapshots=None):
        self._state = _State(accounts, snapshots)

    @property
    def state_copy(self):
        return self._state

    def add_callback(self, cb):
        pass

    def schedule_auto(self, seconds):
        pass


class _MainWin(QWidget):
    def __init__(self):
        super().__init__()
        self.data = {"limit_gauges_style": "bars"}
        self._theme_cache = {}

    def mark_dirty(self, domain=None):
        pass


def _empty_windows():
    return [
        UsageWindow.unavailable(FIVE_HOUR),
        UsageWindow.unavailable(WEEKLY),
    ]


def _live_windows():
    return [
        UsageWindow(FIVE_HOUR, 300, True, 20.0, 80.0),
        UsageWindow(WEEKLY, 10080, True, 40.0, 60.0),
    ]


def _expired_snapshot(account):
    return UsageSnapshot(
        account, UNAVAILABLE, _empty_windows(), plan_type=None,
        error_code="no_plan",
        error_summary="this ZCode account has no active Coding Plan",
        provider_metadata={"subscription_state": "none"})


def _fixture():
    expired = AccountRef("zcode", "expired", "ZCode Expired", "configured")
    live = AccountRef("codex", "live", "Codex Live", "auto_default")
    auth = AccountRef("claude", "auth", "Claude Auth", "auto_default")
    backoff = AccountRef("commandcode", "backoff", "CommandCode Backoff",
                         "runtime")
    wallet = AccountRef("freebuff", "wallet", "Freebuff Wallet", "configured")
    snapshots = {
        expired.key: _expired_snapshot(expired),
        live.key: UsageSnapshot(
            live, OK, _live_windows(), plan_type="plus",
            provider_metadata={"subscription_state": "active"}),
        auth.key: UsageSnapshot(
            auth, AUTH_REQUIRED, _empty_windows(), plan_type=None,
            error_code="auth_required", error_summary="auth required"),
        backoff.key: UsageSnapshot(
            backoff, UNAVAILABLE, _empty_windows(), plan_type=None,
            error_code="UNAVAILABLE",
            error_summary="CommandCode backoff: HTTP 429"),
        wallet.key: UsageSnapshot(
            wallet, ERROR, [], plan_type=None, error_code="ERROR",
            error_summary="temporary provider outage",
            provider_metadata={"wallet_balance": 20.0}),
    }
    return [expired, live, auth, backoff, wallet], snapshots


def test_hover_card_hides_authoritative_absence_but_keeps_diagnostics(qapp):
    accounts, snapshots = _fixture()
    win = _MainWin()
    service = _Service(accounts, snapshots)
    gauge = LimitGauges(win, service)
    try:
        normal = gauge._build_tooltip(ignore_filters=False)
        assert "ZCode Expired" not in normal
        assert "no active Coding Plan" not in normal
        assert "Codex Live" in normal
        assert "Claude Auth" in normal
        assert "CommandCode Backoff" in normal
        assert "backoff" in normal
        assert "Freebuff Wallet" in normal
        # Suppressed accounts are not reported as hidden-by-settings.
        assert "Hidden:" not in normal
        shifted = gauge._build_tooltip(ignore_filters=True)
        assert "ZCode Expired" not in shifted
        for name in ("Codex Live", "Claude Auth", "CommandCode Backoff",
                     "Freebuff Wallet"):
            assert name in shifted
    finally:
        retire(gauge)


def test_gauge_overview_and_selector_agree_on_classification(qapp):
    accounts, snapshots = _fixture()
    win = _MainWin()
    service = _Service(accounts, snapshots)
    gauge = LimitGauges(win, service)
    view = LimitOverview(win, service)
    selector = LimitAccountSelector(win, service)
    try:
        expected = ["codex:live", "claude:auth", "commandcode:backoff",
                    "freebuff:wallet"]
        assert [a.key for a in gauge._visible_accounts()] == expected

        headers = [p.display_name for kind, p, _s in view._rows
                   if kind == "account"]
        assert headers == ["Codex Live", "Claude Auth",
                           "CommandCode Backoff", "Freebuff Wallet"]
        assert not any("ZCode Expired" in str(p) for _k, p, _s in view._rows)

        labels = selector.findChildren(QLabel)
        suppressed = [lbl for lbl in labels
                      if "ZCode Expired" in lbl.text()
                      and "no active subscription" in lbl.text()]
        assert suppressed, "suppressed account must stay discoverable in settings"
        assert "no active subscription" in suppressed[0].toolTip()
    finally:
        retire(selector, view, gauge)


def test_actual_qt_rendering_omits_absent_and_paints_live_surfaces(qapp):
    accounts, snapshots = _fixture()
    win = _MainWin()
    service = _Service(accounts, snapshots)
    gauge = LimitGauges(win, service)
    view = LimitOverview(win, service)
    card = LimitHoverCard(gauge)
    try:
        gauge.resize(gauge.width(), 26)
        gauge_image = QImage(gauge.width(), gauge.height(),
                             QImage.Format.Format_ARGB32)
        gauge_image.fill(0)
        gauge.render(gauge_image)
        assert not gauge_image.isNull()
        assert gauge_image.width() > 0

        view.resize(640, view.height())
        overview_image = view.grab().toImage()
        assert not overview_image.isNull()
        assert overview_image.width() == 640

        html = gauge._build_tooltip(ignore_filters=False)
        card.show_card(html)
        assert card.isVisible()
        rendered_text = card._label.text()
        assert "Codex Live" in rendered_text
        assert "ZCode Expired" not in rendered_text
        card_image = card.grab().toImage()
        assert not card_image.isNull()

        # An expired-only roster draws the neutral placeholder, never a cluster.
        only_expired = [accounts[0]]
        only_service = _Service(
            only_expired, {accounts[0].key: snapshots[accounts[0].key]})
        only_gauge = LimitGauges(_MainWin(), only_service)
        try:
            assert only_gauge._visible_accounts() == []
            only_gauge.resize(only_gauge.width(), 26)
            image = QImage(only_gauge.width(), only_gauge.height(),
                           QImage.Format.Format_ARGB32)
            image.fill(0)
            only_gauge.render(image)
            assert not image.isNull()
        finally:
            retire(only_gauge)
    finally:
        card.hide_now()
        retire(card, view, gauge)


def test_subscription_recovery_after_refresh_restores_all_surfaces(qapp):
    expired = AccountRef("zcode", "recovered", "ZCode Recovered", "configured")
    service = _Service([expired], {
        expired.key: _expired_snapshot(expired),
    })
    win = _MainWin()
    gauge = LimitGauges(win, service)
    view = LimitOverview(win, service)
    selector = LimitAccountSelector(win, service)
    try:
        assert gauge._visible_accounts() == []
        assert not any(kind == "account" for kind, _p, _s in view._rows)
        assert "ZCode Recovered" not in gauge._build_tooltip(
            ignore_filters=False)

        service._state.snapshots[expired.key] = UsageSnapshot(
            expired, OK, _live_windows(), plan_type="Pro",
            provider_metadata={"subscription_state": "active"})
        gauge.refresh_view()
        view.refresh()
        selector.sync(force=True)

        assert [a.key for a in gauge._visible_accounts()] == [expired.key]
        assert any(kind == "account" and p.display_name == "ZCode Recovered"
                   for kind, p, _s in view._rows)
        assert "ZCode Recovered" in gauge._build_tooltip(ignore_filters=False)
        labels = selector.findChildren(QLabel)
        assert not any("no active subscription" in lbl.text() for lbl in labels)
    finally:
        retire(selector, view, gauge)
