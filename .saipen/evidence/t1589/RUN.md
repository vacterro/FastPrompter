# T-1589 RUN — duration slice

Slice: parse_duration, parse_when, format_remaining from
fastprompter.core.duration. resolve_target arithmetic, PRESETS,
aware-now handling stay Python by design.

## What shipped (working tree, uncommitted on top of a79894d)
- Rust core: rust/crates/fastprompter-core/src/duration.rs
  (hand-scanned regexes; Nd digit values; banker round;
  proleptic-Gregorian triples; civil day math).
- PyO3: duration_parse_duration_secs / _parse_when_parts /
  _format_remaining; names in REQUIRED_NATIVE_FUNCTIONS.
- Python: _py_* canon retained; wrappers dispatch; non-finite
  seconds and aware now unsupported in strict (canon outcomes:
  NaN->now, inf->OverflowError, aware tz preserved).
- Bench: tools/rust_duration_bench.py ->
  rust/migration/reports/duration_bench.json.
- Registry: fastprompter.core.duration pilot_verified,
  superseding the NOT_ADOPTED probe (human-cadence single calls)
  with parity terms; format public slowdown recorded.

## Bugs found by tests/fuzz and fixed
1. take_digits rejected 1-digit hours next to a following digit
   check misapplied — `9:00` failed while `09:00` passed.
2. ISO read closure propagated None on the separator after a
   1-digit month (`2026-8-05` failed). Both fixed; fuzz clean.

## Gates (release native, BUILD_PROVEN)
- cargo test workspace: 125 passed.
- pytest duration + parity + timers parity: 254 passed.
- ruff clean; compileall OK.
- Bench (median of 7): public parse_duration 1.681x, parse_when
  0.996x, format 0.668x (direct 5.6x/3.6x/2.7x). Identical true.

## Residuals
- Full suite not rerun; focused suites cover timer-dialog and
  top-bar consumers. format_remaining single-label public path
  stays slower (dispatch-bound) — recorded, not hidden.
