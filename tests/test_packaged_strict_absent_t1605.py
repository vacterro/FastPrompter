"""T-1605: packaged python-only build under strict env must start.

Operator crash (x2): a python-only FastPrompter.exe launched with
FASTPROMPTER_RUST_BACKEND=strict_rust inherited died at first dispatch
(topbar normalize) with NativeBackendUnavailable: import_error.

Contract after the fix:
* packaged + extension absent at admission -> degrade: canon runs,
  fallback recorded, NO native claim, NO refusal;
* packaged + extension present but refusing (wrong API) -> strict raises;
* dev/source + strict + missing -> strict raises (foundation backbone).
"""

from __future__ import annotations

import json

import pytest

from fastprompter.core import hashtags, native_backend


@pytest.fixture()
def backend(monkeypatch):
    saved = (native_backend._NATIVE, native_backend._LOAD_STATE,
             native_backend._LOAD_ERROR, native_backend._LOADING_THREAD,
             native_backend._ADMISSION, native_backend._NATIVE_FILE)
    native_backend.reload_native()
    native_backend.reset_diagnostics()
    monkeypatch.delenv(native_backend.ENV, raising=False)
    yield monkeypatch
    (native_backend._NATIVE, native_backend._LOAD_STATE,
     native_backend._LOAD_ERROR, native_backend._LOADING_THREAD,
     native_backend._ADMISSION, native_backend._NATIVE_FILE) = saved
    native_backend.reset_diagnostics()


def _absent_import(_name):
    err = ModuleNotFoundError("No module named 'fastprompter_native'")
    err.name = "fastprompter_native"
    raise err


def test_packaged_absent_strict_degrades_with_recorded_fallback(backend):
    # XV §3: the REAL locator runs; only its find_spec dependency is
    # mocked (returning None = positively established absence), plus
    # the import. Replacing _locate_native_binary wholesale tested the
    # mock, not the locator's own failure handling.
    monkeypatch = backend
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: True)
    monkeypatch.setattr("importlib.util.find_spec", lambda _n: None)
    monkeypatch.setattr("importlib.import_module", _absent_import)
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    # The operator's crash site: extraction must answer, not raise.
    assert hashtags.extract_tags("#todo") == ["todo"]
    report = native_backend.status()
    receipts = report["receipts"]["hashtags.extract_tags"]
    assert receipts.get("native", 0) == 0
    assert receipts.get("refused", 0) == 0
    assert receipts.get("fallback_missing", 0) == 1
    fallbacks = report["fallbacks"]
    assert fallbacks and fallbacks[0]["category"] == "import_error"


def test_packaged_present_but_refusing_strict_still_raises(backend):
    monkeypatch = backend
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: True)
    monkeypatch.setattr(native_backend, "_locate_native_binary",
                        lambda: "fake/fastprompter_native.pyd")

    class WrongApi:
        BACKEND_API = 999

    monkeypatch.setattr("importlib.import_module", lambda _name: WrongApi())
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeBackendUnavailable):
        hashtags.extract_tags("#todo")
    report = native_backend.status()
    assert report["receipts"]["hashtags.extract_tags"]["refused"] >= 1
    # Privacy contract, asserted for real: the module NAME is a fixed
    # public constant and may appear, but no artifact path, filesystem
    # location or exception text may leak into serialized diagnostics.
    blob = json.dumps(report)
    assert "fake/fastprompter_native.pyd" not in blob
    assert "fake" not in blob
    def _strings(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for v in value.values():
                yield from _strings(v)
        elif isinstance(value, list):
            for v in value:
                yield from _strings(v)
    leaked = [v for v in _strings(report)
              if ".pyd" in v or "/" in v or "\\" in v]
    assert leaked == [], leaked


def _runtime_import(_name):
    raise RuntimeError("native initialization exploded")


def test_packaged_runtime_init_failure_still_raises(backend):
    # XIII §7 negative control: packaged context, no locatable binary,
    # but the import failure is a RuntimeError -- initialization failure,
    # NOT absence. Strict must refuse; degrading here would turn an
    # initialization defect into a silent Python fallback.
    monkeypatch = backend
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: True)
    monkeypatch.setattr(native_backend, "_locate_native_binary", lambda: None)
    monkeypatch.setattr("importlib.import_module", _runtime_import)
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeBackendUnavailable):
        hashtags.extract_tags("#todo")
    report = native_backend.status()
    assert report["receipts"]["hashtags.extract_tags"]["refused"] >= 1
    # Strict refusal records no fallback claim -- the failure is reported
    # through load_error instead, with its category intact.
    assert report["load_error"]["category"] == "import_error"


def test_packaged_dll_load_failure_still_raises(backend):
    # Present module, unloadable artifact: ImportError but not
    # ModuleNotFoundError. Absence claims require actual absence.
    def _dll(_name):
        raise ImportError("DLL load failed: a dependency is missing")

    monkeypatch = backend
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: True)
    monkeypatch.setattr(native_backend, "_locate_native_binary", lambda: None)
    monkeypatch.setattr("importlib.import_module", _dll)
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeBackendUnavailable):
        hashtags.extract_tags("#todo")


def test_dev_strict_missing_still_raises(backend):
    monkeypatch = backend
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: False)
    monkeypatch.setattr("importlib.import_module", _absent_import)
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeBackendUnavailable):
        hashtags.extract_tags("#todo")


def test_packaged_submodule_absence_still_raises(backend):
    # HUNT hostile case: top-level package EXISTS (locator finds it) but a
    # submodule is missing inside it. ModuleNotFoundError fires, yet this
    # is a broken present artifact -- strict must refuse, not degrade.
    def _sub(_name):
        raise ModuleNotFoundError(
            "No module named 'fastprompter_native._core'")

    monkeypatch = backend
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: True)
    monkeypatch.setattr(native_backend, "_locate_native_binary",
                        lambda: "fake/fastprompter_native/__init__.py")
    monkeypatch.setattr("importlib.import_module", _sub)
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeBackendUnavailable):
        hashtags.extract_tags("#todo")


def _mnf(named):
    def _raise(_name):
        err = ModuleNotFoundError("missing")
        err.name = named
        raise err
    return _raise


def test_packaged_unrelated_dependency_missing_still_raises(backend):
    # XIV §8: locator absent AND ModuleNotFoundError for ANOTHER module.
    # The name check must refuse: this is not native-module absence.
    monkeypatch = backend
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: True)
    monkeypatch.setattr(native_backend, "_locate_native_binary", lambda: None)
    monkeypatch.setattr("importlib.import_module", _mnf("another_dependency"))
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeBackendUnavailable):
        hashtags.extract_tags("#todo")
    report = native_backend.status()
    assert "another_dependency" not in json.dumps(report)


def test_packaged_mnf_without_name_still_raises(backend):
    monkeypatch = backend
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: True)
    monkeypatch.setattr(native_backend, "_locate_native_binary", lambda: None)
    monkeypatch.setattr("importlib.import_module", _mnf(None))
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeBackendUnavailable):
        hashtags.extract_tags("#todo")


def test_packaged_genuine_top_level_absence_still_degrades(backend):
    # XV §3: real locator, find_spec -> None proves absence.
    monkeypatch = backend
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: True)
    monkeypatch.setattr("importlib.util.find_spec", lambda _n: None)
    monkeypatch.setattr("importlib.import_module",
                        _mnf("fastprompter_native"))
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    assert hashtags.extract_tags("#todo") == ["todo"]
    report = native_backend.status()
    assert report["receipts"]["hashtags.extract_tags"].get(
        "fallback_missing") == 1


def test_locator_exception_is_not_absence(backend):
    def _locator_boom():
        raise PermissionError("denied")

    monkeypatch = backend
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: True)
    monkeypatch.setattr(native_backend, "_locate_native_binary", _locator_boom)
    monkeypatch.setattr("importlib.import_module",
                        _mnf("fastprompter_native"))
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeBackendUnavailable):
        hashtags.extract_tags("#todo")
