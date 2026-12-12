"""T-1552 focused-unit adapter for the identity pilot (parity + rejection).

The SAIPEN focused harness copies tools/ + src/ into its sandbox, so this
oracle is expressed as unittest methods against the shipped policy. It mirrors
tests/test_usage_limits_identity_parity_t1552.py:

* the canonical merge policy is pinned (verified-only; unresolved never merges);
* when the optional native module is admitted in this interpreter, the direct
  native functions agree with the policy over a small corpus;
* the public functions NEVER dispatch (the measured rejection).

The report-on-disk check stays in the product suite: the focused sandbox does
not carry rust/.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fastprompter.core import native_backend  # noqa: E402
from fastprompter.core.usage_limits import identity as ident  # noqa: E402

FP = ident.KEY_FINGERPRINT
VER = ident.KEY_VERIFIED

METAS = [
    None,
    {},
    {FP: "ABC", VER: True},
    {FP: " abc ", VER: True},
    {FP: "ABC", VER: False},
    {FP: "", VER: True},
    {FP: "ŒUVRE", VER: True},
    {FP: "\u001cab\u001f", VER: True},
]

ROSTERS = [
    [],
    [("a", METAS[2])],
    [("a", METAS[2]), ("b", METAS[2])],
    [("a", METAS[2]), ("b", METAS[6]), ("c", METAS[4])],
]


def _fields(meta):
    if not isinstance(meta, dict):
        return None, False
    value = meta.get(FP)
    return (value if isinstance(value, str) else None), meta.get(VER) is True


class T1552IdentityPilot(unittest.TestCase):
    def setUp(self):
        native_backend.reset_diagnostics()
        self.addCleanup(native_backend.reset_diagnostics)

    def test_the_merge_policy_is_pinned(self):
        self.assertEqual(ident.fingerprint_of(METAS[2]), "abc")
        self.assertEqual(ident.fingerprint_of(METAS[4]), "")
        entries = [("a", METAS[2]), ("b", METAS[4]), ("c", METAS[3])]
        self.assertEqual(ident.group_by_identity(entries), {"abc": ["a", "c"]})
        self.assertEqual(ident.unique_identity_count(entries), 2)
        self.assertEqual(ident.duplicate_report(entries), {"c": "a"})
        self.assertEqual(ident.cache_scope_key("p", "a", METAS[4]), "p|a|")

    def test_identity_changed_needs_both_sides_proven(self):
        self.assertTrue(ident.identity_changed(METAS[2], METAS[6]))
        self.assertFalse(ident.identity_changed(METAS[2], METAS[3]))
        self.assertFalse(ident.identity_changed(None, METAS[6]))
        self.assertFalse(ident.identity_changed(METAS[2], METAS[4]))

    def test_order_is_first_occurrence_and_first_member_canonical(self):
        entries = [("a", METAS[6]), ("b", METAS[2]), ("c", METAS[6]), ("d", METAS[2])]
        groups = ident.group_by_identity(entries)
        self.assertEqual(list(groups.items()), [("œuvre", ["a", "c"]), ("abc", ["b", "d"])])
        self.assertEqual(list(ident.duplicate_report(entries).items()),
                         [("c", "a"), ("d", "b")])

    def test_native_port_is_parity_exact_when_admitted(self):
        if native_backend.load_native() is None:
            self.skipTest("optional native extension not installed in this interpreter")
        native = native_backend.load_native()
        for meta in METAS:
            value, verified = _fields(meta)
            self.assertEqual(
                native.identity_fingerprint(value, verified), ident.fingerprint_of(meta)
            )
            self.assertEqual(
                native.identity_scope_key("p", "a", value, verified),
                ident.cache_scope_key("p", "a", meta),
            )
        for old in METAS:
            for new in METAS:
                ov, of = _fields(old)
                nv, nf = _fields(new)
                self.assertEqual(
                    native.identity_changed(ov, of, nv, nf),
                    ident.identity_changed(old, new),
                )
        for roster in ROSTERS:
            raw = [(key, *_fields(meta)) for key, meta in roster]
            self.assertEqual(dict(native.identity_groups(raw)), ident.group_by_identity(roster))
            self.assertEqual(
                native.identity_unique_count(raw), ident.unique_identity_count(roster)
            )
            self.assertEqual(
                dict(native.identity_duplicates(raw)), ident.duplicate_report(roster)
            )

    def test_public_functions_never_dispatch(self):
        self.assertEqual(ident.fingerprint_of(METAS[2]), "abc")
        self.assertEqual(ident.group_by_identity(ROSTERS[2]), {"abc": ["a", "b"]})
        self.assertEqual(ident.unique_identity_count(ROSTERS[2]), 1)
        self.assertEqual(ident.duplicate_report(ROSTERS[2]), {"b": "a"})
        self.assertEqual(ident.cache_scope_key("p", "a", METAS[2]), "p|a|abc")
        receipts = native_backend.receipts()
        self.assertFalse(
            [name for name in receipts if name.startswith("identity.")], receipts
        )


if __name__ == "__main__":
    unittest.main()
