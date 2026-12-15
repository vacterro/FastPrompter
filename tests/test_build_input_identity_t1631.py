"""SAIHANDOFF XX Wave B: production inputs are not the repository HEAD.

A documentation or evidence commit advances HEAD without changing a byte of
the artifact. A source/Rust/resource/lock change does change it. The release
receipt must therefore bind the artifact to a build-input fingerprint, and
keep the full HEAD, verification inputs and export identity separate.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import subject_identity as SI  # noqa: E402

VERSION = "0.8.76"


def _tree(root: Path) -> None:
    (root / "src" / "fastprompter").mkdir(parents=True, exist_ok=True)
    (root / "rust" / "crates" / "native").mkdir(parents=True, exist_ok=True)
    (root / "tests").mkdir(parents=True, exist_ok=True)
    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / "VERSION").write_text(VERSION + "\n", encoding="utf-8")
    (root / "FastPrompter.pyw").write_text("# entry\n", encoding="utf-8")
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "fastprompter"\nversion = "{VERSION}"\n',
        encoding="utf-8")
    (root / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    (root / "src" / "fastprompter" / "app.py").write_text("VALUE = 1\n",
                                                         encoding="utf-8")
    (root / "rust" / "Cargo.toml").write_text(
        f'[package]\nname = "native"\nversion = "{VERSION}"\n', encoding="utf-8")
    (root / "rust" / "Cargo.lock").write_text("version = 3\n", encoding="utf-8")
    (root / "rust" / "crates" / "native" / "lib.rs").write_text(
        "pub fn x() {}\n", encoding="utf-8")
    (root / "tests" / "test_app.py").write_text("def test_x(): pass\n",
                                                encoding="utf-8")
    (root / "docs" / "README.md").write_text("docs\n", encoding="utf-8")


def test_build_inputs_exclude_documentation_and_evidence(tmp_path):
    _tree(tmp_path)
    before = SI.build_input_identity(tmp_path)["fingerprint"]
    (tmp_path / "docs" / "README.md").write_text("changed docs\n",
                                                 encoding="utf-8")
    (tmp_path / ".saipen").mkdir(exist_ok=True)
    (tmp_path / ".saipen" / "STATE.md").write_text("phase: DONE\n",
                                                   encoding="utf-8")
    after = SI.build_input_identity(tmp_path)["fingerprint"]
    assert before == after, "a documentation/evidence change moved the build input"


def test_every_production_input_class_changes_the_fingerprint(tmp_path):
    _tree(tmp_path)
    baseline = SI.build_input_identity(tmp_path)["fingerprint"]
    changes = (
        ("src/fastprompter/app.py", "VALUE = 2\n"),
        ("rust/crates/native/lib.rs", "pub fn x() { 1; }\n"),
        ("rust/Cargo.lock", "version = 4\n"),
        ("VERSION", "0.8.77\n"),
        ("FastPrompter.pyw", "# changed entry\n"),
    )
    for rel, text in changes:
        _tree(tmp_path)
        (tmp_path / rel).write_text(text, encoding="utf-8")
        assert SI.build_input_identity(tmp_path)["fingerprint"] != baseline, (
            f"{rel} did not invalidate the build input")


def test_verification_inputs_move_only_when_tests_move(tmp_path):
    _tree(tmp_path)
    baseline = SI.verification_input_identity(tmp_path)["fingerprint"]
    (tmp_path / "docs" / "README.md").write_text("docs v2\n", encoding="utf-8")
    assert SI.verification_input_identity(tmp_path)["fingerprint"] == baseline
    (tmp_path / "tests" / "test_app.py").write_text("def test_y(): pass\n",
                                                    encoding="utf-8")
    assert SI.verification_input_identity(tmp_path)["fingerprint"] != baseline


def test_identity_distinguishes_head_from_build_inputs(tmp_path):
    _tree(tmp_path)
    identity = SI.build_input_identity(tmp_path)
    assert identity["scheme"] == SI.BUILD_INPUT_SCHEME
    assert identity["fingerprint"].startswith(SI.BUILD_INPUT_SCHEME + ":")
    assert identity["files"] > 0
    # No git repository here: HEAD is empty, yet the production-input identity
    # remains a real fingerprint. The receipt compares them separately.
    assert identity["head"] == ""
