"""Silo-presets label parity (Python canon vs Rust stage, T-1587).

Exact ``label_for`` results in python/shadow/rust/strict_rust modes.
``load_presets``/``presets_dir`` stay Python by design (filesystem +
cache); what is proven here is the pure naming slice feeding it.
Lone-surrogate text is classified unsupported, never native coverage.
"""

from __future__ import annotations

import random

import pytest

from fastprompter.core import native_backend
from fastprompter.core import silo_presets as P

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")

B = chr(92)
CASES = [
    "03_Bullet list.md", "10_Table.md", "plain.md", "01_TODO.md",
    "02_thoughts.md", "03_.md", "1.md", "12.md", "_x.md", "0_x.md",
    "007_x.md", "3 _x.md", "3-4_name.md", ".hidden.md", "..md", ".md",
    "x.", "x..md", "x.md.", "noext", "a.b.c", "03_Bullet.List.md",
    "UPPER.MD", "trail.", "dir/03_Y.md", "x.md/", "dir/", f"dir{B}",
    "\u0663_x.md", "\uff11\uff12_x.md", "\u00b2_x.md", "\u00bd_x.md",
    "\u00a0pad.md", " 03_lead.md", f"a{B}03_Y.md", f"C:{B}dir{B}03_Y.md",
    f"//srv/sh/f.md", "//x.md", f"{B}{B}srv{B}sh{B}f.md", "C:x.md",
    "a:b.md", f"{B}/x.md", f"/{B}o", "/:x", f"{B}:x",
]


@pytest.fixture(params=["python", "shadow", "rust", "strict_rust"])
def backend(request, monkeypatch):
    monkeypatch.setenv(native_backend.ENV, request.param)
    if request.param != "python" and native_backend.load_native() is None:
        pytest.skip("optional extension not installed")
    native_backend.reset_diagnostics()
    yield request.param
    native_backend.reset_diagnostics()


@requires_native
def test_label_for_matches_canon_on_samples(backend):
    for name in CASES:
        assert P.label_for(name) == P._py_label_for(name), (backend, name)
    if backend == "strict_rust":
        assert native_backend.receipts()[
            "silo_presets.label_for"]["native"] == len(CASES)


@requires_native
def test_hostile_fuzz_matches_canon(backend):
    rng = random.Random(1587)
    alphabet = list("abcXYZ019._- /") + [
        B, "\u0663", "\uff11", "\u00b2", "\u00bd", "\u00e9", "\u732b",
        "\u00a0", "\u2003", "\x00", ":",
    ]
    for _ in range(6000):
        text = "".join(rng.choices(alphabet, k=rng.randint(0, 16)))
        assert P.label_for(text) == P._py_label_for(text), text


def test_surrogate_is_unsupported_not_native(backend):
    if backend == "strict_rust":
        with pytest.raises(native_backend.NativeInputUnsupported):
            P.label_for("x\ud800y.md")
    else:
        assert P.label_for("x\ud800y.md") == P._py_label_for("x\ud800y.md")
