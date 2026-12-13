# T-1616 CPU/RAM/process lifecycle (XVI STREAM C)

Date: 2026-12-13. Source identity: main worktree 263713f + T-1612 fixes
(same routing/code as integrate 4adeed2 for measured paths; profile run
on main because the sandbox/contracts live there — integrate delta is
backup-only and does not touch startup/idle/shutdown code paths).

## Idle (60 s, running Qt event loop, profile_baseline_t1602)

File: profile_60s_main.json (2026-12-13T21:37:02Z)

- cpu_percent: 1.849% over 60 s (process_time/wall)
- timer_ticks_100ms: 548 (i.e. the 100 ms probe timer fired ~9.1/s;
  loop does processEvents+sleep(5ms), so wakeups are probe-driven,
  not app polling storms)
- os_threads: 9; python_threads: 4
- child_processes: UNAVAILABLE (psutil absent; ctypes child count not
  implemented in profiler — reported honestly, never invented)
- working_set_mb: 167.7; peak_working_set_mb: 176.4; private_bytes_mb: 160.4

Comparison: T-1602 quick run earlier today showed idle 6.239% over 3 s
(window-build afterglow) — the 60 s steady-state is the representative
number. No optimization was applied: 1.85% single-core at idle with a
deliberate 100 ms timer is not a polling defect; reducing it further
would mean touching persistence/timer semantics for no measured gain.

## Memory

WS 167.7 MB / private 160.4 MB after window build + scenarios on a
synthetic profile. Peak 176.4 MB. No growth loop observed in 60 s.

## Shutdown: retire is NOT exit (the T-1616 trap)

Cross-process probe (run_exit_probe.py -> exit_probe_child.py):

- close_quit: window.close() + app.quit() -> process died, exit 0,
  total 3585 ms from spawn (READY at 1521 ms, internal close+quit
  119 ms, remainder interpreter/Qt teardown). Proof: parent wait()
  returned.
- retire_only: factory.retire(win) took 1782 ms and the process was
  STILL ALIVE afterwards (alive_after_retire=true) — retire drains
  owned subsystems but neither closes the window nor quits the app.
  Parent terminated its own child.

Profiler's shutdown_retire_ms (22.7 ms in the 60 s run) measures only
retire() on an already-idle window — it must never be quoted as
process-shutdown time. The honest process-exit number is the
close_quit probe above.

## Verdict

No code change: measured steady-state idle CPU (1.85%), memory
(167.7 MB WS) and thread counts (9 OS / 4 Python) show no runaway
work; the one genuine finding is methodological — retire != exit,
now proven cross-process. Backup/sync semantics untouched (scheduled
backup disabled in probe via FASTPROMPTER_DISABLE_SCHEDULED_BACKUP=1,
as in the profiler).
