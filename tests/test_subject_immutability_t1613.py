"""T-1613: a gate's subject identity is frozen before it runs.

The old ``run_gate`` sampled ``subject_binding(root)`` only while assembling the
record AFTER the command had finished. A mutation during the run was therefore
recorded as if it were the identity the gate had executed against.

These controls freeze the snapshot first and prove that a subject which moves
while the gate runs is rejected (status FAIL with the drifting field named),
while a stable subject still yields a PASS record carrying the pre-run
identity.
"""

from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(ROOT / "tools"))

import release_gates as gates  # noqa: E402
import subject_identity as SI  # noqa: E402

HEAD = "a" * 40
BUILD_FP = SI.BUILD_INPUT_SCHEME + ":" + "1" * 64
VERIFY_FP = SI.VERIFICATION_INPUT_SCHEME + ":" + "2" * 64
MOVED_FP = SI.BUILD_INPUT_SCHEME + ":" + "9" * 64


def _tree(tmp_path: pathlib.Path) -> pathlib.Path:
    root = tmp_path / "tree"
    (root / "src").mkdir(parents=True)
    (root / "FastPrompter.pyw").write_text("# entry\n", encoding="utf-8")
    return root


def _subject(root: pathlib.Path, build_fp: str = BUILD_FP) -> dict:
    return {
        "worktree": str(root),
        "head": HEAD,
        "branch": "main",
        "build_input_fingerprint": build_fp,
        "verification_input_fingerprint": VERIFY_FP,
    }


def test_a_gate_rejects_a_subject_that_moves_during_execution(
        tmp_path, monkeypatch):
    root = _tree(tmp_path)
    before = _subject(root)
    after = _subject(root, MOVED_FP)
    seen = {"calls": 0}

    def binding(_root):
        seen["calls"] += 1
        return before if seen["calls"] == 1 else after

    monkeypatch.setattr(gates, "subject_binding", binding)
    record = gates.run_gate(
        "compileall", root=root, evidence_dir=tmp_path / "evidence",
        timeout_s=120.0, profile="native_included")

    assert seen["calls"] >= 2
    assert record["status"] == "FAIL"
    assert any("subject identity changed during execution" in problem
               for problem in record["problems"])
    assert record["subject"] == before


def test_a_gate_with_a_stable_subject_passes_with_the_frozen_identity(
        tmp_path, monkeypatch):
    root = _tree(tmp_path)
    before = _subject(root)

    monkeypatch.setattr(gates, "subject_binding", lambda _root: before)
    record = gates.run_gate(
        "compileall", root=root, evidence_dir=tmp_path / "evidence",
        timeout_s=120.0, profile="native_included")

    assert record["status"] == "PASS"
    assert record["problems"] == []
    assert record["subject"] == before
