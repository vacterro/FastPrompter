"""T-1538 wave D -- receipt membership must be read from the real receipt.

The baseline archive lost two receipt-named documents while the privacy tool
reported OK because it read only an ``items`` key that DELTA_RECEIPT does not
write. These controls are disposable ZIPs against disposable contract roots.
"""

from __future__ import annotations

import json
import os
import sys
import zipfile

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../tools")))

import audit_privacy_membership as privacy


def _root(tmp_path, *, entries=(), patterns=()):
    root = tmp_path / "root"
    (root / ".saipen" / "evidence" / "t1524").mkdir(parents=True)
    (root / ".audapack").mkdir()
    (root / ".saipen" / "PRIVACY_CLASSIFICATION.json").write_text(
        json.dumps({"schema": 1, "entries": list(entries)}), encoding="utf-8")
    (root / ".saipen" / "AUDAPACK_EXCLUDE.txt").write_text(
        "\n".join(patterns) + "\n", encoding="utf-8")
    (root / ".audapack" / "audit.json").write_text(
        json.dumps({"schema_version": 1, "evidence_contracts": []}),
        encoding="utf-8")
    (root / ".saipen" / "evidence" / "t1524" / "DELTA_RECEIPT.json").write_text(
        json.dumps({"required": []}), encoding="utf-8")
    return root


def make_zip(path, members):
    with zipfile.ZipFile(path, "w") as bundle:
        for name, body in members.items():
            bundle.writestr(name, body)
    return path


def make_receipt(root, **payload):
    path = root / "custom_receipt.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_a_receipt_using_changed_paths_is_enforced(tmp_path):
    root = _root(tmp_path)
    archive = make_zip(tmp_path / "a.zip", {
        "docs/kept.md": "kept",
        ".saipen/evidence/t1437-audio/snapshot_local_data.db": "private",
    })
    receipt = make_receipt(root, changed_paths=[
        {"path": "docs/kept.md"},
        {"path": "docs/testing/Test-Cost-Report.md"},
    ])

    problems, members, private_hits, missing = privacy.archive_problems(
        archive, privacy.load_rules(root), receipt)

    assert "docs/testing/Test-Cost-Report.md" in missing
    assert any("required paths missing" in problem for problem in problems)


def test_a_receipt_using_required_items_is_enforced(tmp_path):
    root = _root(tmp_path)
    archive = make_zip(tmp_path / "a.zip", {"docs/kept.md": "kept"})
    receipt = make_receipt(root, required=["docs/kept.md", "docs/missing.md"])

    problems, _members, _private, missing = privacy.archive_problems(
        archive, privacy.load_rules(root), receipt)

    assert missing == ["docs/missing.md"]
    assert problems


def test_classification_entries_and_exclude_patterns_both_reject_members(
        tmp_path):
    root = _root(tmp_path,
                 entries=[{"path": "private/operator.db",
                           "exclude_from_audit_export": True,
                           "preserve": True}],
                 patterns=["private/audio/**"])
    archive = make_zip(tmp_path / "a.zip", {
        "private/operator.db": "x",
        "private/audio/capture.wav": "x",
    })
    receipt = make_receipt(root, items=[])

    problems, members, private_hits, _missing = privacy.archive_problems(
        archive, privacy.load_rules(root), receipt)

    assert len(private_hits) == 2
    assert len([p for p in problems if p.startswith("private payload")]) == 2


def test_the_diagnostic_contains_no_private_paths(tmp_path):
    root = _root(tmp_path,
                 entries=[{"path": ".saipen/evidence/secret.db",
                           "kind": "operator-database",
                           "exclude_from_audit_export": True,
                           "preserve": True},
                          {"path": ".saipen/evidence/sound.wav",
                           "kind": "operator-audio",
                           "exclude_from_audit_export": True,
                           "preserve": True}],
                 patterns=[".saipen/evidence/**"])
    contract = privacy.load_rules(root)
    out = tmp_path / "diag.json"
    privacy.write_diagnostic(out, contract=contract, candidates=["x"],
                             archive=None, members=None, private_hits=[],
                             missing=[])
    text = out.read_text(encoding="utf-8")
    data = json.loads(text)
    assert "secret.db" not in text and "sound.wav" not in text
    assert data["classification"]["by_category"] == {
        "operator-audio": 1, "operator-database": 1}
