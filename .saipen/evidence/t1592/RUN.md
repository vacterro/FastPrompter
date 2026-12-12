# T-1592 RUN — voice_store parse_thresholds slice

Slice: parse_thresholds from fastprompter.core.voice_store.
SQLite VoiceStore, pack roots/scans, DEFAULTS stay Python.

Note: the first SCOUT pick (translations) was superseded at
checkpoint time — registry NOT_ADOPTED probe for tr() stands
(dict lookup; pack is data). voice_store was the open pick.

## What shipped (working tree, uncommitted on top of 63369ea)
- Rust core: rust/crates/fastprompter-core/src/voice_store.rs
  (int() mirror: Nd digits, underscores, signs; known-set filter;
  dedupe; descending sort; inf element -> Overflow sentinel).
- duration.rs: is_py_space/digit_value exposed pub for reuse.
- PyO3: voice_store_parse_thresholds; name in
  REQUIRED_NATIVE_FUNCTIONS.
- Python: _py_parse_thresholds canon retained; wrapper classifies
  elements (bool/int/float/text/bytes/other); surrogate and
  out-of-i64 unsupported in strict; Overflow reproduces canon.
- Bench: tools/rust_voice_store_bench.py ->
  rust/migration/reports/voice_store_bench.json.
- Registry: fastprompter.core.voice_store = pilot_verified.

## Bug found by fuzz and fixed
bytes/bytearray elements: int(b"300") == 300 in the canon, but the
first classifier sent them to Other (dropped). Fixed by decoding
bytes elements as text; fuzz then clean over 4000 cases.

## Gates (release native, BUILD_PROVEN)
- cargo test workspace: 129 passed.
- pytest test_voice_runtime + test_rust_voice_store_parity: 29 passed.
- ruff clean; compileall OK.
- Bench (median of 7): public text 2.607x, list 1.178x.
  outputs_identical true.

## Residuals
- Full suite not rerun; focused suites cover load/save consumers.
  Objects with __int__/__index__ stay on the canon (Other arm).
