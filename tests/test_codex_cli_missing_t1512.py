"""T-1512: a missing Codex CLI is a machine STATE, not a raw Popen exception.

Before this ticket the AI Usage Limits header showed

    error — FileNotFoundError: [WinError 2] The system cannot find the file

for every Codex account on a machine without the CLI: ``_codex_probe``
returned a placeholder ``codex.cmd`` from its own PATH scan and handed it to
``Popen``, whose exception then reached the user through the generic ERROR
summary. The CLI is the ONLY Codex quota source, so the honest answer is
``UNAVAILABLE`` with ``cli_not_installed`` and a remedy, which is what these
controls pin down.
"""

import time

from fastprompter.core.usage_limits.model import (
    UNAVAILABLE,
    AccountRef,
    stable_id_for,
)
from fastprompter.core.usage_limits.providers import _codex_probe as probe_mod
from fastprompter.core.usage_limits.providers.codex import CodexProvider


def _codex_home(tmp_path):
    home = tmp_path / ".codex"
    home.mkdir()
    (home / "auth.json").write_text("{}", encoding="utf-8")
    return home


def _forbid_spawn(monkeypatch):
    """Fail loudly if anything tries to spawn without a resolved binary."""

    def _boom(*_args, **_kwargs):
        raise AssertionError("Popen attempted without a resolved Codex CLI")

    monkeypatch.setattr(probe_mod.subprocess, "Popen", _boom)


def _assert_no_raw_exception(text):
    assert "FileNotFoundError" not in text
    assert "WinError" not in text


def test_resolver_returns_empty_instead_of_placeholder(monkeypatch):
    monkeypatch.setattr(probe_mod, "resolve_binary", lambda key: "")
    assert probe_mod._resolve_codex_cmd() == ""


def test_resolver_passes_through_the_installed_path(monkeypatch):
    monkeypatch.setattr(probe_mod, "resolve_binary",
                        lambda key: r"C:\tools\codex.cmd")
    assert probe_mod._resolve_codex_cmd() == r"C:\tools\codex.cmd"


def test_missing_cli_is_unavailable_with_a_remedy(tmp_path, monkeypatch):
    home = _codex_home(tmp_path)
    monkeypatch.setattr(probe_mod, "resolve_binary", lambda key: "")
    _forbid_spawn(monkeypatch)

    result = probe_mod.probe_codex_home(str(home),
                                        deadline=time.monotonic() + 5.0)

    assert result["ok"] is False
    assert result["status"] == UNAVAILABLE
    assert result["error_code"] == "cli_not_installed"
    assert result["error"] == probe_mod.CLI_NOT_INSTALLED_SUMMARY
    assert "install" in result["error"].lower()
    _assert_no_raw_exception(result["error"])
    assert result["five_hour"]["available"] is False
    assert result["weekly"]["available"] is False


def test_binary_vanishing_between_lookup_and_spawn_is_the_same_state(
        tmp_path, monkeypatch):
    """The resolve->spawn race must not resurrect the raw exception."""
    home = _codex_home(tmp_path)
    monkeypatch.setattr(probe_mod, "_resolve_codex_cmd",
                        lambda: r"C:\gone\codex.cmd")

    def _gone(*_args, **_kwargs):
        raise FileNotFoundError(
            2, "The system cannot find the file specified")

    monkeypatch.setattr(probe_mod.subprocess, "Popen", _gone)

    result = probe_mod.probe_codex_home(str(home),
                                        deadline=time.monotonic() + 5.0)

    assert result["status"] == UNAVAILABLE
    assert result["error_code"] == "cli_not_installed"
    assert result["error"] == probe_mod.CLI_NOT_INSTALLED_SUMMARY
    _assert_no_raw_exception(result["error"])


def test_provider_snapshot_carries_the_actionable_code(tmp_path, monkeypatch):
    home = _codex_home(tmp_path)
    monkeypatch.setattr(probe_mod, "resolve_binary", lambda key: "")
    account = AccountRef(
        provider_id="codex",
        stable_id=stable_id_for("codex", str(home)),
        display_name="Codex 1",
        source_kind="test",
        source_path=str(home),
    )

    snapshot = CodexProvider().probe(account, time.monotonic() + 5.0)

    assert snapshot.status == UNAVAILABLE
    assert snapshot.error_code == "cli_not_installed"
    assert snapshot.error_summary == probe_mod.CLI_NOT_INSTALLED_SUMMARY
    assert all(not window.available for window in snapshot.windows)


def test_consume_reset_reports_the_same_state(tmp_path, monkeypatch):
    home = _codex_home(tmp_path)
    monkeypatch.setattr(probe_mod, "resolve_binary", lambda key: "")
    _forbid_spawn(monkeypatch)

    result = probe_mod.consume_codex_reset(str(home))

    assert result["ok"] is False
    assert result["error_code"] == "cli_not_installed"
    assert result["error"] == probe_mod.CLI_NOT_INSTALLED_SUMMARY
