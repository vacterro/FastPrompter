"""T-1511 (tools plane) — verified-baseline and content-keyed collection.

The full controls for this Work live in ``tests/test_verified_baseline_t1511.py``
(pytest, drives temporary Git repositories). This module is the tools-plane
carrier the core-unit family executes, so the evidence gate can authenticate
the claim from the same tree. It asserts the properties that make the baseline
trustworthy, with no Git and no subprocess:

  * an incomplete, below-tier, failing, unstable or selector-scoped record is
    refused with a specific reason (never fails open);
  * a malformed record is refused, not crashed;
  * the collection cache addresses files by CONTENT, so changed bytes are a
    different subject even when size and mtime are preserved.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
sys.path.insert(0, str(ROOT / "src"))


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, TOOLS / filename)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class VerifiedBaselineT1511(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.baseline = _load("verified_baseline_t1511_tools",
                             "verified_baseline.py")

    def _valid_shape(self) -> dict:
        """A record that passes every cheap field check and fails only later."""
        return {
            "schema": self.baseline.SCHEMA_VERSION,
            "kind": self.baseline.KIND,
            "scope": {
                "kind": "full",
                "verification_complete": True,
                "executed_tier": 3,
                "required_tier": 3,
                "counts": {"tests": 12, "failures": 0, "errors": 0,
                           "skipped": 0, "xfailed": 0},
            },
            "source": {"tree_digest": "a" * 64, "head": "b" * 40},
            "exit_code": 0,
            "source_stable": True,
        }

    def test_an_empty_record_is_refused_with_a_reason(self):
        ok, reason = self.baseline.validate(ROOT, {})
        self.assertFalse(ok)
        self.assertTrue(reason)

    def test_a_malformed_record_is_refused_not_crashed(self):
        ok, reason = self.baseline.validate(ROOT, {"schema": "nonsense"})
        self.assertFalse(ok)
        self.assertTrue(reason)

    def test_a_below_release_tier_record_is_refused(self):
        record = self._valid_shape()
        record["scope"]["executed_tier"] = 2
        ok, reason = self.baseline.validate(ROOT, record)
        self.assertFalse(ok)
        self.assertIn("release tier", str(reason))

    def test_an_unverified_scope_is_refused(self):
        record = self._valid_shape()
        record["scope"]["verification_complete"] = False
        ok, reason = self.baseline.validate(ROOT, record)
        self.assertFalse(ok)
        self.assertIn("complete verification", str(reason))

    def test_a_failing_run_is_refused(self):
        record = self._valid_shape()
        record["exit_code"] = 1
        ok, reason = self.baseline.validate(ROOT, record)
        self.assertFalse(ok)
        self.assertIn("failing run", str(reason))

    def test_an_unstable_source_is_refused(self):
        record = self._valid_shape()
        record["source_stable"] = False
        ok, reason = self.baseline.validate(ROOT, record)
        self.assertFalse(ok)
        self.assertIn("changed during", str(reason))

    def test_a_record_without_executed_tests_is_refused(self):
        record = self._valid_shape()
        record["scope"]["counts"]["tests"] = 0
        ok, reason = self.baseline.validate(ROOT, record)
        self.assertFalse(ok)
        self.assertIn("no executed tests", str(reason))

    def test_a_record_with_failures_is_refused(self):
        record = self._valid_shape()
        record["scope"]["counts"]["failures"] = 2
        ok, reason = self.baseline.validate(ROOT, record)
        self.assertFalse(ok)
        self.assertIn("failures or errors", str(reason))

    def test_a_selector_scoped_command_is_not_a_complete_plane(self):
        problem = self.baseline.complete_plane_problem(
            ROOT, [sys.executable, "-m", "pytest", "tests", "tests_smoke",
                   "-k", "one"])
        self.assertIsNotNone(problem)
        self.assertIn("selector", str(problem))

    def test_a_command_without_pytest_is_not_a_complete_plane(self):
        problem = self.baseline.complete_plane_problem(
            ROOT, [sys.executable, "-c", "print(1)"])
        self.assertIsNotNone(problem)


class CollectionCacheT1511(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ledger = _load("ledger_t1511_tools", "audit_mechanism_ledger.py")

    def test_the_collection_fingerprint_follows_content_not_stat(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sample = root / "module.py"
            sample.write_bytes(b"value = 1\n")
            stat = sample.stat()
            first = self.ledger.collection_fingerprint(["module.py"], root)
            # Same size, restored mtime: a stat-keyed cache would answer the
            # old digest here, which is the defect the content key closes.
            sample.write_bytes(b"value = 2\n")
            os.utime(sample, (stat.st_atime, stat.st_mtime))
            second = self.ledger.collection_fingerprint(["module.py"], root)
            self.assertNotEqual(first, second)

    def test_identical_bytes_produce_the_same_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "module.py").write_bytes(b"value = 1\n")
            self.assertEqual(
                self.ledger.collection_fingerprint(["module.py"], root),
                self.ledger.collection_fingerprint(["module.py"], root))

    def test_a_missing_file_is_not_silently_fingerprinted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            empty = self.ledger.collection_fingerprint([], root)
            missing = self.ledger.collection_fingerprint(["absent.py"], root)
            self.assertNotEqual(empty, missing,
                                "a missing file is not the same collection")


if __name__ == "__main__":
    unittest.main()
