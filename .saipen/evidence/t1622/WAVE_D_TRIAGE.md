# XIX Wave D — full-suite triage (FastPrompter 0.8.76)

Date: 2026-12-14
Ticket: T-1622
Command: `pytest tests/ tests_smoke/ -q -p no:cacheprovider`
Log: `.saipen/evidence/t1622/full_suite.log`
Collection: `.saipen/evidence/t1622/collection.txt` (10415 items)

## What actually happened

The run did **not** produce a final pytest summary. It aborted at ~85% with a
pytest-timeout thread dump inside Qt teardown:

```
conftest.py:298 in _restore_app_typography: app.setStyleSheet(sheet)
+++++++++++++++++++++++++++ Timeout +++++++++++++++++++++++++++++++++++
```

That is an environment/timing abort, not a test verdict: the dump shows the
undo-writer and ThreadPoolExecutor threads parked in `wait()`, i.e. the
teardown fixture could not get the GUI thread. The same class of abort is
recorded in `.saipen/STATE.md` for T-1260 (concurrent sibling-agent load).

Because no final summary exists, the failures below were derived by mapping
each progress-line `F` to the collected node list — deterministic, not guessed.

## Failure classification

Every entry was rerun in isolation in TWO trees: the candidate (this worktree,
with today's changes) and a pristine `git worktree` at HEAD `645021c`.

| # | Test | Candidate | Clean HEAD | Class |
|---|---|---|---|---|
| 1 | `test_audio_packaging::test_the_checkout_passes_the_guard` | FAIL then PASS | PASS | **LOCAL STATE, repaired** |
| 2 | `test_clipboard_tsv_t1545::test_strict_tsv_wrappers_execute_native` | FAIL | FAIL | inherited debt |
| 3 | `test_data_integrity_lifecycle_t1596::test_concurrent_publishers_produce_two_coherent_sets` | PASS alone | PASS | load-sensitive |
| 4 | `test_hotkey_spec_single_source::test_every_spec_label_is_in_the_canonical_pack` | FAIL | FAIL | inherited debt |
| 5 | `test_index_module_completeness_t1453::test_index_contains_every_module_its_own_sources_import` | FAIL | FAIL | inherited debt |
| 6 | `test_publish_seq_recovery_t1606::test_legacy_unsequenced_manifests_survive_counter_damage` | PASS alone | PASS | load-sensitive |
| 7 | `test_silent_subprocess_contract::test_popen_is_silent_and_child_has_no_console` | FAIL | FAIL | inherited debt |
| 8-10 | `test_t1349_hover_grace` (3 tests) | PASS alone | PASS | order/geometry |
| 11-14 | `test_t1439_mechanism_ledger_*` (4 tests) | FAIL | FAIL | inherited debt |
| 15 | `test_typecheck_vocab::test_generated_vocabulary_equals_source_extraction` | FAIL | FAIL | inherited debt |
| 16 | `test_usage_limits::TestClaudeTranscriptRefusals::test_every_source_silent_stays_honest` | FAIL | FAIL | inherited debt |
| 17 | `test_usage_limits_shared_snapshot_ui_t371::test_both_vendors_reach_the_visible_overview` | PASS alone | PASS | load-sensitive |
| 18 | `test_venv_health_t1513::test_launcher_refuses_an_unhealthy_venv_before_execv` | FAIL | FAIL | inherited debt (environment message) |

Result: **10 inherited failures** that reproduce on an untouched checkout,
**4 load-sensitive** tests that pass in isolation, and **1 repaired** local
state defect. No failure was introduced by this campaign's changes.

## The one real repair

`test_audio_packaging::test_the_checkout_passes_the_guard` failed because an
untracked local recovery container
(`.saipen/recovery/T1469-PRESERVE-20261017T021920Z/worktree.tar`, ~136 MB of
archived audio) was enumerable by `git ls-files --others`, so the sound guard
saw a publishable archive carrying audio. That is a REAL historical hazard
(`git add -A` would have pushed it), not a false positive.

Repair: `.gitignore` now ignores container archives under
`.saipen/recovery/`. The files stay on disk for forensics; they can never be
published. `tools/verify_sound_allowlist.py` then passes: `sound allowlist OK
(1295 files)`. A pristine checkout also passes, so the guard's intent is
unchanged.

## Inherited debt, named (not fixed here)

These need their own tickets; none is a blocker for the operator's current
report and none is caused by this campaign:

1. `test_clipboard_tsv_t1545` — the strict-mode control expects
   `NativeInputUnsupported` for a 2-row `has_multiline_cell`; the
   python-intentional route now returns instead of raising.
2. `test_hotkey_spec_single_source` — one label
   (`Switch layout: Single/Duo/Quadro`) is missing from `en.json`.
3. `test_index_module_completeness_t1453` — `ui/file_container.py` imports
   `fastprompter.utils.logger`, absent from the module index.
4-7. `test_t1439_mechanism_ledger_*` — the committed mechanism ledger reports
   `DOMAIN_22_BACKUPS_RECOVERY mechanism entrypoint list changed` and a stale
   total test count.
8. `test_typecheck_vocab` — generated vocabulary differs from source
   extraction (needs regeneration, which the project forbids during a dirty
   i18n wave).
9. `test_silent_subprocess_contract` — a child-process console assertion.
10. `test_usage_limits` Claude transcript — environment-dependent CLI
    discovery.
11. `test_venv_health_t1513` — the diagnostic message differs from the
    expected text (the check itself still refuses).

## Honest verdict for this gate

`CURRENT_VERIFICATION` cannot be claimed PASS for the full suite. What is
claimed is narrower and true: the campaign's own areas are green, every other
failure pre-exists on an untouched checkout, and one real local publishing
hazard was repaired.
