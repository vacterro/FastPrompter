"""T-1558 — one markdown scan for both media reference sets.

``build_silo_index`` called ``find_markdown_refs`` twice for the same block
(valid set and missing set). The pair helper must produce exactly the two
lists two independent calls produced, and the indexer must scan each block
once.
"""

from __future__ import annotations

import fastprompter.core.silo_index as silo_index

TEXTS = [
    "",
    "plain text",
    "![x](media/a.png)",
    "[a](media/a.png) [b](media/b.png) [a](media/a.png)",
    "[other](docs/x.md) [a](media/a.png)",
    "[angle](<media/x y.png>) [bad](media/unclosed",
    "line one [a](media/a.png)\nline two [b](media/b.png)",
    "[файл](media/файл.png) [😀](media/emoji.png)",
    "[nested](media/dir/(one).png \"title\")",
]

VALID = {"media/a.png", "media/b.png", "media/x y.png", "media/файл.png",
         "media/emoji.png", "media/dir/(one).png"}
MISSING = {"media/b.png", "media/zzz.png"}


def test_pair_equals_two_independent_scans():
    for text in TEXTS:
        expected_valid = silo_index.extract_media_references(text, VALID)
        expected_missing = silo_index.extract_media_references(text, MISSING)
        assert silo_index.extract_media_pair(text, VALID, MISSING) == (
            expected_valid, expected_missing), repr(text)


def test_pair_reports_both_sets_from_one_text():
    text = "[a](media/a.png) [b](media/b.png) [z](media/zzz.png)"
    valid, missing = silo_index.extract_media_pair(text, VALID, MISSING)
    assert valid == ["media/a.png", "media/b.png"]
    assert missing == ["media/b.png", "media/zzz.png"]


def test_indexer_scans_each_requirement_block_once(monkeypatch):
    calls = []
    real = silo_index.find_markdown_refs

    def counting(text):
        calls.append(text)
        return real(text)

    monkeypatch.setattr(silo_index, "find_markdown_refs", counting)
    text = "- [ ] one [a](media/a.png)\n- [ ] two [b](media/b.png)"
    index = silo_index.build_silo_index(text, "src.md")
    assert [req.text for req in index.requirements] == [
        "- [ ] one [a](media/a.png)", "- [ ] two [b](media/b.png)"]
    # A one-line requirement now costs ONE block pair scan: the per-line
    # detached-media probe is skipped for top-level bullets. The pre-fix
    # shape was 3 scans per block (probe + one per set), then 2 (probe + pair).
    assert len(calls) == 2
