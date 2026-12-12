"""Tests for fastprompter.theme.themes — generate_custom_theme, THEMES dict."""

import os
import sys
from unittest.mock import MagicMock

from PyQt6.QtWidgets import QApplication

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from fastprompter.theme.themes import (
    THEMES,
    generate_custom_theme,
)
from fastprompter.ui.theme_mixin import ThemeMixin

# ---------------------------------------------------------------------------
# generate_custom_theme
# ---------------------------------------------------------------------------


class TestGenerateCustomTheme:
    def test_returns_dict_with_required_keys(self):
        """A full theme should have all expected keys."""
        theme = generate_custom_theme({})
        assert "stylesheet" in theme
        assert "preset_colors" in theme
        assert "active_temp_color" in theme
        assert "inactive_temp_color" in theme
        assert "tray_color" in theme
        assert "btn_new" in theme
        assert "btn_save" in theme
        assert "lbl_help" in theme
        assert "lbl_title" in theme
        assert "mini_settings" in theme
        assert "raw_colors" in theme

    def test_default_values_when_empty_dict(self):
        """An empty dict should produce a theme with all default color values."""
        theme = generate_custom_theme({})
        assert theme["raw_colors"]["bg_main"] == "#1a1a1a"
        assert theme["raw_colors"]["text_main"] == "#c0c0c0"
        assert theme["raw_colors"]["accent"] == "#bfa65e"

    def test_override_single_color(self):
        """Overriding a single color should be reflected in the output."""
        theme = generate_custom_theme({"bg_main": "#ff0000"})
        assert theme["raw_colors"]["bg_main"] == "#ff0000"
        # Other defaults should remain
        assert theme["raw_colors"]["text_main"] == "#c0c0c0"

    def test_override_multiple_colors(self):
        """Multiple color overrides should all be applied."""
        theme = generate_custom_theme({"bg_main": "#111", "bg_text": "#222", "accent": "#333"})
        assert theme["raw_colors"]["bg_main"] == "#111"
        assert theme["raw_colors"]["bg_text"] == "#222"
        assert theme["raw_colors"]["accent"] == "#333"

    def test_preset_colors_has_10_entries(self):
        """preset_colors should have exactly 10 entries (one per silo)."""
        theme = generate_custom_theme({})
        assert len(theme["preset_colors"]) == 10

    def test_preset_colors_match_bg(self):
        """preset_colors entries should match the bg_main color."""
        theme = generate_custom_theme({"bg_main": "#abc123"})
        for color in theme["preset_colors"]:
            assert color == "#abc123"

    def test_active_temp_color_matches_btn_bg(self):
        """active_temp_color should match the btn_bg color."""
        theme = generate_custom_theme({"btn_bg": "#445566"})
        assert theme["active_temp_color"] == "#445566"

    def test_inactive_temp_color_matches_bg_main(self):
        """inactive_temp_color should match the bg_main color."""
        theme = generate_custom_theme({"bg_main": "#1b2b3b"})
        assert theme["inactive_temp_color"] == "#1b2b3b"

    def test_tray_color_matches_accent(self):
        """tray_color should match the accent color."""
        theme = generate_custom_theme({"accent": "#aabbcc"})
        assert theme["tray_color"] == "#aabbcc"

    def test_btn_new_contains_bg_color(self):
        """btn_new stylesheet should reference the btn_bg color."""
        theme = generate_custom_theme({"btn_bg": "#334455"})
        assert "#334455" in theme["btn_new"]

    def test_stylesheet_contains_widget_selectors(self):
        """The generated stylesheet should contain common Qt widget selectors."""
        theme = generate_custom_theme({})
        ss = theme["stylesheet"]
        assert "QWidget" in ss
        assert "QPushButton" in ss
        assert "QTextEdit" in ss
        assert "QTabBar" in ss
        assert "QMenu" in ss
        assert "QCheckBox" in ss

    def test_stylesheet_reflects_colors(self):
        """The stylesheet should contain the configured color values."""
        theme = generate_custom_theme({"text_main": "#ffee00", "bg_main": "#001122"})
        ss = theme["stylesheet"]
        assert "#ffee00" in ss
        assert "#001122" in ss

    def test_raw_colors_has_all_expected_keys(self):
        """raw_colors should have all default color keys."""
        theme = generate_custom_theme({})
        expected_keys = {
            "bg_main",
            "bg_text",
            "text_main",
            "border_light",
            "border_dark",
            "btn_bg",
            "btn_text",
            "btn_pressed",
            "accent",
            "notif_bg",
            "notif_header",
            "notif_title",
            "notif_text",
            "notif_accent",
            "notif_border",
            "notif_header_text",
            "notif_info",
            "notif_border_dark",
            "notif_btn_bg",
            "notif_btn_text",
            "notif_btn_pressed",
        }
        assert set(theme["raw_colors"].keys()) == expected_keys

    def test_notif_defaults_derive_from_base(self):
        """Notification tokens default from the base palette unless overridden."""
        theme = generate_custom_theme({
            "bg_main": "#111111", "btn_bg": "#222222",
            "accent": "#33cc33", "text_main": "#cccccc",
            "border_light": "#444444",
        })
        rc = theme["raw_colors"]
        assert rc["notif_bg"] == "#111111"
        assert rc["notif_header"] == "#222222"
        assert rc["notif_title"] == "#33cc33"
        assert rc["notif_text"] == "#cccccc"
        assert rc["notif_accent"] == "#33cc33"
        assert rc["notif_border"] == "#444444"

    def test_notif_overrides_are_respected(self):
        theme = generate_custom_theme({
            "bg_main": "#111111",
            "notif_bg": "#999999", "notif_header": "#888888",
        })
        rc = theme["raw_colors"]
        assert rc["notif_bg"] == "#999999"
        assert rc["notif_header"] == "#888888"

    def test_custom_theme_type(self):
        """The result should be coercible to dict (structural check)."""
        theme = generate_custom_theme({"bg_main": "#000"})
        assert isinstance(theme["stylesheet"], str)
        assert isinstance(theme["preset_colors"], list)
        assert isinstance(theme["raw_colors"], dict)


# ---------------------------------------------------------------------------
# THEMES dict
# ---------------------------------------------------------------------------


class TestThemesDict:
    def test_has_all_expected_themes(self):
        """THEMES should contain every built-in theme.

        T-1238-D.1 added the six Wintage palettes ported value-for-value
        from the ProBlipAndroid reference; their exact colours are pinned in
        tests/test_theme_catalog.py.
        """
        expected = {
            "Default",
            "Golden Vintage",
            "Golden Default",
            "Vintage Dark",
            "Vintage Classic",
            "Dark 2 (OLED)",
            "Dracula",
            "Nord",
            "Solarized Dark",
            # -- ported Wintage palettes (T-1238-D.1) --
            "Dark Golden (Win95)",
            "Claude Code",
            "Antigravity",
            "K-Lite (MPC-HC)",
            "FreeBuff",
            "CodeNomad",
        }
        assert set(THEMES.keys()) == expected

    def test_popular_themes_carry_their_signature_accent(self):
        assert THEMES["Dracula"]["raw_colors"]["accent"] == "#bd93f9"
        assert THEMES["Nord"]["raw_colors"]["accent"] == "#88c0d0"
        assert THEMES["Solarized Dark"]["raw_colors"]["accent"] == "#268bd2"

    def test_generate_custom_theme_does_not_mutate_caller_dict(self):
        """It used to c.setdefault() straight into the caller's dict."""
        from fastprompter.theme.themes import generate_custom_theme

        src = {"accent": "#ff00aa"}
        generate_custom_theme(src)
        assert src == {"accent": "#ff00aa"}

    def test_each_theme_has_stylesheet(self):
        """Every theme should have a non-empty stylesheet string."""
        for name, theme in THEMES.items():
            assert "stylesheet" in theme, f"Theme '{name}' missing stylesheet"
            assert len(theme["stylesheet"]) > 100, f"Theme '{name}' stylesheet too short"

    def test_each_theme_has_notification_tokens(self):
        """Every theme must carry the six notif_* tokens for the toast."""
        notif_keys = {
            "notif_bg", "notif_header", "notif_title", "notif_text",
            "notif_accent", "notif_border",
        }
        for name, theme in THEMES.items():
            raw = theme.get("raw_colors", {})
            missing = notif_keys - set(raw.keys())
            assert not missing, f"Theme '{name}' missing notification tokens: {missing}"

    def test_each_theme_has_preset_colors(self):
        """Every theme should have preset_colors list."""
        for name, theme in THEMES.items():
            assert "preset_colors" in theme, f"Theme '{name}' missing preset_colors"
            assert isinstance(theme["preset_colors"], list)
            assert len(theme["preset_colors"]) > 0

    def test_each_theme_has_active_temp_color(self):
        """Every theme should have active_temp_color."""
        for name, theme in THEMES.items():
            assert "active_temp_color" in theme
            assert theme["active_temp_color"].startswith("#")

    def test_each_theme_has_tray_color(self):
        """Every theme should have a tray_color."""
        for name, theme in THEMES.items():
            assert "tray_color" in theme
            assert theme["tray_color"].startswith("#")

    def test_each_theme_has_raw_colors(self):
        """Every theme should have raw_colors dict."""
        for name, theme in THEMES.items():
            assert "raw_colors" in theme
            assert "bg_main" in theme["raw_colors"]

    def test_default_theme_accent(self):
        """The Default theme should have the expected accent color."""
        assert THEMES["Default"]["raw_colors"]["accent"] == "#5a7a96"

    def test_vintage_dark_uses_beveled_borders(self):
        """Vintage Dark stylesheet should contain border-top-color patterns."""
        ss = THEMES["Vintage Dark"]["stylesheet"]
        assert "border-top-color" in ss

    def test_vintage_classic_is_light(self):
        """Vintage Classic should have a light background (Windows 95 style)."""
        assert THEMES["Vintage Classic"]["raw_colors"]["bg_main"] == "#c0c0c0"


class TestFontSizePersistence:
    def test_apply_theme_enforces_square_checkbox_indicators(self, qapp, monkeypatch):
        window = ThemeMixin()
        window.data = {"theme": "Golden Default", "thin_scrollbars": "False"}
        window._refresh_theme_cache = lambda: setattr(
            window, "_theme_cache", THEMES["Golden Default"])
        window.apply_font = MagicMock()
        window.scale_button_qss = lambda qss: qss
        window.btn_new = MagicMock()
        window.btn_save = MagicMock()
        window.btn_help = MagicMock()
        window.mini_settings_frame = MagicMock()
        window.repolish_icon_buttons = MagicMock()
        window._begin_batch_update = MagicMock()
        window.refresh_snippets_panel = MagicMock()
        window.refresh_temp_presets = MagicMock()
        window._end_batch_update = MagicMock()
        window.enforce_button_fit = MagicMock()
        window._apply_kanban_theme = MagicMock()
        window._apply_table_theme = MagicMock()
        monkeypatch.setattr(QApplication.instance(), "setStyleSheet", MagicMock())
        monkeypatch.setattr(QApplication.instance(), "styleSheet", lambda: "")

        ThemeMixin.apply_theme(window)

        qss = QApplication.instance().setStyleSheet.call_args.args[0]
        assert "QCheckBox::indicator { border-radius: 0px; }" in qss

    def test_change_font_size_marks_settings_only(self):
        from unittest.mock import MagicMock

        window = ThemeMixin()
        window.data = {}
        window.apply_font = MagicMock()
        window.mark_dirty = MagicMock()
        ThemeMixin.change_font_size(window, 17)
        assert window.data["font_size"] == 17
        window.mark_dirty.assert_called_once_with("settings")

    def test_programmatic_change_syncs_the_global_control(self, monkeypatch):
        from unittest.mock import MagicMock

        import fastprompter.ui.theme_mixin as theme_mixin

        window = ThemeMixin()
        window.data = {}
        window.apply_font = MagicMock()
        window.mark_dirty = MagicMock()
        window.font_spin = MagicMock()
        window.font_spin.minimum.return_value = 6
        window.font_spin.maximum.return_value = 48
        window.font_spin.value.return_value = 11
        monkeypatch.setattr(theme_mixin, "_is_deleted", lambda _widget: False)

        ThemeMixin.change_font_size(window, 17)

        assert window.data["font_size"] == 17
        window.font_spin.setValue.assert_called_once_with(17)
        assert window.font_spin.blockSignals.call_args_list[0].args == (True,)
        assert window.font_spin.blockSignals.call_args_list[-1].args == (False,)

    def test_rendered_floor_and_control_can_never_disagree(self, monkeypatch):
        from unittest.mock import MagicMock

        import fastprompter.ui.theme_mixin as theme_mixin

        window = ThemeMixin()
        window.data = {}
        window.apply_font = MagicMock()
        window.mark_dirty = MagicMock()
        window.font_spin = MagicMock()
        window.font_spin.minimum.return_value = 6
        window.font_spin.maximum.return_value = 48
        window.font_spin.value.return_value = 11
        monkeypatch.setattr(theme_mixin, "_is_deleted", lambda _widget: False)

        ThemeMixin.change_font_size(window, 6)

        assert window.data["font_size"] == 8
        window.font_spin.setValue.assert_called_once_with(8)


class TestInvalidColourTypesUseTheDocumentedFallback:
    """T-1575: a corrupt custom_colors value must not stop theme generation."""

    def test_non_string_input_is_mid_grey(self):
        from fastprompter.theme.themes import hex_to_rgb

        for bad in (5, ["#fff"], {"a": 1}, 3.5, b"#fff"):
            assert hex_to_rgb(bad) == (128, 128, 128), repr(bad)

    def test_blend_hex_survives_a_non_string_palette_value(self):
        from fastprompter.theme.themes import blend_hex

        for bad in (5, ["#fff"], {"a": 1}):
            colour = blend_hex(bad, "#000000", 0.5)
            assert colour.startswith("#") and len(colour) == 7, repr(bad)

    def test_generate_custom_theme_survives_a_corrupt_nested_value(self):
        theme = generate_custom_theme({
            "bg_main": "#101010", "text_main": 5,
            "border_light": "#333333", "border_dark": "#000000",
        })
        assert "stylesheet" in theme and "QWidget" in theme["stylesheet"]

    def test_valid_hex_parsing_is_unchanged(self):
        from fastprompter.theme.themes import hex_to_rgb

        assert hex_to_rgb("#fff") == (255, 255, 255)
        assert hex_to_rgb("#102030") == (16, 32, 48)
        assert hex_to_rgb("") == (128, 128, 128)
        assert hex_to_rgb(None) == (128, 128, 128)


class TestRawColoursNeverCarryANonString:
    """T-1576: paint consumers call QColor(raw_value); a non-str raises
    TypeError inside a paintEvent slot. The generation boundary sanitizes."""

    def test_present_invalid_values_become_their_defaults(self):
        theme = generate_custom_theme({
            "accent": None, "bg_main": ["#101010"], "text_main": 5,
            "extra_key": {"a": 1},
        })
        raw = theme["raw_colors"]
        assert all(isinstance(v, str) for v in raw.values()), raw
        assert raw["accent"] == "#bfa65e"
        assert raw["bg_main"] == "#1a1a1a"
        assert raw["text_main"] == "#c0c0c0"
        assert raw["extra_key"] == "#808080"

    def test_every_raw_value_is_accepted_by_QColor(self):
        from PyQt6.QtGui import QColor

        theme = generate_custom_theme({"accent": None, "bg_main": ["x"]})
        for value in theme["raw_colors"].values():
            QColor(value)  # must not raise

    def test_valid_string_values_are_unchanged(self):
        theme = generate_custom_theme({"accent": "#ff00aa", "bg_main": "#000"})
        assert theme["raw_colors"]["accent"] == "#ff00aa"
        assert theme["raw_colors"]["bg_main"] == "#000"
