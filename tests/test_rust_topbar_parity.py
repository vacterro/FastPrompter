"""Topbar-visibility parity (Python canon vs Rust stage, T-1591).

Exact healed configs, ranges and requested tokens in
python/shadow/rust/strict_rust modes, including heal/overflow shapes.
The nested dict assembly stays in the Python wrapper by design.
"""

from __future__ import annotations

import copy
import random

import pytest

from fastprompter.core import native_backend
from fastprompter.core import topbar_visibility as T

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")

BASE = None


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


def _base():
    return T._py_default_topbar_visibility()


def _configs():
    base = _base()
    out = [None, {}, {"version": 999}, copy.deepcopy(base)]
    c = copy.deepcopy(base)
    c["items"]["btn_copy"]["wide"] = "hide"
    c["items"]["btn_copy"]["priority"] = 7
    out.append(c)
    out.append({
        "version": 1,
        "breakpoints": [{"id": "wide", "min": "wrong"}],
        "items": {"btn_copy": {"wide": "bananas", "medium": "hide",
                               "priority": "bad"},
                  "future_widget": {"wide": "hide"}},
    })
    out.append({
        "version": 1,
        "breakpoints": [{"id": "narrow", "min": 200.7},
                        {"id": "medium", "min": 900},
                        {"id": "wide", "min": 1280}],
        "items": {"lbl_date": {"detail": {"ultra": "full",
                                          "wide": "bogus"}}},
    })
    out.append({
        "version": True,
        "items": {"btn_copy": {"priority": "4_2", "wide": "hide"},
                  "btn_new": {"priority": -5}},
    })
    out.append({
        "version": 1,
        "items": {"btn_copy": {"priority": float("nan")},
                  "btn_overflow": {"wide": "hide", "priority": 0}},
    })
    return out


@requires_native
def test_normalize_matches_canon(backend):
    for raw in _configs():
        mine = _outcome(lambda: T.normalize_topbar_visibility(raw))
        canon = _outcome(lambda: T._py_normalize_topbar_visibility(raw))
        # XI §4: the version-gate arm is deliberately Python-owned
        # (dispatch_to_python). It answers the canon default in EVERY
        # mode incl. strict_rust and records python_intentional — never
        # a crash, never native coverage.
        assert mine[1] == canon[1], (backend, raw)
        if mine[1] is None:
            assert mine[0] == canon[0], (backend, raw)


@requires_native
def test_range_and_requested_match_canon(backend):
    semantic = {item.token: True for item in T.TOPBAR_ITEMS}
    semantic["btn_project_run"] = False
    widths = [-5, 0, 599, 599.5, 600, 899, 900, 1279, 1280, 1e9,
              float("nan"), float("inf"), "700", "bad", None, True]
    for raw in _configs():
        for width in widths:
            assert _outcome(lambda: T.range_for_width(raw, width)) == \
                _outcome(lambda: T._py_range_for_width(raw, width)), \
                (backend, raw, width)
            assert _outcome(
                lambda: T.requested_tokens(raw, width, semantic)) == \
                _outcome(lambda: T._py_requested_tokens(
                    raw, width, semantic)), (backend, raw, width)


@requires_native
def test_overflow_shapes_heal_like_canon_in_all_modes(backend):
    # T-1594 defect repair: non-finite breakpoint/priority entries heal
    # to defaults in EVERY mode (incl. strict_rust); the canon and the
    # public wrapper must agree exactly and never raise.
    raws = [
        {"version": 1,
         "breakpoints": [{"id": "narrow", "min": float("inf")},
                         {"id": "medium", "min": 900},
                         {"id": "wide", "min": 1280}]},
        {"version": 1,
         "breakpoints": [{"id": "narrow", "min": float("-inf")},
                         {"id": "medium", "min": float("nan")},
                         {"id": "wide", "min": 1280}]},
        {"version": 1,
         "items": {"btn_copy": {"priority": float("inf")}}},
        {"version": 1,
         "items": {"btn_copy": {"priority": float("-inf"),
                                "wide": "hide"}}},
    ]
    for raw in raws:
        mine = _outcome(lambda: T.normalize_topbar_visibility(raw))
        canon = _outcome(lambda: T._py_normalize_topbar_visibility(raw))
        assert canon[1] is None, raw
        assert mine == canon, (backend, raw)
    # Spot-check the healed values, not just agreement.
    healed = T.normalize_topbar_visibility(raws[0])
    mins = {e["id"]: e["min"] for e in healed["breakpoints"]}
    assert (mins["narrow"], mins["medium"], mins["wide"]) == (600, 900, 1280)
    healed2 = T.normalize_topbar_visibility(raws[2])
    assert healed2["items"]["btn_copy"]["priority"] == 32  # default kept


@requires_native
def test_hostile_fuzz_matches_canon(backend):
    rng = random.Random(1591)
    tokens = [item.token for item in T.TOPBAR_ITEMS]
    rule_pool = ["show", "auto", "hide", "bananas", None, 3, True]
    prio_pool = [0, 42, -5, 1001, 3.9, "17", "bad", None, True,
                 float("nan")]
    widths = [0, 599, 600, 900, 1280, 2000, "700", None, float("nan")]
    for _ in range(400):
        items = {}
        for tok in rng.sample(tokens, rng.randint(0, 8)):
            row = {}
            for rid in T.RANGE_IDS:
                if rng.random() < 0.7:
                    row[rid] = rng.choice(rule_pool)
            if rng.random() < 0.7:
                row["priority"] = rng.choice(prio_pool)
            if rng.random() < 0.3:
                row["detail"] = {
                    rid: rng.choice(["full", "compact", "bogus", None])
                    for rid in T.RANGE_IDS}
            items[tok] = row
        raw = {"version": rng.choice([1, 1, True, 999]),
               "items": items}
        if rng.random() < 0.4:
            raw["breakpoints"] = [
                {"id": "narrow", "min": rng.choice([600, 200, "bad", 199])},
                {"id": "medium", "min": rng.choice([900, 600, 901.5])},
                {"id": "wide", "min": rng.choice([1280, 10001, 2000])},
            ]
        mine = _outcome(lambda: T.normalize_topbar_visibility(raw))
        canon = _outcome(lambda: T._py_normalize_topbar_visibility(raw))
        # XI §4: version-gate arm is python-intentional in every mode.
        assert mine[1] == canon[1], raw
        if mine[1] is None:
            assert mine[0] == canon[0], raw
        semantic = {tok: rng.random() < 0.8 for tok in tokens}
        width = rng.choice(widths)
        assert _outcome(
            lambda: T.requested_tokens(raw, width, semantic)) == \
            _outcome(lambda: T._py_requested_tokens(raw, width, semantic)), \
            (raw, width)


def test_semantic_none_and_surrogate_stay_on_canon(backend):
    cfg = _base()
    if backend == "strict_rust":
        with pytest.raises(native_backend.NativeInputUnsupported):
            T.requested_tokens(cfg, 1000, None)
    else:
        assert _outcome(
            lambda: T.requested_tokens(cfg, 1000, None)) == \
            _outcome(lambda: T._py_requested_tokens(cfg, 1000, None))
    surrogate = {"version": 1,
                 "items": {"btn_copy": {"wide": "h\ud800de"}}}
    if backend == "strict_rust":
        with pytest.raises(native_backend.NativeInputUnsupported):
            T.normalize_topbar_visibility(surrogate)
    else:
        assert _outcome(lambda: T.normalize_topbar_visibility(surrogate)) \
            == _outcome(lambda: T._py_normalize_topbar_visibility(surrogate))
