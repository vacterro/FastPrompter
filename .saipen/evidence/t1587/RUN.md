# T-1587 RUN — silo_presets label_for slice

Slice: label_for from fastprompter.core.silo_presets.
presets_dir/load_presets/_CACHE stay Python (resource path,
filesystem, cache).

## What shipped (working tree, uncommitted on top of 7d7a0ee)
- Rust core: rust/crates/fastprompter-core/src/silo_presets.rs
  (ntpath splitdrive-aware basename; splitext leading-dot rule;
  Unicode Nd ranges for the order prefix; Python strip set).
- PyO3: silo_presets_label_for; name in REQUIRED_NATIVE_FUNCTIONS.
- Python: _py_label_for canon retained; label_for dispatches;
  surrogate unsupported on canon.
- Bench: tools/rust_silo_presets_bench.py ->
  rust/migration/reports/silo_presets_bench.json.
- Registry: fastprompter.core.silo_presets = pilot_verified.

## Bugs found by fuzz and fixed (canon-exact forks)
1. ntpath.basename is splitdrive-aware: `//x.md` basename is empty
   (the whole string is the UNC drive), `//srv/sh/f.md` -> `f.md`.
   First port used last-separator only. Fixed to splitdrive tail.
2. A char-boundary panic in the first drive_len draft (byte index
   inside a multibyte char) — fuzz caught it; index math redone in
   char space. \d is Unicode Nd (Arabic-Indic, fullwidth strip; ²/½
   do not), pinned against unicodedata 15.0.0.

## Gates (release native, BUILD_PROVEN)
- cargo test workspace: 120 passed.
- pytest test_silo_presets + test_rust_silo_presets_parity: 17 passed.
- ruff clean; compileall OK.
- Bench (median of 7): public 1.273x small / 1.21x big; direct
  6.7x / 6.0x. outputs_identical true.
- Fuzz seeds 1587/7/99 x6000: 0 mismatches.

## Residuals
- Full suite not rerun; focused suites cover the slice and its
  loader caller. presets_dir/load_presets stay Python by design.
