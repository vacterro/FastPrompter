"""T-1553 Wave B1/C — packaged admission fails closed; metadata stays bounded.

Wave B1 (RED before this change): ``_validate_native`` compared the module
version only when ``_app_version()`` returned a value, so a packaged module
advertising ``0.0.0`` with otherwise valid metadata was ADMITTED when the
independent product version was unavailable. Packaged admission now fails
closed; a source checkout keeps an explicit development tolerance.

Wave C: every value a native module supplies for itself is re-derived through
a closed validator before it may appear in a failure record, an admission
snapshot or a status report. The synthetic sentinel must never be exported,
including a private marker placed in ``UNICODE_DATA_VERSION``, an exception
class name or an incompatible ``BACKEND_API``.

Synthetic modules and sentinels only. No user data.
"""

from __future__ import annotations

import json
import unicodedata

import pytest

from fastprompter.core import hashtags, native_backend

SENTINEL = "SENTINEL-1553 C:\\Users\\operator\\private-marker.txt"


def _metadata(version: str = "0.8.73", profile: str = "debug") -> dict:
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


def _fake(version: str = "0.8.73", profile: str = "debug", **overrides):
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
    yield monkeypatch
    (native_backend._NATIVE, native_backend._LOAD_STATE,
     native_backend._LOAD_ERROR, native_backend._LOADING_THREAD,
     native_backend._ADMISSION, native_backend._NATIVE_FILE) = saved
    native_backend.reset_diagnostics()


def _import(monkeypatch, module) -> None:
    monkeypatch.setattr("importlib.import_module", lambda _name: module)


def _exported() -> str:
    return json.dumps(native_backend.status(), ensure_ascii=False,
                      sort_keys=True)


# --- Wave B1: packaged admission fails closed ----------------------------

def test_packaged_module_without_independent_version_is_rejected(backend,
                                                                 monkeypatch):
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: True)
    monkeypatch.setattr(native_backend, "_app_version", lambda: None)
    _import(backend, _fake(profile="release"))
    assert native_backend.load_native() is None
    error = native_backend.status()["load_error"]
    assert error["category"] == "application_version_missing"
    assert SENTINEL not in json.dumps(error)


def test_development_module_without_independent_version_is_explicitly_kept(
        backend, monkeypatch):
    monkeypatch.setattr(native_backend, "_app_version", lambda: None)
    module = _fake()
    _import(backend, module)
    assert native_backend.load_native() is module
    admission = native_backend.status()["admission"]
    assert admission["packaged"] is False
    assert admission["app_version"] is None


def test_packaged_missing_version_refusal_precedes_profile_admission(
        backend, monkeypatch):
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: True)
    monkeypatch.setattr(native_backend, "_app_version", lambda: None)
    _import(backend, _fake(profile="debug"))
    native_backend.load_native()
    # The first refusal is the missing independent identity, not a profile
    # drift that would hide it behind a later check.
    assert native_backend.status()["load_error"]["category"] == \
        "application_version_missing"


# --- Wave C: closed metadata validators ---------------------------------

def test_unicode_mismatch_never_exports_an_arbitrary_marker(backend):
    _import(backend, _fake(UNICODE_DATA_VERSION=SENTINEL))
    assert native_backend.load_native() is None
    error = native_backend.status()["load_error"]
    assert error["category"] == "unicode_data_mismatch"
    assert "extension_unicode" not in error
    assert error["extension_unicode_shape"] == "too_long"
    assert error["interpreter_unicode"] == unicodedata.unidata_version
    assert SENTINEL not in _exported()


def test_version_shaped_unicode_value_stays_bounded(backend):
    _import(backend, _fake(UNICODE_DATA_VERSION="99.0.0"))
    assert native_backend.load_native() is None
    error = native_backend.status()["load_error"]
    assert error["extension_unicode"] == "99.0.0"
    assert "extension_unicode_shape" not in error


def test_unicode_shape_labels_are_a_closed_set(backend):
    cases = {
        "": ("unicode_metadata_missing", None),
        "x" * 80: ("unicode_data_mismatch", "too_long"),
        "15.0.0.0.0.0": ("unicode_data_mismatch", "not_version"),
        "15.x": ("unicode_data_mismatch", "not_version"),
        42: ("unicode_metadata_missing", None),
    }
    holder = {}
    backend.setattr("importlib.import_module", lambda _name: holder["module"])
    for value, (category, shape) in cases.items():
        native_backend.reload_native()
        holder["module"] = _fake(UNICODE_DATA_VERSION=value)
        assert native_backend.load_native() is None
        error = native_backend.status()["load_error"]
        assert error["category"] == category
        if shape is not None:
            assert error["extension_unicode_shape"] == shape


def test_admission_snapshot_never_exports_raw_module_metadata(backend):
    class Raw:
        pass

    Raw.__version__ = SENTINEL
    Raw.UNICODE_DATA_VERSION = SENTINEL
    Raw.BACKEND_API = SENTINEL
    Raw.NATIVE_ABI = SENTINEL
    Raw.TARGET_ARCH = SENTINEL
    Raw.TARGET_OS = SENTINEL
    Raw.BUILD_PROFILE = SENTINEL
    Raw.BUILD_IDENTITY = SENTINEL
    snapshot = native_backend._admission_snapshot(Raw)
    exported = json.dumps(snapshot, ensure_ascii=False, sort_keys=True)
    assert SENTINEL not in exported
    for field in ("native_version", "backend_api", "unicode_data_version",
                  "native_abi", "target_arch", "target_os",
                  "build_profile", "build_identity"):
        assert snapshot[field] == "invalid", field


def test_status_reads_the_admission_snapshot_not_the_live_module(backend):
    class Raw:
        __version__ = SENTINEL
        UNICODE_DATA_VERSION = SENTINEL

    native_backend._NATIVE = Raw
    native_backend._LOAD_STATE = native_backend.LOADED
    native_backend._ADMISSION = {
        "packaged": False,
        "app_version": "0.8.73",
        "native_version": "0.8.73",
        "backend_api": 1,
        "unicode_data_version": unicodedata.unidata_version,
        "native_abi": native_backend.NATIVE_ABI,
        "target_arch": "x86_64",
        "target_os": "windows",
        "build_profile": "release",
        "build_identity": "validated",
    }
    report = native_backend.status()
    assert report["native_version"] == "0.8.73"
    assert report["unicode_data_version"] == unicodedata.unidata_version
    assert SENTINEL not in json.dumps(report, ensure_ascii=False)


def test_exception_class_name_is_a_closed_category(backend):
    module = _fake()
    foreign = type(SENTINEL, (Exception,), {})

    def boom(_text):
        raise foreign("boom")

    module.extract_tags = staticmethod(boom)
    _import(backend, module)
    backend.setenv(native_backend.ENV, "rust")
    assert hashtags.extract_tags("#todo") == ["todo"]
    record = native_backend.status()["fallbacks"][0]
    assert record["category"] == "native_error"
    assert record["exception"] == "other"
    assert SENTINEL not in json.dumps(record, ensure_ascii=False)


def test_api_type_name_is_a_closed_category(backend):
    _import(backend, _fake(BACKEND_API=type(SENTINEL, (), {})()))
    assert native_backend.load_native() is None
    record = native_backend.status()["load_error"]
    assert record["category"] == "api_mismatch"
    assert record["observed_type"] == "other"
    assert SENTINEL not in _exported()


def test_out_of_range_api_int_is_not_exported(backend):
    _import(backend, _fake(BACKEND_API=10 ** 5000))
    assert native_backend.load_native() is None
    record = native_backend.status()["load_error"]
    assert record["category"] == "api_mismatch"
    assert record["observed_type"] == "int_out_of_range"
    assert "observed" not in record


def test_legitimate_module_snapshot_contains_only_validated_values(backend):
    module = _fake(profile="release")
    _import(backend, module)
    assert native_backend.load_native() is module
    admission = native_backend.status()["admission"]
    assert admission["native_version"] == "0.8.73"
    assert admission["unicode_data_version"] == unicodedata.unidata_version
    assert admission["native_abi"] == native_backend.NATIVE_ABI
    assert admission["build_profile"] == "release"
    assert admission["build_identity"] == native_backend._expected_build_identity(
        "0.8.73", unicodedata.unidata_version, admission["target_arch"],
        admission["target_os"], "release")
