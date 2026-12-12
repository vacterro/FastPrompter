"""T-1552 / RUST-001 pilot 5 — identity port parity, and the measured rejection.

The Rust port (`fastprompter_core::identity`) is parity-exact, but the 2026-12
benchmark measured every public path SLOWER through the PyO3 boundary (the
workload is object marshalling, not computation), so the public functions were
deliberately NOT migrated. These controls pin both halves:

* the direct native functions agree with the canonical Python policy over
  explicit metadata shapes and deterministic roster fuzz, INCLUDING dict order;
* the public functions never dispatch: with the native module admitted and
  STRICT_RUST selected they still run, and no `identity.*` receipt appears;
* the merge policy itself is pinned (verified-only, unresolved never merges);
* the benchmark report records the rejection, so a future reader cannot
  mistake this unit for an adopted pilot.

No production data is read or written.
"""

from __future__ import annotations

import json
import random
from pathlib import Path

import pytest

from fastprompter.core import native_backend
from fastprompter.core.usage_limits import identity as ident

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed"
)

FP = ident.KEY_FINGERPRINT
VER = ident.KEY_VERIFIED

METAS = [
    None,
    {},
    {FP: "ABC", VER: True},
    {FP: " abc ", VER: True},
    {FP: "ABC", VER: False},
    {FP: "ABC", VER: 1},
    {FP: "ABC"},
    {FP: "", VER: True},
    {FP: "   ", VER: True},
    {FP: 123, VER: True},
    {FP: "ŒUVRE", VER: True},
    {FP: "\u001cab\u001f", VER: True},
    {FP: "İSTANBUL", VER: True},
    {"unrelated": "x", VER: True},
]

ROSTERS = [
    [],
    [("a", METAS[2])],
    [("a", METAS[2]), ("b", METAS[5])],
    [("a", METAS[2]), ("b", METAS[2])],
    [("a", METAS[2]), ("b", METAS[7]), ("c", METAS[2])],
    [("a", None), ("b", {}), ("c", METAS[3])],
    [("a", METAS[2]), ("b", METAS[3]), ("c", METAS[10]), ("d", METAS[11])],
]


def _fuzz_rosters() -> list[list[tuple[str, dict | None]]]:
    rng = random.Random(20261207)
    rng_metas = [
        None,
        {},
        {FP: "aaa", VER: True},
        {FP: "AAA ", VER: True},
        {FP: "bbb", VER: True},
        {FP: "aaa", VER: False},
        {FP: "", VER: True},
    ]
    out = []
    for _ in range(80):
        size = rng.randint(0, 12)
        out.append(
            [(f"slot-{index}", rng.choice(rng_metas)) for index in range(size)]
        )
    return out


ALL_ROSTERS = ROSTERS + _fuzz_rosters()


def _fields(meta):
    if not isinstance(meta, dict):
        return None, False
    value = meta.get(FP)
    return (value if isinstance(value, str) else None), meta.get(VER) is True


def _native_entries(roster):
    return [(key, *_fields(meta)) for key, meta in roster]


@pytest.fixture(autouse=True)
def _clean_diagnostics():
    native_backend.reset_diagnostics()
    yield
    native_backend.reset_diagnostics()


@requires_native
def test_native_fingerprint_and_change_agree_with_the_policy():
    for meta in METAS:
        value, verified = _fields(meta)
        assert NATIVE.identity_fingerprint(value, verified) == ident.fingerprint_of(meta)
        assert NATIVE.identity_scope_key("p", "a", value, verified) == ident.cache_scope_key(
            "p", "a", meta
        )
    for old in METAS:
        for new in METAS:
            ov, of = _fields(old)
            nv, nf = _fields(new)
            assert NATIVE.identity_changed(ov, of, nv, nf) == ident.identity_changed(old, new)


@requires_native
def test_native_grouping_order_and_duplicates_agree_with_the_policy():
    for roster in ALL_ROSTERS:
        raw = _native_entries(roster)
        groups = dict(NATIVE.identity_groups(raw))
        expected = ident.group_by_identity(roster)
        assert groups == expected, roster
        assert list(groups.items()) == list(expected.items()), roster
        assert NATIVE.identity_unique_count(raw) == ident.unique_identity_count(roster)
        duplicates = dict(NATIVE.identity_duplicates(raw))
        expected_duplicates = ident.duplicate_report(roster)
        assert duplicates == expected_duplicates, roster
        assert list(duplicates.items()) == list(expected_duplicates.items()), roster


@requires_native
def test_public_functions_never_dispatch(monkeypatch):
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    assert ident.fingerprint_of(METAS[2]) == "abc"
    assert ident.identity_changed(METAS[2], METAS[10])
    assert ident.group_by_identity(ROSTERS[3]) == {"abc": ["a", "b"]}
    assert ident.unique_identity_count(ROSTERS[3]) == 1
    assert ident.duplicate_report(ROSTERS[3]) == {"b": "a"}
    assert ident.cache_scope_key("p", "a", METAS[2]) == "p|a|abc"
    receipts = native_backend.receipts()
    assert not [name for name in receipts if name.startswith("identity.")], receipts
    # Unsupported Python-only inputs still work: they never touch the backend.
    assert ident.group_by_identity(
        pair for pair in [("a", METAS[2])]
    ) == {"abc": ["a"]}


def test_the_merge_policy_is_pinned():
    resolved = {FP: "ABC", VER: True}
    unverified = {FP: "ABC", VER: False}
    assert ident.fingerprint_of(resolved) == "abc"
    assert ident.fingerprint_of(unverified) == ""
    entries = [("a", resolved), ("b", unverified), ("c", {FP: "abc", VER: True})]
    assert ident.group_by_identity(entries) == {"abc": ["a", "c"]}
    assert ident.unique_identity_count(entries) == 2
    assert ident.duplicate_report(entries) == {"c": "a"}


def test_the_rejection_is_recorded_in_the_benchmark_report():
    report = Path("rust/migration/reports/identity_bench.json")
    assert report.is_file(), "the measured rejection must stay on disk"
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["adopted"] is False
    assert payload["decision"] == "NOT_ADOPTED"
    assert all(
        value < 1.0 for value in payload["public_speedup_rust_vs_python"].values()
    ), payload["public_speedup_rust_vs_python"]
