"""T-1553 Wave B2 — exact packaged artifact admission.

The nominal BUILD_IDENTITY repeats across every build of one version. These
controls prove the build manifest adds a real chain: product/toolchain/ABI
facts are checked against the independent runtime, the artifact bytes are
compared to the manifest digest BEFORE import, and the file the loader used
is re-checked after import. The generator's source fingerprint is a RED/GREEN
control against stale build inputs.

Synthetic artifacts and source trees only. No user data.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import unicodedata
from pathlib import Path

import pytest

from fastprompter.core import hashtags, native_backend

ROOT = Path(__file__).resolve().parents[1]
PRODUCT_VERSION = "0.8.73"
TOOLCHAIN = {
    "rustc": "1.97.1",
    "commit": "c" * 40,
    "host": "x86_64-pc-windows-msvc",
    "channel": "stable",
}
TOOLCHAIN_ID = native_backend.toolchain_identity_id(TOOLCHAIN)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _manifest(binary: Path, **overrides) -> dict:
    data = {
        "schema_version": 1,
        "generated_by": "tools/gen_native_build_identity.py",
        "build_provenance": "artifact_reported",
        "product_version": PRODUCT_VERSION,
        "native_version": PRODUCT_VERSION,
        "backend_api": native_backend.BACKEND_API,
        "unicode_data_version": unicodedata.unidata_version,
        "native_abi": native_backend.NATIVE_ABI,
        "target_arch": native_backend._platform_arch(),
        "target_os": native_backend._platform_os(),
        "build_profile": "release",
        "native_module": native_backend.NATIVE_MODULE,
        "native_artifact_sha256": _sha(binary.read_bytes()),
        "rust_sources_sha256": "a" * 64,
        "cargo_lock_sha256": "b" * 64,
        "toolchain": dict(TOOLCHAIN),
        "toolchain_id": TOOLCHAIN_ID,
        "python_binding": {
            "name": "pyo3",
            "version": "0.30.1",
            "abi": native_backend.NATIVE_ABI,
        },
    }
    data.update(overrides)
    return data


def _fake_module(binary: Path):
    values = {
        "__version__": PRODUCT_VERSION,
        "__file__": str(binary),
        "__name__": native_backend.NATIVE_MODULE,
        "BACKEND_API": native_backend.BACKEND_API,
        "UNICODE_DATA_VERSION": unicodedata.unidata_version,
        "NATIVE_ABI": native_backend.NATIVE_ABI,
        "TARGET_ARCH": native_backend._platform_arch(),
        "TARGET_OS": native_backend._platform_os(),
        "BUILD_PROFILE": "release",
        "BUILD_IDENTITY": native_backend._expected_build_identity(
            PRODUCT_VERSION, unicodedata.unidata_version,
            native_backend._platform_arch(), native_backend._platform_os(),
            "release"),
    }

    class Fake:
        pass

    for key, value in values.items():
        setattr(Fake, key, value)
    for name in native_backend.REQUIRED_NATIVE_FUNCTIONS:
        setattr(Fake, name, staticmethod(lambda *args, **kwargs: None))
    # The provenance export is a REQUIRED function too, so install it after
    # the loop that fills every required name with a placeholder.
    setattr(Fake, "native_build_provenance", staticmethod(
        lambda: ("a" * 64, "b" * 64, TOOLCHAIN_ID, "release")))
    return Fake


class Identity:
    def __init__(self, tmp_path: Path):
        self.binary = tmp_path / "fastprompter_native.pyd"
        self.binary.write_bytes(b"native artifact bytes")
        self.path = tmp_path / "_native_build_identity.json"
        self.write(_manifest(self.binary))

    def write(self, data: dict) -> None:
        self.path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture()
def identity(tmp_path, monkeypatch):
    saved = (native_backend._NATIVE, native_backend._LOAD_STATE,
             native_backend._LOAD_ERROR, native_backend._LOADING_THREAD,
             native_backend._ADMISSION, native_backend._NATIVE_FILE)
    native_backend.reload_native()
    native_backend.reset_diagnostics()
    monkeypatch.delenv(native_backend.ENV, raising=False)
    state = Identity(tmp_path)
    monkeypatch.setattr(native_backend, "_identity_manifest_path",
                        lambda: state.path)
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: True)
    monkeypatch.setattr(native_backend, "_app_version",
                        lambda: PRODUCT_VERSION)
    monkeypatch.setattr(native_backend, "_locate_native_binary",
                        lambda: state.binary)
    yield state
    (native_backend._NATIVE, native_backend._LOAD_STATE,
     native_backend._LOAD_ERROR, native_backend._LOADING_THREAD,
     native_backend._ADMISSION, native_backend._NATIVE_FILE) = saved
    native_backend.reset_diagnostics()


def _verify(binary: Path, app_version: str | None = PRODUCT_VERSION):
    return native_backend._verify_packaged_identity(
        app_version=app_version, binary_path=binary)


# --- the manifest binds the artifact and independent facts ---------------

def test_a_valid_manifest_and_artifact_are_accepted(identity):
    manifest, error = _verify(identity.binary)
    assert error is None
    assert manifest["native_artifact_sha256"] == _sha(
        identity.binary.read_bytes())


def test_changed_artifact_bytes_are_refused(identity):
    identity.binary.write_bytes(b"swapped native bytes")
    _manifest_data, error = _verify(identity.binary)
    assert error["category"] == "native_digest_mismatch"
    assert "native_artifact_sha256" not in error


def test_missing_manifest_fails_closed(identity, monkeypatch):
    missing = identity.path.with_name("absent.json")
    monkeypatch.setattr(native_backend, "_identity_manifest_path",
                        lambda: missing)
    _manifest_data, error = _verify(identity.binary)
    assert error["category"] == "native_identity_missing"


def test_missing_independent_version_fails_closed(identity):
    _manifest_data, error = _verify(identity.binary, app_version=None)
    assert error["category"] == "application_version_missing"


def test_manifest_carries_the_packaged_product_version(identity):
    assert native_backend._manifest_product_version() == PRODUCT_VERSION


def test_manifest_product_version_is_bounded(identity):
    identity.write(_manifest(identity.binary, product_version="SENTINEL-1553"))
    assert native_backend._manifest_product_version() is None


@pytest.mark.parametrize("field,value", [
    ("product_version", "0.8.72"),
    ("native_version", "0.8.72"),
    ("backend_api", 2),
    ("unicode_data_version", "99.0.0"),
    ("native_abi", "abi3-py311"),
    ("target_arch", "sparc64"),
    ("target_os", "plan9"),
    ("build_profile", "debug"),
    ("native_module", "other_module"),
])
def test_nominal_facts_must_match_the_runtime(identity, field, value):
    identity.write(_manifest(identity.binary, **{field: value}))
    _manifest_data, error = _verify(identity.binary)
    assert error["category"] == "native_identity_mismatch"
    assert error["field"] == field


@pytest.mark.parametrize("field", [
    "native_artifact_sha256", "rust_sources_sha256", "cargo_lock_sha256",
])
def test_build_identity_digests_must_be_hex64(identity, field):
    identity.write(_manifest(identity.binary, **{field: "not-a-digest"}))
    _manifest_data, error = _verify(identity.binary)
    assert error["category"] == "native_identity_invalid"
    assert error["field"] == field


def test_build_inputs_must_be_present(identity):
    identity.write(_manifest(identity.binary, toolchain=None))
    _manifest_data, error = _verify(identity.binary)
    assert error["category"] == "native_identity_invalid"
    assert error["field"] == "build_inputs"


# --- pre-import refusal and post-import confirmation ---------------------

def test_a_digest_mismatch_never_executes_the_extension(identity,
                                                        monkeypatch):
    identity.binary.write_bytes(b"tampered before import")
    imported = []
    monkeypatch.setattr(
        "importlib.import_module",
        lambda name: imported.append(name) or _fake_module(identity.binary))
    assert native_backend.load_native() is None
    assert imported == []
    assert native_backend.status()["load_error"]["category"] == \
        "native_digest_mismatch"


def test_the_verified_chain_admits_the_loaded_file(identity, monkeypatch):
    module = _fake_module(identity.binary)
    monkeypatch.setattr("importlib.import_module", lambda _name: module)
    monkeypatch.setattr(native_backend, "_extension_file",
                        lambda loaded: str(loaded.__file__))
    assert native_backend.load_native() is module
    report = native_backend.status()
    assert report["admission"]["artifact_identity"] == "verified"


def test_a_python_only_packaged_build_keeps_the_python_route(identity,
                                                             monkeypatch):
    monkeypatch.setattr(native_backend, "_locate_native_binary",
                        lambda: None)

    def absent(_name):
        raise ImportError("no native extension in this build")

    monkeypatch.setattr("importlib.import_module", absent)
    assert native_backend.load_native() is None
    monkeypatch.setenv(native_backend.ENV, "rust")
    assert hashtags.extract_tags("#todo") == ["todo"]
    assert native_backend.status()["fallbacks"][0]["category"] == \
        "import_error"


def test_loaded_artifact_provenance_must_match_the_manifest(identity,
                                                            monkeypatch):
    module = _fake_module(identity.binary)
    monkeypatch.setattr(native_backend, "_extension_file",
                        lambda loaded: str(loaded.__file__))
    assert native_backend._postimport_identity_error(module) is None


def test_missing_embedded_provenance_is_refused(identity, monkeypatch):
    module = _fake_module(identity.binary)
    delattr(module, "native_build_provenance")
    monkeypatch.setattr(native_backend, "_extension_file",
                        lambda loaded: str(loaded.__file__))
    error = native_backend._postimport_identity_error(module)
    assert error["category"] == "native_provenance_missing"


def test_stale_embedded_provenance_is_refused(identity, monkeypatch):
    module = _fake_module(identity.binary)
    module.native_build_provenance = staticmethod(
        lambda: ("f" * 64, "b" * 64, TOOLCHAIN_ID, "release"))
    monkeypatch.setattr(native_backend, "_extension_file",
                        lambda loaded: str(loaded.__file__))
    error = native_backend._postimport_identity_error(module)
    assert error["category"] == "native_provenance_mismatch"


def test_development_admission_does_not_require_the_manifest(identity,
                                                             monkeypatch):
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: False)
    monkeypatch.setattr(native_backend, "_identity_manifest_path",
                        lambda: identity.path.with_name("absent.json"))
    module = _fake_module(identity.binary)
    module.BUILD_PROFILE = "debug"
    module.BUILD_IDENTITY = native_backend._expected_build_identity(
        PRODUCT_VERSION, unicodedata.unidata_version,
        native_backend._platform_arch(), native_backend._platform_os(),
        "debug")
    monkeypatch.setattr("importlib.import_module", lambda _name: module)
    assert native_backend.load_native() is module
    assert native_backend.status()["admission"]["artifact_identity"] == \
        "development"


# --- the generator's source fingerprint is a drift control --------------

def _tool():
    path = ROOT / "tools" / "gen_native_build_identity.py"
    spec = importlib.util.spec_from_file_location(
        "gen_native_build_identity_t1553", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _spec_stub(provenance: dict | None) -> dict:
    spec = {
        "product_version": PRODUCT_VERSION,
        "native_version": PRODUCT_VERSION,
        "backend_api": native_backend.BACKEND_API,
        "unicode_data_version": unicodedata.unidata_version,
        "native_abi": native_backend.NATIVE_ABI,
        "target_arch": native_backend._platform_arch(),
        "target_os": native_backend._platform_os(),
        "build_profile": "release",
        "native_module": native_backend.NATIVE_MODULE,
        "native_artifact_sha256": "a" * 64,
    }
    if provenance is not None:
        spec["provenance"] = provenance
    return spec


def _provenance(tool, rust_root: Path, toolchain: dict, *,
                source_sha: str | None = None,
                cargo_sha: str | None = None,
                toolchain_id: str | None = None) -> dict:
    return {
        "source_sha256": source_sha or tool.rust_source_fingerprint(rust_root),
        "cargo_lock_sha256": cargo_sha or tool.cargo_lock_digest(rust_root),
        "toolchain_id": toolchain_id or native_backend.toolchain_identity_id(
            toolchain),
        "profile": "release",
    }


def _rust_tree(root: Path) -> None:
    (root / "crates" / "x" / "src").mkdir(parents=True)
    (root / "Cargo.toml").write_text("[workspace]\n", encoding="utf-8")
    (root / "Cargo.lock").write_text(
        '[[package]]\nname = "pyo3"\nversion = "0.30.1"\n',
        encoding="utf-8")
    (root / "crates" / "x" / "Cargo.toml").write_text(
        "[package]\nname = \"x\"\n", encoding="utf-8")
    (root / "crates" / "x" / "src" / "lib.rs").write_text(
        "pub fn f() {}\n", encoding="utf-8")


def test_stale_artifact_is_refused_and_a_rebuilt_one_is_accepted(tmp_path):
    tool = _tool()
    rust_root = tmp_path / "rust"
    _rust_tree(rust_root)
    toolchain = {"rustc": "1.97.1", "commit": "c" * 40,
                 "host": "x86_64-pc-windows-msvc", "channel": "stable"}

    first = tool.build_manifest(
        spec=_spec_stub(_provenance(tool, rust_root, toolchain)),
        rust_root=rust_root, toolchain=toolchain)
    assert first["build_provenance"] == "artifact_reported"
    assert first["python_binding"]["version"] == "0.30.1"

    # A1/A2: source B on disk, artifact still reports source A -> refuse.
    (rust_root / "crates" / "x" / "src" / "lib.rs").write_text(
        "pub fn f() { }\n", encoding="utf-8")
    with pytest.raises(tool.IdentityRefused) as caught:
        tool.build_manifest(
            spec=_spec_stub(_provenance(
                tool, rust_root, toolchain,
                source_sha=first["rust_sources_sha256"])),
            rust_root=rust_root, toolchain=toolchain)
    assert caught.value.code == "STALE_ARTIFACT"

    # A6/A7: a rebuild embeds the new source identity -> accepted.
    rebuilt = tool.build_manifest(
        spec=_spec_stub(_provenance(tool, rust_root, toolchain)),
        rust_root=rust_root, toolchain=toolchain)
    assert rebuilt["rust_sources_sha256"] != first["rust_sources_sha256"]

    # A8/A9: Cargo.lock changed without recompiling -> refuse.
    old_cargo = rebuilt["cargo_lock_sha256"]
    (rust_root / "Cargo.lock").write_text(
        '[[package]]\nname = "pyo3"\nversion = "0.31.0"\n',
        encoding="utf-8")
    with pytest.raises(tool.IdentityRefused) as caught:
        tool.build_manifest(
            spec=_spec_stub(_provenance(
                tool, rust_root, toolchain, cargo_sha=old_cargo)),
            rust_root=rust_root, toolchain=toolchain)
    assert caught.value.code == "STALE_CARGO_LOCK"

    # Toolchain drift without rebuilding -> refuse.
    other = dict(toolchain, rustc="1.98.0")
    with pytest.raises(tool.IdentityRefused) as caught:
        tool.build_manifest(
            spec=_spec_stub(_provenance(
                tool, rust_root, toolchain,
                toolchain_id=native_backend.toolchain_identity_id(other))),
            rust_root=rust_root, toolchain=toolchain)
    assert caught.value.code == "TOOLCHAIN_MISMATCH"

    # An artifact built without the wrapper carries no provenance -> refuse.
    with pytest.raises(tool.IdentityRefused) as caught:
        tool.build_manifest(
            spec=_spec_stub(None), rust_root=rust_root, toolchain=toolchain)
    assert caught.value.code == "NATIVE_PROVENANCE_MISSING"
