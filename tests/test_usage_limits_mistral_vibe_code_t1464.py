"""Mistral Vibe Code must survive the real service lifecycle, not just a unit probe.

LIMISAW publishes two independent monthly pools for one vendor account. The
shared-snapshot provider test proves the translation; this file proves the
normal ``UsageLimitService`` path discovers it, keeps its identity across a
refresh, and gives the two pools labels an operator can tell apart.
"""

from __future__ import annotations

import json
import socket
import time

from fastprompter.core.usage_limits.model import OK
from fastprompter.core.usage_limits.providers.shared_snapshot import (
    SNAPSHOT_ENV,
    SNAPSHOT_SCHEMA,
    SharedSnapshotProvider,
)
from fastprompter.core.usage_limits.service import UsageLimitService

NOW = time.time()
SOURCE_ID = "mistral-key-abc"


def _window(key, remaining, group, group_label, reset):
    return {
        "key": key,
        "base": "monthly",
        "label": "month",
        "title": f"month ({group_label})",
        "group": group,
        "group_label": group_label,
        "available": True,
        "remaining": remaining,
        "reset_epoch": reset,
        "duration_minutes": 43200,
        "gated_by": None,
        "assumed_full": False,
    }


def _write(tmp_path, *, accounts=None, checked=NOW):
    if accounts is None:
        accounts = [{
            "key": f"mistral_vibe_code/{SOURCE_ID}",
            "provider": "mistral_vibe_code",
            "provider_label": "Mistral Vibe Code",
            "name": "Mistral Vibe Code",
            "source_id": SOURCE_ID,
            "status": "OK",
            "ok": True,
            "carried": False,
            "auth_failed": False,
            "error": "",
            "windows": [
                _window("monthly@vibe", 99.99, "vibe", "Vibe Code", NOW + 86400),
                _window("monthly@api", 99.95, "api", "API", NOW + 86400),
            ],
            "balances": [],
            "statistics": [],
        }]
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps({
        "schema": SNAPSHOT_SCHEMA,
        "producer": "LIMISAW",
        "checked_at_epoch": checked,
        "accounts": accounts,
    }), encoding="utf-8")
    return str(path)


def _mistral_service(path):
    """Real service, scoped to one vendor so the operator's profile is untouched."""
    service = UsageLimitService(discover=False)
    service._providers = {"mistral_vibe_code": SharedSnapshotProvider(
        "mistral_vibe_code", path=path)}
    return service


def _sync_probe(service, accounts):
    """Run the service's real probe path synchronously and store OK results."""
    with service._lock:
        gen = service._state.generation
        req_id = service._state.request_id
    for account in accounts:
        shot = service._probe_account(account, time.monotonic() + 5.0,
                                      gen, req_id)
        if shot is not None:
            with service._lock:
                service._state.snapshots[account.key] = shot


def test_service_registers_the_provider(tmp_path, monkeypatch):
    path = _write(tmp_path)
    monkeypatch.setenv(SNAPSHOT_ENV, path)
    service = UsageLimitService(discover=False)
    try:
        provider = service._providers["mistral_vibe_code"]
        assert provider.provider_id == "mistral_vibe_code"
    finally:
        service.shutdown()


def test_normal_discovery_and_refresh_keep_one_stable_account(tmp_path):
    path = _write(tmp_path)
    service = _mistral_service(path)
    try:
        service.discover()
        accounts = service.accounts
        mistral = [a for a in accounts if a.provider_id == "mistral_vibe_code"]
        assert len(mistral) == 1
        assert mistral[0].stable_id == SOURCE_ID
        assert mistral[0].display_name == "Mistral Vibe Code"

        _sync_probe(service, accounts)
        shot = service.snapshots[mistral[0].key]
        assert shot.status == OK
        assert {w.key for w in shot.windows} == {"monthly@vibe", "monthly@api"}
        vibe = shot.window("monthly@vibe")
        api = shot.window("monthly@api")
        assert vibe.group_label == "Vibe Code"
        assert api.group_label == "API"
        assert vibe.remaining_percent == 99.99
        assert api.remaining_percent == 99.95

        # Rediscovery must update the same account, not append a twin.
        service.discover()
        assert [(a.provider_id, a.stable_id) for a in service.accounts] == [
            (a.provider_id, a.stable_id) for a in accounts]
        _sync_probe(service, service.accounts)
        again = service.snapshots[mistral[0].key]
        assert {w.key for w in again.windows} == {"monthly@vibe", "monthly@api"}
        assert again.fetched_at == shot.fetched_at
    finally:
        service.shutdown()


def test_missing_snapshot_creates_no_account_and_no_network(tmp_path, monkeypatch):
    def _refuse(*_args, **_kwargs):
        raise AssertionError("Mistral consumer attempted network I/O")

    monkeypatch.setattr(socket, "create_connection", _refuse)
    monkeypatch.setattr(socket.socket, "connect", _refuse)
    service = _mistral_service(str(tmp_path / "absent.json"))
    try:
        service.discover()
        assert service.accounts == []
        service.refresh()
        time.sleep(0.1)
        assert service.snapshots == {}
    finally:
        service.shutdown()


def test_snapshot_error_keeps_diagnostic_state(tmp_path):
    """A producer that stops publishing must not invent health or lose the last reading."""
    from fastprompter.core.usage_limits.model import STALE, UsageSnapshot

    path = _write(tmp_path)
    service = _mistral_service(path)
    try:
        service.discover()
        _sync_probe(service, service.accounts)
        mistral = next(a for a in service.accounts
                       if a.provider_id == "mistral_vibe_code")
        good = service.snapshots[mistral.key]
        assert good.status == OK
        assert {w.key for w in good.windows} == {"monthly@vibe", "monthly@api"}

        # Replace the real provider with one whose probe now fails — the
        # service's sweep must preserve the prior OK reading as STALE.
        class _FailingProvider:
            provider_id = "mistral_vibe_code"

            def discover_accounts(self):
                return [mistral]

            def probe(self, account, deadline):
                return UsageSnapshot(account, "UNAVAILABLE", [],
                                     error_code="shared_snapshot_unavailable")

            def shutdown(self):
                pass

        provider = _FailingProvider()
        service._providers = {"mistral_vibe_code": provider}
        with service._lock:
            gen = service._state.generation
            req_id = service._state.request_id + 1
            service._state.request_id = req_id

        service._sweep([mistral], gen, req_id)
        preserved = service.snapshots[mistral.key]
        assert preserved.status == STALE
        assert preserved.stale_since is not None
        assert {w.key for w in preserved.windows} == {"monthly@vibe", "monthly@api"}
        assert preserved.fetched_at == good.fetched_at
    finally:
        service.shutdown()


def test_two_monthly_pools_stay_visibly_distinct(tmp_path, qapp):
    path = _write(tmp_path)
    service = _mistral_service(path)
    try:
        service.discover()
        _sync_probe(service, service.accounts)
        mistral = next(a for a in service.accounts
                       if a.provider_id == "mistral_vibe_code")
        shot = service.snapshots[mistral.key]

        from fastprompter.ui.limit_gauges import LimitGauges
        from fastprompter.ui.limit_overview import LimitOverview

        class _MainWin(QWidget):
            def __init__(self):
                super().__init__()
                self.data = {}
                self._theme_cache = {}

        from fastprompter.ui.limit_gauges import _PROVIDER_LABEL as gauge_label
        from fastprompter.ui.limit_overview import _PROVIDER_LABEL as overview_label
        assert overview_label["mistral_vibe_code"] == "Mistral Vibe Code"
        assert gauge_label["mistral_vibe_code"] == "Mistral Vibe Code"
        assert mistral.display_name == "Mistral Vibe Code"

        from _qt_retire import retire
        main_win = _MainWin()

        class _Service:
            def __init__(self):
                self._state = type("S", (), {
                    "accounts": [mistral],
                    "snapshots": {mistral.key: shot},
                    "status": "IDLE",
                })()

            @property
            def state_copy(self):
                return self._state

            def add_callback(self, cb):
                pass

        view = LimitOverview(main_win, _Service())
        try:
            pool_headings = [row[1] for row in view._rows if row[0] == "pool"]
            assert "Vibe Code" in pool_headings
            assert "API" in pool_headings
            window_keys = [row[1].key for row in view._rows if row[0] == "window"]
            assert window_keys.count("monthly@vibe") == 1
            assert window_keys.count("monthly@api") == 1
        finally:
            retire(view)

        gauges = LimitGauges(main_win, _Service())
        try:
            tooltip = gauges._build_tooltip()
            assert "Mistral Vibe Code" in tooltip
            assert "monthly@vibe" not in tooltip
        finally:
            retire(gauges)
    finally:
        service.shutdown()


# Imported late so the Qt-free tests above stay runnable without a QApplication.
from PyQt6.QtWidgets import QWidget  # noqa: E402
