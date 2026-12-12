"""Transient probe contention must never paint a healthy account as dead.

T-474: the AI Usage Limits hover card showed "Antigravity 1 unavailable —
install the Antigravity CLI" and "Codex 3 error — ... timed out waiting for
initialize" while both CLIs answered when given a normal window. The sweep
runs three probes at once, and the per-call windows (30s for any CLI, 25s for
a Codex app-server round trip) were shorter than the same work under that
load. A first sweep then had no previous good reading to fall back on, so
contention was published as an account state.

The fix has two halves, tested here: the providers retry or classify the
timeout as transient, and the service keeps a first-sweep transient failure
at the neutral "not probed yet" instead of storing it.
"""

from __future__ import annotations

import time

from fastprompter.core.usage_limits.model import (
    ERROR,
    FIVE_HOUR,
    OK,
    WEEKLY,
    UsageSnapshot,
    UsageWindow,
)
from fastprompter.core.usage_limits.model import AccountRef as AR
from fastprompter.core.usage_limits.providers import _antigravity_cli, _codex_probe
from fastprompter.core.usage_limits.providers._codex_probe import JsonRpcError
from fastprompter.core.usage_limits.providers.antigravity import (
    AntigravityProvider,
)

_READING = {
    "windows": [{
        "key": "weekly", "group": "gemini_models",
        "group_label": "Gemini Models", "remaining": 50.0,
        "resets_at": None, "duration_minutes": 10080, "disabled": False,
    }],
    "captured_at": time.time(),
    "source": "antigravity-cli-usage",
}


def _account(directory) -> AR:
    return AR(provider_id="antigravity", stable_id="one",
              display_name="Antigravity", source_kind="test",
              source_path=str(directory))


class TestAntigravityContention:
    def test_a_timed_out_cli_is_retried_once(self, tmp_path, monkeypatch):
        (tmp_path / "brain").mkdir()
        calls: list[float] = []

        def read_usage(deadline, **_kwargs):
            calls.append(deadline)
            if len(calls) == 1:
                return {"error": ("cli_failed", "agy /usage: timeout")}
            return dict(_READING)

        monkeypatch.setattr(_antigravity_cli, "read_usage", read_usage)
        snap = AntigravityProvider(data_dir=str(tmp_path)).probe(
            _account(tmp_path), time.monotonic() + 120)
        assert len(calls) == 2, "the second attempt is what survives contention"
        assert snap.status == OK
        assert snap.windows

    def test_a_failed_cli_is_not_reported_as_missing(
            self, tmp_path, monkeypatch):
        """The hint must not send the user to install a binary that answered
        (too slowly) on this very machine."""
        (tmp_path / "brain").mkdir()
        monkeypatch.setattr(
            _antigravity_cli, "read_usage",
            lambda deadline, **_kw: {"error": ("cli_failed",
                                               "agy /usage: timeout")})
        snap = AntigravityProvider(data_dir=str(tmp_path)).probe(
            _account(tmp_path), time.monotonic() + 5)
        assert snap.status == "UNAVAILABLE"
        assert snap.error_code == "cli_unreadable"
        assert "install" not in (snap.error_summary or "").lower()
        assert "retr" in (snap.error_summary or "").lower()

    def test_an_absent_cli_still_names_the_install_remedy(
            self, tmp_path, monkeypatch):
        (tmp_path / "brain").mkdir()
        monkeypatch.setattr(
            _antigravity_cli, "read_usage",
            lambda deadline, **_kw: {"error": ("cli_not_installed",
                                               "Antigravity CLI not found")})
        snap = AntigravityProvider(data_dir=str(tmp_path)).probe(
            _account(tmp_path), time.monotonic() + 5)
        assert snap.error_code == "no_refusal_recorded"
        assert "install" in (snap.error_summary or "").lower()


class TestCodexTimeoutClassification:
    def test_initialize_timeout_is_probe_timeout(self, tmp_path, monkeypatch):
        home = tmp_path / ".codex-account3free"
        home.mkdir()
        (home / "auth.json").write_text("{}", encoding="utf-8")

        class _TimedOutSession:
            def call(self, method, params=None, timeout=25.0):
                raise JsonRpcError(
                    "c:\\Users\\x\\.codex-account3free: timed out waiting "
                    "for initialize")

            def notify(self, *_args, **_kwargs):
                pass

            def close(self):
                pass

        monkeypatch.setattr(_codex_probe, "_start_app_server",
                            lambda *_a, **_kw: _TimedOutSession())
        result = _codex_probe.probe_codex_home(
            str(home), deadline=time.monotonic() + 30)
        assert result["ok"] is False
        assert result["status"] == "ERROR"
        assert result["error_code"] == "probe_timeout"


class TestFirstSweepStaysNeutral:
    def _sweep_with(self, snapshot: UsageSnapshot) -> dict:
        from fastprompter.core.usage_limits.service import UsageLimitService

        account = snapshot.account

        class _Provider:
            def probe(self, _account, _deadline):
                return snapshot

        service = UsageLimitService()
        try:
            with service._lock:
                service._providers = {account.provider_id: _Provider()}
                service._state.accounts = [account]
                service._state.snapshots = {}
                generation = service._state.generation
            service._sweep([account], generation, service._state.request_id)
            return service.snapshots
        finally:
            service.shutdown()

    def _snapshot(self, status: str, code: str) -> UsageSnapshot:
        account = AR(provider_id="codex", stable_id="three",
                     display_name="Codex 3", source_kind="test")
        return UsageSnapshot(
            account=account, status=status,
            windows=[UsageWindow.unavailable(FIVE_HOUR),
                     UsageWindow.unavailable(WEEKLY)],
            error_code=code,
            error_summary="timed out waiting for initialize",
        )

    def test_a_first_timeout_is_not_painted_as_an_error(self):
        assert self._sweep_with(self._snapshot(ERROR, "probe_timeout")) == {}

    def test_a_first_unreadable_cli_is_not_painted_as_unavailable(self):
        assert self._sweep_with(
            self._snapshot("UNAVAILABLE", "cli_unreadable")) == {}

    def test_a_real_first_failure_is_still_reported(self):
        stored = self._sweep_with(
            self._snapshot("UNAVAILABLE", "unsupported"))
        assert stored["codex:three"].error_code == "unsupported"
