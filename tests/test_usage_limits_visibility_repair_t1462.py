"""T-1462 -- AI Usage Limits visibility repair.

Contract: filtering must follow REMAINING, SPENDABLE capacity. An untouched
100% quota is healthy; a genuinely exhausted or fully gated account is not.
An unavailable sibling window carries no number and no gating authority, so it
must never veto a live pool (the shared LIMISAW snapshot contract:
``available=false`` means "no number", never "0%").
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from fastprompter.core.usage_limits.model import (
    AUTH_REQUIRED,
    ERROR,
    FIVE_HOUR,
    MONTHLY,
    OK,
    UNAVAILABLE,
    WEEKLY,
    AccountRef,
    UsageSnapshot,
    UsageWindow,
    account_has_no_subscription,
    account_has_usage,
    account_usable_now,
    qualified_key,
)
from fastprompter.ui.limit_account_selector import visible_quota_accounts


def _acc(provider="codex", name="Test"):
    return AccountRef(provider, f"stable_{name}", name, "auto_default")


def _win(key, remaining, *, used=None, duration=None, group="", available=True,
         gated_by=None, reset_pending=False, assumed_full=False,
         remaining_amount=None, unit=""):
    if used is None:
        used = 100.0 - remaining if isinstance(remaining, (int, float)) else None
    return UsageWindow(
        key=key,
        duration_minutes=duration,
        available=available,
        used_percent=used,
        remaining_percent=remaining,
        gated_by=gated_by,
        assumed_full=assumed_full,
        reset_pending=reset_pending,
        group=group,
        remaining_amount=remaining_amount,
        unit=unit,
    )


def _snap(account, *windows, status=OK, metadata=None):
    return UsageSnapshot(account, status, list(windows),
                         provider_metadata=metadata or {})


def _visible(snap, *, hide_zero=True, hide_unusable=True,
             hidden_keys=frozenset()):
    service = SimpleNamespace(state_copy=SimpleNamespace(
        accounts=[snap.account], snapshots={snap.account.key: snap}))
    data = {
        "limit_gauges_hide_zero_usage": "True" if hide_zero else "False",
        "limit_gauges_hidden_accounts": list(hidden_keys),
    }
    return [a.key for a in visible_quota_accounts(data, service,
                                                   hide_unusable)]


# ---------------------------------------------------------------------------
# Live capacity matrix (both filters ON unless stated)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("windows", [
    # Untouched, fully available governing quota.
    (_win(FIVE_HOUR, 100.0), _win(WEEKLY, 100.0)),
    # CommandCode GOAT: 5h 98%, weekly 61%, monthly unavailable (no number).
    (_win(FIVE_HOUR, 98.0), _win(WEEKLY, 61.0),
     _win(MONTHLY, None, available=False)),
    # OpenCode Go: 5h 43%, weekly 78%, monthly 89%.
    (_win(FIVE_HOUR, 43.0), _win(WEEKLY, 78.0), _win(MONTHLY, 89.0)),
    # Monthly-only plan, full capacity.
    (_win(MONTHLY, 100.0),),
])
def test_live_capacity_survives_both_filters(windows):
    snap = _snap(_acc(), *windows)
    assert account_has_usage(snap) is True
    assert account_usable_now(snap) is True
    assert _visible(snap) == [snap.account.key]


def test_unavailable_optional_window_does_not_veto_live_pool():
    """CommandCode publishes NO monthly object; the unavailable placeholder
    must not reject the live 5h/weekly pair (ProbeCommandCode.cs:214-216)."""
    snap = _snap(_acc(), _win(FIVE_HOUR, 98.0), _win(WEEKLY, 61.0),
                 _win(MONTHLY, None, available=False))
    assert account_usable_now(snap) is True


def test_unavailable_shorter_window_does_not_veto_live_longer_window():
    snap = _snap(_acc(), _win(FIVE_HOUR, None, available=False),
                 _win(WEEKLY, 69.0))
    assert account_usable_now(snap) is True


def test_required_governing_window_unknown_is_not_confirmed_usable():
    """Explicit gated_by evidence pointing at an unreadable dependency stays
    uncertain: no availability and no exhaustion is invented for it."""
    snap = _snap(_acc(), _win(FIVE_HOUR, 50.0, gated_by=WEEKLY),
                 _win(WEEKLY, None, available=False))
    assert account_usable_now(snap) is False


def test_exhausted_longer_window_still_gates_shorter_one():
    snap = _snap(_acc(), _win(FIVE_HOUR, 50.0), _win(WEEKLY, 0.0))
    resolved = __import__(
        "fastprompter.core.usage_limits.model", fromlist=["resolved_windows"]
    ).resolved_windows(snap.windows)
    assert any(w.gated_by == WEEKLY for w in resolved)
    assert account_usable_now(snap) is False
    assert account_has_usage(snap) is False


def test_exhausted_5h_with_live_weekly_follows_each_filter():
    snap = _snap(_acc(), _win(FIVE_HOUR, 0.0), _win(WEEKLY, 69.0))
    # Hide exhausted only: weekly capacity keeps the account.
    assert account_has_usage(snap) is True
    assert _visible(snap, hide_unusable=False) == [snap.account.key]
    # Available-only ON: the 5h short window governs immediate work.
    assert account_usable_now(snap) is False
    assert _visible(snap, hide_unusable=True) == []


def test_all_applicable_pools_exhausted_are_hidden():
    snap = _snap(_acc(), _win(FIVE_HOUR, 0.0), _win(WEEKLY, 0.0))
    assert account_has_usage(snap) is False
    assert account_usable_now(snap) is False
    assert _visible(snap) == []


def test_one_antigravity_pool_exhausted_other_live():
    snap = _snap(
        _acc("antigravity", "AG"),
        _win(qualified_key(FIVE_HOUR, "gemini"), 0.0, group="gemini"),
        _win(qualified_key(WEEKLY, "gemini"), 0.0, group="gemini"),
        _win(qualified_key(FIVE_HOUR, "claude_gpt"), 43.0,
             group="claude_gpt"),
        _win(qualified_key(WEEKLY, "claude_gpt"), 78.0,
             group="claude_gpt"),
    )
    assert account_has_usage(snap) is True
    assert account_usable_now(snap) is True
    assert _visible(snap) == [snap.account.key]


def test_wallet_capacity_survives_exhausted_meter():
    snap = _snap(_acc("freebuff", "FB"),
                 _win(FIVE_HOUR, 0.0), _win(WEEKLY, 0.0),
                 metadata={"wallet_balance": 30.0})
    assert account_has_usage(snap) is True
    assert account_usable_now(snap) is True
    assert _visible(snap) == [snap.account.key]


def test_effective_one_percent_floor_is_not_spendable():
    snap = _snap(_acc(), _win(FIVE_HOUR, 1.0), _win(WEEKLY, 1.0))
    assert account_has_usage(snap) is False
    assert account_usable_now(snap) is False


def test_reset_pending_is_not_invented_as_replenished():
    snap = _snap(_acc(), _win(FIVE_HOUR, None, available=False,
                              reset_pending=True),
                 _win(WEEKLY, None, available=False, reset_pending=True))
    assert account_has_usage(snap) is False
    assert account_usable_now(snap) is False


# ---------------------------------------------------------------------------
# Shared filtering authority and diagnostic surface
# ---------------------------------------------------------------------------

def test_filter_combinations_and_explicit_hide():
    live = _snap(_acc("codex", "Live"), _win(FIVE_HOUR, 100.0),
                 _win(WEEKLY, 100.0))
    service = SimpleNamespace(state_copy=SimpleNamespace(
        accounts=[live.account], snapshots={live.account.key: live}))
    base = {"limit_gauges_hidden_accounts": []}

    for hide_zero, hide_unusable in ((False, False), (False, True),
                                     (True, False), (True, True)):
        data = dict(base,
                    limit_gauges_hide_zero_usage="True" if hide_zero else "False")
        shown = visible_quota_accounts(data, service, hide_unusable)
        assert [a.key for a in shown] == [live.account.key]

    data = dict(base, limit_gauges_hide_zero_usage="False",
                limit_gauges_hidden_accounts=[live.account.key])
    assert visible_quota_accounts(data, service, False) == []


def test_diagnostic_status_keeps_visibility_without_claiming_usable():
    snap = _snap(_acc("antigravity", "Offline"), status=AUTH_REQUIRED)
    assert account_has_usage(snap) is False
    assert account_usable_now(snap) is False
    assert _visible(snap) == [snap.account.key]


# ---------------------------------------------------------------------------
# Subscription classification: authoritative absence vs unknown quota
# ---------------------------------------------------------------------------

def _subscription_shot(provider, status, *, error_code="", error_summary="",
                       plan_type=None, windows=None, metadata=None):
    return UsageSnapshot(
        _acc(provider, "Sub"),
        status,
        list(windows) if windows is not None else [
            UsageWindow.unavailable(FIVE_HOUR),
            UsageWindow.unavailable(WEEKLY),
        ],
        plan_type=plan_type,
        error_code=error_code,
        error_summary=error_summary,
        provider_metadata=metadata or {},
    )


def test_active_coding_plan_is_never_classified_as_absent():
    """Control: an active plan with a live window stays visible."""
    snap = _subscription_shot(
        "zcode", OK, error_summary="coding plan active", plan_type="Pro",
        windows=[_win(FIVE_HOUR, 80.0), _win(WEEKLY, 60.0)])
    assert account_has_no_subscription(snap) is False
    assert _visible(snap, hide_zero=False, hide_unusable=False) == [snap.account.key]
    assert _visible(snap) == [snap.account.key]


@pytest.mark.parametrize("summary", [
    "coding plan temporarily unavailable",
    "CommandCode backoff: HTTP 429",
    "coding plan active",
    "no readable window",
    "no windowLimits object",
    "CommandCode backoff: 721s",
    "CommandCode credits: HTTP 503",
    "codex app-server timeout",
    "claude /usage returned no readable quota windows",
    "claude /usage reported no subscription limits",
    "当前用户不存在coding plan",
    "subscription expired",
    "no subscription",
    "auth required",
])
def test_error_prose_alone_never_proves_a_missing_subscription(summary):
    """Control: no broad substring matching over error_summary."""
    snap = _subscription_shot("commandcode", ERROR, error_code="ERROR",
                              error_summary=summary)
    assert account_has_no_subscription(snap) is False
    assert _visible(snap, hide_zero=False, hide_unusable=False) == [snap.account.key]


def test_contradictory_error_prose_cannot_conceal_a_live_plan():
    """Synthetic control 1/3: marker text loses to plan and live windows."""
    snap = _subscription_shot(
        "zcode", ERROR, error_code="ERROR",
        error_summary="coding plan temporarily unavailable", plan_type="Pro",
        windows=[_win(FIVE_HOUR, 90.0)])
    assert account_has_no_subscription(snap) is False
    assert _visible(snap, hide_zero=False, hide_unusable=False) == [snap.account.key]


def test_coding_plan_active_with_error_status_still_keeps_visible():
    snap = _subscription_shot(
        "zcode", OK, error_summary="coding plan active", plan_type="Pro",
        windows=[_win(FIVE_HOUR, 90.0)])
    assert account_has_no_subscription(snap) is False
    assert _visible(snap, hide_zero=False, hide_unusable=False) == [snap.account.key]


def test_commandcode_backoff_without_plan_is_unknown_not_absent():
    """Synthetic control 2: 429/backoff without plan/window stays diagnostic."""
    snap = _subscription_shot(
        "commandcode", ERROR, error_code="ERROR",
        error_summary="CommandCode backoff: HTTP 429")
    assert account_has_no_subscription(snap) is False
    assert _visible(snap, hide_zero=False, hide_unusable=False) == [snap.account.key]


def test_missing_readable_window_is_ambiguous_not_absent():
    """Synthetic control 4: missing telemetry never proves absence."""
    snap = _subscription_shot(
        "commandcode", ERROR, error_code="ERROR",
        error_summary="no readable window")
    assert account_has_no_subscription(snap) is False
    assert _visible(snap, hide_zero=False, hide_unusable=False) == [snap.account.key]


@pytest.mark.parametrize("fields", [
    {"metadata": {"subscription_state": "expired"}},
    {"metadata": {"has_subscription": False}},
    {"plan_type": "expired"},
])
def test_expired_subscription_metadata_is_authoritative_absence(fields):
    """Control: expired provider state IS confirmed absence of a plan."""
    snap = _subscription_shot(
        "commandcode", UNAVAILABLE, error_code="UNAVAILABLE", **fields)
    assert account_has_no_subscription(snap) is True
    assert _visible(snap, hide_zero=False, hide_unusable=False) == []
    assert _visible(snap) == []


def test_nested_provider_subscription_expiry_is_recognised():
    snap = _subscription_shot(
        "zcode", UNAVAILABLE, error_code="no_plan",
        metadata={"subscription": {"status": "expired"}})
    assert account_has_no_subscription(snap) is True
    assert _visible(snap, hide_zero=False, hide_unusable=False) == []


@pytest.mark.parametrize("provider,code,summary", [
    ("zcode", "no_plan", "this ZCode account has no active Coding Plan"),
    ("claude", "cli_no_limits", "claude /usage reported no subscription limits"),
])
def test_explicit_no_plan_response_is_suppressed(provider, code, summary):
    """Control: provider-specific explicit no-plan code is authoritative."""
    snap = _subscription_shot(
        provider, UNAVAILABLE, error_code=code, error_summary=summary)
    assert account_has_no_subscription(snap) is True
    assert _visible(snap, hide_zero=False, hide_unusable=False) == []
    assert _visible(snap) == []


def test_antigravity_cli_no_limits_is_ambiguous_not_absent():
    """``cli_no_limits`` is shared by two providers with different meanings."""
    snap = _subscription_shot(
        "antigravity", UNAVAILABLE, error_code="cli_no_limits",
        error_summary="agy /usage reported no readable quota window")
    assert account_has_no_subscription(snap) is False
    assert _visible(snap, hide_zero=False, hide_unusable=False) == [snap.account.key]


def test_zcode_no_limits_is_ambiguous_not_explicit_no_plan():
    snap = _subscription_shot(
        "zcode", UNAVAILABLE, error_code="no_limits",
        error_summary="ZCode reported no readable quota window")
    assert account_has_no_subscription(snap) is False
    assert _visible(snap, hide_zero=False, hide_unusable=False) == [snap.account.key]


@pytest.mark.parametrize("provider,status,error", [
    ("codex", ERROR, "codex app-server timeout"),
    ("commandcode", ERROR, "CommandCode credits: HTTP 503"),
    ("commandcode", ERROR, "CommandCode credits: HTTP 429"),
    ("commandcode", ERROR, "CommandCode backoff: HTTP 429"),
    ("zcode", UNAVAILABLE, "ZCode quota endpoint returned HTTP 500"),
    ("antigravity", UNAVAILABLE, "Context unavailable for AG1"),
    ("claude", UNAVAILABLE, "claude /usage returned no readable quota windows"),
    ("codex", AUTH_REQUIRED, "auth required"),
])
def test_transient_outage_rate_limit_and_auth_remain_visible(provider, status, error):
    snap = UsageSnapshot(
        _acc(provider, "Temporary"), status,
        [UsageWindow.unavailable(FIVE_HOUR), UsageWindow.unavailable(WEEKLY)],
        plan_type=None, error_code=status, error_summary=error)
    assert account_has_no_subscription(snap) is False
    assert _visible(snap, hide_zero=False, hide_unusable=False) == [snap.account.key]


def test_authentication_failure_is_authored_diagnostic_not_absence():
    for status, code in (("AUTH_REQUIRED", "auth_required"),
                         ("UNAVAILABLE", "auth_failed"),
                         ("UNAVAILABLE", "cli_not_logged_in")):
        snap = _subscription_shot(
            "zcode", status, error_code=code, error_summary="auth required")
        assert account_has_no_subscription(snap) is False
        assert _visible(snap, hide_zero=False, hide_unusable=False) == [snap.account.key]


@pytest.mark.parametrize("metadata", [
    {"wallet_balance": 30.0},
    {"total_balance": 12.0},
    {"mode": "freebucks", "total_balance": 25.0},
    {"balances": [{"id": "monthly_credits", "value": 42.5, "unit": "credits"}]},
])
def test_positive_wallet_without_windows_stays_visible(metadata):
    snap = _subscription_shot(
        "freebuff", ERROR, error_code="ERROR",
        error_summary="temporary provider outage", windows=[], metadata=metadata)
    assert account_has_no_subscription(snap) is False
    assert _visible(snap, hide_zero=False, hide_unusable=False) == [snap.account.key]


@pytest.mark.parametrize("snap", [
    # Explicit no-plan contradicts a plan label.
    _subscription_shot("zcode", UNAVAILABLE, error_code="no_plan",
                       plan_type="Pro"),
    # Explicit no-plan contradicts a usable window.
    _subscription_shot("zcode", UNAVAILABLE, error_code="no_plan",
                       windows=[_win(FIVE_HOUR, 55.0)]),
    # Explicit metadata says none, but a live window proves usage.
    _subscription_shot(
        "commandcode", UNAVAILABLE, error_code="UNAVAILABLE",
        metadata={"subscription_state": "none"},
        windows=[_win(FIVE_HOUR, 40.0), _win(WEEKLY, 70.0)]),
    # Expired metadata plus a positive wallet still has spendable value.
    _subscription_shot(
        "freebuff", ERROR, error_code="ERROR",
        metadata={"subscription_state": "expired", "wallet_balance": 5.0}),
    # Explicit active state wins over an otherwise ambiguous failure.
    _subscription_shot(
        "commandcode", ERROR, error_code="ERROR",
        error_summary="no subscription", metadata={"subscription_state": "active"}),
    # Contradictory boolean/string states resolve to visible.
    _subscription_shot(
        "commandcode", UNAVAILABLE, error_code="UNAVAILABLE",
        metadata={"subscription_state": "none", "has_subscription": True}),
])
def test_contradictory_provider_metadata_preserves_visibility(snap):
    assert account_has_no_subscription(snap) is False
    assert _visible(snap, hide_zero=False, hide_unusable=False) == [snap.account.key]


def test_subscription_recovery_after_refresh_restores_visibility():
    account = _acc("zcode", "Recovered")
    ended = UsageSnapshot(
        account, UNAVAILABLE,
        [UsageWindow.unavailable(FIVE_HOUR), UsageWindow.unavailable(WEEKLY)],
        error_code="no_plan",
        error_summary="this ZCode account has no active Coding Plan",
        provider_metadata={"subscription_state": "none"})
    active = UsageSnapshot(
        account, OK, [_win(FIVE_HOUR, 100.0), _win(WEEKLY, 100.0)],
        plan_type="Pro", provider_metadata={"subscription_state": "active"})
    snapshots = {account.key: ended}
    service = SimpleNamespace(state_copy=SimpleNamespace(
        accounts=[account], snapshots=snapshots))
    data = {"limit_gauges_hide_zero_usage": "False",
            "limit_gauges_hidden_accounts": []}
    assert visible_quota_accounts(data, service, False) == []
    snapshots[account.key] = active
    assert [a.key for a in visible_quota_accounts(data, service, False)] == [
        account.key]


def test_plan_known_failure_remains_visible():
    """A subscription that published a plan is not silently hidden on error."""
    snap = UsageSnapshot(
        _acc("commandcode", "Goat"), ERROR,
        [UsageWindow.unavailable(FIVE_HOUR)], plan_type="GOAT",
        error_code="ERROR", error_summary="CommandCode backoff: 721s")
    assert account_has_no_subscription(snap) is False
    assert _visible(snap, hide_zero=False, hide_unusable=False) == [snap.account.key]


def test_authoritative_providers_publish_explicit_subscription_state():
    from fastprompter.core.usage_limits.providers.claude import (
        _unavailable as claude_unavailable,
    )
    from fastprompter.core.usage_limits.providers.zcode import (
        _unavailable as zcode_unavailable,
    )

    zcode = _acc("zcode", "ZCode")
    absent = zcode_unavailable(zcode, "no_plan", "no active Coding Plan")
    assert absent.provider_metadata["subscription_state"] == "none"
    assert account_has_no_subscription(absent) is True
    unreadable = zcode_unavailable(zcode, "no_limits", "no readable window")
    assert "subscription_state" not in unreadable.provider_metadata
    assert account_has_no_subscription(unreadable) is False

    claude = _acc("claude", "Claude")
    api_key = claude_unavailable(
        claude, "cli_no_limits", "claude /usage reported no subscription limits")
    assert api_key.provider_metadata["subscription_state"] == "none"
    assert account_has_no_subscription(api_key) is True
    transient = claude_unavailable(
        claude, "cli_unreadable", "claude /usage returned no readable quota windows")
    assert "subscription_state" not in transient.provider_metadata
    assert account_has_no_subscription(transient) is False
