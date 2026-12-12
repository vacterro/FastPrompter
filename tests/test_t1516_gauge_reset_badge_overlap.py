"""T-1516: the ★ reset badge must not be painted over the last account cluster.

The operator's header showed the trailing cluster and its quota bars running
under the star ("OR ★ || 1"). ``_update_width`` reserves the badge, so the
widget was the right size; ``paintEvent`` fitted the label plan against the
full client width, granted one cluster more than the reserved space, and drew
it through the badge. The fix is one shared budget: everything left of the
badge.
"""

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fastprompter.core.usage_limits.model import (  # noqa: E402
    FIVE_HOUR,
    OK,
    WEEKLY,
    AccountRef,
    ResetOffer,
    UsageSnapshot,
    UsageWindow,
)
from fastprompter.ui.limit_gauges import LimitGauges  # noqa: E402

pytest.importorskip("PyQt6.QtWidgets")

from PyQt6.QtWidgets import QApplication, QWidget  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    yield QApplication.instance() or QApplication([])


class _State:
    def __init__(self, accounts, snapshots):
        self.accounts = list(accounts)
        self.snapshots = dict(snapshots)
        self.status = "IDLE"


class _Service:
    def __init__(self, state):
        self._state = state

    @property
    def state_copy(self):
        return self._state

    def add_callback(self, cb):
        pass

    def schedule_auto(self, *a):
        pass

    def refresh(self):
        pass


def _build(offers_at: int | None):
    accounts = []
    snaps = {}
    now = time.time()
    spec = [
        ("antigravity", "s1", "AG1"),
        ("antigravity", "s2", "AG2"),
        ("codex", "s3", "C1"),
        ("codex", "s4", "CO"),
        ("codex", "s5", "OR"),
    ]
    for index, (provider, stable, label) in enumerate(spec):
        account = AccountRef(
            provider_id=provider,
            stable_id=stable,
            display_name=f"{provider} {index}",
            source_kind="configured",
            source_path=f"x{index}",
        )
        accounts.append(account)
        offers = ()
        if offers_at is not None and index == offers_at:
            offers = (
                ResetOffer(
                    offer_id="",
                    provider_id=provider,
                    account_key=account.key,
                    status="available",
                    quantity=1,
                    redeemable_in_fastprompter=True,
                ),
            )
        snaps[account.key] = UsageSnapshot(
            account=account,
            status=OK,
            windows=[
                UsageWindow(
                    key=FIVE_HOUR,
                    duration_minutes=300,
                    available=True,
                    used_percent=20.0,
                    remaining_percent=80.0,
                    resets_at_epoch=now + 3600,
                ),
                UsageWindow(
                    key=WEEKLY,
                    duration_minutes=10080,
                    available=True,
                    used_percent=60.0,
                    remaining_percent=40.0,
                    resets_at_epoch=now + 7200,
                ),
            ],
            fetched_at=now,
            reset_offers=offers,
        )
    main = QWidget()
    main.data = {
        "limit_gauges": "True",
        "limit_gauges_show_labels": "True",
        "limit_gauges_account_labels": {
            account.key: label for account, (_, _, label) in zip(accounts, spec)
        },
    }
    return LimitGauges(main, _Service(_State(accounts, snaps))), accounts


def _painted_right(gauge, accounts, budget):
    """Where the cluster row ends when the paint plan is taken from ``budget``."""
    labels_on, _per_cluster, count_fit = gauge._fit_layout(budget, accounts)
    plan = gauge._label_plan(accounts, budget) if labels_on else set()
    if not count_fit:
        return gauge.PAD + gauge._status_width(accounts)
    width = sum(gauge._cluster_width_in(a, plan) for a in accounts[:count_fit])
    return gauge.PAD + gauge._status_width(accounts) + width - gauge.GAP_ACC


def test_badge_is_excluded_from_the_paint_budget(qapp):
    gauge, accounts = _build(offers_at=4)
    gauge._update_width()
    assert gauge._reset_badge_text() == "★ 1"

    seen = {}
    original = gauge._fit_layout

    def spy(available, accounts_or_count):
        seen["budget"] = available
        return original(available, accounts_or_count)

    gauge._fit_layout = spy
    gauge.grab()  # runs paintEvent synchronously
    gauge._fit_layout = original

    x = gauge.PAD + gauge._status_width(accounts)
    badge_start = gauge.width() - gauge.PAD - gauge._reset_badge_width()
    assert "budget" in seen, "paintEvent did not run"
    # the budget must end exactly where the badge begins
    assert x + seen["budget"] == badge_start
    assert _painted_right(gauge, accounts, seen["budget"]) <= badge_start


def test_without_offers_the_full_width_is_used(qapp):
    gauge, accounts = _build(offers_at=None)
    gauge._update_width()
    assert gauge._reset_badge_text() == ""
    x = gauge.PAD + gauge._status_width(accounts)
    assert gauge._layout_budget(gauge.width(), x) == gauge.width() - x - gauge.PAD
