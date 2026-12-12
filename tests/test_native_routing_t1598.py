"""Selective-activation routing (T-1598, Adoption Policy 2.0).

Public paths whose measured public speedup is < 1.20x must NOT execute
natively in ordinary rust/shadow modes: they route to Python
(``python_intentional`` receipt, never a fallback, never a mismatch).
XI §4 contract: ``strict_rust`` runs the canon too, recording
``python_intentional`` — deliberate Python routing never crashes the
hybrid GUI and never counts as native coverage (``native`` receipt
stays 0). Results stay byte-identical to the canon in every mode.
"""

from __future__ import annotations

import copy

import pytest

from fastprompter.core import duration as D
from fastprompter.core import native_backend
from fastprompter.core import rich_preview as RP
from fastprompter.core import silo_index as SI
from fastprompter.core import topbar_visibility as T
from fastprompter.theme import themes as TH
from fastprompter.ui import clipboard_tsv as C
from fastprompter.ui import shortcut_display as SD

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")


@pytest.fixture(params=["shadow", "rust", "strict_rust"])
def routed_mode(request, monkeypatch):
    monkeypatch.setenv(native_backend.ENV, request.param)
    if native_backend.load_native() is None:
        pytest.skip("optional extension not installed")
    native_backend.reset_diagnostics()
    yield request.param
    native_backend.reset_diagnostics()


def _assert_routed(fn_name, call, canon_call):
    """Every mode runs the canon with an intentional receipt, 0 native."""
    assert call() == canon_call()
    counts = native_backend.receipts()[fn_name]
    assert counts.get("python_intentional", 0) >= 1, fn_name
    assert counts.get("native", 0) == 0, fn_name
    assert counts.get("refused", 0) == 0, fn_name


@requires_native
def test_format_remaining_is_python_intentional(routed_mode):
    _assert_routed("duration.format_remaining",
                   lambda: D.format_remaining(125),
                   lambda: D._py_format_remaining(125))


@requires_native
def test_shortcut_display_is_python_intentional(routed_mode):
    from types import SimpleNamespace

    owner = SimpleNamespace(data={"hk_new_snippet": "Alt+N"})
    _assert_routed(
        "shortcut_display.value",
        lambda: SD.shortcut_display(owner, "hk_new_snippet"),
        lambda: SD._py_shortcut_display(owner, "hk_new_snippet"))
    _assert_routed(
        "shortcut_display.tooltip",
        lambda: SD.tooltip_with_shortcut("New ({})", "Ctrl+N"),
        lambda: SD._py_tooltip_with_shortcut("New ({})", "Ctrl+N"))


@requires_native
def test_detect_syntax_is_python_intentional(routed_mode):
    text = "[b]bold[/b] and [i]italic[/i] plain words here"
    _assert_routed("rich_preview.detect_syntax",
                   lambda: RP.detect_syntax(text),
                   lambda: RP._py_detect_syntax(text))


@requires_native
def test_has_multiline_small_grid_is_python_intentional(routed_mode):
    small = [["a", "b"], ["c", "d"]]
    big = [["x"] * 10 for _ in range(2000)]
    fn = "clipboard_tsv.has_multiline_cell"
    _assert_routed(fn,
                   lambda: C.has_multiline_cell(small),
                   lambda: C._py_has_multiline_cell(small))
    if routed_mode == "strict_rust":
        # Large grids still execute natively in strict mode.
        assert C.has_multiline_cell(big) is False
        assert native_backend.receipts()[fn].get("native", 0) >= 1


@requires_native
def test_themes_scalars_are_python_intentional(routed_mode):
    palette = TH._py_generate_custom_theme(None)["raw_colors"] \
        if hasattr(TH, "_py_generate_custom_theme") else None
    cases = [
        ("themes.blend_hex",
         lambda: TH.blend_hex("#102030", "#ffffff", 0.37)),
    ]
    if palette:
        cases.append(("themes.generate_custom_theme",
                      lambda: TH.generate_custom_theme(
                          copy.deepcopy(palette))))
        cases.append(("themes.scrollbar_qss",
                      lambda: TH.scrollbar_qss(
                          copy.deepcopy(palette))))
    for fn, call in cases:
        assert call() is not None
        counts = native_backend.receipts()[fn]
        assert counts.get("python_intentional", 0) >= 1, fn
        assert counts.get("native", 0) == 0, fn


@requires_native
def test_extract_priority_short_text_is_python_intentional(routed_mode):
    fn = "silo_index.extract_priority"
    _assert_routed(fn,
                   lambda: SI.extract_priority("plain line"),
                   lambda: SI._py_extract_priority("plain line"))
    if routed_mode == "strict_rust":
        long_text = "\n".join(
            f"requirement {i} plain text" for i in range(400))
        assert SI.extract_priority(long_text) is None
        assert native_backend.receipts()[fn].get("native", 0) >= 1


@requires_native
def test_topbar_default_is_python_intentional(routed_mode):
    _assert_routed("topbar_visibility.default",
                   lambda: T.default_topbar_visibility(),
                   lambda: T._py_default_topbar_visibility())


@requires_native
def test_fast_paths_still_execute_natively(routed_mode):
    # Guard against over-routing: measured winners keep dispatching.
    assert D.parse_duration("4d 11h") == D._py_parse_duration("4d 11h")
    counts = native_backend.receipts().get("duration.parse_duration", {})
    assert counts.get("native", 0) >= 1 or routed_mode == "shadow"
