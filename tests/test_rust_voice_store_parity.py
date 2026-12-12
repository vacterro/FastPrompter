"""Voice-thresholds parity (Python canon vs Rust stage, T-1592).

Exact results and exception shapes in python/shadow/rust/strict_rust
modes. The SQLite store and pack filesystem stay Python by design;
what is proven here is the `parse_thresholds` slice feeding them.
"""

from __future__ import annotations

import random

import pytest

from fastprompter.core import native_backend
from fastprompter.core import voice_store as V

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")

CASES = [
    "1800,7,300,notanumber", "3600,1800,900,600,300", "300,300,1800",
    " 1800 , 300 ", "", "abc", None, 1800, 900.0, True,
    [1800, "300", 7.5, True, None, 300], "1800,,300", ",300,",
    "1_800", "0x708", "+1800", "-300", " 900 ", "900.0", "inf", "1e3",
    "\u0661\u0668\u0660\u0660", "900" * 5000, [float("inf")],
    float("inf"), float("nan"), {1800, 300}, (300, 1800), {"a": 1},
    b"1800", "3600", [1800.0, 300.9], [" 900 "], ["1_800"],
    [b"300"], [bytearray(b"600")],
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
def test_parse_thresholds_matches_canon(backend):
    for raw in CASES:
        mine = _outcome(lambda: V.parse_thresholds(raw))
        canon = _outcome(lambda: V._py_parse_thresholds(raw))
        assert mine == canon, (backend, raw)


@requires_native
def test_hostile_fuzz_matches_canon(backend):
    rng = random.Random(1592)
    pool = [
        "1800", "300", "900", "7", "bad", "", " 600 ", "+3600",
        "1_800", "0x708", "\u0661\u0668\u0660\u0660", "900.0", "inf",
        "nan", 1800, 300, 7.5, True, None, float("inf"),
        float("nan"), b"300", bytearray(b"600"), {"x": 1},
    ]
    for _ in range(4000):
        if rng.random() < 0.5:
            raw = [rng.choice(pool) for _ in range(rng.randint(0, 6))]
        else:
            raw = ",".join(str(rng.choice(pool))
                           for _ in range(rng.randint(0, 5)))
        mine = _outcome(lambda: V.parse_thresholds(raw))
        canon = _outcome(lambda: V._py_parse_thresholds(raw))
        assert mine == canon, raw


def test_surrogate_refuses_in_strict(backend):
    if backend == "strict_rust":
        with pytest.raises(native_backend.NativeInputUnsupported):
            V.parse_thresholds(["x\ud800y"])
    else:
        assert V.parse_thresholds(["x\ud800y"]) == []
