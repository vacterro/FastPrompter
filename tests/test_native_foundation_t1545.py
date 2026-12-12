"""T-1545 Wave B — native foundation contracts.

B1: the loader is one synchronized state machine; concurrent readers wait for
the verified import instead of observing a half-initialized ``None``.
B2: strict Rust execution can never silently return a Python result — an
unrepresentable argument is refused, and every wrapper publishes receipts.
B3: exportable diagnostics are bounded and privacy-safe; raw exception text
never reaches status, receipts, or an audit export.

Determinism: barriers/events and synthetic sentinels only. No user data.
"""

from __future__ import annotations

import json
import threading
import time
import unicodedata

import pytest

from fastprompter.core import hashtags, native_backend
from fastprompter.ui import clipboard_tsv

SENTINEL = "SENTINEL-DOC-7f3a#private C:\\Users\\operator\\secret.txt"


class FakeNative:
    BACKEND_API = native_backend.BACKEND_API
    __version__ = native_backend._app_version() or "0.8.73"
    UNICODE_DATA_VERSION = unicodedata.unidata_version
    NATIVE_ABI = native_backend.NATIVE_ABI
    TARGET_ARCH = native_backend._platform_arch()
    TARGET_OS = native_backend._platform_os()
    BUILD_PROFILE = "debug"
    BUILD_IDENTITY = native_backend._expected_build_identity(
        __version__, UNICODE_DATA_VERSION, TARGET_ARCH, TARGET_OS,
        BUILD_PROFILE)


# T-1547: admission requires the complete export contract; a loader fixture
# must look like a real extension, not a one-function stub.
for _name in native_backend.REQUIRED_NATIVE_FUNCTIONS:
    setattr(FakeNative, _name, staticmethod(lambda *args, **kwargs: None))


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


def _patch_import(monkeypatch, behaviour):
    monkeypatch.setattr("importlib.import_module", behaviour)


# --- B1: loader state machine --------------------------------------------

def test_concurrent_load_waits_and_returns_one_verified_module(backend):
    monkeypatch = backend
    fake = FakeNative()
    entered = threading.Event()
    release = threading.Event()
    import_calls: list[str] = []

    def blocking_import(name):
        import_calls.append(name)
        entered.set()
        if not release.wait(10):
            raise TimeoutError("release barrier never fired")
        return fake

    _patch_import(monkeypatch, blocking_import)

    results: dict[object, object] = {}

    def loader():
        results["loader"] = native_backend.load_native()

    loader_thread = threading.Thread(target=loader, name="loader")
    loader_thread.start()
    assert entered.wait(5), "loader never started the import"

    # The published state is truthful while the import is still in flight.
    mid = native_backend.status()
    assert mid["load_state"] == "loading"
    assert mid["native_available"] is False

    started = [threading.Event() for _ in range(6)]
    done = [threading.Event() for _ in range(6)]

    def reader(index):
        started[index].set()
        results[index] = native_backend.load_native()
        done[index].set()

    readers = [threading.Thread(target=reader, args=(index,))
               for index in range(6)]
    for thread in readers:
        thread.start()
    for event in started:
        assert event.wait(5), "reader never started"
    # A reader must not publish a false None while the loader is running.
    deadline = time.monotonic() + 0.4
    for event in done:
        assert not event.wait(max(0.0, deadline - time.monotonic())), \
            "a concurrent reader returned before the import completed"

    release.set()
    loader_thread.join(10)
    for thread in readers:
        thread.join(10)

    assert import_calls == [native_backend.NATIVE_MODULE]
    assert all(result is fake for result in results.values())
    final = native_backend.status()
    assert final["load_state"] == "loaded"
    assert final["native_available"] is True


def test_concurrent_dispatch_and_status_stay_consistent(backend):
    """Receipts and bounded records are shared state; status must not race."""
    monkeypatch = backend
    fake = FakeNative()
    fake.extract_tags = lambda text: hashtags._py_extract_tags(text)
    _patch_import(monkeypatch, lambda _name: fake)
    monkeypatch.setenv(native_backend.ENV, "rust")

    errors: list[BaseException] = []

    def worker():
        try:
            for _ in range(200):
                hashtags.extract_tags("#Todo #b")
        except BaseException as exc:                    # noqa: BLE001
            errors.append(exc)

    def monitor():
        try:
            for _ in range(200):
                json.dumps(native_backend.status(), sort_keys=True)
        except BaseException as exc:                    # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(3)]
    threads.append(threading.Thread(target=monitor))
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert not errors, errors
    assert native_backend.native_execution_count("hashtags.extract_tags") == 600
    status = native_backend.status()
    assert status["receipts"]["hashtags.extract_tags"]["native"] == 600
    assert status["mismatches"] == []


def test_failed_import_is_cached_and_stays_truthful(backend):
    monkeypatch = backend

    def failing_import(_name):
        raise RuntimeError(SENTINEL)

    _patch_import(monkeypatch, failing_import)

    assert native_backend.load_native() is None
    assert native_backend.load_native() is None
    report = native_backend.status()
    assert report["load_state"] == "failed"
    assert report["native_available"] is False
    assert report["load_error"]["category"] == "import_error"
    assert report["load_error"]["exception"] == "RuntimeError"
    assert "detail_length" not in report["load_error"]
    serialized = json.dumps(report, ensure_ascii=False, sort_keys=True)
    assert "SENTINEL-DOC" not in serialized
    assert "C:\\Users" not in serialized


def test_reload_after_failure_reimports(backend):
    monkeypatch = backend
    fake = FakeNative()
    calls = {"count": 0}

    def flaky_import(_name):
        calls["count"] += 1
        if calls["count"] == 1:
            raise OSError(SENTINEL)
        return fake

    _patch_import(monkeypatch, flaky_import)
    assert native_backend.load_native() is None
    assert native_backend.load_state() == native_backend.FAILED

    native_backend.reload_native()
    assert native_backend.load_state() == native_backend.UNLOADED
    assert native_backend.load_native() is fake
    assert native_backend.status()["load_error"] is None


def test_unicode_data_mismatch_disables_the_module(backend):
    monkeypatch = backend

    class Mismatched(FakeNative):
        UNICODE_DATA_VERSION = "99.0"

    _patch_import(monkeypatch, lambda _name: Mismatched)
    assert native_backend.load_native() is None
    report = native_backend.status()
    assert report["load_state"] == "failed"
    assert report["load_error"]["category"] == "unicode_data_mismatch"
    assert report["load_error"]["extension_unicode"] == "99.0"
    assert report["load_error"]["interpreter_unicode"]


# --- B2: strict execution truth ------------------------------------------

UNSUPPORTED_CASES = [
    (hashtags.extract_tags, (42,), "hashtags.extract_tags"),
    (hashtags.tags_in_line, (42,), "hashtags.tags_in_line"),
    (hashtags.tag_at, ("#tag", "column"), "hashtags.tag_at"),
    (hashtags.find_occurrences, ("tag", [42]), "hashtags.find_occurrences"),
    (hashtags.collect_all, (["#test", 42],), "hashtags.collect_all"),
    (clipboard_tsv.encode_cell, (42,), "clipboard_tsv.encode_cell"),
    (clipboard_tsv.encode_grid, ([[42]],), "clipboard_tsv.encode_grid"),
    (clipboard_tsv.scan_shape, (42,), "clipboard_tsv.scan_shape"),
    (clipboard_tsv.decode_grid, (42,), "clipboard_tsv.decode_grid"),
    (clipboard_tsv.has_multiline_cell, ([[None]],),
     "clipboard_tsv.has_multiline_cell"),
]


@pytest.mark.parametrize("function,arguments,label", UNSUPPORTED_CASES)
def test_strict_rust_refuses_unsupported_input(backend, function, arguments,
                                               label):
    backend.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported) as caught:
        function(*arguments)
    assert caught.value.function == label
    receipts = native_backend.status()["receipts"]
    assert receipts[label]["refused"] == 1


@pytest.mark.parametrize("function,arguments,label", UNSUPPORTED_CASES)
def test_relaxed_modes_keep_python_compatibility(backend, function, arguments,
                                                 label):
    def outcome():
        try:
            return ("value", function(*arguments))
        except Exception as exc:                        # noqa: BLE001
            return ("error", type(exc))

    backend.setenv(native_backend.ENV, "python")
    expected = outcome()
    native_backend.reset_diagnostics()

    backend.setenv(native_backend.ENV, "rust")
    assert outcome() == expected
    receipts = native_backend.status()["receipts"]
    if label == "clipboard_tsv.has_multiline_cell":
        # T-1601 integration: [[None]] is native-unrepresentable, so the
        # size gate must not bypass admission -- dispatch() records the
        # unsupported-input fallback in relaxed modes, exactly like every
        # other case here. Same canon outcome, honest receipt.
        assert receipts[label]["unsupported_python"] == 1
        return
    assert receipts[label]["unsupported_python"] == 1
    fallbacks = native_backend.status()["fallbacks"]
    assert fallbacks and fallbacks[0]["category"] == "unsupported_input"


def test_strict_returns_the_native_result_not_python(backend):
    monkeypatch = backend
    fake = FakeNative()

    def native_extract(_text):
        return ["native-only"]

    fake.extract_tags = native_extract
    _patch_import(monkeypatch, lambda _name: fake)
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    assert hashtags.extract_tags("#todo") == ["native-only"]
    assert native_backend.native_execution_count(
        "hashtags.extract_tags") == 1
    assert native_backend.status()["receipts"][
        "hashtags.extract_tags"]["native"] == 1


def test_strict_missing_module_records_a_refusal(backend):
    monkeypatch = backend

    def failing_import(_name):
        raise ImportError(SENTINEL)

    _patch_import(monkeypatch, failing_import)
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeBackendUnavailable) as caught:
        hashtags.extract_tags("#todo")
    assert "strict Rust mode refuses fallback" in str(caught.value)
    report = native_backend.status()
    assert report["receipts"]["hashtags.extract_tags"]["refused"] == 1
    assert "SENTINEL-DOC" not in json.dumps(report)


def test_native_error_fallback_never_claims_native_coverage(backend):
    monkeypatch = backend
    fake = FakeNative()

    def boom(_text):
        raise RuntimeError(SENTINEL)

    fake.extract_tags = boom
    _patch_import(monkeypatch, lambda _name: fake)
    monkeypatch.setenv(native_backend.ENV, "rust")
    assert hashtags.extract_tags("#todo") == ["todo"]
    assert native_backend.native_execution_count("hashtags.extract_tags") == 0
    assert native_backend.status()["receipts"][
        "hashtags.extract_tags"]["fallback_error"] == 1


# --- B3: privacy-safe diagnostics ----------------------------------------

def test_import_failure_diagnostics_are_privacy_safe(backend):
    monkeypatch = backend

    def failing_import(_name):
        raise RuntimeError(f"cannot load at {SENTINEL}")

    _patch_import(monkeypatch, failing_import)
    assert native_backend.load_native() is None
    report = native_backend.status()
    record = report["load_error"]
    assert record["exception"] == "RuntimeError"
    # T-1547: neither the message nor any partial oracle over it is exported.
    assert "detail_sha256" not in record
    assert "detail_length" not in record
    exported = json.dumps(report, ensure_ascii=False, sort_keys=True)
    assert "SENTINEL-DOC" not in exported
    assert "secret.txt" not in exported


def test_api_mismatch_metadata_never_trusts_repr(backend):
    monkeypatch = backend

    class Leaky:
        def __repr__(self):
            return "<" + SENTINEL + ">"

    class Fake:
        BACKEND_API = Leaky()
        __version__ = "test"

    _patch_import(monkeypatch, lambda _name: Fake)
    assert native_backend.load_native() is None
    report = native_backend.status()
    record = report["load_error"]
    assert record["category"] == "api_mismatch"
    assert record["observed_type"] == "Leaky"
    assert "observed" not in record
    assert "SENTINEL-DOC" not in json.dumps(report, sort_keys=True)


def test_native_execution_error_diagnostics_are_privacy_safe(backend):
    monkeypatch = backend
    fake = FakeNative()

    def boom(_text):
        raise ValueError(f"bad cell {SENTINEL}")

    fake.extract_tags = boom
    _patch_import(monkeypatch, lambda _name: fake)
    monkeypatch.setenv(native_backend.ENV, "rust")
    assert hashtags.extract_tags("#todo") == ["todo"]
    record = native_backend.status()["fallbacks"][0]
    assert record["category"] == "native_error"
    assert record["exception"] == "ValueError"
    assert SENTINEL not in json.dumps(record)


def test_status_is_json_serializable_and_bounded(backend):
    monkeypatch = backend

    def failing_import(_name):
        raise RuntimeError(SENTINEL)

    _patch_import(monkeypatch, failing_import)
    native_backend.load_native()
    blob = json.dumps(native_backend.status(), ensure_ascii=False,
                      sort_keys=True)
    assert "SENTINEL-DOC" not in blob
    assert len(blob) < 4000
