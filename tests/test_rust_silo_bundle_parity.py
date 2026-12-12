"""Silo-bundle text-helper parity (Python canon vs native).

Exact sanitize_residual_local_paths / find_local_refs /
extract_selection_words results over explicit markdown cases and a
generated corpus, in python/shadow/rust/strict. Unrepresentable inputs
(lone surrogates, non-str text) are classified, never counted as native
coverage.
"""

from __future__ import annotations

import os
import random

import pytest

from fastprompter.core import native_backend
from fastprompter.core import silo_bundle as sb

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")

TEXTS = [
    "",
    "plain prose with no paths at all",
    "see C:/a/b.txt ok and C:\\Users\\u\\file.txt end",
    "leak \\\\server\\share\\dir\\f.png inside prose",
    "file:///V:/a/b.png and FILE:///C:/x/y.txt links",
    "[x](C:/abs/p.png) and ![img](file:///V:/pics/a%20b.jpg) inline",
    "[remote](https://example.com/C:/masked) stays",
    "quoted \"C:/quoted dir/file name.txt\" and 'D:\\sq\\f.txt'",
    "angle <C:/angle/path/a b.png> target",
    "posix /home/bob/secret.txt and /etc/hosts leaked, /api/v1/ok kept",
    "unc \\\\srv\\share\\My Documents\\secret file.txt end",
    "bare C:\\Users\\Name\\My Documents\\secret file.txt for details",
    "trailing C:/a/b.txt. Next sentence here.",
    "C:/a/b.txt, then continue prose words",
    "multi\nline C:/x/y.png\nthird line D:/z/w.mov end",
    "[rel](rel/path.png) and [up](../up.png) and [frag](a.png#sec)",
    "[anchor](#heading) and [mail](mailto:x@y.z) and [web](http://a.b/c)",
    "![alt](pic.png \"Title\") with title part",
    "[sp](<C:/angle/a b.png>) angle dest link",
    "file:///C:/Users/u/My%20Doc.txt pct encoded",
    "no leak a:b and xC:/not/path and 1C:\\users",
    "UNC \\\\server\\share end and lone \\\\ backslash",
    "# Heading Words Here\n- bullet two words\n- [ ] task P0 item",
    "**bold** words and [link label](https://x) plus `code words`",
    "P1 priority first and (P2) second and P3 third words",
    "12345. too many digits header\n999. numbered words stay",
    "unicode caf\u00e9 \u00df words \U0001f600 emoji heading",
    "tabs\tand  spaces\r\ncrlf C:/x/y.txt lines",
    "![img alt](a.png) ![second](b.jpg) images gone",
    "trailing slash C:/dir/sub/ and root D:\\ end",
    "C:/a/b.txt C:/c/d.txt two leaks one line",
    "unclosed \"C:/open/quote.txt no closer here",
    "<C:/a<b>.txt weird angle prose",
    "[empty]() and ![alt]() both empty",
    "![nested [bracket]](x.png) tricky",
    "[paren](a(1).png) balanced paren dest",
    "win path with trailing prose noext C:\\dir\\nodot more words after",
    "mail me at file:///etc/passwd unix file url",
    "x" * 3000,
    "\n".join(f"line {i} C:/Users/u{i}/file {i}.txt tail"
             for i in range(40)),
    "\n".join(f"- item {i} words **bold** [l](https://x/{i})"
             for i in range(40)),
]

FRAGMENTS = [
    "plain words ", "C:/a/b.txt ", "C:\\x\\y\\f.png ", "file:///V:/z.png ",
    "\\\\srv\\sh\\f.txt ", "/home/bob/s.txt ", "/api/v1/ ", "[lab](dst.png) ",
    "![alt](img.png) ", "[x](C:/abs/p.png) ", "[r](https://a.b/c) ",
    "<C:/q/w.txt> ", "\"C:/quoted/p.txt\" ", "P1 ", "# Head\n", "- item\n",
    "1. num\n", "**bold** ", "[a](<C:/a b.png>) ", "%20pct ", "#frag ",
    "mailto:x@y.z ", "\n", "  ", "\t", "caf\u00e9 ", "\U0001f600 ",
    "C:/trail.txt. ", "words after ", "[up](../u.png) ", "[f](a.png#s) ",
    "\\\\unc\\share\\dir ", "x", "]]", "[[", "\"", "<", ">", "(", ")",
]

BASE_DIRS = (None, "C:\\base\\dir", "V:/base/sub/")


def _fuzz_texts() -> list[str]:
    rng = random.Random(20261211)
    out = []
    for _ in range(300):
        out.append("".join(rng.choice(FRAGMENTS)
                           for _ in range(rng.randint(0, 14))))
    return out


TEXT_CORPUS = TEXTS + _fuzz_texts()
FALLBACKS = ("", "Fallback Title Words")

SANITIZE_REF = sb._py_sanitize_residual_local_paths
LOCAL_REF = sb._py_find_local_refs
WORDS_REF = sb._py_extract_selection_words


def _local_tuple(refs):
    return [(r.raw, r.path, r.kind, r.is_image, r.doc_index,
             tuple(r.link_span), tuple(r.target_span)) for r in refs]


@pytest.fixture(autouse=True)
def _clean_diagnostics():
    native_backend.reset_diagnostics()
    yield
    native_backend.reset_diagnostics()


def _assert_parity(monkeypatch, mode: str) -> None:
    monkeypatch.setenv(native_backend.ENV, mode)
    for text in TEXT_CORPUS:
        assert sb.sanitize_residual_local_paths(text) == SANITIZE_REF(text), \
            repr(text)[:80]
        for fallback in FALLBACKS:
            assert sb.extract_selection_words(text, fallback) == \
                WORDS_REF(text, fallback), (repr(text)[:80], fallback)
        for base_dir in BASE_DIRS:
            assert _local_tuple(sb.find_local_refs(text, base_dir)) == \
                _local_tuple(LOCAL_REF(text, base_dir)), \
                (repr(text)[:80], base_dir)
    if mode in ("shadow", "rust", "strict_rust"):
        assert native_backend.status()["mismatches"] == []


@requires_native
def test_python_mode_matches_the_canonical_helpers(monkeypatch):
    _assert_parity(monkeypatch, "python")


@requires_native
def test_shadow_mode_matches(monkeypatch):
    _assert_parity(monkeypatch, "shadow")


@requires_native
def test_rust_mode_matches(monkeypatch):
    _assert_parity(monkeypatch, "rust")


@requires_native
def test_strict_rust_matches(monkeypatch):
    _assert_parity(monkeypatch, "strict_rust")


@requires_native
def test_unrepresentable_inputs_are_classified(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "rust")

    def reasons():
        return [f["reason"] for f in native_backend.status()["fallbacks"]
                if "reason" in f]

    assert sb.sanitize_residual_local_paths("a\ud800b") == \
        SANITIZE_REF("a\ud800b")
    assert "silo_bundle.lone_surrogate" in reasons()

    native_backend.reset_diagnostics()
    with pytest.raises(TypeError):
        sb.sanitize_residual_local_paths(123)  # type: ignore[arg-type]
    assert "silo_bundle.text" in reasons()

    native_backend.reset_diagnostics()
    assert sb.find_local_refs("a\ud800b") == LOCAL_REF("a\ud800b")
    assert "silo_bundle.lone_surrogate" in reasons()

    native_backend.reset_diagnostics()
    assert sb.extract_selection_words("a\ud800b") == WORDS_REF("a\ud800b")
    assert "silo_bundle.lone_surrogate" in reasons()

    native_backend.reset_diagnostics()
    with pytest.raises(AttributeError):
        sb.extract_selection_words(123)  # type: ignore[arg-type]
    assert "silo_bundle.text" in reasons()


@requires_native
def test_strict_rust_refuses_unrepresentable_input(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported) as caught:
        sb.sanitize_residual_local_paths("x\ud800")
    assert caught.value.reason == "silo_bundle.lone_surrogate"
    with pytest.raises(native_backend.NativeInputUnsupported) as caught:
        sb.extract_selection_words(123)  # type: ignore[arg-type]
    assert caught.value.reason == "silo_bundle.text"
    with pytest.raises(native_backend.NativeInputUnsupported) as caught:
        sb.find_local_refs("x\ud800")
    assert caught.value.reason == "silo_bundle.lone_surrogate"


@requires_native
def test_fragment_candidate_resolves_existing_file(monkeypatch, tmp_path):
    target = tmp_path / "frag#sec.png"
    target.write_bytes(b"x")
    text = f"[x](file:///{target.as_posix()})"
    expected = LOCAL_REF(text)
    monkeypatch.setenv(native_backend.ENV, "rust")
    refs = sb.find_local_refs(text)
    assert _local_tuple(refs) == _local_tuple(expected)
    assert len(refs) == 1
    assert refs[0].path is not None and refs[0].path.endswith("frag#sec.png")
    assert os.path.exists(refs[0].path)


@requires_native
def test_native_receipts_are_real(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    native_backend.reset_diagnostics()
    sb.sanitize_residual_local_paths("see C:/a/b.txt")
    sb.find_local_refs("[x](a.png)", "C:/base")
    sb.extract_selection_words("# Heading Words")
    receipts = native_backend.status()["receipts"]
    assert receipts["silo_bundle.sanitize_residual_local_paths"].get(
        "native") == 1
    assert receipts["silo_bundle.find_local_refs"].get("native") == 1
    assert receipts["silo_bundle.extract_selection_words"].get(
        "native") == 1
