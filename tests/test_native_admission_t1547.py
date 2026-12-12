"""T-1547 Wave B/C — explicit native admission and bounded diagnostics.

Wave B: a native module is admitted only when the WHOLE contract holds --
backend API, Unicode metadata checked against the running interpreter, a
compatible version, every required export, ABI, architecture, OS, a canonical
build identity, and (in a packaged application) a release profile. The
controlled module from the V14 handoff (`BACKEND_API = 1`, `__version__ =
"0.0.0"`, no `UNICODE_DATA_VERSION`) must be refused.

Wave C: invalid mode spellings and exception messages must never reach an
exported diagnostic. Collections are bounded and reason codes are a closed set.

Determinism: synthetic modules and sentinels only. No user data.
"""

from __future__ import annotations

import json
import unicodedata

import pytest

from fastprompter.core import hashtags, native_backend

SENTINEL = "SENTINEL-ADMISSION-9c1f C:\\Users\\operator\\secret.txt"


def _metadata(version: str | None = None, profile: str = "debug") -> dict:
    version = version or (native_backend._app_version() or "0.8.73")
    arch = native_backend._platform_arch()
    os_name = native_backend._platform_os()
    return {
        "__version__": version,
        "BACKEND_API": native_backend.BACKEND_API,
        "UNICODE_DATA_VERSION": unicodedata.unidata_version,
        "NATIVE_ABI": native_backend.NATIVE_ABI,
        "TARGET_ARCH": arch,
        "TARGET_OS": os_name,
        "BUILD_PROFILE": profile,
        "BUILD_IDENTITY": native_backend._expected_build_identity(
            version, unicodedata.unidata_version, arch, os_name, profile),
    }


def _fake(version: str | None = None, profile: str = "debug", **overrides):
    """A controlled module that satisfies the contract unless overridden.

    An override value of ``...`` removes the attribute entirely, which is how
    a truncated or hand-built extension looks.
    """
    values = _metadata(version=version, profile=profile)
    values.update(overrides)
    values = {key: value for key, value in values.items() if value is not ...}

    class Fake:
        pass

    for key, value in values.items():
        setattr(Fake, key, value)
    for name in native_backend.REQUIRED_NATIVE_FUNCTIONS:
        setattr(Fake, name, staticmethod(lambda *args, **kwargs: None))
    return Fake


@pytest.fixture()
def backend(monkeypatch):
    saved = (native_backend._NATIVE, native_backend._LOAD_STATE,
             native_backend._LOAD_ERROR, native_backend._LOADING_THREAD,
             native_backend._ADMISSION, native_backend._NATIVE_FILE)
    native_backend.reload_native()
    native_backend.reset_diagnostics()
    monkeypatch.delenv(native_backend.ENV, raising=False)
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: False)
    # Artifact binding (T-1553 Wave B2) has its own controls; these tests
    # exercise nominal metadata admission only.
    monkeypatch.setattr(native_backend, "_preimport_identity_error", lambda: None)
    monkeypatch.setattr(native_backend, "_postimport_identity_error",
                        lambda _module: None)
    yield monkeypatch
    (native_backend._NATIVE, native_backend._LOAD_STATE,
     native_backend._LOAD_ERROR, native_backend._LOADING_THREAD,
     native_backend._ADMISSION, native_backend._NATIVE_FILE) = saved
    native_backend.reset_diagnostics()


def _import(monkeypatch, module) -> None:
    monkeypatch.setattr("importlib.import_module", lambda _name: module)


# --- Wave B: the controlled module from the handoff is refused ------------

def test_controlled_module_without_unicode_metadata_is_rejected(backend):
    module = _fake(UNICODE_DATA_VERSION=...)
    _import(backend, module)
    assert native_backend.load_native() is None
    assert native_backend.status()["load_error"]["category"] == \
        "unicode_metadata_missing"


def test_controlled_zero_version_is_rejected(backend):
    module = _fake(version="0.0.0")
    _import(backend, module)
    assert native_backend.load_native() is None
    assert native_backend.status()["load_error"]["category"] == \
        "version_incompatible"


def test_unicode_version_is_checked_not_trusted(backend):
    module = _fake(UNICODE_DATA_VERSION="99.0.0")
    _import(backend, module)
    assert native_backend.load_native() is None
    error = native_backend.status()["load_error"]
    assert error["category"] == "unicode_data_mismatch"
    assert error["extension_unicode"] == "99.0.0"
    assert error["interpreter_unicode"] == unicodedata.unidata_version


@pytest.mark.parametrize("field,value,category", [
    ("NATIVE_ABI", "abi3-py311", "abi_mismatch"),
    ("TARGET_ARCH", "sparc64", "arch_mismatch"),
    ("TARGET_OS", "plan9", "os_mismatch"),
    ("BUILD_PROFILE", "profile", "build_profile_invalid"),
])
def test_platform_and_profile_fields_are_required(backend, field, value,
                                                  category):
    module = _fake(**{field: value})
    _import(backend, module)
    assert native_backend.load_native() is None
    assert native_backend.status()["load_error"]["category"] == category


def test_missing_export_is_rejected(backend):
    module = _fake()
    delattr(module, "decode_grid")
    _import(backend, module)
    assert native_backend.load_native() is None
    error = native_backend.status()["load_error"]
    assert error["category"] == "missing_exports"
    assert error["missing_names"] == ["decode_grid"]


def test_build_identity_must_be_canonical_and_consistent(backend):
    module = _fake()
    module.BUILD_IDENTITY = "fastprompter-native/1.2.3/api1/u0.0.0/sparc-plan9/debug"
    _import(backend, module)
    assert native_backend.load_native() is None
    assert native_backend.status()["load_error"]["category"] == \
        "build_identity_mismatch"


def test_a_legitimate_development_module_is_admitted(backend):
    module = _fake()
    _import(backend, module)
    assert native_backend.load_native() is module
    report = native_backend.status()
    assert report["native_available"] is True
    assert report["admission"]["packaged"] is False
    assert report["admission"]["build_profile"] == "debug"
    assert json.dumps(report, sort_keys=True)


def test_packaged_release_requires_a_release_profile(backend, monkeypatch):
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: True)
    module = _fake(profile="debug")
    _import(backend, module)
    assert native_backend.load_native() is None
    assert native_backend.status()["load_error"]["category"] == \
        "release_profile_required"


def test_packaged_release_requires_the_exact_app_version(backend, monkeypatch):
    app_version = native_backend._app_version()
    if not app_version:
        pytest.skip("no independent application version to compare against")
    major, minor, patch = app_version.split(".")
    other = f"{major}.{minor}.{int(patch) + 1}"
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: True)
    _import(backend, _fake(version=other, profile="release"))
    assert native_backend.load_native() is None
    error = native_backend.status()["load_error"]
    assert error["category"] == "version_incompatible"
    assert error["required"] == "exact"


def test_packaged_release_module_is_admitted(backend, monkeypatch):
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: True)
    _import(backend, _fake(profile="release"))
    assert native_backend.load_native() is not None
    assert native_backend.status()["admission"]["packaged"] is True


# --- Wave B: mode-specific consequences ----------------------------------

def test_strict_rust_rejects_an_incompatible_module(backend):
    _import(backend, _fake(BACKEND_API=999))
    backend.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeBackendUnavailable):
        hashtags.extract_tags("#todo")


def test_rust_mode_falls_back_from_an_incompatible_module(backend):
    _import(backend, _fake(BACKEND_API=999))
    backend.setenv(native_backend.ENV, "rust")
    assert hashtags.extract_tags("#todo") == ["todo"]
    fallbacks = native_backend.status()["fallbacks"]
    assert fallbacks and fallbacks[0]["category"] == "api_mismatch"
    assert "SENTINEL" not in json.dumps(fallbacks)


def test_python_mode_never_imports_the_module(backend, monkeypatch):
    def explode(_name):
        raise AssertionError("python mode must not import the native module")

    monkeypatch.setattr("importlib.import_module", explode)
    backend.setenv(native_backend.ENV, "python")
    assert hashtags.extract_tags("#todo") == ["todo"]
    assert native_backend.load_state() == native_backend.UNLOADED


def test_provenance_digest_is_opt_in(backend):
    _import(backend, _fake())
    assert native_backend.load_native() is not None
    assert "provenance" not in native_backend.status()
    report = native_backend.status(provenance=True)
    assert report["provenance"]["native_file_sha256"] is None


# --- Wave C: bounded, reason-coded diagnostics ---------------------------

def test_invalid_mode_spelling_never_reaches_diagnostics(backend):
    backend.setenv(native_backend.ENV, SENTINEL)
    assert hashtags.extract_tags("#todo") == ["todo"]
    report = native_backend.status()
    exported = json.dumps(report, ensure_ascii=False, sort_keys=True)
    assert SENTINEL not in exported
    assert report["requested_mode"] is None
    assert report["requested_mode_reason"] == "non_token"
    assert report["mode"] == "python"


def test_invalid_mode_collection_is_bounded(backend):
    for index in range(40):
        native_backend.set_mode(f"unknown_mode_{index}")
        hashtags.extract_tags("#todo")
    native_backend.set_mode("x" * 80)
    hashtags.extract_tags("#todo")
    report = native_backend.status()
    assert len(report["invalid_modes"]) <= native_backend.MAX_INVALID_MODE_CODES
    assert set(report["invalid_modes"]) == {"unknown", "too_long"}
    assert report["invalid_mode_total"] >= 41
    assert all(isinstance(count, int) for count in report["invalid_modes"].values())


def test_exception_message_length_and_digest_are_not_exported(backend):
    module = _fake()

    def boom(_text):
        raise RuntimeError(SENTINEL)

    module.extract_tags = staticmethod(boom)
    _import(backend, module)
    backend.setenv(native_backend.ENV, "rust")
    assert hashtags.extract_tags("#todo") == ["todo"]
    record = native_backend.status()["fallbacks"][0]
    assert record["category"] == "native_error"
    assert record["exception"] == "RuntimeError"
    assert "detail_sha256" not in record
    assert "detail_length" not in record
    assert SENTINEL not in json.dumps(record, ensure_ascii=False)


def test_load_error_record_is_privacy_safe(backend):
    def failing_import(_name):
        raise RuntimeError(SENTINEL)

    backend.setattr("importlib.import_module", failing_import)
    assert native_backend.load_native() is None
    record = native_backend.status()["load_error"]
    assert record == {"category": "import_error", "exception": "RuntimeError"}
    assert SENTINEL not in json.dumps(native_backend.status(), ensure_ascii=False)


def test_api_mismatch_never_trusts_repr(backend):
    class Leaky:
        def __repr__(self):
            return "<" + SENTINEL + ">"

    _import(backend, _fake(BACKEND_API=Leaky()))
    assert native_backend.load_native() is None
    record = native_backend.status()["load_error"]
    assert record["category"] == "api_mismatch"
    assert record["observed_type"] == "Leaky"
    assert "observed" not in record
    assert SENTINEL not in json.dumps(native_backend.status())
