# T-1585 RUN — path_safety codec slice (validate/fs/alloc)

Slice: validate_component, _readable_prefix, fs_component,
alloc_fs_names (+ _digest/_ci_component_key helpers) from
fastprompter.utils.path_safety. Containment helpers (safe_join,
is_within*, capture_resolved_root, recovery_path_owned,
unique_temp_path) stay Python by design: host os.path semantics.

## What shipped (working tree, uncommitted)
- Rust core: rust/crates/fastprompter-core/src/path_safety.rs
  (Windows splitdrive mirrored: char-wise X: drive + two-separator
  UNC with separator-vs-colon precedence; reserved-stem scan;
  self-contained SHA-1 byte-identical to hashlib.sha1).
- PyO3: path_safety_validate_component / _fs_component /
  _alloc_fs_names; names added to REQUIRED_NATIVE_FUNCTIONS.
- Python: _py_validate_component/_py_fs_component/_py_alloc_fs_names
  canon retained; public wrappers dispatch via native_backend.
  Non-str and lone-surrogate input is unsupported (canon arm), never
  counted as native coverage in strict_rust.
- unicode_compat::lower: ASCII fast path (byte scan), same output.
- Bench: tools/rust_path_safety_bench.py ->
  rust/migration/reports/path_safety_bench.json.
- Registry: fastprompter.utils.path_safety = pilot_verified.

## Bugs found by fuzz and fixed (canon-exact forks)
1. UNC: `//x`, `/\o`, `\/o` are drive-qualified in ntpath.splitdrive;
   first port only handled `\`. Fixed to two-separator rule.
2. Drive char is char-wise, not byte-wise: `ж:x`/`ß:x` are drives.
3. Separator-first beats colon: `/:x` is NOT a drive (absolute arm).
5000+8000-case hostility fuzz x4 seeds (1585/7/99/4242): 0 mismatches.

## Gates (release native, BUILD_PROVEN)
- cargo test workspace: 116 passed.
- pytest test_path_safety + test_rust_path_safety_parity +
  test_rust_unicode_parity_t1545: 115 passed.
- ruff clean; compileall OK.
- Bench (median of 7): public validate 1.277x, fs 1.226x,
  alloc 0.812x (405-name Vec<String> marshaling dominates);
  direct validate 5.1x, fs 2.0x, alloc ~parity. outputs_identical true.

## Honest residuals
- alloc public path slower: PyO3 conversion of 405 names per call.
  Direct core ties canon. Batch ownership API would fix it.
- Full suite not rerun; focused suites cover all codec consumers
  (main.py cats, portable_backup, silo_bundle naming, state.py).
- Drive semantics encode the Windows contract explicitly; on a POSIX
  host the canon splitdrive would differ — port documents this.
