# T-1614 startup performance (XVI STREAM B)

Date: 2026-12-13. Method: stage probe (.saipen/evidence/t1614/startup_probe.py,
3 fresh processes per tree) + profiler window_build/cold-start scenarios.

## Sources

- MAIN: main worktree 263713f + T-1612 fixes.
- INTEGRATE: integrate/0.8.76 @ 4adeed2 worktree
  (probe copied to $INT/.saipen/evidence/t1614/).

## Stage breakdown (ms, median of 3 fresh processes)

| Stage | MAIN | INTEGRATE | Note |
|---|---|---|---|
| import_qtwidgets | 38 | 43 | interpreter/Qt import |
| app_construct | 14 | 18 | QApplication |
| sandbox_install | 74 | 71 | storage context (probe-only stage) |
| import_smoke_support | 297 | 355 | imports fastprompter.main et al. |
| window_create | 1733 | 1432 | THE critical path (single observation per process) |
| first_processevents (first paint chance) | 33 | 42 | |
| first_keystroke_landed | 25 | 27 | verified landed=True every run |
| TOTAL to first keystroke | ~2216 | ~2068 | same class |

Profiler cross-check (same day): window_build p50 1289 ms (main 60 s run,
n=5) / 1320 ms (integrate full run, n=5); process cold start
(interpreter+Qt only, no window) p50 ~131 ms. Warm/cold distinction:
the probe above is cold-process every run; in-process window rebuilds
(profiler) skip interpreter+import stages.

## Bottleneck identification

window_create dominates (~1.2-2.1 s of ~2.1 s total). The import chain
(main module via smoke support) is second (~0.3-0.45 s). Everything
else is noise (<0.1 s each). MAIN vs INTEGRATE deltas are within
run-to-run variance (window_create ranges overlap: 1230-2122 ms);
neither tree changed startup code in T-1612..T-1618.

## Verdict

No optimization applied this cycle: there is no measured before/after
delta to claim, and shaving window_create would require restructuring
main-window construction (lazy panels, deferred theme/db work) with
regression risk across the whole UI suite — out of proportion to a
single-window ~1.3 s build that the profiler itself measures at
p50 1.29-1.32 s in-process. The honest deliverable is the breakdown:
if a future ticket attacks startup, window_create internals
(init_ui cost split) is the only lever worth pulling, and import
eagerness second. No startup improvement is claimed from isolated
kernel benchmarks.
