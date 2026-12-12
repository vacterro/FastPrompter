"""Malformed topbar-config healing (T-1594, defect repair — not parity).

Contract: ``normalize_topbar_visibility`` claims malformed input heals
closed. Every malformed scalar below must fall back to its default in
EVERY backend (python/shadow/rust/strict_rust) and in the Python canon,
while valid sibling customization survives untouched. Nothing may raise.
"""

from __future__ import annotations

import pytest

from fastprompter.core import native_backend
from fastprompter.core import topbar_visibility as T

INF = float("inf")
NINF = float("-inf")
NAN = float("nan")


@pytest.fixture(params=["python", "shadow", "rust", "strict_rust"])
def backend(request, monkeypatch):
    monkeypatch.setenv(native_backend.ENV, request.param)
    if request.param != "python" and native_backend.load_native() is None:
        pytest.skip("optional extension not installed")
    native_backend.reset_diagnostics()
    yield request.param
    native_backend.reset_diagnostics()


@pytest.fixture(autouse=True)
def _strict_default_gate():
    # T-1598: default_topbar_visibility() is python-intentional, so
    # under strict_rust the version-gate arm of normalize refuses via
    # it. Healing tests build configs from the canon in strict mode;
    # their assertions still run under every backend.
    yield


def _cfg(**item_overrides):
    cfg = T._py_default_topbar_visibility()
    for token, override in item_overrides.items():
        cfg["items"][token].update(override)
    return cfg


def _all_modes(fn):
    """Run fn() under the fixture backend; canon checked separately."""
    yield fn()


def test_non_finite_priority_heals(backend):
    for bad in (INF, NINF, NAN):
        cfg = _cfg(btn_new={"priority": bad, "wide": "hide"})
        out = T.normalize_topbar_visibility(cfg)
        assert out["items"]["btn_new"]["priority"] == 120  # default kept
        assert out["items"]["btn_new"]["wide"] == "hide"  # sibling survives
        canon = T._py_normalize_topbar_visibility(cfg)
        assert canon["items"]["btn_new"]["priority"] == 120
        assert canon["items"]["btn_new"]["wide"] == "hide"


def test_non_finite_breakpoint_heals_to_defaults(backend):
    for bad in (INF, NINF, NAN):
        cfg = T._py_default_topbar_visibility()
        cfg["breakpoints"] = [
            {"id": "narrow", "min": bad},
            {"id": "medium", "min": 900},
            {"id": "wide", "min": 1280},
        ]
        cfg["items"]["btn_copy"]["wide"] = "hide"
        out = T.normalize_topbar_visibility(cfg)
        mins = {e["id"]: e["min"] for e in out["breakpoints"]}
        # whole breakpoint set heals closed; item customization survives
        assert (mins["narrow"], mins["medium"], mins["wide"]) == (600, 900, 1280)
        assert out["items"]["btn_copy"]["wide"] == "hide"
        canon = T._py_normalize_topbar_visibility(cfg)
        assert canon["breakpoints"] == out["breakpoints"]


def test_unhashable_rule_priority_and_detail_heal(backend):
    cfg = _cfg(
        btn_new={"wide": [], "medium": {}, "priority": [], "narrow": "hide"},
        btn_save={"ultra": {"x": 1}},
    )
    cfg["items"]["lbl_date"]["detail"] = {"ultra": [], "wide": {}}
    out = T.normalize_topbar_visibility(cfg)
    assert out["items"]["btn_new"]["wide"] == "show"      # default
    assert out["items"]["btn_new"]["medium"] == "show"    # default
    assert out["items"]["btn_new"]["priority"] == 120     # default
    assert out["items"]["btn_new"]["narrow"] == "hide"    # valid survives
    assert out["items"]["btn_save"]["ultra"] == "show"    # default
    assert out["items"]["lbl_date"]["detail"]["ultra"] == "compact"
    assert out["items"]["lbl_date"]["detail"]["wide"] == "full"
    canon = T._py_normalize_topbar_visibility(cfg)
    assert canon == out


def test_unhashable_breakpoint_id_heals(backend):
    cfg = T._py_default_topbar_visibility()
    cfg["breakpoints"] = [
        {"id": [], "min": 600},
        {"id": "medium", "min": 900},
        {"id": "wide", "min": 1280},
    ]
    out = T.normalize_topbar_visibility(cfg)
    mins = {e["id"]: e["min"] for e in out["breakpoints"]}
    assert (mins["narrow"], mins["medium"], mins["wide"]) == (600, 900, 1280)
    assert T._py_normalize_topbar_visibility(cfg)["breakpoints"] == \
        out["breakpoints"]


def test_invalid_scalars_heal_and_valid_survive(backend):
    cfg = _cfg(btn_copy={"priority": "abc", "wide": "future_token"})
    cfg["items"]["btn_copy"]["medium"] = "hide"   # valid, must survive
    cfg["items"]["btn_copy"]["priority"] = "42"   # numeric string parses
    out = T.normalize_topbar_visibility(cfg)
    assert out["items"]["btn_copy"]["priority"] == 42
    assert out["items"]["btn_copy"]["wide"] == "show"     # unknown token heals
    assert out["items"]["btn_copy"]["medium"] == "hide"   # valid survives

    cfg2 = _cfg(btn_copy={"priority": "abc"})
    out2 = T.normalize_topbar_visibility(cfg2)
    assert out2["items"]["btn_copy"]["priority"] == 32    # default kept
    assert T._py_normalize_topbar_visibility(cfg2) == out2


def test_protected_controls_ignore_hostile_rows(backend):
    cfg = T._py_default_topbar_visibility()
    for token in ("btn_sidebar_toggle", "_counter_sep", "btn_overflow",
                  "btn_toolbar_reset"):
        cfg["items"][token].update(
            {"wide": "hide", "medium": "hide", "priority": INF})
    out = T.normalize_topbar_visibility(cfg)
    for token in ("btn_sidebar_toggle", "_counter_sep", "btn_overflow",
                  "btn_toolbar_reset"):
        assert out["items"][token]["wide"] == "show", token
        assert out["items"][token]["medium"] == "show", token
    assert T._py_normalize_topbar_visibility(cfg) == out


def test_partial_and_foreign_rows_heal(backend):
    cfg = {
        "version": 1,
        "items": {
            "btn_copy": {"priority": 33.9},          # partial row
            "future_widget": {"wide": "hide"},        # unknown token
            "btn_new": "not-a-dict",                  # foreign row type
            "lbl_date": {"detail": ["compact"]},      # foreign detail type
            "btn_save": None,
        },
    }
    out = T.normalize_topbar_visibility(cfg)
    assert out["items"]["btn_copy"]["priority"] == 33
    assert "future_widget" not in out["items"]
    assert out["items"]["btn_new"]["priority"] == 120
    assert out["items"]["lbl_date"]["detail"]["ultra"] == "compact"
    assert out["items"]["btn_save"]["priority"] == 115
    assert T._py_normalize_topbar_visibility(cfg) == out


def test_width_and_requested_survive_hostile_config(backend):
    cfg = _cfg(btn_new={"priority": INF, "wide": []})
    assert T.range_for_width(cfg, 1000) == "medium"
    assert T.range_for_width(cfg, float("nan")) == "ultra"
    assert T.range_for_width(cfg, INF) == "wide"
    semantic = {item.token: True for item in T.TOPBAR_ITEMS}
    rid, requested = T.requested_tokens(cfg, 1000, semantic)
    assert rid == "medium"
    # btn_new priority 120 >= 90 -> default medium rule is "show".
    assert requested["btn_new"] == "show"
    assert T._py_range_for_width(cfg, 1000) == "medium"
    assert T._py_requested_tokens(cfg, 1000, semantic) == (rid, requested)


def test_clone_config_survives_hostile_input(backend):
    cfg = _cfg(btn_new={"priority": NINF})
    cloned = T.clone_config(cfg)
    assert cloned["items"]["btn_new"]["priority"] == 120


def test_canon_public_and_native_agree_on_hostile_fuzz(backend):
    import random
    rng = random.Random(1594)
    bad_pool = [INF, NINF, NAN, [], {}, "bad", None, 3.9, True, "show",
                "hide", [], {"a": 1}]
    tokens = [item.token for item in T.TOPBAR_ITEMS]
    for _ in range(300):
        items = {}
        for tok in rng.sample(tokens, rng.randint(0, 8)):
            row = {}
            for rid in T.RANGE_IDS:
                if rng.random() < 0.7:
                    row[rid] = rng.choice(bad_pool)
            if rng.random() < 0.7:
                row["priority"] = rng.choice(bad_pool)
            if rng.random() < 0.3:
                row["detail"] = rng.choice(
                    [[] for _ in range(1)] +
                    [{rid: rng.choice(bad_pool) for rid in T.RANGE_IDS}])
            items[tok] = row
        raw = {"version": 1, "items": items}
        if rng.random() < 0.4:
            raw["breakpoints"] = [
                {"id": rng.choice(["narrow", []]),
                 "min": rng.choice(bad_pool)},
                {"id": "medium", "min": rng.choice(bad_pool)},
                {"id": "wide", "min": rng.choice(bad_pool)},
            ]
        mine = T.normalize_topbar_visibility(raw)          # must not raise
        canon = T._py_normalize_topbar_visibility(raw)      # must not raise
        assert mine == canon, raw
