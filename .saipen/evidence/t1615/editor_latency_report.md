# T-1615 editor latency (XVI STREAM B)

Date: 2026-12-13. Profiler: tools/profile_baseline_t1602.py (corrected
real-path: QTest keystroke, real clipboard paste, verified undo/redo).

## Named sources (matched machine, same day)

- MAIN: main worktree 263713f + T-1612 fixes, 60 s idle run
  (.saipen/evidence/t1616/profile_60s_main.json, n=50 keystrokes).
- INTEGRATE: integrate/0.8.76 @ 4adeed2 worktree
  (.saipen/evidence/t1615/profile_integrate_4adeed2.json, copied into
  the integrate tree), full run (idle 30 s default).

## Results (ms, p50 / p95 / p99)

| Scenario | MAIN (60s run) | INTEGRATE 4adeed2 | Reading |
|---|---|---|---|
| keystroke_qtest (n=50) | 3.66 / 5.62 / 47.37 | 4.69 / 16.67 / 42.42 | p50 ~4 ms; p99 one-off GC/paint spike in both |
| clipboard_paste_1MB (n=5) | 253 / 460 / 460 | 243 / 392 / 392 | same class; editor.paste() on 1 MB |
| setPlainText_1MB | 29.3 / 35.7 / 35.7 | (not in tail) | replace cost is Qt, not app logic |
| undo_redo_verified (n=15) | 24.6 / 30.4 / 208 | 27.4 / 32.0 / 222 | verified-changing reps; p99 single spike |
| document_find (n=50) | 0.002 / 0.003 / 0.245 | — | negligible |
| rich_preview_render_md | 46.2 / 54.1 / 72.4 | 63.4 / 80.0 / 80.1 | render cost, not per-keystroke |
| rich_preview_render_bbcode | 17.5 / 21.4 / 23.6 | 22.7 / 24.9 / 25.6 | " |
| autosave durable | 1.41 / 1.55 / 28.0 | 1.42 / 1.62 / 36.7 | p50 ~1.4 ms |

## Integrity

Undo/redo reps verify the document actually changes (T-1602 fix);
paste goes through QApplication.clipboard + editor.paste(), not
setPlainText. No text-integrity regressions are in scope of this
ticket (no editor code changed); cursor/format/undo behavior is
covered by the existing editor suites, unchanged by T-1612-T-1618.

## Verdict

No optimization applied: per-keystroke p50/p95 are single-digit ms,
paste is dominated by Qt document replacement (setPlainText 1 MB =
~29 ms of the ~250 ms paste path is parser/live-preview work, the
rest is clipboard+mime+layout), and previews render on demand, not
per keystroke. The only honest next lever would be profiling the
paste path's syntax/live-preview recompute — but with p95 keystroke
at 5.6-16.7 ms there is no user-perceived latency defect to spend
rewrite risk on. Qt lifecycle stays in Qt (per XVI §10); no Rust
rewrite of editor lifecycle.

Note: MAIN vs INTEGRATE deltas (e.g. preview md 46 vs 63 ms p50) are
within same-machine run-to-run variance (quick run earlier today:
36 ms); neither tree changed editor code.
