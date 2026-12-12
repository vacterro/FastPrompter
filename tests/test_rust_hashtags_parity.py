"""RUST-001 Wave D — hashtags parity between Python and the native port.

The Python implementation is canonical. These controls:

* compare every public function on explicit and randomized Unicode corpora;
* compare character offsets (not bytes/UTF-16 units) exactly;
* prove SHADOW returns Python and records a bounded mismatch summary;
* prove RUST falls back with a recorded reason on a native error;
* prove STRICT_RUST refuses a missing/incompatible module instead of silently
  running Python;
* prove the default PYTHON mode works with no native module at all.

Native-direct controls skip when the extension is not installed; the Python
suite still runs everywhere. No production data is read or written.
"""

from __future__ import annotations

import json
import random

import pytest

from fastprompter.core import hashtags, native_backend

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")

ALPHABET = list(
    "abcXYZ019 _-#-_.\n\r\t"
    "õäöüß"
    "абвгдеёжз"
    "日本語タグ"
    "\u0301\u0308"           # combining marks
    "😀🎉"
    "\u2028\u2029\u0085"     # extra splitlines boundaries
)

EXPLICIT = [
    "",
    " ",
    "#",
    "# ",
    "#todo",
    "buy milk #todo",
    "# Title",
    "## Sub #tag",
    "###### Deep",
    "####### not-a-header #tag",
    "### Heading with #tag",
    "#Todo and #todo and #TODO",
    "#b #a #b #c",
    "надо купить #дела",
    "#in-progress #two_words",
    "#2026goals",
    "c# is a language",
    "item#5",
    "http://x/page#anchor",
    "see ##notatag",
    "#a #a",
    "#cafe\u0301",
    "#tag😀",
    "#tag-",
    "#-not",
    "##foo",
    "x\n#one\r\n#two\ry\n#three\u2028#four",
    "#日本語 #Ελληνικά #қазақ",
    "#_",
    "#a-_b",
]


def _native_views(value):
    return (NATIVE.extract_tags(value),
            NATIVE.tags_in_line(value),
            NATIVE.tag_at(value, 3),
            NATIVE.find_occurrences("todo", [value, None], ["n", None]),
            NATIVE.collect_all([value, None, ""]))


@requires_native
@pytest.mark.parametrize("text", EXPLICIT)
def test_explicit_corpus_matches_exactly(text):
    python_tags = hashtags._py_extract_tags(text)
    assert NATIVE.extract_tags(text) == python_tags
    python_line = hashtags._py_tags_in_line(text)
    native_line = NATIVE.tags_in_line(text)
    assert native_line == python_line
    # Native find_occurrences cannot take the junk 42 body; compare the
    # string/None subset exactly.
    assert NATIVE.find_occurrences(
        "todo", [text, None], ["n", None]) == \
        hashtags._py_find_occurrences("todo", [text, None], ["n", None])
    # A missing body in silos is skipped by Python; drop it for the native
    # comparison of collect_all too.
    native_counts = NATIVE.collect_all([text, None, ""])
    python_counts = hashtags._py_collect_all([text, None, ""])
    assert native_counts == python_counts


@requires_native
@pytest.mark.parametrize("text", EXPLICIT)
def test_tag_at_offsets_match_for_every_column(text):
    length = len(text)
    for column in range(-2, length + 3):
        assert NATIVE.tag_at(text, column) == hashtags._py_tag_at(text, column)


@requires_native
def test_randomized_unicode_corpus_matches():
    rng = random.Random(1545)
    corpus = [rng.choice(ALPHABET) *
              rng.randint(0, 60) for _ in range(400)]
    corpus += ["".join(rng.choice(ALPHABET)
                       for _ in range(rng.randint(0, 120)))
               for _ in range(400)]
    for text in corpus:
        assert NATIVE.extract_tags(text) == hashtags._py_extract_tags(text)
        assert NATIVE.tags_in_line(text) == hashtags._py_tags_in_line(text)
        assert NATIVE.collect_all([text]) == hashtags._py_collect_all([text])
        for column in {0, 1, len(text) // 2, len(text) - 1, len(text)}:
            assert NATIVE.tag_at(text, column) == \
                hashtags._py_tag_at(text, column)


@requires_native
def test_large_text_offsets_and_order_match():
    text = "\n".join(
        f"line {i} #tag{i % 7} and #Common #{'x' * (i % 5)}"
        for i in range(5000))
    assert NATIVE.extract_tags(text) == hashtags._py_extract_tags(text)
    assert NATIVE.tags_in_line(text) == hashtags._py_tags_in_line(text)
    assert NATIVE.collect_all([text]) == hashtags._py_collect_all([text])


@requires_native
def test_shadow_mode_with_the_real_native_records_no_mismatch(monkeypatch):
    native_backend.reset_diagnostics()
    monkeypatch.setenv(native_backend.ENV, "shadow")
    for text in EXPLICIT:
        assert hashtags.extract_tags(text) == hashtags._py_extract_tags(text)
        assert hashtags.tags_in_line(text) == hashtags._py_tags_in_line(text)
        assert hashtags.collect_all([text]) == hashtags._py_collect_all([text])
        assert hashtags.find_occurrences("todo", [text, None]) == \
            hashtags._py_find_occurrences("todo", [text, None])
    assert native_backend.status()["mismatches"] == []


# --- dispatch modes (no real native module required) ----------------------

@pytest.fixture()
def isolated_backend(monkeypatch):
    monkeypatch.delenv(native_backend.ENV, raising=False)
    native_backend.reset_diagnostics()
    saved = (native_backend._NATIVE, native_backend._LOAD_STATE,
             native_backend._LOAD_ERROR, native_backend._LOADING_THREAD)
    native_backend.reload_native()
    yield monkeypatch
    (native_backend._NATIVE, native_backend._LOAD_STATE,
     native_backend._LOAD_ERROR, native_backend._LOADING_THREAD) = saved
    native_backend.reset_diagnostics()


def _fake_native(monkeypatch, functions):
    class Fake:
        BACKEND_API = native_backend.BACKEND_API
        __version__ = "test"
    for name, function in functions.items():
        setattr(Fake, name, staticmethod(function))
    monkeypatch.setattr(native_backend, "_NATIVE", Fake)
    monkeypatch.setattr(native_backend, "_LOAD_STATE", native_backend.LOADED)
    monkeypatch.setattr(native_backend, "_LOAD_ERROR", None)
    return Fake


def test_default_python_mode_never_loads_native(isolated_backend):
    monkeypatch = isolated_backend
    monkeypatch.setattr(native_backend, "_NATIVE", None)
    monkeypatch.setattr(native_backend, "_LOAD_STATE", native_backend.UNLOADED)
    assert hashtags.extract_tags("#todo") == ["todo"]
    assert native_backend._LOAD_STATE == native_backend.UNLOADED


def test_shadow_returns_python_and_records_a_mismatch(isolated_backend):
    monkeypatch = isolated_backend
    _fake_native(monkeypatch, {"extract_tags": lambda text: ["WRONG"]})
    monkeypatch.setenv(native_backend.ENV, "shadow")
    assert hashtags.extract_tags("#todo") == ["todo"]
    report = native_backend.status()
    assert report["mismatches"], report
    assert report["mismatches"][0]["function"] == "hashtags.extract_tags"
    assert "text" not in report["mismatches"][0]


def test_shadow_matching_native_records_no_mismatch(isolated_backend):
    monkeypatch = isolated_backend
    _fake_native(monkeypatch, {
        "extract_tags": lambda text: hashtags._py_extract_tags(text)})
    monkeypatch.setenv(native_backend.ENV, "shadow")
    assert hashtags.extract_tags("#Todo #b") == ["todo", "b"]
    assert native_backend.status()["mismatches"] == []


def test_rust_native_error_falls_back_with_reason(isolated_backend):
    monkeypatch = isolated_backend
    def boom(_text):
        raise RuntimeError("native exploded")
    _fake_native(monkeypatch, {"extract_tags": boom})
    monkeypatch.setenv(native_backend.ENV, "rust")
    assert hashtags.extract_tags("#todo") == ["todo"]
    fallbacks = native_backend.status()["fallbacks"]
    assert fallbacks and fallbacks[0]["category"] == "native_error"
    assert fallbacks[0]["exception"] == "RuntimeError"
    # T-1547: no message digest/length is exported -- only the exception type.
    assert "detail_sha256" not in fallbacks[0]
    assert "native exploded" not in json.dumps(fallbacks)


def test_strict_rust_refuses_a_missing_module(isolated_backend):
    monkeypatch = isolated_backend
    monkeypatch.setattr(native_backend, "_NATIVE", None)
    monkeypatch.setattr(native_backend, "_LOAD_STATE", native_backend.FAILED)
    monkeypatch.setattr(native_backend, "_LOAD_ERROR",
                        {"category": "unavailable"})
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeBackendUnavailable):
        hashtags.extract_tags("#todo")


def test_strict_rust_does_not_swallow_a_native_error(isolated_backend):
    monkeypatch = isolated_backend
    def boom(_text):
        raise RuntimeError("native exploded")
    _fake_native(monkeypatch, {"extract_tags": boom})
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(RuntimeError, match="native exploded"):
        hashtags.extract_tags("#todo")


def test_incompatible_backend_api_is_refused(isolated_backend, monkeypatch):
    backend = isolated_backend

    class Fake:
        BACKEND_API = 999
        __version__ = "test"

    backend.setattr(native_backend, "_NATIVE", None)
    backend.setattr(native_backend, "_LOAD_STATE", native_backend.UNLOADED)
    backend.setattr(native_backend, "_LOAD_ERROR", None)
    monkeypatch.setattr("importlib.import_module", lambda name: Fake)
    assert native_backend.load_native() is None
    error = native_backend.status()["load_error"]
    assert error["category"] == "api_mismatch"
    assert error["observed"] == 999
    backend.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeBackendUnavailable):
        hashtags.extract_tags("#x")
