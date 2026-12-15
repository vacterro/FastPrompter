"""XVIII Wave B hostile controls for tools/subject_identity (P0-B1/B2/B3).

Each control reproduces a fail-open path the handoff measured on the shipped
implementation: an empty pointer admitted any tree, a missing Git identity
read as CLEAN, and an artifact/probe hash mismatch was ignored.  Every one
of these must FAIL the old implementation and PASS (reject) on the repair.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

_TOOLS = Path(__file__).resolve().parents[1] / "tools"
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

import subject_identity as SI  # noqa: E402


def _versions(root, version="0.8.76"):
    def w(rel, text):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    w("VERSION", version + "\n")
    w("pyproject.toml",
      f'[project]\nname = "fastprompter"\nversion = "{version}"\n')
    w("rust/Cargo.toml",
      f'[package]\nname = "fastprompter_native"\nversion = "{version}"\n')
    w("FastPrompter.pyw", f"# nuitka-project: --product-version={version}\n")
    w("src/fastprompter/__init__.py", "")


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True,
                   capture_output=True)


def _good_pointer(root):
    return {
        "schema": 1,
        "kind": SI.POINTER_KIND,
        "worktree": str(root.resolve()),
        "head": "a" * 40,
        "version": "0.8.76",
        "lineage_policy": "descendants",
    }


def _current(root, *, head="a" * 40, artifact=None, probe=None):
    _versions(root)
    current = {
        "worktree": str(root.resolve()),
        "git": {"head": head, "available": bool(head), "failures": {}},
        "dirty": {"state": "CLEAN"},
        "versions": SI.version_metadata(root.resolve()),
        "artifact": artifact or {"present_in_tree": False, "receipt": None,
                                  "exe": None, "recorded": None,
                                  "observed": None},
        "probe": probe or {"present": False},
    }
    return current


# --- P0-B1: pointer schema ---------------------------------------------------

def test_empty_pointer_is_rejected(tmp_path):
    problems = SI.identity_problems(_current(tmp_path), {})
    assert problems, "empty pointer must not admit any subject"
    assert any("schema" in p or "kind" in p or "worktree" in p
               for p in problems)


def test_partial_pointer_is_rejected(tmp_path):
    pointer = {"worktree": str(tmp_path.resolve()), "version": "0.8.76"}
    problems = SI.identity_problems(_current(tmp_path), pointer)
    assert problems
    assert any("head" in p for p in problems)


def test_pointer_without_lineage_policy_is_rejected(tmp_path):
    pointer = _good_pointer(tmp_path)
    del pointer["lineage_policy"]
    problems = SI.identity_problems(_current(tmp_path), pointer)
    assert any("lineage_policy" in p for p in problems)


def test_pointer_with_relative_worktree_is_rejected(tmp_path):
    pointer = _good_pointer(tmp_path)
    pointer["worktree"] = "relative/tree"
    problems = SI.identity_problems(_current(tmp_path), pointer)
    assert any("not absolute" in p for p in problems)


def test_pointer_with_malformed_head_is_rejected(tmp_path):
    pointer = _good_pointer(tmp_path)
    pointer["head"] = "HEAD"
    problems = SI.identity_problems(_current(tmp_path), pointer)
    assert any("head" in p for p in problems)


def test_record_refuses_a_tree_without_git(tmp_path):
    _versions(tmp_path)
    try:
        SI.record(tmp_path)
    except ValueError as exc:
        assert "HEAD" in str(exc)
    else:
        raise AssertionError("record() admitted a non-repository tree")


def test_record_writes_atomically_and_revalidates(tmp_path):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "audit@example.invalid")
    _git(tmp_path, "config", "user.name", "audit")
    _versions(tmp_path)
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "candidate")

    pointer = SI.record(tmp_path)

    assert SI.pointer_problems(pointer) == []
    assert not (tmp_path / (SI.POINTER_REL + ".partial")).exists()
    reread = SI.read_pointer(tmp_path)
    assert reread["head"] == pointer["head"]


# --- P0-B2: missing Git identity ---------------------------------------------

def test_missing_git_head_fails_canonical_admission(tmp_path):
    current = _current(tmp_path, head="")
    current["git"]["failures"] = {
        "head": {"returncode": 128,
                 "stderr": "fatal: not a git repository", "error": None}}
    problems = SI.identity_problems(current, _good_pointer(tmp_path))
    assert any("git identity unavailable" in p for p in problems)


def test_unknown_dirty_state_is_not_clean(tmp_path):
    state = SI.dirty_state(tmp_path)  # tmp_path is not a git repository
    assert state["state"] == "UNKNOWN"
    assert "git_error" in state
    current = _current(tmp_path)
    current["dirty"] = state
    problems = SI.identity_problems(current, _good_pointer(tmp_path))
    assert any("UNKNOWN" in p for p in problems)


def test_git_failure_keeps_stderr_and_returncode(tmp_path):
    result = SI._git_result(tmp_path, "rev-parse", "HEAD")
    assert result["ok"] is False
    assert result["returncode"] not in (0, None)
    assert result["stderr"]


# --- P0-B3: artifact / probe binding ------------------------------------------

def test_artifact_probe_hash_mismatch_is_rejected(tmp_path):
    artifact = {"present_in_tree": False, "receipt": "r/build_report.json",
                "recorded": {"sha256": "a" * 64, "size": 10},
                "observed": None,
                "exe": {"sha256": "a" * 64, "size": 10}}
    probe = {"present": True, "receipt": "r/probe.json", "ok": True,
             "exe_sha256": "b" * 64}
    problems = SI.identity_problems(
        _current(tmp_path, artifact=artifact, probe=probe),
        _good_pointer(tmp_path))
    assert any("probe" in p and "does not match" in p for p in problems)


def test_observed_exe_mismatch_against_receipt_is_rejected(tmp_path):
    artifact = {"present_in_tree": True, "receipt": "r/build_report.json",
                "recorded": {"sha256": "a" * 64, "size": 10},
                "observed": {"sha256": "c" * 64, "size": 10},
                "exe": {"sha256": "a" * 64, "size": 10}}
    problems = SI.identity_problems(_current(tmp_path, artifact=artifact),
                                    _good_pointer(tmp_path))
    assert any("observed EXE" in p for p in problems)


def test_claimed_and_observed_identity_are_kept_separate(tmp_path):
    _versions(tmp_path)
    (tmp_path / ".saipen/evidence/t9/release").mkdir(parents=True)
    (tmp_path / ".saipen/evidence/t9/release/build_report.json").write_text(
        json.dumps({"recorded_at": "2026-12-13T00:00:00Z",
                    "native_backend": "python-only",
                    "exe": {"path": "build/FastPrompter.exe", "size": 5,
                            "sha256": "d" * 64}}), encoding="utf-8")
    (tmp_path / "build").mkdir()
    (tmp_path / "build/FastPrompter.exe").write_bytes(b"exe-bytes")

    artifact = SI.artifact_identity(tmp_path)

    assert artifact["recorded"]["sha256"] == "d" * 64
    assert artifact["exe"]["sha256"] == "d" * 64  # claim preserved
    assert artifact["observed"]["sha256"] != "d" * 64
    assert artifact["observed"]["size"] == len(b"exe-bytes")


def test_malformed_artifact_hash_is_rejected(tmp_path):
    artifact = {"present_in_tree": False, "receipt": "r/build_report.json",
                "recorded": {"sha256": "not-a-hash", "size": 10},
                "observed": None, "exe": {"sha256": "not-a-hash"}}
    problems = SI.identity_problems(_current(tmp_path, artifact=artifact),
                                    _good_pointer(tmp_path))
    assert any("malformed" in p for p in problems)


def test_failed_probe_is_rejected_even_when_hashes_agree(tmp_path):
    artifact = {"present_in_tree": False, "receipt": "r/build_report.json",
                "recorded": {"sha256": "a" * 64, "size": 10},
                "observed": None, "exe": {"sha256": "a" * 64, "size": 10}}
    probe = {"present": True, "receipt": "r/probe.json", "ok": False,
             "exe_sha256": "a" * 64}
    problems = SI.identity_problems(
        _current(tmp_path, artifact=artifact, probe=probe),
        _good_pointer(tmp_path))
    assert any("ok=true" in p for p in problems)


def test_matching_artifact_and_probe_pass(tmp_path):
    artifact = {"present_in_tree": False, "receipt": "r/build_report.json",
                "recorded": {"sha256": "a" * 64, "size": 10},
                "observed": None, "exe": {"sha256": "a" * 64, "size": 10}}
    probe = {"present": True, "receipt": "r/probe.json", "ok": True,
             "exe_sha256": "a" * 64}
    assert SI.identity_problems(
        _current(tmp_path, artifact=artifact, probe=probe),
        _good_pointer(tmp_path)) == []
