"""T-1551 focused-unit receipt adapter for the qt_text_coords Rust pilot.

The SAIPEN focused harness copies tools/ + src/ into its sandbox, so this
oracle is expressed as unittest methods against the real shipped module. It
mirrors the contract in tests/test_qt_text_coords_parity_t1551.py: the Python
bridge stays canonical, the two dispatched functions return identical results
under SHADOW/RUST/STRICT_RUST when the optional native module is admitted, and
STRICT_RUST refuses what the native contract cannot represent.

Native-only checks skip when the optional extension is not installed in the
interpreter running the family; the canonical Python contract is asserted
either way.
"""

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from fastprompter.core import native_backend  # noqa: E402
from fastprompter.ui import qt_text_coords as q  # noqa: E402

TEXTS = (
    "",
    "a",
    "abc",
    "😀",
    "A😀B",
    "A😀B日",
    "😀😀",
    "👨‍👩‍👧‍👦",
    "start 😀 middle 日 end",
    "a" * 40 + "😀" + "b" * 40,
)


class T1551CoordinateContract(unittest.TestCase):
    def setUp(self):
        native_backend.reset_diagnostics()
        self.addCleanup(native_backend.reset_diagnostics)
        self._previous = os.environ.get(native_backend.ENV)
        self.addCleanup(self._restore_mode)

    def _restore_mode(self):
        if self._previous is None:
            os.environ.pop(native_backend.ENV, None)
        else:
            os.environ[native_backend.ENV] = self._previous

    def test_the_python_bridge_is_exact(self):
        for text in TEXTS:
            units = len(text.encode("utf-16-le")) // 2
            self.assertEqual(q.qt_units(text), units)
            for index in range(-2, len(text) + 3):
                expected = (
                    0
                    if index <= 0
                    else (units if index >= len(text) else q._py_qt_units(text[:index]))
                )
                self.assertEqual(q.py_to_qt(text, index), expected, (text, index))
            for position in range(-2, units + 3):
                self.assertEqual(
                    q.qt_to_py(text, position), q._py_qt_to_py(text, position), (text, position)
                )

    def test_mid_pair_maps_to_the_character(self):
        self.assertEqual(q.qt_units("A😀B"), 4)
        self.assertEqual(q.py_to_qt("A😀B", 2), 3)
        self.assertEqual(q.qt_to_py("A😀B", 2), 1)
        self.assertEqual(q.qt_to_py("A😀B", 3), 2)
        self.assertEqual(q.convert_spans_py_to_qt("A😀B", [(1, 2)]), [(1, 3)])

    def test_convert_spans_is_endpoint_equivalent(self):
        for text in TEXTS:
            length = len(text)
            spans = [(-5, 0), (0, 99), (1, 2), (length, length + 4), (length // 2, length)]
            self.assertEqual(
                q.convert_spans_py_to_qt(text, spans),
                [(q._py_py_to_qt(text, a), q._py_py_to_qt(text, b)) for a, b in spans],
                repr(text),
            )

    def test_modes_match_the_canonical_bridge_when_native_is_admitted(self):
        if native_backend.load_native() is None:
            self.skipTest("optional native extension not installed in this interpreter")
        for mode in ("python", "shadow", "rust", "strict_rust"):
            os.environ[native_backend.ENV] = mode
            for text in TEXTS:
                units = q.qt_units(text)
                for position in range(-2, units + 3):
                    self.assertEqual(
                        q.qt_to_py(text, position),
                        q._py_qt_to_py(text, position),
                        (mode, text, position),
                    )
                spans = [(0, len(text)), (1, 2), (-1, units + 1)]
                self.assertEqual(
                    q.convert_spans_py_to_qt(text, spans),
                    [(q._py_py_to_qt(text, a), q._py_py_to_qt(text, b)) for a, b in spans],
                    (mode, text),
                )
            self.assertEqual(native_backend.status()["mismatches"], [], mode)

    def test_strict_rust_refuses_unrepresentable_input(self):
        if native_backend.load_native() is None:
            self.skipTest("optional native extension not installed in this interpreter")
        os.environ[native_backend.ENV] = "strict_rust"
        with self.assertRaises(native_backend.NativeInputUnsupported):
            q.qt_to_py("abc", "1")
        with self.assertRaises(native_backend.NativeInputUnsupported):
            q.convert_spans_py_to_qt("abc", (pair for pair in [(0, 1)]))


if __name__ == "__main__":
    unittest.main()
