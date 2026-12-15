"""Wave E: the failure ledger is derived, deduped and reconciled.

The XIX triage reported classification totals that no machine could reproduce
from the failed-node list. These controls pin the parser and the arithmetic.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import audit_failure_ledger as ledger  # noqa: E402


def _log(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "run.log"
    path.write_text(text, encoding="utf-8")
    return path


def test_short_summary_is_the_node_source(tmp_path):
    path = _log(tmp_path, (
        "..F.\n"
        "=========================== short test summary info ===========================\n"
        "FAILED tests/test_a.py::test_one - assert 1 == 2\n"
        "FAILED tests/test_a.py::test_one - assert 1 == 2\n"
        "ERROR tests/test_b.py::test_two - RuntimeError: boom\n"
        "2 failed, 1 error in 12.34s\n"
    ))
    report = ledger.parse_log(path)
    assert [row["node"] for row in report["nodes"]] == [
        "tests/test_a.py::test_one",
        "tests/test_b.py::test_two",
    ]
    assert report["duplicate_failure_lines"] == ["tests/test_a.py::test_one"]


def test_totals_are_sums_of_the_unique_node_list(tmp_path):
    path = _log(tmp_path, (
        "FAILED tests/test_a.py::test_one - x\n"
        "FAILED tests/test_b.py::test_two - y\n"
        "2 failed in 1.00s\n"
    ))
    report = ledger.build_ledger(path, repro=False)
    assert report["unique_failed_nodes"] == 2
    assert report["classifications"] == {"UNREPRODUCED": 2}
    assert report["reconciliation"] == {
        "sum_of_classifications": 2,
        "unique_nodes": 2,
        "consistent": True,
    }


def test_a_progress_dot_is_not_a_failure(tmp_path):
    path = _log(tmp_path, "F. [ 50%]\n1 passed in 1.00s\n")
    report = ledger.parse_log(path)
    assert report["nodes"] == []
    assert report["summary"] == "1 passed in 1.00s"


def test_classification_is_explicit():
    assert ledger.classify(None) == "UNREPRODUCED"
    assert ledger.classify({"outcome": "PASS"}) == "LOAD_SENSITIVE_OR_ORDER"
    assert ledger.classify({"outcome": "FAIL"}) == "REPRODUCIBLE"
    assert ledger.classify({"outcome": "TIMEOUT"}) == "ENVIRONMENT_TIMEOUT"
