"""Path-safety codec parity: Python canon vs native slice (T-1585).

``validate_component`` / ``fs_component`` / ``alloc_fs_names`` must return
identical tuples, digests and collision handling in python/shadow/rust/
strict_rust modes. Containment helpers stay Python by host design and
are covered by tests/test_path_safety.py.
"""

import pytest

from fastprompter.core import native_backend
from fastprompter.utils import path_safety as P

requires_native = pytest.mark.skipif(
    native_backend.load_native() is None,
    reason="optional native extension not installed")


@pytest.fixture(params=["python", "shadow", "rust", "strict_rust"])
def backend(request, monkeypatch):
    monkeypatch.setenv(native_backend.ENV, request.param)
    if request.param != "python" and native_backend.load_native() is None:
        pytest.skip("optional extension not installed")
    native_backend.reset_diagnostics()
    yield request.param
    native_backend.reset_diagnostics()


VALIDATE_CASES = [
    "note.txt", "просто заметка.txt", "my notes.txt", "dash-name", "a_b",
    "..evil", "a..b", "clip 2026-01-01", "foo .", "foo.", ".", "...",
    "   ", "", "../x", "..\\x", "..\\..\\x", "a/..\\b", "a/b", "a\\b",
    "foo:bar", "C:\\evil.txt", "c:/evil.txt", "\\evil", "/evil",
    "\\\\server\\share\\evil", "\\\\?\\C:\\evil", "CON", "con", "CON.txt",
    "NUL", "prn", "aux.bin", "COM1", "com9", "LPT3", "lpt8.txt",
    "name\x00x", "a\tb", "1:evil", ":x", "C:", "com0", "com10", "lpt",
    "prn0", "aux.txt.bak", "con.foo.bar", "..", "trailing. ", "  pad  ",
    "\u00a0x\u00a0", "x\u2003y", "a\u0085b", "emoji 🎯 ok", "Ülesanne",
    "日本語", "A" * 200 + " one", "..\\..\\project alpha",
    chr(92) * 2, chr(92) * 2 + "x", chr(92) * 2 + "srv",
]

FS_CASES = [
    "normal", "with spaces", "Проект", "Ülesanne", "日本語",
    "emoji 🎯 ok", "dots.in.middle", "..", "../x", "..\\x", "C:\\evil",
    "c:/evil", "\\abs", "/abs", "\\\\server\\share", "A:B", "A?B", "CON",
    "nul", "name\x00ctrl", "a/b", "trailing. ", "A" * 200 + " one",
    "A" * 200 + " two", "..\\..\\project alpha", "_" * 70, "x" * 61,
    "x" * 60 + ".y", "con.foo.bar", "CO" + "\u212a" + "N",
]


@requires_native
def test_validate_component_matches_canon_in_every_mode(backend):
    for name in VALIDATE_CASES:
        expected = P._py_validate_component(name)
        actual = P.validate_component(name)
        assert actual == expected, (backend, name)
    if backend == "strict_rust":
        assert native_backend.receipts()[
            "path_safety.validate_component"]["native"] == len(VALIDATE_CASES)


@requires_native
def test_fs_component_matches_canon_in_every_mode(backend):
    for name in FS_CASES:
        expected = P._py_fs_component(name)
        actual = P.fs_component(name)
        assert actual == expected, (backend, name)


@requires_native
def test_alloc_fs_names_matches_canon_in_every_mode(backend):
    if backend == "strict_rust":
        # T-1598/XI §4: <1024 names is python-intentional (0.812x) —
        # strict answers the canon and records python_intentional.
        # A >=1024-name batch still executes natively.
        small = ["Project", "project"]
        assert P.alloc_fs_names(small) == P._py_alloc_fs_names(small)
        counts = native_backend.receipts()[
            "path_safety.alloc_fs_names"]
        assert counts.get("python_intentional", 0) >= 1
        assert counts.get("refused", 0) == 0
        big = [f"name{i}" for i in range(1100)]
        assert P.alloc_fs_names(big) == P._py_alloc_fs_names(big)
        return
    name_sets = [
        ["Project", "project"],
        ["Code", "Text", "A:B", "..", "日本語", "project", "Project"],
        ["a:b", "a?b", "a<b", "a>b", "CON", "con", "..", "...",
         "project", "Project", "Проект", "ПРОЕКТ",
         "x" * 200 + "1", "x" * 200 + "2"],
        ["dup", "dup", "DUP"],
        [],
    ]
    for names in name_sets:
        assert P.alloc_fs_names(names) == P._py_alloc_fs_names(names), names


def test_surrogate_and_nonstr_stay_on_canon(backend):
    # Lone surrogates and non-str input cannot cross the native boundary:
    # strict refuses, every other mode returns the canon result.
    if backend == "strict_rust":
        with pytest.raises(native_backend.NativeInputUnsupported):
            P.validate_component("x\ud800y")
        with pytest.raises(native_backend.NativeInputUnsupported):
            P.fs_component("x\ud800y")
        with pytest.raises(native_backend.NativeInputUnsupported):
            P.validate_component(None)
    else:
        assert P.validate_component("x\ud800y") == P._py_validate_component("x\ud800y")
        assert P.fs_component("x\ud800y") == P._py_fs_component("x\ud800y")
        assert P.validate_component(None) == (None, "not a string")
        assert P.validate_component(123) == (None, "not a string")


@requires_native
def test_admission_reports_no_missing_exports():
    status = native_backend.status()
    assert status.get("native_available") is True
