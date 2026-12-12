"""Limits parity (Python canon vs Rust stage, T-1590).

Exact LimitState fields (reached/resets_at/matched/source) and
exception shapes in python/shadow/rust/strict_rust modes. The
``LimitState`` objects and datetime assembly stay Python by design;
what is proven here is the regex scan slice feeding them.
"""

from __future__ import annotations

import datetime
import random

import pytest

from fastprompter.core import native_backend
from fastprompter.core import limits as L

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")

NOW = datetime.datetime(2026, 7, 22, 14, 30)

CASES = [
    "5-hour limit reached \u2219 resets 3pm",
    "limit reached, resets at 9:00",
    "usage limit reached \u2014 available again at 21:05",
    "rate limited. try again in 2h 15m",
    "quota exceeded, try again in 45 minutes",
    "You are out of free messages.",
    "Daily free limit reached for deepseek/deepseek-v4-flash. "
    "Come back after the daily reset.",
    "limit reached, resets at 12am",
    "limit reached, resets at 12pm",
    "context limit: 200000 tokens",
    "No limit on file size.",
    "Standard rate limits apply to this endpoint.",
    "Read about usage limits in the docs",
    "unlimited messages on this plan",
    "",
    "There is no limit reached warning on this plan.",
    "rate limited. try again later, in the meantime wait",
    "you have hit your daily limit",
    "reached your limit",
    "come back after the hourly reset",
    "resets at 14:30 without a hit phrase",
    "refreshes in 3 hours, no hit here",
    "limit reached in 999999999999999999999999999999h",
    "x" * 5000 + "\nall good, working normally\n"
    "Daily limit reached. Come back after the daily reset.\n",
]


@pytest.fixture(params=["python", "shadow", "rust", "strict_rust"])
def backend(request, monkeypatch):
    monkeypatch.setenv(native_backend.ENV, request.param)
    if request.param != "python" and native_backend.load_native() is None:
        pytest.skip("optional extension not installed")
    native_backend.reset_diagnostics()
    yield request.param
    native_backend.reset_diagnostics()


def _outcome(fn):
    try:
        return fn(), None
    except Exception as exc:  # noqa: BLE001 - compared by type name
        return None, type(exc).__name__


def _state_eq(a, b):
    return (a.reached == b.reached and a.resets_at == b.resets_at
            and a.matched == b.matched and a.source == b.source)


@requires_native
def test_scan_matches_canon_on_samples(backend):
    for text in CASES:
        mine = _outcome(lambda: L.scan_text(text, NOW))
        canon = _outcome(lambda: L._py_scan_text(text, NOW))
        assert mine[1] == canon[1], (backend, text)
        if mine[1] is None:
            assert _state_eq(mine[0], canon[0]), (backend, text)


@requires_native
def test_hostile_fuzz_matches_canon(backend):
    rng = random.Random(1590)
    words = [
        "limit", "reached", "usage", "resets", "reset", "at", "in",
        "pm", "am", "9:00", "3pm", "daily", "free", "quota",
        "exceeded", "rate", "limited", "try", "again", "later",
        "out", "of", "messages", "no", "unlimited", "about", "the",
        "your", "hit", "\u732b", "\u00e9", "\u00a0",
    ]
    seps = [" ", "  ", "\n", ".", ", ", "\t", "\u2028"]
    for _ in range(4000):
        text = "".join(rng.choices(words + seps, k=rng.randint(1, 14)))
        mine = _outcome(lambda: L.scan_text(text, NOW))
        canon = _outcome(lambda: L._py_scan_text(text, NOW))
        assert mine[1] == canon[1], text
        if mine[1] is None:
            assert _state_eq(mine[0], canon[0]), text


def test_aware_now_and_surrogate_stay_on_canon(backend):
    aware = datetime.datetime(2026, 7, 22, 14, 30,
                              tzinfo=datetime.timezone.utc)
    if backend == "strict_rust":
        with pytest.raises(native_backend.NativeInputUnsupported):
            L.scan_text("limit reached", aware)
        with pytest.raises(native_backend.NativeInputUnsupported):
            L.scan_text("limit reached \ud800", NOW)
    else:
        assert _state_eq(L.scan_text("limit reached", aware),
                         L._py_scan_text("limit reached", aware))
        assert _state_eq(L.scan_text("limit reached \ud800", NOW),
                         L._py_scan_text("limit reached \ud800", NOW))
