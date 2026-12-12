"""T-1466 — Duo/Quadro workspace layout model contracts (pure, Qt-free).

Pins the ui/silo_workspace.py layout model:
- migration: a profile without workspace state lands on Single mode;
- the hotkey cycle order Single -> Duo H -> Duo V -> Quadro -> Single;
- normalize_layout fail-safe behavior on malformed/stale data;
- ratio normalization: pixel-free clamped proportions, no zero-width pane;
- persistence round-trip via layout_to_jsonable / normalize_layout.
"""

import importlib

from fastprompter.core.default_profile import DEFAULT_PROFILE
from fastprompter.core.state import _JSON_SETTINGS, _STRUCTURED_CODECS
from fastprompter.ui import silo_workspace as sw


def test_settings_contract_covers_workspace_layout():
    # T-1409-class loss: a structured setting registered in one contract
    # but not the other silently reverts on reload.
    assert "workspace_layout_v1" in _JSON_SETTINGS
    assert "workspace_layout_v1" in _STRUCTURED_CODECS
    assert "workspace_layout_v1" in DEFAULT_PROFILE
    assert set(_JSON_SETTINGS) == set(_STRUCTURED_CODECS) or all(
        key in _STRUCTURED_CODECS for key in _JSON_SETTINGS)


def test_migration_defaults_to_single():
    layout = sw.normalize_layout(None)
    assert layout["mode"] == "single"
    assert layout["active_pane"] == 1
    assert layout["assignments"] == {}
    # The shipped default must be a recognized JSON document for the codec.
    import json
    parsed = json.loads(DEFAULT_PROFILE["workspace_layout_v1"])
    assert sw.normalize_layout(parsed)["mode"] == "single"


def test_cycle_mode_order():
    assert sw.cycle_mode("single") == "duo_h"
    assert sw.cycle_mode("duo_h") == "duo_v"
    assert sw.cycle_mode("duo_v") == "quadro"
    assert sw.cycle_mode("quadro") == "single"
    assert sw.cycle_mode("bogus") == "duo_h"


def test_pane_capacity():
    assert sw.pane_capacity("single") == 1
    assert sw.pane_capacity("duo_h") == 2
    assert sw.pane_capacity("duo_v") == 2
    assert sw.pane_capacity("quadro") == 4


def test_normalize_layout_never_raises_on_garbage():
    for garbage in (
        [],
        "single",
        5,
        {"mode": "tiny_disk_theatre", "active_pane": 99},
        {"mode": "duo_h", "assignments": "nope"},
        {"mode": "quadro", "assignments": {2: "text"}},
        {"mode": "quadro", "assignments": {2: {"category": "", "slot": 0}}},
        {"mode": "quadro", "assignments": {
            2: {"category": "A", "slot": -1, "silo_id": "x"}}},
        {"mode": "quadro", "assignments": {
            2: {"category": "A", "slot": 0, "silo_id": "pending::A:0:0"}}},
        {"mode": "quadro", "active_pane": "two"},
    ):
        layout = sw.normalize_layout(garbage)
        assert layout["mode"] in sw.WORKSPACE_MODES
        assert layout["active_pane"] in (1, 2, 3, 4)
        assert isinstance(layout["assignments"], dict)
        for entry in layout["assignments"].values():
            assert entry["category"]
            assert entry["silo_id"] and not entry["silo_id"].startswith("pending::")
            assert 0 <= entry["slot"]


def test_valid_assignment_survives_roundtrip():
    raw = {
        "mode": "quadro",
        "active_pane": 3,
        "assignments": {
            "2": {"category": "SAIPEN", "slot": 12, "is_archive": False,
                  "silo_id": "abc123"},
            "3": {"category": "ZAICODE", "slot": 5, "is_archive": True,
                  "silo_id": "def456"},
            "4": {"category": "BZ_MAP_MAG", "slot": 8, "silo_id": "789aaa"},
            # pane 1 is the legacy editor and is never persisted
            "1": {"category": "X", "slot": 0, "silo_id": "nope"},
        },
        "ratios": {"duo_h": {"root": [0.62, 0.38]}},
    }
    layout = sw.normalize_layout(raw)
    assert layout["mode"] == "quadro"
    assert layout["active_pane"] == 3
    assert set(layout["assignments"]) == {2, 3, 4}
    assert layout["assignments"][3]["silo_id"] == "def456"
    assert layout["assignments"][3]["is_archive"] is True
    assert layout["assignments"][2]["slot"] == 12
    assert layout["ratios"]["duo_h"]["root"] == [0.62, 0.38]

    again = sw.normalize_layout(sw.layout_to_jsonable(layout))
    assert again["mode"] == layout["mode"]
    assert again["active_pane"] == layout["active_pane"]
    assert again["assignments"] == layout["assignments"]
    assert again["ratios"] == layout["ratios"]


def test_ratios_clamped_never_zero():
    layout = sw.normalize_layout({
        "mode": "duo_h",
        "ratios": {"duo_h": {"root": [0.0, 1.0]}}})
    root = layout["ratios"]["duo_h"]["root"]
    assert all(r >= sw._RATIO_MIN for r in root)
    assert all(r <= sw._RATIO_MAX for r in root)


def test_ratio_size_roundtrip():
    ratios = sw.ratios_from_sizes([300, 300])
    assert ratios == [0.5, 0.5]
    ratios = sw.ratios_from_sizes([120, 280])
    sizes = sw.absolute_sizes_from_ratios(ratios, 400)
    assert sizes == [120, 280]
    # pathological: all-zero sizes and empty input never divide by zero
    assert sw.ratios_from_sizes([]) == [1.0]
    assert sw.ratios_from_sizes([0, 0]) == [0.5, 0.5]
    assert sw.absolute_sizes_from_ratios(None, 400) == []
    # degenerate total: never crashes, yields a minimal distribution
    assert sw.absolute_sizes_from_ratios([0.3, 0.7], 0) == [0, 1]


def test_pane_assignment_key_shape():
    a = sw.PaneAssignment(pane=2, category="SAIPEN", slot=3,
                         is_archive=True, silo_id="sid")
    assert a.key() == ("SAIPEN", True, 3)


def test_import_side_effect_free_for_model():
    # The pure-model section must not grow Qt-object dependencies later:
    # normalize_layout runs on the settings load path, pre-QApplication.
    fresh = importlib.reload(sw)
    assert fresh.WORKSPACE_MODES == sw.WORKSPACE_MODES
    importlib.reload(sw)
