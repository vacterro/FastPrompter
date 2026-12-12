"""T-1545 Wave E — shadow and strict execution audit.

Runs the real native extension against the canonical Python implementation on
synthetic corpora under all three execution contracts:

* ``shadow``      both run; the Python result is returned; any mismatch or
                  fallback must be reported, and the audit requires zero.
* ``strict_rust`` supported inputs must execute natively and produce the
                  Python-identical result; unsupported inputs must be refused.
* ``python``      the extension must not be loaded at all.

Writes a JSON receipt. Synthetic data only; no user document is read.
"""

from __future__ import annotations

import hashlib
import json
import random
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

OUT = PROJECT_ROOT / ".saipen" / "evidence" / "t1545" / "shadow_strict_audit.json"

TEXT_PIECES = list(" \t\n\r#-_abcXYZ019") + [
    chr(code) for code in
    (0x0301, 0x0345, 0x05B0, 0x0610, 0x093E, 0x0410, 0x0434, 0x4E2D,
     0x0130, 0x1E9E, 0x1C89, 0x1F600, 0x2028, 0x2029, 0x0085, 0x1C)
]
TSV_PIECES = ["", "x", " ", 'quote"in"cell', '"', '""', "tab\there",
              "\t", "日本語", "emoji🙂", "a\nb", "\r\n"]


def text_corpus(seed: int, count: int = 300) -> list[str]:
    rng = random.Random(seed)
    return ["".join(rng.choice(TEXT_PIECES)
                    for _ in range(rng.randint(0, 90)))
            for _ in range(count)]


def tsv_corpus(seed: int, count: int = 300):
    rng = random.Random(seed)
    payloads = []
    grids = []
    for _ in range(count):
        rows = rng.randint(1, 5)
        cols = rng.randint(1, 4)
        grid = [[rng.choice(TSV_PIECES) for _ in range(cols)]
                for _ in range(rows)]
        grids.append(grid)
        payloads.append(hashtag_safe_join(grid))
    return payloads, grids


def hashtag_safe_join(grid) -> str:
    from fastprompter.ui.clipboard_tsv import _py_encode_grid
    return _py_encode_grid(grid)


def run_hashtags(corpus, functions):
    from fastprompter.core import hashtags
    for text in corpus:
        functions.append(hashtags.extract_tags(text))
        functions.append(hashtags.tags_in_line(text))
        functions.append(hashtags.tag_at(text, len(text) // 2))
        functions.append(hashtags.collect_all([text, None, ""]))
        functions.append(hashtags.find_occurrences(
            "tag", [text, None], ["a", None]))


def run_tsv(payloads, grids, functions):
    from fastprompter.ui import clipboard_tsv
    for payload in payloads:
        functions.append(clipboard_tsv.scan_shape(payload))
        functions.append(clipboard_tsv.decode_grid(payload))
    for grid in grids:
        functions.append(clipboard_tsv.encode_grid(grid))
        functions.append(clipboard_tsv.encode_cell(grid[0][0]))
        functions.append(clipboard_tsv.has_multiline_cell(grid))


def python_expected(texts, payloads, grids):
    from fastprompter.core import hashtags
    from fastprompter.ui import clipboard_tsv
    expected = []
    for text in texts:
        expected.append(hashtags._py_extract_tags(text))
        expected.append(hashtags._py_tags_in_line(text))
        expected.append(hashtags._py_tag_at(text, len(text) // 2))
        expected.append(hashtags._py_collect_all([text, None, ""]))
        expected.append(hashtags._py_find_occurrences(
            "tag", [text, None], ["a", None]))
    for payload in payloads:
        expected.append(clipboard_tsv._py_scan_shape(payload))
        expected.append(clipboard_tsv._py_decode_grid(payload))
    for grid in grids:
        expected.append(clipboard_tsv._py_encode_grid(grid))
        expected.append(clipboard_tsv._py_encode_cell(grid[0][0]))
        expected.append(clipboard_tsv._py_has_multiline_cell(grid))
    return expected


def digest(values) -> str:
    return hashlib.sha256(
        json.dumps(values, ensure_ascii=False, sort_keys=False)
        .encode("utf-8")).hexdigest()


def main() -> int:
    from fastprompter.core import hashtags, native_backend
    from fastprompter.ui import clipboard_tsv
    native_backend.reload_native()
    native_backend.reset_diagnostics()
    native = native_backend.load_native()
    if native is None:
        raise SystemExit("native extension unavailable or incompatible")

    texts = text_corpus(1545)
    payloads, grids = tsv_corpus(1545)
    expected = python_expected(texts, payloads, grids)

    report = {
        "schema_version": 1,
        "ticket": "T-1545",
        "wave": "E-shadow-strict",
        "native_version": getattr(native, "__version__", None),
        "backend_api": getattr(native, "BACKEND_API", None),
        "unicode_data_version": getattr(native, "UNICODE_DATA_VERSION", None),
        "corpus": {"texts": len(texts), "payloads": len(payloads),
                   "grids": len(grids)},
    }

    # --- shadow -----------------------------------------------------------
    native_backend.set_mode("shadow")
    native_backend.reset_diagnostics()
    actual = []
    run_hashtags(texts, actual)
    run_tsv(payloads, grids, actual)
    shadow_status = native_backend.status()
    report["shadow"] = {
        "results_match_python": actual == expected,
        "mismatches": shadow_status["mismatches"],
        "fallbacks": shadow_status["fallbacks"],
        "receipts": shadow_status["receipts"],
        "ok": actual == expected
        and not shadow_status["mismatches"]
        and not shadow_status["fallbacks"],
    }

    # --- strict -----------------------------------------------------------
    native_backend.set_mode("strict_rust")
    native_backend.reset_diagnostics()
    strict = []
    run_hashtags(texts, strict)
    run_tsv(payloads, grids, strict)
    strict_status = native_backend.status()
    refusals = 0
    for call in (
        lambda: hashtags.collect_all(["#x", 42]),
        lambda: hashtags.tag_at("#x", "column"),
        lambda: clipboard_tsv.scan_shape(42),
    ):
        try:
            call()
        except native_backend.NativeInputUnsupported:
            refusals += 1
    report["strict_rust"] = {
        "results_match_python": strict == expected,
        "native_executions": native_backend.native_execution_count(),
        "fallbacks": strict_status["fallbacks"],
        "unsupported_refusals": refusals,
        "ok": strict == expected
        and native_backend.native_execution_count() >= len(expected)
        and not strict_status["fallbacks"] and refusals == 3,
    }

    # --- python rollback --------------------------------------------------
    native_backend.set_mode("python")
    native_backend.reload_native()
    native_backend.reset_diagnostics()
    rolled_back = []
    run_hashtags(texts, rolled_back)
    run_tsv(payloads, grids, rolled_back)
    python_status = native_backend.status()
    report["python"] = {
        "results_match_python": rolled_back == expected,
        "load_state": python_status["load_state"],
        "native_executions": native_backend.native_execution_count(),
        "ok": rolled_back == expected
        and python_status["load_state"] == "unloaded"
        and native_backend.native_execution_count() == 0,
    }
    report["expected_digest"] = digest(expected)
    report["ok"] = all(report[key]["ok"]
                       for key in ("shadow", "strict_rust", "python"))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"ok": report["ok"], "out": str(OUT)}))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
