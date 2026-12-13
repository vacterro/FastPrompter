"""Tests for fastprompter.core.hotkeys — parse_hotkey, _resolve_vk."""

import ctypes
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from fastprompter.core.hotkeys import (
    MOD_ALT,
    MOD_CONTROL,
    MOD_SHIFT,
    MOD_WIN,
    _resolve_vk,
    parse_hotkey,
)

# ---------------------------------------------------------------------------
# _resolve_vk
# ---------------------------------------------------------------------------


class TestResolveVk:
    def test_letters(self):
        """Letter keys A-Z should resolve to 0x41-0x5A."""
        assert _resolve_vk("A") == 0x41
        assert _resolve_vk("Z") == 0x5A
        assert _resolve_vk("M") == 0x4D

    def test_digits(self):
        """Digit keys 0-9 should resolve to 0x30-0x39."""
        assert _resolve_vk("0") == 0x30
        assert _resolve_vk("9") == 0x39

    def test_function_keys(self):
        """F1-F12 should resolve to 0x70-0x7B, F24 to 0x87."""
        assert _resolve_vk("F1") == 0x70
        assert _resolve_vk("F12") == 0x7B
        assert _resolve_vk("F13") == 0x7C
        assert _resolve_vk("F20") == 0x83
        assert _resolve_vk("F24") == 0x87

    def test_named_keys(self):
        """Named keys should have correct VK codes."""
        assert _resolve_vk("SPACE") == 0x20
        assert _resolve_vk("ENTER") == 0x0D
        assert _resolve_vk("ESC") == 0x1B
        assert _resolve_vk("TAB") == 0x09
        assert _resolve_vk("BACKSPACE") == 0x08
        assert _resolve_vk("INSERT") == 0x2D
        assert _resolve_vk("DELETE") == 0x2E
        assert _resolve_vk("HOME") == 0x24
        assert _resolve_vk("END") == 0x23
        assert _resolve_vk("PAGEUP") == 0x21
        assert _resolve_vk("PAGEDOWN") == 0x22

    def test_arrow_keys(self):
        """Arrow keys should have correct VK codes."""
        assert _resolve_vk("UP") == 0x26
        assert _resolve_vk("DOWN") == 0x28
        assert _resolve_vk("LEFT") == 0x25
        assert _resolve_vk("RIGHT") == 0x27

    def test_oem_fallback(self):
        """OEM keys that fail VkKeyScanW should fall back to static mapping.
        Note: VkKeyScanW resolves characters based on the current keyboard layout,
        so the fallback is only tested for keys known to fail VkKeyScanW.
        """
        # These keys use the layout-dependent VkKeyScanW path.
        # On the current keyboard layout, the result may differ from the
        # static US mapping — that's correct behavior (layout awareness).
        # Just verify the function returns something non-zero.
        vk = _resolve_vk(";")
        assert vk > 0, "Semicolon should resolve to a valid VK code"
        vk = _resolve_vk("-")
        assert vk > 0, "Hyphen should resolve to a valid VK code"

    def test_unknown_key_returns_zero(self):
        """Unknown key names should return 0."""
        assert _resolve_vk("NONEXISTENT") == 0
        assert _resolve_vk("") == 0
        assert _resolve_vk("\x00") == 0  # null char, VkKeyScanW will fail


# ---------------------------------------------------------------------------
# parse_hotkey
# ---------------------------------------------------------------------------


class TestParseHotkey:
    def test_empty_string(self):
        """Empty hotkey string should return (0, 0)."""
        assert parse_hotkey("") == (0, 0)

    def test_single_key(self):
        """A single key without modifiers should parse correctly."""
        mod, vk = parse_hotkey("A")
        assert mod == 0
        assert vk == 0x41

    def test_ctrl_alt_shift(self):
        """CTRL+ALT+SHIFT combination should set all three modifier flags."""
        mod, vk = parse_hotkey("Ctrl+Alt+Shift+X")
        assert mod & MOD_CONTROL
        assert mod & MOD_ALT
        assert mod & MOD_SHIFT
        assert vk == 0x58  # X

    def test_ctrl_key(self):
        """Ctrl+X should have MOD_CONTROL and VK for X."""
        mod, vk = parse_hotkey("Ctrl+X")
        assert mod == MOD_CONTROL
        assert vk == 0x58

    def test_alt_key(self):
        """Alt+Z should have MOD_ALT and VK for Z."""
        mod, vk = parse_hotkey("Alt+Z")
        assert mod == MOD_ALT
        assert vk == 0x5A

    def test_shift_key(self):
        """Shift+F1 should have MOD_SHIFT and VK for F1."""
        mod, vk = parse_hotkey("Shift+F1")
        assert mod == MOD_SHIFT
        assert vk == 0x70

    def test_win_key(self):
        """Win+X should have MOD_WIN."""
        mod, vk = parse_hotkey("Win+X")
        assert mod == MOD_WIN
        assert vk == 0x58

    def test_all_modifiers(self):
        """Ctrl+Alt+Shift+Win+A should set all four modifier flags."""
        mod, vk = parse_hotkey("Ctrl+Alt+Shift+Win+A")
        expected = MOD_CONTROL | MOD_ALT | MOD_SHIFT | MOD_WIN
        assert mod == expected
        assert vk == 0x41

    def test_numpad_keys(self):
        """NUMPAD0-NUMPAD9 should resolve to 0x60-0x69."""
        for i in range(10):
            mod, vk = parse_hotkey(f"Ctrl+Shift+Numpad{i}")
            assert vk == 0x60 + i
        mod, vk = parse_hotkey("Numpad5")
        assert mod == 0
        assert vk == 0x65

    def test_function_keys(self):
        """F1-F24 should resolve correctly."""
        for i in range(1, 25):
            mod, vk = parse_hotkey(f"Alt+F{i}")
            assert vk == 0x6F + i, f"F{i} should be {hex(0x6F + i)}"
        # F25+ should be 0
        mod, vk = parse_hotkey("F25")
        assert vk == 0

    def test_case_insensitive(self):
        """Hotkey parsing should be case-insensitive."""
        mod1, vk1 = parse_hotkey("CTRL+X")
        mod2, vk2 = parse_hotkey("ctrl+x")
        mod3, vk3 = parse_hotkey("Ctrl+X")
        assert (mod1, vk1) == (mod2, vk2) == (mod3, vk3)

    def test_whitespace_tolerance(self):
        """Hotkey strings with extra whitespace should parse correctly."""
        mod, vk = parse_hotkey(" Ctrl + Shift + A ")
        assert mod == (MOD_CONTROL | MOD_SHIFT)
        assert vk == 0x41

    def test_default_hotkeys(self):
        """Common default hotkeys should work."""
        # Alt+X (default toggle)
        mod, vk = parse_hotkey("Alt+X")
        assert mod == MOD_ALT
        assert vk == 0x58

        # Shift+Alt+X (default pie menu)
        mod, vk = parse_hotkey("Shift+Alt+X")
        assert mod == (MOD_SHIFT | MOD_ALT)
        assert vk == 0x58

        # Ctrl+Shift+L (default lock)
        mod, vk = parse_hotkey("Ctrl+Shift+L")
        assert mod == (MOD_CONTROL | MOD_SHIFT)
        assert vk == 0x4C

        # Ctrl+Shift+E (default AOT)
        mod, vk = parse_hotkey("Ctrl+Shift+E")
        assert mod == (MOD_CONTROL | MOD_SHIFT)
        assert vk == 0x45

    def test_special_character_handling(self):
        """Symbol characters should resolve (may be layout-dependent)."""
        # '-' is in _LAYOUT_DEPENDENT, so it resolves via VkKeyScanW against
        # the CURRENT keyboard layout (module docstring: hotkeys work on any
        # layout). On the US layout the hyphen is VK 0xBD; on others (e.g.
        # Estonian 0x425) the character lives on a different physical key, so
        # the exact VK is only asserted under US — elsewhere just assert a
        # valid VK, mirroring test_oem_fallback.
        mod, vk = parse_hotkey("Ctrl+Shift+-")
        assert mod == (MOD_CONTROL | MOD_SHIFT)
        if ctypes.windll.user32.GetKeyboardLayout(0) & 0xFFFF == 0x0409:
            assert vk == 0xBD  # US layout hyphen
        else:
            assert vk > 0  # valid, layout-dependent VK


class TestShiftedSymbolsResolveToTheirPhysicalKey:
    """T-723: `~ ! @ # $ % ^ & * ( ) _ + { } | : " < > ?` were all in
    `_LAYOUT_DEPENDENT` and in no fallback map, so on any layout where
    VkKeyScanW cannot produce the character — the Estonian layout cannot
    produce `~`, it is a dead key there — `_resolve_vk` returned VK 0 and the
    hotkey was registered on a key that does not exist. Reported as "Alt+~
    does nothing on Estonian"; it was the whole shifted row.
    """

    SHIFTED = "~!@#$%^&*()_+{}|:\"<>?"

    def test_no_shifted_symbol_resolves_to_zero(self):
        from fastprompter.core.hotkeys import _resolve_vk
        dead = [c for c in self.SHIFTED if _resolve_vk(c) == 0]
        assert dead == [], f"these resolve to VK 0, i.e. an unregistrable hotkey: {dead}"

    def test_shifted_and_unshifted_are_the_same_physical_key(self):
        from fastprompter.core.hotkeys import _SHIFTED_TO_BASE, _resolve_vk
        for shifted, base in _SHIFTED_TO_BASE.items():
            assert _resolve_vk(shifted) == _resolve_vk(base), (
                f"{shifted!r} and {base!r} are one key and must resolve alike")

    def test_alt_tilde_parses_to_a_real_key(self):
        from fastprompter.core.hotkeys import MOD_ALT, parse_hotkey
        mods, vk = parse_hotkey("Alt+~")
        assert mods == MOD_ALT
        assert vk > 0, "Alt+~ resolved to VK 0 — the reported dead hotkey"
        assert parse_hotkey("Alt+~") == parse_hotkey("Alt+`")

    def test_every_default_hotkey_resolves(self):
        """Whatever the machine's active layout is."""
        from fastprompter.core.hotkeys import parse_hotkey
        defaults = ["Ctrl+Z", "Ctrl+E", "Ctrl+B", "Ctrl+W", "Alt+W", "Alt+`",
                    "Alt+~", "Alt+Z", "Ctrl+Shift+Z", "Ctrl+Shift+S",
                    "Ctrl+Q", "Ctrl+D", "Ctrl+F", "Alt+Shift+C", "F5"]
        dead = [h for h in defaults if parse_hotkey(h)[1] == 0]
        assert dead == [], f"unregistrable on this layout: {dead}"


class TestThePlusKeyRoundTripsThroughTheCaptureGrammar:
    """T-1571: the plus key is also the separator, and the Settings capture
    widget renders it as a trailing "++". Splitting on '+' alone left an empty
    key name, so the binding was saved and silently never registered."""

    def test_a_captured_plus_binding_parses_like_its_physical_key(self):
        for prefix in ("", "Ctrl+", "Alt+", "Ctrl+Shift+", "Win+Alt+"):
            captured = prefix + "+"
            # the widget joins modifiers with '+', so the captured string is
            # exactly "Ctrl++", "Ctrl+Shift++", ... and a bare "+".
            assert parse_hotkey(captured) == parse_hotkey(prefix + "="), captured
        mods, vk = parse_hotkey("Ctrl++")
        assert mods == MOD_CONTROL
        assert vk > 0, "the captured plus binding must resolve to a real key"

    def test_a_bare_plus_is_the_plus_key(self):
        assert parse_hotkey("+") == parse_hotkey("=")
        assert parse_hotkey("+")[1] > 0

    def test_shift_and_plus_keep_both_modifiers(self):
        mods, vk = parse_hotkey("Ctrl+Shift++")
        assert mods == (MOD_CONTROL | MOD_SHIFT)
        assert vk == parse_hotkey("Ctrl+Shift+=")[1]

    def test_the_rest_of_the_shifted_row_still_parses(self):
        for ch in "~!@#$%^&*()_{}|:\"<>?":
            assert parse_hotkey("Ctrl+" + ch)[1] > 0, ch


class TestAnUnregistrableSpecIsReported:
    def test_a_spec_resolving_to_vk_zero_is_logged_not_silent(self, caplog):
        """P1-8: a failed registration is REPORTED; F25 parses but has no VK."""
        from fastprompter.ui.hotkey_mixin import HotkeyMixin

        class _Host(HotkeyMixin):
            data = {}
            registered_hotkeys = []
            _current_lang = "EN"

        with caplog.at_level("ERROR"):
            ok = _Host()._register_single("F25", 1)
        assert ok is False
        assert "no virtual key" in caplog.text

    def test_an_os_refusal_names_the_win32_error(self, caplog, monkeypatch):
        """NIGHT HUNT 2/10: a refused RegisterHotKey must say WHY.

        The live road showed 'registration FAILED' with no cause while
        error 1409 (already registered) was retrievable. Without the
        code the user cannot tell a conflict from a bad binding.
        """
        import ctypes

        from fastprompter.ui import hotkey_mixin

        class _Host(hotkey_mixin.HotkeyMixin):
            def __init__(self):
                self.data = {}
                self.registered_hotkeys = []
                self._current_lang = "EN"

            def winId(self):
                return 12345

        calls = []

        class _RecordingUser32:
            def RegisterHotKey(self, hwnd, hk_id, modifiers, vk):
                calls.append((hk_id, modifiers, vk))
                return 0

        def fake_windll(name, **kwargs):
            assert kwargs.get("use_last_error") is True, kwargs
            return _RecordingUser32()

        monkeypatch.setattr(ctypes, "WinDLL", fake_windll)
        monkeypatch.setattr(ctypes, "get_last_error", lambda: 1409)
        host = _Host()
        with caplog.at_level("ERROR"):
            ok = host._register_single("Alt+X", 1)
        assert ok is False
        assert calls and calls[0][0] == 1
        assert "1409" in caplog.text
        assert "already registered" in caplog.text

    def test_an_unregister_refusal_names_the_win32_error(self, caplog, monkeypatch):
        """NIGHT HUNT 10/10: unregister must name its error too — same
        last-error blindness the register fix closed in 2/10 lived on
        in the unregister path (prosecution found it)."""
        import ctypes

        from fastprompter.ui import hotkey_mixin

        class _Host(hotkey_mixin.HotkeyMixin):
            def __init__(self):
                self.data = {}
                self.registered_hotkeys = [1, 101]
                self._current_lang = "EN"

            def winId(self):
                return 12345

        calls = []

        class _RecordingUser32:
            def UnregisterHotKey(self, hwnd, hk_id):
                calls.append(hk_id)
                return 0

        def fake_windll(name, **kwargs):
            assert kwargs.get("use_last_error") is True, kwargs
            return _RecordingUser32()

        monkeypatch.setattr(ctypes, "WinDLL", fake_windll)
        monkeypatch.setattr(ctypes, "get_last_error", lambda: 1409)
        host = _Host()
        with caplog.at_level("ERROR"):
            ok = host.unregister_all_hotkeys()
        assert ok is False
        assert calls == [1, 101]
        assert host.registered_hotkeys == [1, 101]  # retained for retry
        assert "1409" in caplog.text


class TestTheCaptureVocabularyRoundTrips:
    """T-1573: the Settings widget stores Qt's spellings of six keys; the
    parser knew only the canonical names, so the saved binding was VK 0."""

    QT_ALIASES = {
        "Return": "Enter",
        "Ins": "Insert",
        "Del": "Delete",
        "PgUp": "PageUp",
        "PgDown": "PageDown",
        "Print": "PrintScreen",
    }

    def test_every_qt_spelling_matches_its_canonical_vk(self):
        for qt_name, canonical in self.QT_ALIASES.items():
            captured = parse_hotkey("Ctrl+" + qt_name)
            assert captured == parse_hotkey("Ctrl+" + canonical), qt_name
            assert captured[1] > 0, f"{qt_name} still resolves to an unregistrable VK"

    def test_case_does_not_matter_for_the_aliases(self):
        for qt_name in self.QT_ALIASES:
            assert parse_hotkey(qt_name.lower()) == parse_hotkey(qt_name)


class TestANationalLetterGoesThroughTheLayoutScanner:
    """T-1572: the capture widget emits 'Alt+Ö' on a non-US layout, but
    _resolve_vk only consulted VkKeyScanW for the ASCII symbol set, so every
    national letter resolved to VK 0 and the binding never registered."""

    def test_a_non_ascii_letter_consults_the_scanner(self, monkeypatch):
        from fastprompter.core import hotkeys

        calls = []

        def scanner(ch):
            calls.append(ch)
            return 0x00BA

        monkeypatch.setattr(hotkeys, "_VkKeyScanW", scanner)
        assert hotkeys._resolve_vk("Ö") == 0xBA
        assert calls == ["Ö"]
        assert hotkeys.parse_hotkey("Alt+Ö") == (MOD_ALT, 0xBA)

    def test_a_statically_known_key_keeps_the_fast_path(self, monkeypatch):
        from fastprompter.core import hotkeys

        def forbidden(_ch):
            raise AssertionError("the scanner must not be consulted for A/F5")

        monkeypatch.setattr(hotkeys, "_VkKeyScanW", forbidden)
        assert hotkeys._resolve_vk("A") == 0x41
        assert hotkeys._resolve_vk("F5") == 0x74
        assert hotkeys._resolve_vk("SPACE") == 0x20

    def test_a_scanner_failure_falls_back_to_zero(self, monkeypatch):
        from fastprompter.core import hotkeys

        monkeypatch.setattr(hotkeys, "_VkKeyScanW", lambda _ch: -1)
        assert hotkeys._resolve_vk("Ö") == 0
        assert hotkeys._resolve_vk("NO_SUCH_KEY") == 0
