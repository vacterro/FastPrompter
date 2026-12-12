# T-1588 RUN — shortcut_display composition slice

Slice: shortcut_display value strip + tooltip_with_shortcut
composition from fastprompter.ui.shortcut_display. SPEC/FIXED
tables, DEFAULT_PROFILE read and tr() stay Python (data + i18n).

## What shipped (working tree, uncommitted on top of b3ee769)
- Rust core: rust/crates/fastprompter-core/src/shortcut_display.rs
  (single-arg format mirror: {{ }}, {}, {0}, specs; auto/manual
  mixing refusal; Refused -> canon exception via Python branch).
- PyO3: shortcut_display_value + shortcut_display_tooltip; names
  in REQUIRED_NATIVE_FUNCTIONS.
- Python: _py_shortcut_display/_py_tooltip_with_shortcut canon
  retained; wrappers dispatch; surrogate unsupported on canon.
- Bench: tools/rust_shortcut_display_bench.py ->
  rust/migration/reports/shortcut_display_bench.json.
- Registry: fastprompter.ui.shortcut_display = pilot_verified,
  with the slowdown recorded as such (0.729x/0.929x).

## Bugs found by probes and fixed
- CPython forbids mixing manual {0} and auto {} in one format
  string (ValueError both directions). First port accepted mixes;
  fuzz/probe caught 2 mismatches. Numbering state added; 3000-case
  format fuzz then 0 mismatches (exception types compared too).

## Gates (release native, BUILD_PROVEN)
- cargo test workspace: 122 passed.
- pytest test_rust_shortcut_display_parity +
  test_shortcut_hover_t1410: 38 passed.
- ruff clean; compileall OK.
- Bench (median of 7): public tooltip 0.729x, value 0.929x —
  SLOWER than canon. Direct strip 0.152ms vs 0.497ms. Recorded
  honestly: parity adoption, not a speedup (themes precedent).

## Residuals
- Full suite not rerun; focused suites cover the hover/tooltip
  consumers. Gate-or-retire reconsideration noted in registry.
