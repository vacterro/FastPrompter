"""SAIHANDOFF XX Wave G: AUDAPACK status is a machine record, never prose.

The external archive reported ``PROTOCOL_INCOMPLETE`` with 340 required paths
omitted: 254 absent on disk, 69 ``generated_output`` and 17 privacy-policy.
The 69 exist on disk and are members of the project's canonical export, so
their exclusion is a producer defect, not a historical loss.

These controls pin the accounting and the dirty-field semantics, and prove
that an omission is reported rather than silently upgraded.
"""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import audapack_status as audapack  # noqa: E402


def _archive(path: Path, *, project: str = "FastPrompter",
             schema: int = 3, rows: list[dict] | None = None,
             git_dirty: bool = False, git_block_dirty: bool = True) -> Path:
    manifest = {
        "schema_version": schema,
        "project": project,
        "producer": {"audapack_version": "0.3.2"},
        "git": {"head": "a" * 40, "dirty": git_block_dirty,
                "changed_files": 0},
        "git_dirty": git_dirty,
        "saipen_snapshot": {
            "status": "PROTOCOL_INCOMPLETE",
            "authoritative_state": False,
            "evidence_complete": False,
            "protocol_version": "8.1.3",
            "contract_version": 3,
            "missing_required": [row["path"] for row in rows or []],
            "omitted_required": rows or [],
            "required_evidence_omitted": True,
        },
    }
    with zipfile.ZipFile(path, "w") as bundle:
        bundle.writestr("_AUDAPACK_MANIFEST.json", json.dumps(manifest))
    return path


def _rows() -> list[dict]:
    return [
        {"path": ".saipen/evidence/t1288/bisect_mid_143.log",
         "reason": "generated_output", "tier": "conditional"},
        {"path": ".saipen/evidence/t1288/bisect_mid_167.log",
         "reason": "generated_output", "tier": "conditional"},
        {"path": ".saipen/evidence/core-unit/gone.json",
         "reason": "evidence_absent_on_disk", "tier": "cited"},
        {"path": ".saipen/evidence/t1606/private.zip",
         "reason": "privacy_policy", "tier": "cited"},
    ]


def test_accounting_is_counted_from_the_producer_list(tmp_path):
    root = tmp_path / "repo"
    (root / ".saipen/evidence/t1288").mkdir(parents=True)
    (root / ".saipen/evidence/t1288/bisect_mid_143.log").write_text("x")
    export = tmp_path / "export.zip"
    with zipfile.ZipFile(export, "w") as bundle:
        bundle.writestr(".saipen/evidence/t1288/bisect_mid_143.log", "x")
    archive = _archive(tmp_path / "audapack.zip", rows=_rows())

    status = audapack.build_status(archive, root=root, export=export)

    assert status["status"] == "PROTOCOL_INCOMPLETE"
    assert status["missing_required_paths"] == 4
    assert status["classes"] == {
        "evidence_absent_on_disk": 1,
        "generated_output": 2,
        "privacy_policy": 1,
    }
    probe = status["generated_output_probe"]
    assert probe["omitted_by_generated_extension"] == 2
    assert probe["present_on_disk"] == 1
    assert probe["absent_on_disk"] == 1
    assert probe["in_export"] == 1
    assert probe["not_in_export"] == [".saipen/evidence/t1288/bisect_mid_167.log"]


def test_dirty_fields_are_recorded_as_a_contradiction_not_resolved(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    archive = _archive(tmp_path / "audapack.zip", rows=[])
    status = audapack.build_status(archive, root=root)
    semantics = status["git_dirty_semantics"]
    assert semantics["manifest_git_dirty"] is False
    assert semantics["manifest_git_dot_dirty"] is True
    assert semantics["observed_contradiction"] is True
    assert "TRACKED" in semantics["intended"]["git_dirty"]


def test_another_project_manifest_is_refused(tmp_path):
    archive = _archive(tmp_path / "audapack.zip", project="NotFastPrompter",
                       rows=[])
    with pytest.raises(ValueError, match="not 'FastPrompter'"):
        audapack.build_status(archive, root=tmp_path)


def test_unknown_schema_is_refused(tmp_path):
    archive = _archive(tmp_path / "audapack.zip", schema=2, rows=[])
    with pytest.raises(ValueError, match="schema"):
        audapack.build_status(archive, root=tmp_path)


def test_self_inconsistent_manifest_is_refused(tmp_path):
    archive = _archive(tmp_path / "audapack.zip", rows=_rows())
    # Rewrite the zip with a mismatched missing_required list.
    with zipfile.ZipFile(archive) as bundle:
        manifest = json.loads(bundle.read("_AUDAPACK_MANIFEST.json"))
    manifest["saipen_snapshot"]["missing_required"] = ["only-one"]
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("_AUDAPACK_MANIFEST.json", json.dumps(manifest))
    with pytest.raises(ValueError, match="disagrees with itself"):
        audapack.build_status(archive, root=tmp_path)
