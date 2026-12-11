# T-1584 RUN — text_stats + markdown_hints parity fix, bench, registry

SCOUT found the slice already ported in the working tree (untracked
src/fastprompter/core/text_stats.py + markdown_hints.py, rs cores, parity
tests) but RED: test_native_mask_matches_python_for_every_sample failed,
native IMAGE|BARE bits diverged from the Python canon.

## Defect fixed (real, user-visible path)
- markdown_hints.rs BARE: first fix `i > 0 && starts_with("//")` was WRONG
  the other way — canon has_bare_marker accepts orphan `://` (no scheme
  char required). Restored canon-exact fork; verified `://orphan` parity.
- inline_mask rewritten from per-byte loop to substring searches mirroring
  the canon eight-scan shape; direct core 0.462ms vs canon 1.270ms.
- Fuzz caught a second bug in my rewrite: IMAGE bit only checked the FIRST
  `[`. Canon sets IMAGE for ANY `![` pair. Fixed; 5000-case fuzz seed 1584
  now 0 mismatches; layout parity suite green.

## Gates (release native build)
- cargo test workspace: 115 passed. Native rebuilt release via
  tools/native_build.py (BUILD_PROVEN).
- pytest test_rust_markdown_hints + test_rust_text_stats: 29 passed.
- pytest test_link_tokens + parity_t1554 + test_markdown_highlighter: 78 passed.
- ruff clean; compileall OK.
- Bench tools/rust_text_hints_bench.py -> text_hints_bench.json:
  word_count public 3.009x big / 2.595x paragraph (direct 75.1ms vs 22.4ms);
  inline_mask public 0.991x rich / 1.035x lines with the existing >=256
  char gate (direct core 2.7x canon; public path pays dispatch+UTF-8 copy).
  outputs_identical true. The <256 gate is kept: short blocks stay CPython.

## Registry
fastprompter.core.text_stats + fastprompter.core.markdown_hints recorded
pilot_verified in rust/migration/registry/registry.json (key order kept).

## Residuals
- inline_mask public path at parity, not a speedup: adopted for contract
  parity + direct-core headroom; batch API would be needed for a win.
- Full suite not rerun; focused suites above cover both consumers
  (editor word count, markdown highlighter, link_tokens).
