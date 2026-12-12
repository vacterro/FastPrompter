"""Code-detection parity (Python canon vs native).

Exact candidates (language, source, spans, confidence, reason,
ambiguity, document_id/revision) over explicit detection cases and a
generated corpus, in python/shadow/rust/strict. Unrepresentable
inputs (lone surrogates, non-int positions, out-of-range selections,
non-str document_id, non-int revision) are classified, never counted
as native coverage.
"""

from __future__ import annotations

import random

import pytest

from fastprompter.core import code_detection as cd
from fastprompter.core import native_backend

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")

KWS = dict(
    caret_pos=None, sel_start=None, sel_end=None,
    document_id="", revision=0,
)

TEXTS = [
    "",
    "   \n\t  ",
    "plain prose with no code at all and nothing runnable here today",
    "intro\n```python\nprint(1)\n```\noutro",
    "```ps1\nWrite-Host 1\n```",
    "```PowerShell\nWrite-Host 1\n```",
    "```\nprint(1)\n```",
    "```python\n```",
    "```zed\nprint(1)\n```",
    "intro\n```python\nprint(1)\n```\nmiddle\n```powershell\nWrite-Host 2\n```\nend",
    "```python\nprint(ßé\U0001f600)\n```",
    "```py\nx = 1\r\n```",
    "```python  \nprint(1)\n```",
    "```python\nprint(1)",
    "``python\nprint(1)\n``",
    "````python\nprint(1)\n````",
    "```python extra\nprint(1)\n```",
    "``````python\nprint(1)\n```",
    "def foo():\n    import os\n    print(os.getcwd())\n",
    "@echo off\nset X=1\nif exist X (echo yes)\nrem done\n",
    "const x = 1;\nfunction f() { console.log(x); }\n",
    "#Persistent\nRun notepad.exe\nMsgBox Hello\n",
    "#!/usr/bin/env python\nprint(1)\n",
    "#!/usr/bin/python3\nprint(1)\n",
    "#!python\nprint(1)\n",
    "#!/usr/bin/env\n",
    "#!/usr/bin/env ruby\nputs 1\n",
    "puts 'hello'\nrequire 'json'\n",
    "<?php\nfunction foo() { $x = 1; echo $x; }\n",
    "use strict;\nmy $x = 1;\nprint $x;\n",
    "local x = 1\nprint(x)\nio.open('f')\n",
    "The documentation explains how to use the Python language for "
    "scientific computing, and many examples show print statements "
    "being used in tutorials across the world wide web of code.",
    "x" * 5000,
    ("```python\nprint(1)\n```\n" * 20),
    ("word " * 500) + "\nprint(\n",
]

PROSE = ("Yesterday I read an article about running scripts with "
         "PowerShell, Node.js and the cmd shell, but I have not written "
         "any code myself today or tried any of those interpreters out, "
         "even though the editor is open on my desk right here.")

FRAGMENTS = [
    "```python\n", "```\n", "```powershell\n", "print(1)\n", "Write-Host 2\n",
    "def f():\n", "    pass\n", "import os\n", "#!/usr/bin/env python\n",
    "prose words here\n", "\n", " ", "```zed\nx\n", "const x = 1;\n",
    "console.log(x);\n", "@echo off\n", "set X=1\n", "MsgBox hi\n",
    "ßé\U0001f600\n", "```\n\n", "end\n", "do |x|\n", "<?php\n",
    "local x = 1\n", "echo hi\n", "``\n", "`code`\n", "x" * 30,
]


def _fuzz_texts() -> list[str]:
    rng = random.Random(20261211)
    out = []
    for _ in range(300):
        out.append("".join(rng.choice(FRAGMENTS)
                           for _ in range(rng.randint(0, 8))))
    return out


TEXT_CORPUS = TEXTS + [PROSE] + _fuzz_texts()


def _kwargs_variants(text: str) -> list[dict]:
    """Representable keyword combos for one document."""
    n = len(text)
    variants = [dict(KWS)]
    variants.append({**KWS, "caret_pos": 0})
    variants.append({**KWS, "caret_pos": n // 2 if n else 0})
    variants.append({**KWS, "caret_pos": n + 5})
    variants.append({**KWS, "caret_pos": -3})
    if n >= 2:
        variants.append({**KWS, "sel_start": 0, "sel_end": n})
        variants.append({**KWS, "sel_start": n // 3,
                         "sel_end": min(n, n // 3 + 4)})
    variants.append({**KWS, "sel_start": 0, "sel_end": 0})
    variants.append({**KWS, "sel_start": None, "sel_end": n or None})
    variants.append({**KWS, "document_id": "siloA", "revision": 7})
    return variants


def _all_cases():
    for text in TEXT_CORPUS:
        for kw in _kwargs_variants(text):
            yield text, kw


@pytest.fixture(autouse=True)
def _clean_diagnostics():
    native_backend.reset_diagnostics()
    yield
    native_backend.reset_diagnostics()


def _ref(text, kw):
    return cd._py_detect_all(text, **kw)


def _assert_parity(monkeypatch, mode: str) -> None:
    cases = list(_all_cases())
    expected = [_ref(t, kw) for t, kw in cases]
    monkeypatch.setenv(native_backend.ENV, mode)
    for (text, kw), reference in zip(cases, expected):
        assert cd.detect_all(text, **kw) == reference, (repr(text)[:80], kw)
    if mode in ("shadow", "rust", "strict_rust"):
        assert native_backend.status()["mismatches"] == []


@requires_native
def test_python_mode_matches_the_canonical_pipeline(monkeypatch):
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

    assert cd.detect_all("```python\nprint(1)\n```\ud800") == \
        _ref("```python\nprint(1)\n```\ud800", KWS)
    assert "code_detection.lone_surrogate" in reasons()

    native_backend.reset_diagnostics()
    assert cd.detect_all("print(1)\n", caret_pos=1.5) == \
        _ref("print(1)\n", {**KWS, "caret_pos": 1.5})
    assert "code_detection.caret_pos" in reasons()

    native_backend.reset_diagnostics()
    assert cd.detect_all("print(1)\n", sel_start=0, sel_end=999) == \
        _ref("print(1)\n", {**KWS, "sel_start": 0, "sel_end": 999})
    assert "code_detection.selection_range" in reasons()

    native_backend.reset_diagnostics()
    assert cd.detect_all("print(1)\n", document_id=3) == \
        _ref("print(1)\n", {**KWS, "document_id": 3})
    assert "code_detection.document_id" in reasons()

    native_backend.reset_diagnostics()
    assert cd.detect_all("print(1)\n", revision="r") == \
        _ref("print(1)\n", {**KWS, "revision": "r"})
    assert "code_detection.revision" in reasons()

    # The canon early-returns on falsy text in detect_document, so a None
    # document scans through the python route ("" output via detect_from_fence).
    try:
        result = cd.detect_all(None)
    except (AttributeError, TypeError):
        result = None
    ref = None
    try:
        ref = _ref(None, KWS)
    except (AttributeError, TypeError):
        pass
    assert result == ref


@requires_native
def test_strict_rust_refuses_unrepresentable_input(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported) as caught:
        cd.detect_all("x\ud800")
    assert caught.value.reason == "code_detection.lone_surrogate"
    with pytest.raises(native_backend.NativeInputUnsupported) as caught:
        cd.detect_all("print(1)\n", sel_start=0, sel_end=999)
    assert caught.value.reason == "code_detection.selection_range"
    with pytest.raises(native_backend.NativeInputUnsupported) as caught:
        cd.detect_all("print(1)\n", revision=1.5)
    assert caught.value.reason == "code_detection.revision"


@requires_native
def test_native_receipts_are_real(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    native_backend.reset_diagnostics()
    cd.detect_all("```python\nprint(1)\n```")
    receipts = native_backend.status()["receipts"]
    assert receipts["code_detection.detect_all"].get("native") == 1


@requires_native
def test_document_id_and_revision_are_stamped(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "rust")
    cands = cd.detect_all("```python\nprint(1)\n```",
                          document_id="A", revision=3)
    assert [(c.document_id, c.revision) for c in cands] == [("A", 3)]
