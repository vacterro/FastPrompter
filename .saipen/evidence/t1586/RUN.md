# T-1586 RUN — silo_export drag-stem slice

Slice: _title_from + drag_filename stem from
fastprompter.core.silo_export. Timestamp formatting, scratch_dir,
_prune, write_drag_file stay Python (datetime + filesystem).

## What shipped (working tree, uncommitted)
- Rust core: rust/crates/fastprompter-core/src/silo_export.rs
  (hand-scanned _MARKERS repeated group; exact py3.12 splitlines
  break set incl. \x85/U+2028/U+2029, \x1f excluded; strip(" ._")).
- PyO3: silo_export_drag_stem + silo_export_title_from; names in
  REQUIRED_NATIVE_FUNCTIONS.
- Python: _py_title_from/_py_drag_stem canon retained; public
  wrappers dispatch; surrogate unsupported on canon.
- Bench: tools/rust_silo_export_bench.py ->
  rust/migration/reports/silo_export_bench.json.
- Registry: fastprompter.core.silo_export = pilot_verified.

## Bug found by fuzz and fixed
Stem strip set is " ._" (underscore included): a trailing illegal
char becomes "_" via substitution and must strip off. First port
used " ." only; 6000-case fuzz caught 5 mismatches. Fixed; seeds
1586/7/99 now 0 mismatches.

## Gates (release native, BUILD_PROVEN)
- cargo test workspace: 118 passed.
- pytest test_silo_export + test_rust_silo_export_parity: 19 passed.
- ruff clean; compileall OK.
- Bench (median of 7): public drag_filename 1.48x, title 1.432x;
  direct stem 1.71x, title 2.07x. outputs_identical true.

## Residuals
- Full suite not rerun; focused suites cover the slice and its
  only caller chain (snippet_panel drag-out).
