"""Duration parity (Python canon vs Rust stage, T-1589).

Exact parse/format results in python/shadow/rust/strict_rust modes,
including refusal shapes (None) and exception types. ``resolve_target``
datetime arithmetic stays in the Python wrapper by design; aware
``now`` values stay on the canon.
"""

from __future__ import annotations

import datetime
import random

import pytest

from fastprompter.core import native_backend
from fastprompter.core import duration as D

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")

NOW = datetime.datetime(2026, 7, 21, 10, 0, 0)

DURATION_CASES = [
    "4 days 11 hours", "4d 11h", "4d11h", "30m", "30 minutes", "2h",
    "1 week", "90s", "1d, 2h", "1d and 2h", "1d + 2h", "1.5h", "1,5h",
    "45", "1h 30", "1h30", "2h05", "4 \u0434\u043d\u044f 11 \u0447\u0430\u0441\u043e\u0432",
    "45 \u043c\u0438\u043d", "2 \u043d\u0435\u0434\u0435\u043b\u0438", "3 \u0447",
    "4 DAYS 11 HOURS", "  2h   30m  ", "", "   ", "soon", "later today",
    "4 blah", "abc", "4 days blah 2h", "4 5", "-3h", "0", "0m",
    "500 days", "10 weeks", "\u0664h", "1.5.2h", "1,5,2h", "1h30m",
    "12.03", "1m5", "1.5", "0.5h", ".5h", "5.h", "1e2m", "4 dayss",
    "4 mo", "4 months", "4 \u043d\u0435\u0434", "4 \u043c\u0438\u043d\u0443\u0442\u043a\u0443",
]

WHEN_CASES = [
    "18:30", "09:00", "tomorrow 9:00", "tmr 9:00", "today 9:00",
    "\u0437\u0430\u0432\u0442\u0440\u0430 09:00", "\u0441\u0435\u0433\u043e\u0434\u043d\u044f 9:00",
    "25:00", "10:99", "4 days", "2026-08-10", "2026-08-10 11:00",
    "2026-13-45 11:00", "2026-08-10junk", "2026-08-10 25:00",
    "2026-8-5", "1:30", "tomorrow9:00",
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


@requires_native
def test_parse_duration_matches_canon(backend):
    for text in DURATION_CASES:
        assert D.parse_duration(text) == D._py_parse_duration(text), \
            (backend, text)


@requires_native
def test_parse_when_matches_canon(backend):
    for text in WHEN_CASES:
        assert D.parse_when(text, NOW) == D._py_parse_when(text, NOW), \
            (backend, text)


@requires_native
def test_format_remaining_matches_canon(backend):
    cases = [
        (0, False, False), (90, False, False), (45, False, False),
        (-5, False, False), (4 * 86400 + 11 * 3600, False, False),
        (4 * 86400 + 11 * 3600 + 5 * 60, True, True),
        (2 * 3600 + 5 * 60, True, True), (86399.9, False, False),
    ]
    for secs, short, minutes in cases:
        mine = _outcome(lambda: D.format_remaining(secs, short, minutes))
        canon = _outcome(
            lambda: D._py_format_remaining(secs, short, minutes))
        assert mine == canon, (backend, secs, short, minutes)
    # Non-finite seconds are unsupported input for the native contract:
    # strict refuses; every other mode reproduces the canon outcome
    # (NaN -> "now" via max(), inf -> OverflowError via int()).
    for secs in (float("nan"), float("inf")):
        if backend == "strict_rust":
            with pytest.raises(native_backend.NativeInputUnsupported):
                D.format_remaining(secs)
        else:
            assert _outcome(lambda: D.format_remaining(secs)) == \
                _outcome(lambda: D._py_format_remaining(secs)), secs


@requires_native
def test_hostile_fuzz_matches_canon(backend):
    rng = random.Random(1589)
    alphabet = list("abcXYZ019._- /:+.,;") + [
        "\u00e9", "\u0436", "\u732b", "\u0663", "\uff11", "\u00a0",
        "\u2003", "\x00", "h", "m", "d", "w", "s",
        "\u0447", "\u043c", "\u0434", "\u0441",
    ]
    for _ in range(6000):
        text = "".join(rng.choices(alphabet, k=rng.randint(0, 14)))
        assert _outcome(lambda: D.parse_duration(text)) == \
            _outcome(lambda: D._py_parse_duration(text)), text
        assert _outcome(lambda: D.parse_when(text, NOW)) == \
            _outcome(lambda: D._py_parse_when(text, NOW)), text


def test_aware_now_stays_on_canon(backend):
    aware = datetime.datetime(2026, 7, 21, 10, 0,
                              tzinfo=datetime.timezone.utc)
    if backend == "strict_rust":
        with pytest.raises(native_backend.NativeInputUnsupported):
            D.parse_when("18:30", aware)
    else:
        assert D.parse_when("18:30", aware) == \
            D._py_parse_when("18:30", aware)


def test_surrogate_is_unsupported_not_native(backend):
    if backend == "strict_rust":
        with pytest.raises(native_backend.NativeInputUnsupported):
            D.parse_duration("1h \ud800")
    else:
        assert D.parse_duration("1h \ud800") is None
