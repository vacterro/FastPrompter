# T-1627 / T-1628 — why the full suite aborted, and what was repaired

Date: 2026-12-14
Context: the XIX handoff's `CURRENT_VERIFICATION` gate could not be claimed
PASS because `pytest tests/ tests_smoke/` aborted at ~85 % on a
pytest-timeout thread dump. Two runs were spent turning that dump into facts.

## What the dump actually showed

First run (`.saipen/evidence/t1622/full_suite.log`):

* main thread inside `conftest.py:298 app.setStyleSheet(sheet)` — the
  typography-restore fixture;
* **12 live `fastprompter-undo-write` threads** in a process whose tests had
  finished;
* two `FastPrompter audio` threads and several idle `ThreadPoolExecutor`
  pools.

Widget count was measured with the existing opt-in lifetime trace
(`FASTPROMPTER_QT_LIFETIME_TRACE=1`, 386 records): first test 0 widgets, last
72, peak 148, threads 2. **No widget accumulation** — the "thousands of live
widgets" hypothesis is FALSE for this suite and was dropped.

## Repair 1 (T-1627): a discarded window left its undo writer behind

`_dispatch_undo_save` starts one persistent `fastprompter-undo-write` thread
per window. Only `_wait_for_undo_saves` — the CLEAN shutdown drain — sets the
quit flag that lets it leave `cv.wait()`. The discard path,
`tests/_qt_retire.retire()`, never called it, so the thread waited for the
life of the process. The dump found twelve.

`stop_undo_writer(timeout_s)` is the discard seam: it drops the queued backlog
(undo history is secondary data by that module's own contract), signals quit,
joins bounded, and prunes the bookkeeping. `retire()` calls it, so a discarded
window owns nothing that outlives it. The clean drain is untouched and still
reports publication failure. Controls:
`tests/test_undo_writer_lifecycle_t1627.py` (5).

Measured effect: the same dump after the repair shows **5** writers instead of
12, and the suite advanced from 85 % to 80 %+ with far shorter wall time.

## Repair 2 (T-1628): theme repolish cost is process history

Re-running with `--timeout=300` produced the timeout again, now in
`src/fastprompter/ui/theme_mixin.py:222 app.setStyleSheet(app_qss)` from
`tests/test_visual_scale_silo_click_regression.py::test_vs04_theme_repolish_keeps_typography_without_click`.

That test alone: 0.9 s. In the suite at 80 %: beyond 300 s. The mechanism is
already documented in `.saipen/KNOWLEDGE/cards/qt-suite-cost-is-process-history.md`
— `setStyleSheet` repolishes every widget the process still owns, so its cost
tracks accumulated history, not the stylesheet string (measured here: 0.7 ms
with zero live widgets, 401 ms with 6,000).

Fix, following the card's rule: VS04 now runs in `tests/_vs04_theme_child.py`
(fresh `QApplication`, fresh temp root, one window). Every VS04 assertion moved
with it — font size, UI scale, stylesheet presence and editor geometry must all
survive a repolish — plus a negative control that must fire, so a comparator
that went blind fails as `VS04_NEGATIVE_CONTROL_MISSING` instead of passing an
empty check.

## What was deliberately NOT done

* No test deleted, no assertion weakened, no skip broadened.
* The clean-shutdown drain was not repurposed for discarding (its contract is
  "history was published"; a discard cannot honour that).
* Widget-scope globals were not purged wholesale: 93 module-scoped fixtures
  legitimately keep windows alive, so a blanket purge would destroy live test
  state. Only the specific leak was repaired.

## Tooling added

`conftest.py` now measures the typography restore and writes one bounded
stderr line when it exceeds 1 s:

```
FP-TYPOGRAPHY-RESTORE 4.21s (#3) repolish cost is live widget history
```

A future slow restore is therefore a number in the log, not a mystery thread
dump.

## Honest status

The two defects above are real and repaired with controls. They are NOT
proven to be the only reasons the suite is slow on this machine: it also runs
alongside several other agent processes (measured: many unrelated
`python.exe` workers), and the first run's box aborted at 85 % while the
instrumented run was killed externally at 4 %. The gate stays open until one
complete run produces a final summary.
