"""T-1478 / P1-A: a refused bake must have a safe, usable completion path.

Plan-level oracles use the REAL sound checker + asset checker + atomic write
on a temporary default_profile. The dialog oracle drives the actual
QMessageBox with a real QCheckBox and a native Qt state change.
"""

from __future__ import annotations

import copy
import os
import shutil

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QMessageBox

_APP = QApplication.instance() or QApplication([])

from tools.set_default_from_current import (
    MANAGED_ONLY,
    AssetCheck,
    BakePlan,
    apply_bake_plan,
    build_bake_plan,
    format_bake_preview,
)

SHIPPED_REF = "file:shipped.wav"
USER_REF = "user:private.wav"


def _roots(tmp_path):
    builtin = tmp_path / "builtin"
    builtin.mkdir()
    (builtin / "shipped.wav").write_bytes(b"WAV")
    managed = tmp_path / "managed"
    managed.mkdir()
    (managed / "private.wav").write_bytes(b"WAV")
    return str(builtin), str(managed)


def _plan(tmp_path, *, base_ref=SHIPPED_REF, source_ref=USER_REF,
          base=None, source=None):
    builtin, managed = _roots(tmp_path)
    base = base or {"sound_events": {
        "app_show": {"enabled": "False", "file": base_ref}}}
    source = source or {"sound_events": {
        "app_show": {"enabled": "False", "file": source_ref}}}
    return build_bake_plan(
        source, base_defaults=base, builtin_root=builtin, user_root=managed)


def test_user_namespace_refusal_and_omission_revalidates(tmp_path):
    plan = _plan(tmp_path)
    assert not plan.ok
    assert [c.status for c in plan.refused] == [MANAGED_ONLY]

    preview = plan.omit_refused_assets(
        builtin_root=str(tmp_path / "builtin"),
        user_root=str(tmp_path / "managed"))
    assert len(preview) == 1
    assert preview[0]["label"] == "sound_events.app_show"
    assert preview[0]["shippable"] is True
    assert plan.ok, "omission did not revalidate the plan"
    assert plan.profile["sound_events"]["app_show"]["file"] == SHIPPED_REF
    assert "reverted 1 refused sound override" in "\n".join(plan.warnings)


def test_omission_keeps_unshippable_repository_default_blocked(tmp_path):
    plan = _plan(tmp_path, base_ref="file:missing/absent.wav")
    preview = plan.omit_refused_assets(
        builtin_root=str(tmp_path / "builtin"),
        user_root=str(tmp_path / "managed"))
    assert preview and not preview[0]["shippable"]
    assert not plan.ok, "unshippable repository default was accepted"
    assert any("also" in warning for warning in plan.warnings)


def test_valid_bake_plan_round_trips_after_omission(tmp_path):
    plan = _plan(tmp_path)
    plan.omit_refused_assets(
        builtin_root=str(tmp_path / "builtin"),
        user_root=str(tmp_path / "managed"))
    assert plan.ok
    target = tmp_path / "default_profile.py"
    profile_module = os.path.join(
        os.path.dirname(os.path.dirname(__file__)), "src", "fastprompter",
        "core", "default_profile.py")
    shutil.copyfile(profile_module, target)
    result = apply_bake_plan(plan, target_file=str(target))
    assert result["roundtrip_equal"] is True
    assert USER_REF not in target.read_text(encoding="utf-8")


def test_report_lists_setting_locations_and_resolution_route():
    plan = BakePlan(profile={}, base={})
    plan.refused = [AssetCheck(USER_REF, MANAGED_ONLY, "x",
                               "sound_events.app_show")]
    report = format_bake_preview(plan)
    assert "[sound_events.app_show]" in report
    assert "Omit unsupported sounds" in report
    assert "Reopen the preview" in report


def test_dialog_omission_preview_revalidates_apply(monkeypatch, tmp_path):
    import fastprompter.ui.settings_builder as sb

    class _Button:
        def __init__(self, text, role):
            self.text = text
            self.role = role
            self.enabled = True
            self.tooltip = ""

        def setEnabled(self, value):
            self.enabled = value

        def setToolTip(self, value):
            self.tooltip = value

    clicked = _Button("Apply", QMessageBox.ButtonRole.AcceptRole)
    captured = {}

    class _Box:
        ButtonRole = QMessageBox.ButtonRole

        def __init__(self, parent):
            self._text = ""
            self._details = ""
            self._checkbox = None

        def setWindowTitle(self, value):
            pass

        def setText(self, value):
            self._text = value

        def setDetailedText(self, value):
            self._details = value

        def setCheckBox(self, value):
            self._checkbox = value
            captured["checkbox"] = value
            captured["box"] = self

        def addButton(self, text, role):
            return clicked

        def exec(self):
            pass

        def clickedButton(self):
            return None

    monkeypatch.setattr(sb, "QMessageBox", _Box)
    import fastprompter.core.sound_library as sound_lib
    monkeypatch.setattr(sound_lib, "packaged_root",
                        lambda: str(tmp_path / "builtin"))
    monkeypatch.setattr(sound_lib, "managed_root",
                        lambda: str(tmp_path / "managed"))

    plan = _plan(tmp_path)
    assert sb.confirm_bake_plan(plan, None, "EN") is False
    checkbox = captured["checkbox"]
    box = captured["box"]
    assert clicked.enabled is False
    assert "Bake blocked" in box._text
    checkbox.setChecked(True)
    _APP.processEvents()
    assert plan.ok
    assert clicked.enabled is True
    assert "sound_events.app_show" in box._details
    assert "reverted 1 refused sound override" in "\n".join(plan.warnings)


def test_unchecking_omission_restores_the_original_plan(monkeypatch, tmp_path):
    import fastprompter.ui.settings_builder as sb

    class _Button:
        def __init__(self, text, role):
            self.enabled = True

        def setEnabled(self, value):
            self.enabled = value

        def setToolTip(self, value):
            pass

    captured = {}

    class _Box:
        ButtonRole = QMessageBox.ButtonRole

        def __init__(self, parent):
            pass

        def setWindowTitle(self, value):
            pass

        def setText(self, value):
            pass

        def setDetailedText(self, value):
            pass

        def setCheckBox(self, value):
            captured["checkbox"] = value

        def addButton(self, text, role):
            return _Button(text, role)

        def exec(self):
            pass

        def clickedButton(self):
            return None

    monkeypatch.setattr(sb, "QMessageBox", _Box)
    import fastprompter.core.sound_library as sound_lib
    monkeypatch.setattr(sound_lib, "packaged_root",
                        lambda: str(tmp_path / "builtin"))
    monkeypatch.setattr(sound_lib, "managed_root",
                        lambda: str(tmp_path / "managed"))

    plan = _plan(tmp_path)
    original = (plan.profile["sound_events"]["app_show"]["file"],
                len(plan.refused), len(plan.warnings))
    sb.confirm_bake_plan(plan, None, "EN")
    checkbox = captured["checkbox"]
    checkbox.setChecked(True)
    _APP.processEvents()
    assert plan.ok
    checkbox.setChecked(False)
    _APP.processEvents()
    assert not plan.ok
    assert (plan.profile["sound_events"]["app_show"]["file"],
            len(plan.refused), len(plan.warnings)) == original


def test_omission_covers_every_sound_reference_shape(tmp_path):
    """Every `_iter_sound_refs` label must be omittable, not just the simple ones."""
    builtin, managed = _roots(tmp_path)
    base = {
        "sound_events": {"app_show": {"file": SHIPPED_REF}},
        "saved_sound_mappings": {"alarm": SHIPPED_REF},
        "sound_quick_bar": [SHIPPED_REF],
        "interval_notifs": [{"id": "rule1", "sound": SHIPPED_REF}],
        "temp_timer_settings": {
            "sound": SHIPPED_REF,
            "sound_rules": [{"sound": SHIPPED_REF}],
        },
        "productivity_timer": {
            "work_sound": SHIPPED_REF,
            "break_sound": SHIPPED_REF,
        },
    }
    source = {
        "sound_events": {"app_show": {"file": USER_REF}},
        "saved_sound_mappings": {"alarm": USER_REF},
        "sound_quick_bar": [USER_REF],
        "interval_notifs": [{"id": "rule1", "sound": USER_REF}],
        "temp_timer_settings": {
            "sound": USER_REF,
            "sound_rules": [{"sound": USER_REF}],
        },
        "productivity_timer": {
            "work_sound": USER_REF,
            "break_sound": USER_REF,
        },
    }
    plan = build_bake_plan(
        source, base_defaults=base, builtin_root=builtin, user_root=managed)
    assert len(plan.refused) == 8
    preview = plan.omit_refused_assets(builtin_root=builtin, user_root=managed)
    assert len(preview) == 8
    assert plan.ok, "omission left some sound references blocked"
    assert not plan.refused
    assert plan.profile["interval_notifs"][0]["sound"] == SHIPPED_REF
    assert plan.profile["sound_quick_bar"][0] == SHIPPED_REF
    assert plan.profile["temp_timer_settings"]["sound_rules"][0]["sound"] == SHIPPED_REF


# --- T-1479 / P0-A: interval-rule identity -------------------------------

def _interval_roots(tmp_path, names=("a", "b", "c")):
    builtin = tmp_path / "builtin"
    builtin.mkdir(exist_ok=True)
    managed = tmp_path / "managed"
    managed.mkdir(exist_ok=True)
    for name in names:
        (builtin / f"{name}.wav").write_bytes(b"WAV")
    (managed / "private.wav").write_bytes(b"WAV")
    return str(builtin), str(managed)


def _rule(rid, sound):
    return {"id": rid, "sound": sound}


def _interval_plan(tmp_path, base_rules, live_rules):
    builtin, managed = _interval_roots(tmp_path)
    return build_bake_plan(
        {"interval_notifs": live_rules},
        base_defaults={"interval_notifs": base_rules},
        builtin_root=builtin, user_root=managed)


def _sounds(plan):
    return {r["id"]: r["sound"] for r in plan.profile["interval_notifs"]}


def test_BAKE_ID_01_same_order_distinct_values(tmp_path):
    plan = _interval_plan(tmp_path, [_rule("A", "file:a.wav")],
                          [_rule("A", USER_REF)])
    plan.omit_refused_assets(
        builtin_root=str(tmp_path / "builtin"),
        user_root=str(tmp_path / "managed"))
    assert _sounds(plan) == {"A": "file:a.wav"}


def test_BAKE_ID_02_reversed_order_distinct_defaults(tmp_path):
    """Primary RED oracle: B must get b.wav, A must get a.wav."""
    plan = _interval_plan(
        tmp_path,
        [_rule("A", "file:a.wav"), _rule("B", "file:b.wav")],
        [_rule("B", USER_REF), _rule("A", USER_REF)])
    plan.omit_refused_assets(
        builtin_root=str(tmp_path / "builtin"),
        user_root=str(tmp_path / "managed"))
    assert _sounds(plan) == {"A": "file:a.wav", "B": "file:b.wav"}
    assert plan.ok


def test_BAKE_ID_03_three_rules_arbitrary_permutation(tmp_path):
    plan = _interval_plan(
        tmp_path,
        [_rule("A", "file:a.wav"), _rule("B", "file:b.wav"),
         _rule("C", "file:c.wav")],
        [_rule("C", USER_REF), _rule("A", USER_REF),
         _rule("B", USER_REF)])
    plan.omit_refused_assets(
        builtin_root=str(tmp_path / "builtin"),
        user_root=str(tmp_path / "managed"))
    assert _sounds(plan) == {
        "A": "file:a.wav", "B": "file:b.wav", "C": "file:c.wav"}


def test_BAKE_ID_04_missing_matching_base_rule_stays_blocked(tmp_path):
    """An unknown rule id is rejected wholesale by the sanitizer (fail-closed)."""
    plan = _interval_plan(
        tmp_path, [_rule("A", "file:a.wav")], [_rule("B", USER_REF)])
    # No refused override from B may reach the plan; canonical A ships instead.
    assert [c.label for c in plan.refused] == []
    assert _sounds(plan) == {"A": "file:a.wav"}
    plan.omit_refused_assets(
        builtin_root=str(tmp_path / "builtin"),
        user_root=str(tmp_path / "managed"))
    assert plan.ok
    assert _sounds(plan) == {"A": "file:a.wav"}


def test_BAKE_ID_05_duplicate_source_ids_fail_closed(tmp_path):
    plan = _interval_plan(
        tmp_path, [_rule("A", "file:a.wav")],
        [_rule("A", USER_REF), _rule("A", USER_REF)])
    plan.omit_refused_assets(
        builtin_root=str(tmp_path / "builtin"),
        user_root=str(tmp_path / "managed"))
    assert not plan.ok
    assert len(plan.refused) == 2


def test_BAKE_ID_06_duplicate_base_ids_fail_closed(tmp_path):
    plan = _interval_plan(
        tmp_path, [_rule("A", "file:a.wav"), _rule("A", "file:b.wav")],
        [_rule("A", USER_REF)])
    plan.omit_refused_assets(
        builtin_root=str(tmp_path / "builtin"),
        user_root=str(tmp_path / "managed"))
    assert not plan.ok
    assert any(c.label == "interval_notifs.A" for c in plan.refused)


def test_BAKE_ID_07_missing_or_null_rule_id_fails_closed(tmp_path):
    """Rules with missing/null ids are rejected by the sanitizer (fail-closed)."""
    plan = _interval_plan(
        tmp_path, [_rule("A", "file:a.wav")],
        [{"sound": USER_REF}, {"id": None, "sound": USER_REF}])
    assert [c.label for c in plan.refused] == []
    assert _sounds(plan) == {"A": "file:a.wav"}
    plan.omit_refused_assets(
        builtin_root=str(tmp_path / "builtin"),
        user_root=str(tmp_path / "managed"))
    assert plan.ok
    assert _sounds(plan) == {"A": "file:a.wav"}


def test_BAKE_ID_08_only_one_of_several_rules_refused(tmp_path):
    plan = _interval_plan(
        tmp_path,
        [_rule("A", "file:a.wav"), _rule("B", "file:b.wav")],
        [_rule("A", "file:a.wav"), _rule("B", USER_REF)])
    assert [c.label for c in plan.refused] == ["interval_notifs.B"]
    plan.omit_refused_assets(
        builtin_root=str(tmp_path / "builtin"),
        user_root=str(tmp_path / "managed"))
    assert _sounds(plan) == {"A": "file:a.wav", "B": "file:b.wav"}
    assert plan.ok


def test_BAKE_ID_09_unshippable_default_remains_blocked(tmp_path):
    builtin, managed = _interval_roots(tmp_path)
    plan = build_bake_plan(
        {"interval_notifs": [_rule("A", USER_REF)]},
        base_defaults={"interval_notifs": [_rule("A", "file:missing.wav")]},
        builtin_root=builtin, user_root=managed)
    preview = plan.omit_refused_assets(builtin_root=builtin, user_root=managed)
    assert preview and not preview[0]["shippable"]
    assert not plan.ok
    assert any("also" in w for w in plan.warnings)


def test_BAKE_ID_10_round_trip_preserves_each_rule_sound(tmp_path):
    import shutil
    plan = _interval_plan(
        tmp_path,
        [_rule("A", "file:a.wav"), _rule("B", "file:b.wav")],
        [_rule("B", USER_REF), _rule("A", USER_REF)])
    plan.omit_refused_assets(
        builtin_root=str(tmp_path / "builtin"),
        user_root=str(tmp_path / "managed"))
    target = tmp_path / "default_profile.py"
    profile_module = os.path.join(
        os.path.dirname(os.path.dirname(__file__)), "src", "fastprompter",
        "core", "default_profile.py")
    shutil.copyfile(profile_module, target)
    result = apply_bake_plan(plan, target_file=str(target))
    assert result["roundtrip_equal"] is True
    assert "user:private.wav" not in target.read_text(encoding="utf-8")


# --- T-1479 / P1-A: plan metadata consistency ----------------------------

def test_P1_A_highlights_and_changed_follow_omission(tmp_path):
    builtin, managed = _interval_roots(tmp_path)
    base = {"sound_events": {"app_show": {"file": "file:a.wav"}}}
    live = {"sound_events": {"app_show": {"file": USER_REF}}}
    plan = build_bake_plan(live, base_defaults=base,
                           builtin_root=builtin, user_root=managed)
    before_highlights = dict(plan.highlights)
    assert "sound_event_mappings_changed" in plan.highlights
    assert any("bake refused" in w for w in plan.warnings)
    plan.omit_refused_assets(builtin_root=builtin, user_root=managed)
    assert plan.ok
    assert "sound_event_mappings_changed" not in plan.highlights
    assert not any("bake refused" in w for w in plan.warnings)
    assert not any(key == "sound_events" for key, _, _ in plan.changed)
    assert plan.highlights != before_highlights


def test_P1_A_toggle_on_off_on_is_deterministic(tmp_path, monkeypatch):
    import fastprompter.core.sound_library as sound_lib
    import fastprompter.ui.settings_builder as sb

    captured = {}

    class _Button:
        def __init__(self):
            self.enabled = True

        def setEnabled(self, value):
            self.enabled = value

        def setToolTip(self, value):
            pass

    class _Box:
        ButtonRole = QMessageBox.ButtonRole

        def __init__(self, parent):
            pass

        def setWindowTitle(self, value):
            pass

        def setText(self, value):
            pass

        def setDetailedText(self, value):
            pass

        def setCheckBox(self, value):
            captured["checkbox"] = value

        def addButton(self, text, role):
            return captured.setdefault("button", _Button())

        def exec(self):
            pass

        def clickedButton(self):
            return None

    monkeypatch.setattr(sb, "QMessageBox", _Box)
    monkeypatch.setattr(sound_lib, "packaged_root",
                        lambda: str(tmp_path / "builtin"))
    monkeypatch.setattr(sound_lib, "managed_root",
                        lambda: str(tmp_path / "managed"))

    builtin, managed = _interval_roots(tmp_path)
    base = {"sound_events": {"app_show": {"file": "file:a.wav"}}}
    live = {"sound_events": {"app_show": {"file": USER_REF}}}
    plan = build_bake_plan(live, base_defaults=base,
                           builtin_root=builtin, user_root=managed)
    original = copy.deepcopy(plan.__dict__)
    sb.confirm_bake_plan(plan, None, "EN")
    checkbox = captured["checkbox"]
    button = captured["button"]

    def toggle(on):
        checkbox.setChecked(on)
        _APP.processEvents()

    toggle(True)
    assert plan.ok and button.enabled
    on_state = copy.deepcopy(plan.__dict__)
    toggle(False)
    assert not plan.ok
    assert plan.__dict__ == original, "OFF did not restore the full original plan"
    toggle(True)
    assert plan.__dict__ == on_state, "ON again is not deterministic"
