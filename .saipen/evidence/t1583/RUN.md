# T-1583 RUN — timers + interval_schedule window_probe Rust slice

Phase trail: SCOUT -> BUILD -> VERIFY (this receipt). Port in working tree
from prior session slice; verified and closed this session.

## What shipped (working tree, uncommitted)
- Rust core: rust/crates/fastprompter-core/src/timers.rs (605 lines, 11 tests),
  rust/crates/fastprompter-core/src/interval_schedule.rs (48 lines, 1 test).
- PyO3: timers_* (11 exports) + interval_window_probe in
  rust/crates/fastprompter-python/src/lib.rs.
- Dispatch: src/fastprompter/core/timers.py (alarm_display, temperature_color,
  _heal_bool/_heal_int/_heal_volume/_heal_sound_rules, _rule_matches_window,
  occurs_on_date, occurrences_in_month, timers_on_date, month_markers;
  _py_ canon retained, _heal_row gate keeps surrogate/out-of-i64 on canon);
  src/fastprompter/core/interval_schedule.py _py_window_probe + dispatch.
- REQUIRED_NATIVE_FUNCTIONS += 12 names in native_backend.py.
- Consumers inherit dispatch: ui/timer_dialog.py (month_markers,
  timers_on_date, alarm_display), main.py _heal_volume.
- Bench: tools/rust_timers_bench.py -> rust/migration/reports/timers_bench.json.
- Registry: decisions fastprompter.core.timers + fastprompter.core.interval_schedule
  = pilot_verified (key order preserved; inventory generator NOT rerun —
  it resets hand decisions, see registry note in FUTURE).

## Gates (this session, .venv python)
- cargo test workspace: 115 passed.
- pytest tests/test_rust_timers_parity.py tests/test_rust_interval_schedule.py: 210 passed.
- pytest tests/test_timers.py tests/test_timer_dialog_wave.py tests/test_missed_attention.py
  + parity batch: 363 passed total batch run.
- ruff check touched files: clean. compileall: OK.
- Bench (median of 7, 500 timers/501 alarms/200 rules): timers_on_date 1.433x,
  month_markers 1.458x, alarm_display 6.563x, heal_sound_rules 0.984x,
  temperature_color 2.743x; outputs_identical true.
- Qt bench tools/rust_timer_calendar_bench.py: monthly 1.71x, mixed 1.15x,
  alarm_tick 2.45x, daily 0.81x (Qt-bound selection path).

## Honest residuals
- heal_sound_rules 0.984x: row marshalling dominates; load-time only.
- themes registry decision absent at HEAD (pre-existing, not this ticket).
- Full suite not rerun (16+ min); focused suites above cover the slice.
