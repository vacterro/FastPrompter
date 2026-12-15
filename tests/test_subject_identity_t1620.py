"""T-1620: one verification subject, and an export that cannot claim another.

XVI section 9 requires an explicit subject identity in every audit export:
worktree, commit, dirty class, source fingerprint, version metadata, native and
EXE identity, probe identity and project-memory identity.  XVI section 0 failed
because an archive labelled "current" carried 0.8.73 sources beside 0.8.76
tests.  These controls pin the fail-closed part: a tree that is not the
recorded candidate cannot produce a PASS receipt.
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


def _write(root, rel, text):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True,
                   capture_output=True)


def _init_repo(root, version="0.8.76"):
    """A committed tree: record() refuses a HEAD-less subject (XVIII P0-B1)."""
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "audit@example.invalid")
    _git(root, "config", "user.name", "audit")
    _versions(root, version)
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "candidate")


def _strict_pointer(root, head, version="0.8.76"):
    return {"schema": 1, "kind": SI.POINTER_KIND,
            "worktree": str(root.resolve()), "head": head,
            "version": version, "lineage_policy": "descendants"}


def _versions(root, version="0.8.76", *, pyproject=None, cargo=None,
              product=None):
    _write(root, "VERSION", version + "\n")
    _write(root, "pyproject.toml",
           f'[project]\nname = "fastprompter"\nversion = "{pyproject or version}"\n')
    _write(root, "rust/Cargo.toml",
           f'[package]\nname = "fastprompter_native"\nversion = "{cargo or version}"\n')
    _write(root, "FastPrompter.pyw",
           f"# nuitka-project: --product-version={product or version}\n")
    _write(root, "src/fastprompter/__init__.py", "")


def test_agreeing_version_surfaces_are_accepted(tmp_path):
    _versions(tmp_path)

    metadata = SI.version_metadata(tmp_path)

    assert metadata["agrees"] is True
    assert metadata["declared"] == ["0.8.76"]


def test_a_stale_version_surface_fails_the_subject(tmp_path):
    """The exact XVI shape: source says 0.8.73 while the label says 0.8.76."""
    _versions(tmp_path, "0.8.76", pyproject="0.8.73")

    metadata = SI.version_metadata(tmp_path)

    assert metadata["agrees"] is False
    assert metadata["surfaces"]["pyproject.toml"] == "0.8.73"
    pointer = _strict_pointer(tmp_path, "a" * 40)
    problems = SI.identity_problems(
        {"worktree": str(tmp_path.resolve()),
         "git": {"head": "a" * 40, "available": True, "failures": {}},
         "dirty": {"state": "CLEAN"}, "versions": metadata,
         "artifact": {"present_in_tree": False, "receipt": None},
         "probe": {"present": False}},
        pointer)
    assert any("version surfaces disagree" in problem for problem in problems)


def test_the_windows_product_version_is_a_required_surface(tmp_path):
    """0.8.75 in the launcher beside 0.8.76 elsewhere is the measured drift."""
    _versions(tmp_path, "0.8.76", product="0.8.75")

    metadata = SI.version_metadata(tmp_path)

    assert metadata["surfaces"]["FastPrompter.pyw"] == "0.8.75"
    assert metadata["agrees"] is False


def test_an_unrecorded_subject_fails_closed(tmp_path):
    _versions(tmp_path)
    current = SI.subject(tmp_path)

    problems = SI.identity_problems(current, None)

    assert problems == [
        "no canonical subject recorded (.saipen/CANONICAL.json absent)"]


def test_a_different_worktree_fails_closed(tmp_path):
    recorded_root = tmp_path / "integrate"
    other_root = tmp_path / "main"
    recorded_root.mkdir()
    other_root.mkdir()
    _init_repo(recorded_root, "0.8.76")
    _init_repo(other_root, "0.8.73")

    pointer = SI.record(recorded_root)
    other = SI.subject(other_root)

    problems = SI.identity_problems(other, pointer)
    assert any("worktree mismatch" in problem for problem in problems)


def test_a_head_outside_the_recorded_lineage_fails_closed(tmp_path):
    _versions(tmp_path)
    current = SI.subject(tmp_path)
    current["git"] = {"head": "f" * 40, "available": True, "failures": {}}
    current["dirty"] = {"state": "CLEAN"}
    pointer = _strict_pointer(tmp_path, "a" * 40)

    problems = SI.identity_problems(current, pointer)

    assert any("head mismatch" in problem for problem in problems)


def test_a_descendant_of_the_recorded_candidate_is_still_that_candidate(tmp_path):
    """Section 2 asks for fc737a9 *or a descendant*: both are one subject."""
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True,
                       capture_output=True)

    git("init", "-q")
    git("config", "user.email", "audit@example.invalid")
    git("config", "user.name", "audit")
    _versions(tmp_path)
    git("add", "-A")
    git("commit", "-q", "-m", "candidate")
    pointer = SI.record(tmp_path)

    _write(tmp_path, "tools/next_fix.py", "x = 1\n")
    git("add", "-A")
    git("commit", "-q", "-m", "repair")

    assert SI.identity_problems(SI.subject(tmp_path), pointer) == []


def test_the_recorded_candidate_matches_itself(tmp_path):
    _init_repo(tmp_path)

    pointer = SI.record(tmp_path)
    current = SI.subject(tmp_path)

    assert pointer["worktree"] == str(tmp_path.resolve())
    assert pointer["version"] == "0.8.76"
    assert SI.identity_problems(current, pointer) == []


def test_an_unreadable_pointer_is_not_treated_as_absent(tmp_path):
    _versions(tmp_path)
    (tmp_path / ".saipen").mkdir()
    (tmp_path / SI.POINTER_REL).write_text("{ not json", encoding="utf-8")

    problems = SI.identity_problems(SI.subject(tmp_path),
                                    SI.read_pointer(tmp_path))

    assert any("unreadable" in problem for problem in problems)


def test_publication_state_is_derived_not_assumed(tmp_path):
    """A local-only head must read UNPUBLISHED."""
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True,
                       capture_output=True)

    git("init", "-q")
    git("config", "user.email", "audit@example.invalid")
    git("config", "user.name", "audit")
    _versions(tmp_path)
    git("add", "-A")
    git("commit", "-q", "-m", "candidate")

    assert SI.publication_state(tmp_path)["state"] == "UNPUBLISHED"
    git("tag", "v0.8.76")
    published = SI.publication_state(tmp_path)
    assert published["state"] == "PUBLISHED"
    assert published["tags_pointing_at_head"] == ["v0.8.76"]


def test_fingerprint_is_order_independent_and_content_bound():
    first = [("src/a.py", "a" * 64), ("src/b.py", "b" * 64)]
    reversed_members = list(reversed(first))

    assert SI.source_fingerprint(first) == SI.source_fingerprint(reversed_members)
    assert SI.source_fingerprint(first) != SI.source_fingerprint(
        [("src/a.py", "a" * 64), ("src/b.py", "c" * 64)])
    # a renamed member is a different tree even with identical content
    assert SI.source_fingerprint(first) != SI.source_fingerprint(
        [("src/a.py", "a" * 64), ("src/c.py", "b" * 64)])


def test_dirty_state_separates_tracked_edits_from_untracked_evidence(tmp_path):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True,
                       capture_output=True)

    git("init", "-q")
    git("config", "user.email", "audit@example.invalid")
    git("config", "user.name", "audit")
    _write(tmp_path, "VERSION", "0.8.76\n")
    git("add", "VERSION")
    git("commit", "-q", "-m", "candidate")
    assert SI.dirty_state(tmp_path)["state"] == "CLEAN"

    _write(tmp_path, "VERSION", "0.8.77\n")
    assert SI.dirty_state(tmp_path)["state"] == "DIRTY_TRACKED"

    git("checkout", "--", "VERSION")
    _write(tmp_path, ".saipen/evidence/probe.json", "{}\n")
    state = SI.dirty_state(tmp_path)
    assert state["state"] == "DIRTY_UNTRACKED"
    assert state["has_uncommitted_changes"] is False


def test_the_receipt_keeps_the_historical_artifact_as_historical(tmp_path):
    """A build report in the tree is evidence about ITS tree, not this one."""
    _versions(tmp_path)
    _write(tmp_path, ".saipen/evidence/t1619-night/release/build_report.json",
           json.dumps({"recorded_at": "2026-12-13T23:32:44Z",
                       "native_backend": "python-only",
                       "exe": {"path": "build/FastPrompter.exe",
                               "size": 71298048,
                               "sha256": "bbc1fb55" + "0" * 56}}))

    artifact = SI.artifact_identity(tmp_path)

    assert artifact["present_in_tree"] is False
    assert artifact["native_backend"] == "python-only"
    assert artifact["exe"]["size"] == 71298048
