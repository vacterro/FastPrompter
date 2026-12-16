"""T-1639 regression controls for the UI latency recovery.

Pins the two caching mechanisms introduced to remove the 7-second open
cost, so a future change cannot turn them into stale-forever caches:

* the identity-stamped sound catalog snapshot must invalidate when an addon
  file appears or disappears;
* the data-directory memo must re-resolve when the exe dir (context root)
  changes, and must not leak between sandboxes.
"""

from __future__ import annotations

import os
import sys
import wave

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from fastprompter.core import sound_library
from fastprompter.utils import paths


def _wav(path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with wave.open(path, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\x00\x00" * 8)


def test_sound_catalog_snapshot_sees_new_and_removed_addon_files(tmp_path, monkeypatch):
    monkeypatch.setattr(sound_library, "get_data_dir", lambda: str(tmp_path))
    addon = tmp_path / "addon" / "sounds"
    first = addon / "one.wav"
    _wav(str(first))

    names = sound_library.list_selectable_sounds([])
    assert "addon:one.wav" in names

    # Warm snapshot is reused on an unchanged tree.
    assert sound_library.list_selectable_sounds([]) == names

    # A new file in the tree must invalidate the listing + selectable snapshot.
    second = addon / "two.wav"
    _wav(str(second))
    names2 = sound_library.list_selectable_sounds([])
    assert "addon:one.wav" in names2
    assert "addon:two.wav" in names2

    # And a removal must be seen too.
    second.unlink()
    names3 = sound_library.list_selectable_sounds([])
    assert "addon:two.wav" not in names3
    assert "addon:one.wav" in names3


def test_data_dir_memo_re_resolves_for_a_new_exe_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "_DATA_DIR_MEMO", {})
    exe_a = tmp_path / "a"
    exe_b = tmp_path / "b"
    exe_a.mkdir()
    exe_b.mkdir()
    # The test session's storage sandbox wins over production resolution
    # inside get_data_dir; bypass it to exercise the production memo path.
    monkeypatch.setattr(
        "fastprompter.utils.storage_context.current_context",
        lambda: type("Ctx", (), {"sandboxed": False})(),
    )
    monkeypatch.setattr(paths, "get_exe_dir", lambda: str(exe_a))
    first = paths.get_data_dir()
    assert os.path.normcase(first) == os.path.normcase(str(exe_a / "data"))
    assert os.path.isdir(exe_a / "data")

    monkeypatch.setattr(paths, "get_exe_dir", lambda: str(exe_b))
    second = paths.get_data_dir()
    assert os.path.normcase(second) == os.path.normcase(str(exe_b / "data"))
    assert os.path.isdir(exe_b / "data")
    assert first != second

def test_theme_palette_prevents_white_prepaint():
    """T-1639: native windows pre-paint with the app palette; it must carry
    the active theme's window colour, never the default white."""
    from PyQt6.QtGui import QPalette
    from PyQt6.QtWidgets import QApplication

    from fastprompter.theme.themes import THEMES
    from fastprompter.ui.theme_mixin import _apply_theme_palette

    app = QApplication.instance() or QApplication([])
    original = app.palette()
    raw = THEMES["Golden Default"]["raw_colors"]
    try:
        _apply_theme_palette(app, raw)
        assert app.palette().color(QPalette.ColorRole.Window).name().lower() ==         raw["bg_main"].lower()
        assert app.palette().color(QPalette.ColorRole.Base).name().lower() ==         raw["bg_text"].lower()
    finally:
        app.setPalette(original)
