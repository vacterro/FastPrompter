"""T-1623 Wave C: an export receipt must describe the bytes it archived.

XIX P1-C1 measured the ordering defect: ``build`` wrote the ZIP and only then
sampled the subject (HEAD, dirty class, version surfaces, native identity), so
a source mutation during the export could produce an archive of state A with a
receipt claiming state B.  These controls drive the two required outcomes with
deterministic barriers -- never sleeps:

* a mutation between the member write and the post-write verification is
  REFUSED, and the partial archive is removed;
* a mutation between the subject samples (a commit, a version edit, a native
  swap) is REFUSED with the drifting field named;
* an untouched tree exports coherently and its receipt's git facts come from
  the same subject that binds the fingerprint.

Synthetic trees only.  No user data.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest

_TOOLS = Path(__file__).resolve().parents[1] / "tools"
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

import subject_identity as SI  # noqa: E402

from tools import build_audit_export as EXP  # noqa: E402

VERSION = "0.8.76"


def _write(root, rel, text):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True,
                   capture_output=True)


def _tree(root, version=VERSION):
    """A small but contract-complete audit tree.

    The privacy contract needs a classification file, an exclude file and the
    project audit contract; the exporter needs the two docs the DELTA_RECEIPT
    names.  Everything here is synthetic.
    """
    _write(root, "VERSION", version + "\n")
    _write(root, "pyproject.toml",
           f'[project]\nname = "fastprompter"\nversion = "{version}"\n')
    _write(root, "rust/Cargo.toml",
           f'[package]\nname = "fastprompter_native"\nversion = "{version}"\n')
    _write(root, "FastPrompter.pyw",
           f"# nuitka-project: --product-version={version}\n")
    _write(root, "src/fastprompter/__init__.py", "")
    _write(root, "docs/testing/Test-Cost-Report.md", "# Test cost\n")
    _write(root, "docs/testing/Test-Tiers-and-Cost-Policy.md", "# Tiers\n")
    _write(root, ".audapack/audit.json", json.dumps({
        "schema_version": 1,
        "evidence_contracts": [{
            "name": "delta-receipt-required-docs",
            "version": 1,
            "paths": ["docs/testing/Test-Cost-Report.md",
                      "docs/testing/Test-Tiers-and-Cost-Policy.md"],
        }],
    }))
    _write(root, ".saipen/PRIVACY_CLASSIFICATION.json", json.dumps({
        "entries": [{
            "path": "private/operator.db",
            "exclude_from_audit_export": True,
            "preserve": True,
        }],
    }))
    _write(root, ".saipen/AUDAPACK_EXCLUDE.txt", "private/operator.db\n")
    _write(root, "private/operator.db", "not really a database\n")
    receipt_dir = root / ".saipen" / "evidence" / "t1524"
    receipt_dir.mkdir(parents=True, exist_ok=True)
    (receipt_dir / "DELTA_RECEIPT.json").write_text(json.dumps({
        "items": ["docs/testing/Test-Cost-Report.md",
                  "docs/testing/Test-Tiers-and-Cost-Policy.md"],
    }), encoding="utf-8")
    _write(root, "src/fastprompter/core/thing.py", "VALUE = 1\n")
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "audit@example.invalid")
    _git(root, "config", "user.name", "audit")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "candidate")


@pytest.fixture()
def tree(tmp_path, monkeypatch):
    root = tmp_path / "candidate"
    root.mkdir()
    _tree(root)
    SI.record(root)
    # The native probe would otherwise inspect this machine's installed
    # extension instead of the synthetic tree.
    monkeypatch.setattr(SI, "_locate_installed_native", lambda: ("absent", None))
    return root


def _export(root, out, barrier=None, allow_noncanonical=False):
    return EXP.build(root, out, allow_noncanonical=allow_noncanonical,
                     barrier=barrier)


# --- baseline ---------------------------------------------------------------

def test_an_untouched_tree_exports_coherently(tree, tmp_path):
    out = tmp_path / "audit.zip"

    payload = _export(tree, out)

    assert payload["verdict"] == "PASS"
    assert out.is_file()
    subject = payload["subject"]
    head = subprocess.run(["git", "-C", str(tree), "rev-parse", "HEAD"],
                          capture_output=True, text=True,
                          check=True).stdout.strip()
    assert subject["git"]["head"] == head
    assert payload["source"]["git_head"] == head
    # git facts come from the subject, never from a second sampling pass
    assert payload["source"]["git_facts_from"] == "subject"
    assert subject["fingerprint"]["sha256"]
    assert subject["fingerprint"]["members"] == payload["archive"]["members"]


def test_the_receipt_fingerprint_is_recomputable_from_the_archive(tree,
                                                                  tmp_path):
    out = tmp_path / "audit.zip"
    payload = _export(tree, out)

    import zipfile

    archived = []
    with zipfile.ZipFile(out) as bundle:
        for info in bundle.infolist():
            if info.is_dir():
                continue
            data = bundle.read(info)
            archived.append((info.filename,
                             hashlib.sha256(data).hexdigest()))

    assert SI.source_fingerprint(archived) == \
        payload["subject"]["fingerprint"]["sha256"]


# --- 1. mutation during the archive write -----------------------------------

def test_a_source_mutation_during_the_write_is_refused(tree, tmp_path):
    out = tmp_path / "audit.zip"
    target = tree / "src" / "fastprompter" / "core" / "thing.py"

    def barrier(point):
        if point == "after_write":
            target.write_text("VALUE = 2  # mutated mid-export\n",
                              encoding="utf-8")

    with pytest.raises(RuntimeError) as caught:
        _export(tree, out, barrier=barrier)

    assert "changed while the archive was being written" in str(caught.value)
    assert not out.exists()
    assert not out.with_name(out.name + ".partial").exists()


def test_a_vanished_member_is_refused(tree, tmp_path):
    out = tmp_path / "audit.zip"
    target = tree / "src" / "fastprompter" / "core" / "thing.py"

    def barrier(point):
        if point == "after_write":
            target.unlink()

    with pytest.raises(RuntimeError) as caught:
        _export(tree, out, barrier=barrier)

    assert "unreadable after archive write" in str(caught.value)
    assert not out.exists()


# --- 2. mutation between the subject samples --------------------------------

def test_a_commit_during_the_export_is_refused(tree, tmp_path):
    out = tmp_path / "audit.zip"

    def barrier(point):
        if point == "after_verify":
            _write(tree, "tools/late.py", "x = 1\n")
            _git(tree, "add", "-A")
            _git(tree, "commit", "-q", "-m", "mutated during export")

    with pytest.raises(RuntimeError) as caught:
        _export(tree, out, barrier=barrier)

    assert "cannot describe one snapshot" in str(caught.value)
    assert "git" in str(caught.value)
    assert not out.exists()


def test_a_version_edit_during_the_export_is_refused(tree, tmp_path):
    out = tmp_path / "audit.zip"

    def barrier(point):
        if point == "after_verify":
            _write(tree, "VERSION", "0.8.77\n")

    with pytest.raises(RuntimeError) as caught:
        _export(tree, out, barrier=barrier)

    assert "cannot describe one snapshot" in str(caught.value)
    assert "versions" in str(caught.value)
    assert not out.exists()


def test_an_untracked_evidence_write_is_allowed_but_still_coherent(tree,
                                                                   tmp_path):
    """Untracked .saipen writes are the sanctioned case; they must not fail
    the export, and the receipt's dirty class must be the sampled one."""
    out = tmp_path / "audit.zip"

    def barrier(point):
        if point == "after_verify":
            _write(tree, ".saipen/evidence/note.txt", "new evidence\n")

    payload = _export(tree, out, barrier=barrier)

    assert payload["verdict"] == "PASS"
    assert payload["subject"]["dirty"]["state"] == "DIRTY_UNTRACKED"


# --- 3. native identity is part of the subject ------------------------------

def test_a_native_mismatch_fails_the_export(tree, tmp_path, monkeypatch):
    out = tmp_path / "audit.zip"
    monkeypatch.setattr(SI, "native_identity", lambda root: {
        "state": "mismatch", "present": True, "files": [],
        "installed": {"found": True},
        "extension": None, "verified": False,
        "mismatch": {"reason": "stale_native_version"},
        "runtime": None, "inside_tree": True,
    })

    with pytest.raises(RuntimeError) as caught:
        _export(tree, out)

    assert "stale_native_version" in str(caught.value)
    assert not out.exists()


def test_native_absence_is_admitted(tree, tmp_path):
    out = tmp_path / "audit.zip"

    payload = _export(tree, out)

    assert payload["verdict"] == "PASS"
    assert payload["subject"]["native"]["state"] == "absent"


# --- 4. the diagnostic override stays labelled ------------------------------

def test_coherence_is_not_overridable_by_the_diagnostic_flag(tree, tmp_path):
    """``--allow-noncanonical`` admits a noncanonical SUBJECT, not an
    incoherent snapshot: bytes that changed mid-export describe no state."""
    out = tmp_path / "audit.zip"

    def barrier(point):
        if point == "after_verify":
            _write(tree, "VERSION", "0.8.77\n")

    with pytest.raises(RuntimeError) as caught:
        _export(tree, out, barrier=barrier, allow_noncanonical=True)

    assert "cannot describe one snapshot" in str(caught.value)
    assert not out.exists()


def test_the_override_marks_a_stable_but_noncanonical_tree(tree, tmp_path):
    """A dirty tracked tree is a diagnostic export, clearly labelled."""
    out = tmp_path / "audit.zip"
    _write(tree, "src/fastprompter/core/thing.py", "VALUE = 9\n")

    payload = _export(tree, out, allow_noncanonical=True)

    assert payload["verdict"] == "DIAGNOSTIC_NONCANONICAL"
    assert payload["source_review_ready"] is False
    assert payload["canonical"]["override_used"] is True
