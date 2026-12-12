"""T-1476: a refused bake must explain why Apply does nothing.

The dialog used to show only "Bake the current profile...?" while Apply was
disabled by 88 refused sound references. The user perceived a dead button.
The visible text must now name the blocker and point to Details.
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QMessageBox

_APP = QApplication.instance() or QApplication([])


class _BoxBase:
    ButtonRole = QMessageBox.ButtonRole

    def setWindowTitle(self, value):
        pass

    def setDetailedText(self, value):
        pass

    def setCheckBox(self, value):
        pass

    def exec(self):
        pass

    def clickedButton(self):
        return None


def test_refused_plan_explains_disabled_apply(monkeypatch):
    import fastprompter.ui.settings_builder as sb
    from tools.set_default_from_current import AssetCheck, BakePlan

    plan = BakePlan(profile={"theme": "X"}, base={})
    for i in range(88):
        plan.refused.append(
            AssetCheck(f"file:user/s{i}.wav", "MANAGED-ONLY", "x"))

    seen = {"text": "", "enabled": None, "tooltip": ""}

    class _Button:
        def __init__(self, text, role):
            self.text = text
            self.role = role
            self.enabled = True

        def setEnabled(self, value):
            self.enabled = value
            seen["enabled"] = value

        def setToolTip(self, value):
            seen["tooltip"] = value

    class _Box(_BoxBase):
        def __init__(self, parent):
            pass

        def setText(self, value):
            seen["text"] = value

        def setDetailedText(self, value):
            seen["details"] = value

        def addButton(self, text, role):
            return _Button(text, role)

    monkeypatch.setattr(sb, "QMessageBox", _Box)
    assert sb.confirm_bake_plan(plan, None, "ET") is False
    assert seen["enabled"] is False
    assert "88" in seen["text"]
    assert "keelatud" in seen["text"]
    assert "88" in seen["tooltip"]
    assert "file:user/s0.wav" in seen["details"]


def test_ok_plan_keeps_apply_enabled(monkeypatch):
    import fastprompter.ui.settings_builder as sb
    from tools.set_default_from_current import BakePlan

    seen = {"enabled": None}

    class _Button:
        def __init__(self, text, role):
            self.enabled = True

        def setEnabled(self, value):
            self.enabled = value
            seen["enabled"] = value

        def setToolTip(self, value):
            pass

    class _Box(_BoxBase):
        def __init__(self, parent):
            pass

        def setText(self, value):
            seen["text"] = value

        def addButton(self, text, role):
            return _Button(text, role)

    monkeypatch.setattr(sb, "QMessageBox", _Box)
    assert sb.confirm_bake_plan(BakePlan(profile={}, base={}), None, "EN") is False
    assert seen["enabled"] is True
    assert "Bake blocked" not in seen["text"]


def test_refusal_report_categorizes_statuses():
    """T-1477: the refusal report must explain categories and a safe route."""
    from tools.set_default_from_current import (
        AssetCheck,
        BakePlan,
        format_bake_preview,
    )

    plan = BakePlan(profile={}, base={})
    plan.refused = [
        AssetCheck("file:user/a.wav", "MANAGED-ONLY", "x"),
        AssetCheck("file:user/b.wav", "MANAGED-ONLY", "x"),
        AssetCheck("file:c.wav", "MISSING", ""),
    ]
    report = format_bake_preview(plan)
    assert "MANAGED-ONLY=2" in report
    assert "MISSING=1" in report
    assert "import it into the packaged sound vault" in report
    assert "No asset is copied or substituted automatically" in report
