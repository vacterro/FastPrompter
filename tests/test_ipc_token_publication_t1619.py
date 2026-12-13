"""NIGHT HUNT 6/10: IPC token publication must not be world-readable
or race-truncatable, and the auth comparison must be timing-safe.

Pre-fix _get_token() used a plain open("w") in the shared temp dir
(mode 0644 on POSIX) and _resolve_frame compared with ==. Each test
pins one property; all fail on the pre-fix code.
"""

from __future__ import annotations

import os
import stat
import sys

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

import pytest  # noqa: E402

from fastprompter.core import ipc_server  # noqa: E402


@pytest.fixture()
def _token_home(tmp_path, monkeypatch):
    target = tmp_path / "ipc_home"
    target.mkdir()
    monkeypatch.setattr(ipc_server, "_token_path",
                        lambda: str(target / "fastprompter_ipc.token"))
    return target


def test_symlinked_token_path_is_not_followed(_token_home, tmp_path):
    """A planted symlink at the token path must not become the write
    target (no truncate-through-link)."""
    victim = tmp_path / "victim.txt"
    victim.write_text("ORIGINAL", encoding="utf-8")
    link = _token_home / "fastprompter_ipc.token"
    try:
        os.symlink(victim, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable on this platform")
    token = ipc_server._get_token()
    assert token
    assert victim.read_text(encoding="utf-8") == "ORIGINAL"


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode bits only")
def test_token_file_is_owner_only(_token_home):
    ipc_server._get_token()
    mode = stat.S_IMODE(os.stat(_token_home / "fastprompter_ipc.token").st_mode)
    assert mode & 0o077 == 0, oct(mode)


def test_stale_regular_token_file_is_replaced_exclusively(_token_home):
    stale = _token_home / "fastprompter_ipc.token"
    stale.write_text("stale-token", encoding="utf-8")
    token = ipc_server._get_token()
    assert stale.read_text(encoding="utf-8") == token
    assert token != "stale-token"


def test_token_match_is_exact_and_timing_safe():
    assert ipc_server._token_matches("abc-123", "abc-123") is True
    assert ipc_server._token_matches("abc-123", "abc-124") is False
    assert ipc_server._token_matches("", "abc") is False
    assert ipc_server._token_matches("abc", "") is False


def test_frame_resolution_uses_the_timing_safe_helper(monkeypatch):
    """NIGHT HUNT 8/10 prosecution: mutating _token_matches alone must
    be noticed by the suite. The helper's own unit test cannot see a
    caller that bypasses it, so drive _resolve_frame with a spy."""
    calls = []
    real = ipc_server._token_matches

    def spy(received, expected):
        calls.append((received, expected))
        return real(received, expected)

    monkeypatch.setattr(ipc_server, "_token_matches", spy)

    shown = []
    server = ipc_server.IpcServer(lambda: shown.append(True))
    pending = ipc_server._PendingSocket.__new__(ipc_server._PendingSocket)
    pending.server = server
    pending.done = False
    pending.buf = b""
    pending.timer = None
    acked = []

    class _Sock:
        def write(self, payload):
            acked.append(payload)

        def flush(self):
            pass

        def disconnectFromServer(self):
            pass

        def deleteLater(self):
            pass

    pending.sock = _Sock()
    server._show_window = lambda: shown.append(True)
    server._token = "sekret-token"
    ok = pending._resolve_frame(b"TOKEN:sekret-token|SHOW")
    assert ok is True
    assert calls == [("sekret-token", "sekret-token")]
    assert shown == [True]
    # Timing-safety is the actual claim: the matcher must delegate to
    # hmac.compare_digest (mutation-checked in 8/10 — an == body is
    # functionally identical, so only a source-level pin notices).
    # Read the module-level function by name (the monkeypatched spy
    # shadows the attribute during this test).
    import inspect
    assert "compare_digest" in inspect.getsource(real)
