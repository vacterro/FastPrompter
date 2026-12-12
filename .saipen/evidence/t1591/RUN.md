# T-1591 RUN — topbar_visibility slice

Slice: default/normalize/range/requested from
fastprompter.core.topbar_visibility. Nested dict assembly,
TOPBAR_ITEMS table data and clone_config stay Python.

## What shipped (working tree, uncommitted on top of 73ab38b)
- Rust core: rust/crates/fastprompter-core/src/topbar.rs
  (46-row static policy table; heal classification mirroring
  canon int(): bool/float-trunc/str forms, Overflow propagates).
- PyO3: topbar_defaults / _heal_breakpoints / _heal_row /
  _range_for_width / _requested; names in REQUIRED_NATIVE_FUNCTIONS.
- Python: _py_* canon retained; wrappers dispatch with classified
  rows; breakpoint overflow -> canon OverflowError (strict
  refuses), priority overflow -> canon raise; semantic=None and
  surrogates unsupported in strict.
- Bench: tools/rust_topbar_bench.py ->
  rust/migration/reports/topbar_bench.json.
- Registry: fastprompter.core.topbar_visibility = pilot_verified,
  superseding the NOT_ADOPTED probe on parity terms.

## Notes
- A stray deletion of the (also dead-at-HEAD) clone_config helper
  crept into the working tree mid-slice; restored from HEAD before
  wiring — no behavior change beyond the intended dispatch.

## Gates (release native, BUILD_PROVEN)
- cargo test workspace: 128 passed.
- pytest test_topbar_visibility + test_rust_topbar_parity: 27 passed.
- ruff clean; compileall OK.
- Bench (median of 7): public normalize 0.99x, requested 1.54x,
  range 1.443x, default 0.47x (marshaling-bound, recorded).
  outputs_identical true. Fuzz seed 1591: 0 mismatches.

## Residuals
- Full suite not rerun; focused suites cover settings/resize
  consumers. default_topbar_visibility public path stays slower
  (tuple marshaling) — recorded in registry, not hidden.
