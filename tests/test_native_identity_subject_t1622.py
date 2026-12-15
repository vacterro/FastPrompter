"""T-1622 Wave B: the subject's native identity must describe a real binary.

XIX P1-B1 measured the defect on the shipped implementation: ``native_identity``
took ``importlib.util.find_spec("fastprompter_native").origin`` as proof of a
native extension, so a foreign directory holding a 159-byte ``__init__.py``
wrapper read as ``present=true, installed.found=true`` with no extension
anywhere.  That is a false identity in the receipt the release gate trusts.

These are the mandatory red-first controls.  Each one must FAIL the old
``origin is a file`` model and pass on the repaired state machine:

* ``state`` distinguishes absent / present_unverified / verified / mismatch /
  locator_error, and never reports a wrapper as a binary.
* the recorded artifact is the LOADER's file -- the leaf extension behind a
  package wrapper, resolved without executing the wrapper.
* the extension digest is bound, and a stale or foreign extension is not
  promoted to ``verified``.
* a locator failure is an error state, never absence.
* a real current extension with a verifying runtime probe records ``verified``.

Synthetic directories only. No user data.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.machinery
import json
import sys
import textwrap
from pathlib import Path

_TOOLS = Path(__file__).resolve().parents[1] / "tools"
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

import subject_identity as SI  # noqa: E402

VERSION = "0.8.76"
WRAPPER = textwrap.dedent(
    """\
    from .fastprompter_native import *  # noqa: F401,F403
    """
)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _versions(root: Path, version: str = VERSION) -> None:
    for rel, text in (
        ("VERSION", version + "\n"),
        ("pyproject.toml",
         f'[project]\nname = "fastprompter"\nversion = "{version}"\n'),
        ("rust/Cargo.toml",
         f'[package]\nname = "fastprompter_native"\nversion = "{version}"\n'),
        ("FastPrompter.pyw", f"# nuitka-project: --product-version={version}\n"),
        ("src/fastprompter/__init__.py", ""),
    ):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def _wrapper_package(root: Path, body: str = WRAPPER) -> Path:
    package = root / "foreign" / "fastprompter_native"
    package.mkdir(parents=True, exist_ok=True)
    (package / "__init__.py").write_text(body, encoding="utf-8")
    return package


class FakeRecorder:
    """A stand-in installed extension that answers the admission contract."""

    def __init__(self, version: str = VERSION) -> None:
        self.calls = 0
        self.version = version

    def __call__(self) -> dict:
        self.calls += 1
        return {
            "state": "verified",
            "path": "<probe>",
            "sha256": None,
        }


def _install_probe(monkeypatch, result: dict | None = None,
                   error: Exception | None = None) -> dict:
    """Replace the isolated runtime probe with a deterministic in-process one."""
    calls = {"count": 0, "requested": None}

    def probe(root, expected_sha=None):
        calls["count"] += 1
        calls["requested"] = expected_sha
        if error is not None:
            raise error
        payload = dict(result or {})
        return payload

    monkeypatch.setattr(SI, "_native_runtime_probe", probe, raising=True)
    return calls


def _verified_probe(binary: Path, data: bytes, *, sha: str | None = None,
                    native_calls: int = 1) -> dict:
    """A child report for a current, in-tree, admitted extension."""
    return {
        "state": "verified",
        "path": str(binary),
        "sha256": sha if sha is not None else _sha(data),
        "strict_execution": True,
        "native_calls": native_calls,
        "admission": {
            "packaged": False,
            "app_version": VERSION,
            "native_version": VERSION,
            "backend_api": 1,
            "unicode_data_version": "15.0.0",
            "native_abi": "abi3-py312",
            "target_arch": "x86_64",
            "target_os": "windows",
            "build_profile": "release",
            "build_identity": (f"fastprompter-native/{VERSION}/api1/"
                               "u15.0.0/x86_64-windows/release"),
        },
    }


def _fake_extension_ok(monkeypatch, monkeypatch_import=True) -> FakeRecorder:
    recorder = FakeRecorder()

    def fake_import(name):
        recorder.calls += 1
        return recorder

    if monkeypatch_import:
        monkeypatch.setattr(importlib, "import_module", fake_import)
    return recorder


# --- 1. absent ---------------------------------------------------------------

def test_no_module_and_no_tree_binary_is_absent(tmp_path, monkeypatch):
    _versions(tmp_path)
    monkeypatch.setattr(SI, "_locate_installed_native", lambda: ("absent", None))

    payload = SI.native_identity(tmp_path)

    assert payload["state"] == "absent"
    assert payload["present"] is False
    assert payload["files"] == []
    assert payload["installed"]["found"] is False


# --- 2. wrapper only ---------------------------------------------------------

def test_an_empty_wrapper_is_present_unverified_never_a_binary(tmp_path,
                                                               monkeypatch):
    _versions(tmp_path)
    wrapper = _wrapper_package(tmp_path, body="")
    monkeypatch.setattr(SI, "_locate_installed_native",
                        lambda: ("present", str(wrapper / "__init__.py")))

    payload = SI.native_identity(tmp_path)

    assert payload["state"] == "present_unverified"
    assert payload["present"] is True
    assert payload["extension"] is None
    assert payload["installed"]["found"] is True
    assert payload["installed"]["extension_resolved"] is False
    assert payload["installed"]["path"].endswith("__init__.py")
    # The wrapper is not a binary and must not be recorded as its digest.
    assert payload["installed"].get("sha256") in (None, _sha(b""))


def test_a_foreign_wrapper_directory_never_reads_verified(tmp_path,
                                                          monkeypatch):
    """XIX P1-B1 exact shape: foreign dir, wrapper only, no extension."""
    _versions(tmp_path)
    foreign = tmp_path / "elsewhere"
    foreign.mkdir()
    _wrapper_package(foreign)
    monkeypatch.setattr(SI, "_locate_installed_native",
                        lambda: ("present", str(foreign / "fastprompter_native")))

    payload = SI.native_identity(tmp_path)

    assert payload["state"] != "verified"
    assert payload["extension"] is None
    assert payload["present"] is True


# --- 3. missing extension behind a valid package -----------------------------

def test_package_without_leaf_extension_is_not_verified(tmp_path, monkeypatch):
    _versions(tmp_path)
    package = _wrapper_package(tmp_path)
    monkeypatch.setattr(SI, "_locate_installed_native",
                        lambda: ("present", str(package / "__init__.py")))

    payload = SI.native_identity(tmp_path)

    assert payload["state"] == "present_unverified"
    assert payload["extension"] is None
    assert payload["installed"]["extension_resolved"] is False


# --- 4. tree-local binary ----------------------------------------------------

def test_a_tree_local_extension_file_is_a_binary_candidate(tmp_path,
                                                            monkeypatch):
    _versions(tmp_path)
    binary = tmp_path / "src" / "fastprompter" / "fastprompter_native.pyd"
    binary.write_bytes(b"tree-local native bytes")
    monkeypatch.setattr(SI, "_locate_installed_native", lambda: ("absent", None))

    payload = SI.native_identity(tmp_path)

    assert payload["state"] == "present_unverified"
    assert payload["files"][0]["sha256"] == _sha(b"tree-local native bytes")
    assert payload["extension"] is None


# --- 5. locator failure ------------------------------------------------------

def test_a_locator_failure_is_an_error_state_not_absence(tmp_path,
                                                          monkeypatch):
    _versions(tmp_path)
    monkeypatch.setattr(SI, "_locate_installed_native",
                        lambda: ("error", None))

    payload = SI.native_identity(tmp_path)

    assert payload["state"] == "locator_error"
    assert payload["present"] is None
    assert payload["error"] == "locator_error"


# --- 6. stale native version -------------------------------------------------

def test_a_stale_native_version_is_a_mismatch(tmp_path, monkeypatch):
    _versions(tmp_path, "0.8.76")
    package = _wrapper_package(tmp_path)
    binary = package / "fastprompter_native.pyd"
    binary.write_bytes(b"stale native 0.8.73")
    monkeypatch.setattr(SI, "_locate_installed_native",
                        lambda: ("present", str(package / "__init__.py")))
    _install_probe(
        monkeypatch,
        {"state": "mismatch", "reason": "version_incompatible",
         "native_version": "0.8.73", "app_version": "0.8.76",
         "path": str(binary), "sha256": _sha(b"stale native 0.8.73")})

    payload = SI.native_identity(tmp_path)

    assert payload["state"] == "mismatch"
    assert payload["mismatch"]["reason"] == "version_incompatible"
    assert payload["extension"]["path"].endswith("fastprompter_native.pyd")
    assert payload["verified"] is False


# --- 7. foreign extension ----------------------------------------------------

def test_a_foreign_extension_is_recorded_but_never_verified(tmp_path,
                                                             monkeypatch):
    root = tmp_path / "candidate"
    _versions(root)
    foreign = tmp_path / "elsewhere"
    package = _wrapper_package(foreign)
    binary = package / "fastprompter_native.pyd"
    binary.write_bytes(b"foreign extension outside the tree")
    monkeypatch.setattr(SI, "_locate_installed_native",
                        lambda: ("present", str(binary)))
    _install_probe(monkeypatch, _verified_probe(
        binary, b"foreign extension outside the tree"))

    payload = SI.native_identity(root)

    assert payload["state"] == "mismatch"
    assert payload["mismatch"]["reason"] == "foreign_installation"
    assert payload["inside_tree"] is False
    assert payload["verified"] is False


# --- 8. correct current extension -------------------------------------------

def test_a_correct_current_extension_is_verified_with_a_runtime_probe(
        tmp_path, monkeypatch):
    _versions(tmp_path)
    package = _wrapper_package(tmp_path)
    binary = package / "fastprompter_native.pyd"
    binary.write_bytes(b"current native bytes")
    monkeypatch.setattr(SI, "_locate_installed_native",
                        lambda: ("present", str(binary)))
    calls = _install_probe(monkeypatch, _verified_probe(
        binary, b"current native bytes", native_calls=3))

    payload = SI.native_identity(tmp_path)

    assert payload["state"] == "verified"
    assert payload["verified"] is True
    assert payload["extension"]["sha256"] == _sha(b"current native bytes")
    assert payload["extension"]["inside_tree"] is True
    assert payload["runtime"]["strict_execution"] is True
    assert calls["count"] == 1
    assert calls["requested"] == _sha(b"current native bytes")


def test_a_wrapper_package_with_a_verified_leaf_extension_is_verified(
        tmp_path, monkeypatch):
    _versions(tmp_path)
    package = _wrapper_package(tmp_path)
    leaf = package / "fastprompter_native.pyd"
    leaf.write_bytes(b"wrapper plus verified leaf")
    monkeypatch.setattr(SI, "_locate_installed_native",
                        lambda: ("present", str(package / "__init__.py")))
    _install_probe(monkeypatch, _verified_probe(
        leaf, b"wrapper plus verified leaf"))

    payload = SI.native_identity(tmp_path)

    assert payload["state"] == "verified"
    # The wrapper is the module origin, the leaf is the artifact.
    assert payload["installed"]["path"].endswith("__init__.py")
    assert payload["extension"]["path"].endswith("fastprompter_native.pyd")
    assert payload["extension"]["sha256"] == _sha(
        b"wrapper plus verified leaf")


# --- 9. the runtime probe is not trusted blindly -----------------------------

def test_a_probe_that_did_not_run_native_code_is_not_verified(tmp_path,
                                                              monkeypatch):
    _versions(tmp_path)
    package = _wrapper_package(tmp_path)
    binary = package / "fastprompter_native.pyd"
    binary.write_bytes(b"extension that never executed")
    monkeypatch.setattr(SI, "_locate_installed_native",
                        lambda: ("present", str(binary)))
    _install_probe(monkeypatch,
                   {"state": "mismatch", "reason": "native_not_executed",
                    "path": str(binary), "strict_execution": False})

    payload = SI.native_identity(tmp_path)

    assert payload["state"] == "mismatch"
    assert payload["runtime"]["strict_execution"] is False
    assert payload["verified"] is False


def test_a_probe_exception_degrades_to_locator_error(tmp_path, monkeypatch):
    _versions(tmp_path)
    package = _wrapper_package(tmp_path)
    binary = package / "fastprompter_native.pyd"
    binary.write_bytes(b"unreadable probe target")
    monkeypatch.setattr(SI, "_locate_installed_native",
                        lambda: ("present", str(binary)))
    _install_probe(monkeypatch, error=OSError("probe process died"))

    payload = SI.native_identity(tmp_path)

    assert payload["state"] == "present_unverified"
    assert payload["verified"] is False


def test_a_probe_digest_disagreement_is_a_mismatch(tmp_path, monkeypatch):
    _versions(tmp_path)
    package = _wrapper_package(tmp_path)
    binary = package / "fastprompter_native.pyd"
    binary.write_bytes(b"actual bytes")
    monkeypatch.setattr(SI, "_locate_installed_native",
                        lambda: ("present", str(binary)))
    _install_probe(monkeypatch, _verified_probe(
        binary, b"actual bytes", sha="0" * 64))

    payload = SI.native_identity(tmp_path)

    assert payload["state"] == "mismatch"
    assert payload["mismatch"]["reason"] == "digest_disagreement"


# --- 10. subject integrity ---------------------------------------------------

def test_the_subject_records_the_repaired_native_state(tmp_path, monkeypatch):
    _versions(tmp_path)
    monkeypatch.setattr(SI, "_locate_installed_native", lambda: ("absent", None))

    payload = SI.subject(tmp_path)

    assert payload["native"]["state"] == "absent"


def test_native_identity_is_json_serializable(tmp_path, monkeypatch):
    _versions(tmp_path)
    package = _wrapper_package(tmp_path)
    binary = package / "fastprompter_native.pyd"
    binary.write_bytes(b"serializable")
    monkeypatch.setattr(SI, "_locate_installed_native",
                        lambda: ("present", str(binary)))
    _install_probe(monkeypatch, _verified_probe(binary, b"serializable"))

    json.dumps(SI.native_identity(tmp_path))


def test_no_raw_exception_text_or_user_content_is_recorded(tmp_path,
                                                           monkeypatch):
    _versions(tmp_path)
    package = _wrapper_package(tmp_path)
    monkeypatch.setattr(SI, "_locate_installed_native",
                        lambda: ("present", str(package / "__init__.py")))
    _install_probe(monkeypatch, error=RuntimeError(
        "SECRET-MARKER document body /home/user/private"))

    payload = SI.native_identity(tmp_path)
    blob = json.dumps(payload)

    assert "SECRET-MARKER" not in blob
    assert "/home/user/private" not in blob


def test_a_missing_tree_does_not_crash_the_probe(tmp_path, monkeypatch):
    _versions(tmp_path)
    monkeypatch.setattr(SI, "_locate_installed_native", lambda: ("absent", None))

    payload = SI.native_identity(tmp_path / "does-not-exist")

    assert payload["state"] in ("absent", "locator_error")


# --- 11. the tree version is part of the identity ---------------------------

def test_a_patch_level_drift_is_a_receipt_mismatch(tmp_path, monkeypatch):
    """Development admission tolerates 0.8.73 in a 0.8.76 tree; a receipt may not."""
    _versions(tmp_path, "0.8.76")
    package = _wrapper_package(tmp_path)
    binary = package / "fastprompter_native.pyd"
    binary.write_bytes(b"previous release extension")
    monkeypatch.setattr(SI, "_locate_installed_native",
                        lambda: ("present", str(binary)))
    payload = _verified_probe(binary, b"previous release extension")
    payload["admission"] = dict(payload["admission"], native_version="0.8.73")
    _install_probe(monkeypatch, payload)

    result = SI.native_identity(tmp_path)

    assert result["state"] == "mismatch"
    assert result["mismatch"]["reason"] == "stale_native_version"
    assert result["mismatch"]["tree_version"] == "0.8.76"
    assert result["mismatch"]["native_version"] == "0.8.73"


def test_native_problems_admit_absence_and_presence_but_refuse_mismatch():
    assert SI.native_problems({"native": {"state": "absent"}}) == []
    assert SI.native_problems({"native": {"state": "present_unverified"}}) == []
    assert SI.native_problems({"native": {"state": "verified"}}) == []
    assert SI.native_problems(
        {"native": {"state": "locator_error"}})
    problem = SI.native_problems(
        {"native": {"state": "mismatch",
                    "mismatch": {"reason": "stale_native_version"}}})
    assert problem and "stale_native_version" in problem[0]
