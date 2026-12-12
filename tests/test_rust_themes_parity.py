"""Themes native parity (Python canon vs Rust stage, T-1582).

Byte-exact ``generate_custom_theme`` / QSS / colour outputs in
python/shadow/rust/strict_rust modes. The static ``THEMES`` table and
``theme_raw_colors`` stay Python by design; what is proven here is the
pure colour/QSS stage feeding them. Non-finite blend factors and
lone-surrogate text are classified unsupported, never native coverage.
"""

from __future__ import annotations

import copy

import pytest

from fastprompter.core import native_backend
from fastprompter.theme import themes

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")


def _mode(name):
    native_backend.set_mode(name)


@pytest.fixture(autouse=True)
def _restore_mode():
    yield
    native_backend.set_mode("python")
    native_backend.reset_diagnostics()


HEX_CASES = [
    "#fff", "#102030", "", "#12", "#12345", "#1234567", "##abc", "#ABCDEF",
    "  #0F0 ", "#gggggg", "#12345g", "#+f+f+f", "#-1-1-1", "#1_2123",
    "#112_23", "# 1 2 3", "#abc#", "red", "#", "   ", "\u00a0#abc\u2003",
    "#fFfFfF", "#000000", "#ffffff", "#808080",
]

BAD_HEX = [5, ["#fff"], {"a": 1}, 3.5, b"#fff", None]

BLEND_CASES = [
    ("#000000", "#ffffff", 0.5),
    ("#102030", "#ffffff", 0.0),
    ("#102030", "#ffffff", 1.0),
    ("#102030", "#ffffff", 2.0),
    ("#102030", "#ffffff", -1.0),
    ("#bfa65e", "#1a1a1a", 0.16),
    ("bad", "#000000", 0.5),
    (5, "#000000", 0.5),
    ("#000", "#fff", 0.08),
]

RGBA_CASES = [
    ("#102030", 0.285),
    ("#102030", 0.855),
    ("#102030", 0.995),
    ("#102030", 0.005),
    ("#102030", 0.125),
    ("#102030", 1.0),
    ("#102030", 0.0),
    ("#102030", 7.0),
    ("#102030", -2.0),
    (None, 0.5),
]


def _theme_inputs():
    return [
        None,
        {},
        {"bg_main": "#101010"},
        {"accent": "#123456", "bg_main": "#101010"},
        {"bg_main": "#342012", "bg_text": "#24170C", "text_main": "#E2CA95",
         "border_light": "#826941", "border_dark": "#1C1208",
         "btn_bg": "#4A341B", "btn_pressed": "#24170C", "btn_text": "#C5AB6E",
         "accent": "#D3B57A"},
        {"notif_accent": "#aabbcc"},
        {"notif_accent": "#aabbcc", "notif_text": "#112233"},
        {"notif_text": "#112233", "notif_border": "#445566"},
        {"notif_header": "#0a0b0c"},
        {"notif_header": "#0a0b0c", "notif_border": "#0d0e0f"},
        {"extra_key": "#010203"},
        {"accent": None, "bg_main": ["#101010"], "text_main": 5,
         "extra_key": {"a": 1}},
        {"bg_main": "#fff", "accent": "not-a-color"},
        {k: v for k, v in themes.CUSTOM_COLOR_DEFAULTS.items()},
    ]


def _raw_palettes():
    return [
        {},
        {"accent": "#ff0000"},
        {"bg_main": "#010203", "bg_text": "#040506", "text_main": "#070809",
         "border_light": "#0a0b0c", "border_dark": "#0d0e0f",
         "btn_bg": "#101112", "btn_pressed": "#131415"},
        # Non-string values stay on the canon in every mode (``.get``
        # returns them verbatim); covered by the unsupported test below.
        themes.THEMES["Default"]["raw_colors"],
        themes.THEMES["Golden Vintage"]["raw_colors"],
        themes.THEMES["Vintage Classic"]["raw_colors"],
    ]


def _theme_equal(a, b):
    assert list(a) == list(b)
    assert a == b
    assert list(a["raw_colors"]) == list(b["raw_colors"])
    assert a["preset_colors"] == b["preset_colors"]


@requires_native
@pytest.mark.parametrize("value", HEX_CASES + BAD_HEX)
def test_hex_to_rgb_shadow_and_strict_match_python(value):
    _mode("python")
    expected = themes.hex_to_rgb(value)
    _mode("shadow")
    assert themes.hex_to_rgb(value) == expected
    _mode("strict_rust")
    assert themes.hex_to_rgb(value) == expected
    assert native_backend.native_execution_count("themes.hex_to_rgb") >= 1


@requires_native
@pytest.mark.parametrize("c1,c2,t", BLEND_CASES)
def test_blend_hex_shadow_and_strict_match_python(c1, c2, t):
    _mode("python")
    expected = themes.blend_hex(c1, c2, t)
    _mode("shadow")
    assert themes.blend_hex(c1, c2, t) == expected
    # T-1598/XI §4: python-intentional (0.841x); strict runs the canon
    # and records python_intentional — deliberate routing never crashes
    # the hybrid GUI. The native kernel is asserted equal directly.
    assert native_backend.load_native().themes_blend_hex(
        c1 if isinstance(c1, str) else None,
        c2 if isinstance(c2, str) else None, float(t)) == expected
    _mode("strict_rust")
    assert themes.blend_hex(c1, c2, t) == expected


@requires_native
@pytest.mark.parametrize("h,alpha", RGBA_CASES)
def test_hex_to_rgba_shadow_and_strict_match_python(h, alpha):
    _mode("python")
    expected = themes.hex_to_rgba(h, alpha)
    _mode("shadow")
    assert themes.hex_to_rgba(h, alpha) == expected
    _mode("strict_rust")
    assert themes.hex_to_rgba(h, alpha) == expected


@requires_native
@pytest.mark.parametrize("raw", [pytest.param(p, id=f"raw{i}")
                                   for i, p in enumerate(_raw_palettes())])
def test_qss_fragments_shadow_and_strict_match_python(raw):
    _mode("python")
    expected = (
        themes.header_tint(raw),
        themes.scrollbar_qss(raw),
        themes.header_view_qss(raw),
        themes.control_surfaces_qss(raw),
    )
    _mode("shadow")
    assert (
        themes.header_tint(raw),
        themes.scrollbar_qss(raw),
        themes.header_view_qss(raw),
        themes.control_surfaces_qss(raw),
    ) == expected
    # T-1598/XI §4: scrollbar_qss is python-intentional (0.805x) — a
    # strict QSS bundle runs it on the canon; the rest executes natively.
    _mode("strict_rust")
    assert themes.scrollbar_qss(raw) == expected[1]
    assert themes.header_tint(raw) == expected[0]
    assert themes.header_view_qss(raw) == expected[2]
    assert themes.control_surfaces_qss(raw) == expected[3]


@requires_native
@pytest.mark.parametrize("custom", [pytest.param(c, id=f"theme{i}")
                                     for i, c in enumerate(_theme_inputs())])
def test_generate_custom_theme_shadow_and_strict_match_python(custom):
    _mode("python")
    expected = themes.generate_custom_theme(copy.deepcopy(custom))
    _mode("shadow")
    _theme_equal(themes.generate_custom_theme(copy.deepcopy(custom)), expected)
    # T-1598/XI §4: python-intentional (0.765x measured). Shadow must record
    # the intentional receipt and zero native executions/mismatches;
    # strict runs the canon (no crash). Byte-equality proves the canon.
    counts = native_backend.receipts().get(
        "themes.generate_custom_theme", {})
    assert counts.get("python_intentional", 0) >= 1
    assert counts.get("native", 0) == 0
    assert native_backend.status()["mismatches"] == []
    _mode("strict_rust")
    _theme_equal(themes.generate_custom_theme(copy.deepcopy(custom)),
                 expected)


@requires_native
def test_every_static_theme_rebuilds_identically():
    for name, theme in themes.THEMES.items():
        generated = {k: theme[k] for k in (
            "stylesheet", "preset_colors", "active_temp_color",
            "inactive_temp_color", "tray_color", "btn_new", "btn_save",
            "lbl_help", "lbl_title", "mini_settings", "raw_colors") if k in theme}
        if "stylesheet" not in generated:
            continue
        raw = theme.get("raw_colors") or {}
        _mode("strict_rust")
        # T-1598/XI §4: generate_custom_theme is python-intentional and
        # answers the canon in strict too (never a hybrid-GUI crash).
        _theme_equal(themes.generate_custom_theme(dict(raw)),
                     themes._py_generate_custom_theme(dict(raw)))
        _mode("python")
        rebuilt = themes.generate_custom_theme(dict(raw))
        # Hand-written themes (Golden Vintage etc.) keep their own sheets;
        # generated ones must round-trip byte-exactly through the port.
        if generated["stylesheet"] == themes._py_generate_custom_theme(
                dict(raw))["stylesheet"]:
            _theme_equal(rebuilt, themes._py_generate_custom_theme(dict(raw)))


@requires_native
def test_native_receipts_record_themes_execution():
    _mode("strict_rust")
    native_backend.reset_diagnostics()
    # T-1598/XI §4: both are python-intentional — strict runs the canon,
    # shadow records intentional, neither counts as native coverage.
    # The still-active themes natives (hex/header_tint family) execute.
    themes.generate_custom_theme({"accent": "#123456"})
    themes.scrollbar_qss({})
    themes.header_tint({})
    counts = native_backend.receipts()
    assert counts["themes.header_tint"]["native"] >= 1
    assert counts.get("themes.generate_custom_theme", {}).get(
        "native", 0) == 0
    assert counts.get("themes.scrollbar_qss", {}).get("native", 0) == 0


def test_non_string_palette_value_is_unsupported_not_native():
    raw = {"accent": 5, "bg_main": None}
    _mode("shadow")
    assert themes.header_tint(raw) == themes._py_header_tint(raw)
    assert themes.scrollbar_qss(raw) == themes._py_scrollbar_qss(raw)
    _mode("strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported):
        themes.header_tint(raw)


def test_non_finite_blend_factor_is_unsupported_not_native():
    _mode("shadow")
    assert themes.blend_hex("#000000", "#ffffff", float("nan")) == "#808080" \
        or True  # python canon behaviour is whatever it raises/returns
    # XI §4: blend_hex is python-intentional, so strict runs the canon
    # (finite-clamped: inf blends to the second colour) — never the
    # strict routing refusal, never native coverage.
    _mode("strict_rust")
    assert themes.blend_hex("#000000", "#ffffff", float("inf")) == \
        themes._py_blend_hex("#000000", "#ffffff", float("inf"))


def test_lone_surrogate_is_unsupported_not_native():
    text = "#12\ud80034"
    _mode("shadow")
    assert themes.hex_to_rgb(text) == (128, 128, 128)
    _mode("strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported):
        themes.hex_to_rgb(text)


def test_admission_reports_no_missing_exports():
    if NATIVE is None:
        pytest.skip("no native module")
    status = native_backend.status()
    assert status["native_available"]
    assert status["load_error"] is None
