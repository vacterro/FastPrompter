"""T-1543 Wave G -- one canonical text_file_paste_style resolution.

V10 requires a malformed or unsupported persisted value to mean the same
thing in the editor, the settings combo, the settings loader/migration and the
default-baking tool. The unsupported value resolves to ``path`` everywhere;
the stored row is repaired so the choice survives a restart.
"""

from __future__ import annotations

import copy
import os
import sqlite3

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication, QComboBox

import fastprompter.core.state as state_mod
from fastprompter.core.default_profile import DEFAULT_PROFILE
from fastprompter.core.state import (
    TEXT_FILE_PASTE_DEFAULT,
    FastPrompterState,
    normalize_text_file_paste_style,
)
from fastprompter.ui import settings_builder
from fastprompter.ui.editor import text_file_paste_style

_APP = QApplication.instance() or QApplication([])

VALID = ("content", "path")
UNSUPPORTED = (None, "", "bogus", "CONTENT", "Path", "content ", 0, 1, [], {},
               True)


@pytest.mark.parametrize("value", VALID)
def test_valid_values_round_trip(value):
    assert normalize_text_file_paste_style(value) == value


@pytest.mark.parametrize("value", UNSUPPORTED)
def test_missing_malformed_and_unsupported_values_resolve_to_path(value):
    assert normalize_text_file_paste_style(value) == TEXT_FILE_PASTE_DEFAULT \
        == "path"


class _Win:
    def __init__(self, data):
        self.data = data


@pytest.mark.parametrize("value", VALID + UNSUPPORTED)
def test_editor_resolver_agrees_with_the_canonical_resolver(value):
    assert text_file_paste_style(_Win({"text_file_paste_style": value})) == \
        normalize_text_file_paste_style(value)


def test_editor_resolver_survives_a_broken_settings_mapping():
    class Broken:
        @property
        def data(self):
            raise RuntimeError("settings not loaded")

    assert text_file_paste_style(Broken()) == "path"


@pytest.mark.parametrize("value", ["bogus", None, 7])
def test_settings_combo_shows_path_and_repairs_malformed_data(value):
    combo = QComboBox()
    combo.addItem("Insert Text", "content")
    combo.addItem("Plain path", "path")
    data = {"text_file_paste_style": value}
    settings_builder.select_text_file_paste_style(combo, data)
    assert combo.currentData() == "path"
    assert data["text_file_paste_style"] == "path"


def test_settings_combo_keeps_content_and_unrelated_keys():
    combo = QComboBox()
    combo.addItem("Insert Text", "content")
    combo.addItem("Plain path", "path")
    data = {"text_file_paste_style": "content", "font_size": 11}
    settings_builder.select_text_file_paste_style(combo, data)
    assert combo.currentData() == "content"
    assert data == {"text_file_paste_style": "content", "font_size": 11}


@pytest.fixture()
def state_db(tmp_path, monkeypatch):
    db = str(tmp_path / "wave_g.db")
    monkeypatch.setattr(state_mod, "get_db_path",
                        lambda profile_id=1, _db=db: _db)
    monkeypatch.setattr(
        "fastprompter.utils.portable_backup.run_portable_backup",
        lambda data, profile_id=1, **_kw: None)
    return db


def _seed_settings_row(db, value):
    conn = sqlite3.connect(db)
    try:
        conn.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        conn.execute("INSERT INTO settings VALUES (?, ?)",
                     ("text_file_paste_style", value))
        conn.commit()
    finally:
        conn.close()


def _stored_value(db):
    conn = sqlite3.connect(db)
    try:
        row = conn.execute(
            "SELECT value FROM settings WHERE key='text_file_paste_style'"
        ).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


@pytest.mark.parametrize("stored", ["bogus", "", "CONTENT", "content "])
def test_loader_repairs_malformed_rows_and_a_restart_stays_path(
        state_db, stored):
    _seed_settings_row(state_db, stored)
    first = FastPrompterState(profile_id=1)
    try:
        assert first.data["text_file_paste_style"] == "path"
    finally:
        first.conn.close()
    assert _stored_value(state_db) == "path"

    second = FastPrompterState(profile_id=1)
    try:
        assert second.data["text_file_paste_style"] == "path"
    finally:
        second.conn.close()


def test_loader_keeps_a_valid_content_choice_across_restart(state_db):
    _seed_settings_row(state_db, "content")
    first = FastPrompterState(profile_id=1)
    try:
        assert first.data["text_file_paste_style"] == "content"
    finally:
        first.conn.close()
    assert _stored_value(state_db) == "content"
    second = FastPrompterState(profile_id=1)
    try:
        assert second.data["text_file_paste_style"] == "content"
    finally:
        second.conn.close()


@pytest.mark.parametrize("live", ["bogus", "", None, 3])
def test_default_baking_ships_path_for_a_malformed_live_value(live):
    from tools import set_default_from_current as bake

    source = copy.deepcopy(DEFAULT_PROFILE)
    source["text_file_paste_style"] = live
    plan = bake.build_bake_plan(source, check_assets=False)
    assert plan.profile["text_file_paste_style"] == "path"


def test_default_baking_keeps_a_valid_content_choice():
    from tools import set_default_from_current as bake

    source = copy.deepcopy(DEFAULT_PROFILE)
    source["text_file_paste_style"] = "content"
    plan = bake.build_bake_plan(source, check_assets=False)
    assert plan.profile["text_file_paste_style"] == "content"
