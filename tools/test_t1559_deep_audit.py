"""T-1559 focused-unit adapter for the deep audit.

The SAIPEN focused harness copies tools/ + src/ into its sandbox, so this
oracle is expressed as unittest methods against the shipped modules:

* the persisted-int coercion keeps the observed startup crash impossible;
* the media pair is exactly two independent scans, and the indexer scans a
  one-line requirement once (no per-bullet probe, no per-set duplicate);
* the SiloKanban public parser is Python-only after the adoption reversal,
  while the Rust reference port still matches it when admitted;
* the SiloTable native reference matches the canonical parser.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import fastprompter.core.silo_index as silo_index  # noqa: E402
from fastprompter.core import native_backend  # noqa: E402
from fastprompter.core.state import coerce_int_setting  # noqa: E402
from fastprompter.ui import silo_kanban as kanban  # noqa: E402
from fastprompter.ui import silo_table as table  # noqa: E402


class T1559DeepAudit(unittest.TestCase):
    def test_persisted_int_coercion_keeps_the_startup_expression_safe(self):
        for value in ("0", "2", "broken", None, "", "3.9"):
            self.assertIsInstance(coerce_int_setting(value), int)
        self.assertEqual(max(0, min(coerce_int_setting("broken"), 4)), 0)
        self.assertEqual(max(0, min(coerce_int_setting("2"), 4)), 2)

    def test_media_pair_equals_two_independent_scans(self):
        valid = {"media/a.png", "media/b.png"}
        missing = {"media/b.png", "media/z.png"}
        text = "[a](media/a.png) [b](media/b.png) [z](media/z.png)"
        self.assertEqual(
            silo_index.extract_media_pair(text, valid, missing),
            (silo_index.extract_media_references(text, valid),
             silo_index.extract_media_references(text, missing)))

    def test_indexer_scans_a_one_line_requirement_once(self):
        calls = []
        real = silo_index.find_markdown_refs

        def counting(text):
            calls.append(text)
            return real(text)

        silo_index.find_markdown_refs = counting
        try:
            doc = "- [ ] one [a](media/a.png)\n- [ ] two [b](media/b.png)"
            index = silo_index.build_silo_index(doc, "src.md")
        finally:
            silo_index.find_markdown_refs = real
        self.assertEqual(len(index.requirements), 2)
        self.assertEqual(len(calls), 2)

    def test_kanban_public_parser_is_python_only(self):
        lines = ["## A", "- [x] done", "  cont", "- [ ] open"]
        expected = kanban._py_parse(lines)
        for mode in ("python", "shadow", "rust", "strict_rust"):
            native_backend.set_mode(mode)
            self.assertEqual(kanban.parse(lines), expected)
        native_backend.set_mode("python")

    @unittest.skipIf(native_backend.load_native() is None,
                     "optional native extension not installed")
    def test_native_reference_ports_match_the_canonical_parsers(self):
        native = native_backend.load_native()
        kanban_lines = ["## A", "- [x] done", "  cont", "## B", "- [ ] open"]
        self.assertEqual(
            kanban._board_from_native(native.silo_kanban_parse(kanban_lines)),
            kanban._py_parse(kanban_lines))
        table_lines = ["| a | b |", "| --- | ---: |", "| x | y |"]
        self.assertEqual(
            table._table_from_native(
                native.silo_table_parse(table_lines, 0, None)),
            table._py_parse(table_lines, 0))


if __name__ == "__main__":
    unittest.main()
