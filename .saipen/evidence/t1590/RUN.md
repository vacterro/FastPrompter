# T-1590 RUN — limits scan slice

Slice: scan_text regex scan from fastprompter.core.limits.
LimitState/datetime assembly and assume_window stay Python.

## What shipped (working tree, uncommitted on top of e3a0dfb)
- Rust core: rust/crates/fastprompter-core/src/limits.rs
  (regex crate, canon patterns verbatim; char-indexed 4000-char
  tail and ±60 window; timedelta-overflow mirror).
- PyO3: limits_scan (None = canon OverflowError, wrapper
  reproduces via canon); name in REQUIRED_NATIVE_FUNCTIONS.
- duration.rs: add_days_pub exposed for the reset triple math.
- Python: _py_scan_text canon retained; scan_text dispatches;
  aware now / surrogate unsupported in strict.
- Bench: tools/rust_limits_bench.py ->
  rust/migration/reports/limits_bench.json.
- Registry: fastprompter.core.limits = pilot_verified.

## Bug found by fuzz and fixed
Huge relative deltas (`in 999...h`): canon raises OverflowError
from timedelta()/int() digit limits; first port silently dropped
the match. Port now mirrors the raise decision (component caps,
4300-digit int limit, year range) and the wrapper re-raises via
the canon. Fuzz seeds then clean.

## Gates (release native, BUILD_PROVEN)
- cargo test workspace: 126 passed.
- pytest test_limits + test_rust_limits_parity: 28 passed.
- ruff clean; compileall OK.
- Bench (median of 7): public 1.114x, direct 1.072x on long
  transcripts. outputs_identical true. Modest win, recorded.

## Residuals
- Full suite not rerun; focused suites cover the scanner. The
  module has no direct src/ caller today (watcher surface), so
  the slice is parity seat + future batch entry.
