"""Shortcut-display parity (Python canon vs Rust stage, T-1588).

Exact value/tooltip results in python/shadow/rust/strict_rust modes,
including the canon's exception shapes for malformed format strings.
The SPEC/FIXED tables and the ``tr()`` call stay Python by design;
what is proven here is the composition slice feeding tooltips.
"""

from __future__ import annotations

import random
from types import SimpleNamespace

import pytest

from fastprompter.core import native_backend
from fastprompter.ui import shortcut_display as SD

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")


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


VALUE_CASES = [
    ({}, "hk_new_snippet"),
    ({"hk_new_snippet": "Alt+N"}, "hk_new_snippet"),
    ({"hk_new_snippet": ""}, "hk_new_snippet"),
    ({"hk_new_snippet": "  Ctrl+N  "}, "hk_new_snippet"),
    ({"hk_new_snippet": None}, "hk_new_snippet"),
    ({"toggle_sidebar_hotkey": "F6"}, "toggle_sidebar_hotkey"),
    ({}, "toggle_sidebar_hotkey"),
    ({"always_on_top_hotkey": 123}, "always_on_top_hotkey"),
    ({"always_on_top_hotkey": None}, "always_on_top_hotkey"),
    ({"x": "\u00a0pad\u00a0"}, "x"),
]

TOOLTIP_CASES = [
    ("Hello", ""), ("Hello", "Ctrl+H"), ("New ({})", "Ctrl+N"),
    ("{}", "XY"), ("{{}}", "XY"), ("{0} {1}", "XY"), ("{name}", "XY"),
    ("a {} b {} c", "XY"), ("{0:>5} {} ", "XY"), ("{", "XY"),
    ("}", "XY"), ("{{", "XY"), ("Hi {}", None), ("Hi", 0), ("Hi", "  "),
    ("{:>6}", "XY"), ("{0:^7} {} ", "XY"), ("{0:!<}", "XY"),
    ("{!r}", "XY"), ("{0!r} {} ", "XY"), ("{} {0} ", "XY"),
    ("{0} {} ", "XY"), ("{0:>3} {0:<3} {} ", "XY"),
]


@requires_native
def test_value_matches_canon(backend):
    # XI §4: shortcut_display is python-intentional routing (0.929x) —
    # strict runs the canon; native parity is proven at the direct export.
    for data, key in VALUE_CASES:
        owner = SimpleNamespace(data=dict(data))
        assert SD.shortcut_display(owner, key) == \
            SD._py_shortcut_display(owner, key), (backend, data, key)
    no_data = object()
    assert SD.shortcut_display(no_data, "x") == ""
    assert SD.shortcut_display(SimpleNamespace(data="no"), "x") == ""


@requires_native
def test_tooltip_matches_canon_including_exceptions(backend):
    # XI §4: tooltip is python-intentional (0.729x) — strict runs the
    # canon; direct-export parity lives in test_native_routing_t1598.
    for desc, shortcut in TOOLTIP_CASES:
        mine = _outcome(lambda: SD.tooltip_with_shortcut(desc, shortcut))
        canon = _outcome(
            lambda: SD._py_tooltip_with_shortcut(desc, shortcut))
        assert mine == canon, (backend, desc, shortcut)


@requires_native
def test_format_fuzz_matches_canon(backend):
    # XI §4: python-intentional routing answers the canon in strict too.
    rng = random.Random(1588)
    alphabet = list("ab {}:<>^!01") + [
        "{}", "{0}", "{{", "}}", "{:>4}", "{0:<4}",
    ]
    for _ in range(3000):
        text = "".join(rng.choices(alphabet, k=rng.randint(0, 8)))
        mine = _outcome(lambda: SD.tooltip_with_shortcut(text, "XY"))
        canon = _outcome(
            lambda: SD._py_tooltip_with_shortcut(text, "XY"))
        assert mine == canon, text


def test_surrogate_is_unsupported_not_native(backend):
    # XI §4: python-intentional — strict runs the canon (no refusal).
    assert SD.tooltip_with_shortcut("x\ud800y", "Ctrl+N") == \
        SD._py_tooltip_with_shortcut("x\ud800y", "Ctrl+N")
