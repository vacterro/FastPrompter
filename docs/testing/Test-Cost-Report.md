# Test Cost Report (T-1509 + T-1510, SRC-184/SRC-185)

Measured on this repository, on an idle machine unless stated. Every "after"
number is from the same command as the "before" number; the full-suite result
is recorded in the final section once the release plane run finished.

## Summary

The campaign targeted wasted work, not test count. Nothing was deleted,
skipped, mocked down, or moved out of the release tier.

Landed:

1. a conservative change-impact planner (`tools/test_impact.py`);
2. a single-stream staged-index read for the git completeness control;
3. a validated per-file collection inventory for the mechanism ledger;
4. stress markers plus a Tier 0-4 runner (`tools/test_tier.py`);
5. a machine-readable performance report (`tools/test_perf.py`);
6. a negative control proving the theme x scale clipping guard can still fail,
   and process isolation for that matrix (fresh child: ~18 s instead of the
   140-200 s it cost inside the accumulated suite process).

T-1510 then made those tools fail-closed: the collection cache validates
source/helper dependency closures, the effective tier cannot be lower than
the planner's requirement, test-support and tool changes select their
consumers, `--base` keeps committed changes in scope, stale ownership
escalates, empty selections are decisions (never a PASS), Tier 0 fails when
ruff is unavailable, and JUnit results are attributed only through an
immutable run record.

## Measured savings

| Check | Before | After | What changed |
|---|---:|---:|---|
| `test_index_contains_every_module_its_own_sources_import` | 110.99 s | 5.87 s | one `git cat-file --batch` stream instead of one `git show` per staged file |
| that whole module (3 tests -> 12 tests, 9 new controls) | 116.1 s | 21.0 s | same |
| mechanism-ledger red-control module (19 tests) | 217.2 s | 33.9 s | per-file collection inventory + AST memoization |
| one `derive()` call | ~23.3 s | 7.3 s cold, 4.4 s warm | memoized `imported_modules`, reused index in `classify_planes` |
| collection answer for 391 test files | ~24-55 s subprocess | 0.06 s when the inventory is valid | content-keyed per-file inventory |
| theme x scale clipping matrix | 140.64 s | 17.07 s | matrix moved to its own child process with a fresh QApplication |
| Tier 0 static preflight | n/a (did not exist) | 6.1 s | syntax + module resolution + scoped ruff |
| new control tests (impact selector + cost tooling) | n/a | +21.8 s | IMPACT/PERF controls |

Cold-cache caveat: the first ledger derivation in a fresh checkout still pays
one real collection pass (measured 23-55 s depending on load). Every later
answer, and every one-file red control, reuses the inventory.

Measured on the final run: the three targeted modules saved **402 s** against
the T-1505 baseline (index 95 s, ledger 183 s, matrix 124 s) while gaining 42
new control tests (+22 s). The full plane landed at **2,486 s (41:26) versus
2,643 s (44:03)**, a modest end-to-end gain because unrelated modules
(kanban, topbar idle, settings) ran slower in this pass. The per-module
numbers are the attributable saving; the wall difference also carries machine
and ordering variance.

The larger saving is operational: a normal iteration runs Tier 1 (seconds to
a few minutes) instead of the 44-minute plane, and the plane runs once per
stable release candidate rather than once per correction.

### Planner breadth on this monolith

Sampled source edits — `core/weather.py`, `ui/limit_account_selector.py`,
`core/duration.py`, `core/interval_presets.py`, `core/markdown_refs.py`,
`core/silo_index.py`, `core/audio_level.py` — all resolve to Tier 2 BROAD:
their transitive dependents reach `main.py`, so the plan includes the
app-constructing tests and the smoke plane (199-316 of 394 test files). That is
the honest conservative answer for a single-window application, not a bug: a
test that constructs `FastPrompter` does exercise the changed module. The
planner's value here is deterministic completeness and an explicit escalation
record, not a dramatic shrink for core edits. Real iteration savings come from
Tier 0 (6 s), Tier 1 for test-only/leaf changes, stress exclusion in Tiers 1/2,
and running the full plane once per release candidate instead of four times.

## Theme x scale clipping test — process isolation, not weaker assertions

Probe: `.saipen/evidence/t1509/probe_theme_matrix.py` (real offscreen window,
same `_clipped_buttons` helper). In a fresh process the full 15 theme x 3 scale
matrix takes ~16 s: `apply_theme` 14.9 s (15 global repolishes cost 7.6 s),
`apply_scaled_ui` 0.4 s, event processing 1.1 s, clipping scan 0.2 s. Of the 27
`change_theme` calls, 12 already skip a byte-identical application stylesheet.

The same matrix measured 140.6 s in the T-1505 run and 199.6 s in the T-1509
run 1, because a global repolish walks every widget the shared process has
ever created. The matrix body itself was not the cost.

A candidate loop that applied each theme once and only walked the scales
produced a **different clipping finding set** (61 vs 75 findings in the probe
environment), so the per-scale state transition was not flattened. Instead:

* the matrix runs in `tests_smoke/_theme_matrix_child.py` — fresh QApplication,
  fresh temp data root, one hidden window (shown windows resolve a different
  font baseline and produced false findings), every theme and every scale;
* the child squeezes one button on purpose and requires the same helper to
  report it; exit 3 = clipped labels, exit 4 = the control did not fire;
* the parent test keeps its name (recorded evidence stays attributable) and
  asserts both markers;
* an in-suite negative control (`test_the_clipping_detector_reports_a_squeezed_button`)
  still exercises the helper directly.

The contract is unchanged: every theme, every scale, every visible button,
and a clipped button still makes the test red.

## Qt modal lifecycle stress — tiered, not weakened

`tests/test_modal_dialog_retirement_tnext.py` (241 s) and the 100-cycle timer
dialog test (48 s) keep every iteration. Their five 20/50-cycle repeats plus
the 100-cycle test now carry `@pytest.mark.stress`:

* Tier 1/2 exclude them (`-m "not stress"`) — 70 representative lifecycle
  cases remain in the modal module;
* Tier 3 and Tier 4 execute all of them, unchanged.

The 17 fixed `QTest.qWait(350)` calls were measured at ~6 s in total; they
were left alone rather than replaced with a bespoke bounded-wait helper,
because the yield was small and the waits are what lets deferred deletes
actually run in the shared event loop.

### Fixture construction

`--durations=0` on three representative ownership routes shows the `host`
fixture (a full `FastPrompter` window) at **0.62-0.81 s setup** against
**0.27 s call**; across 75 tests that is roughly 50 s of the module's measured
time spent building windows. Reusing one host across tests was rejected: the
tests deliberately drive it through accept/reject/close and assert its child
list, timer state and focus lock, so shared mutable state would change what is
being tested. The tier split (stress cases out of Tiers 1/2) is the safe lever,
not fixture sharing.

For the clipping matrix the window construction is 0.885 s against a 14.9 s
`apply_theme` cost, so fixtures are not its driver either; process history was.

## Mechanism ledger — fail-closed collection

The old `collected_counts()` parsed stdout and ignored the exit code. It was
hiding a real collection error in this tree: `tests/_fresh_conflict_oracle.py`
raises at import without its harness env var. Now:

* only `test_*.py` files are submitted to pytest;
* a non-zero exit, a missing summary, or a parsed/summary mismatch raises
  `CollectionError` and caches nothing;
* the cache is a per-file inventory keyed by the root, every conftest, pytest
  configuration, interpreter/pytest/plugin versions, the effective child
  environment, and each file's content digest;
* adding a case to one file recollects one file, not the plane;
* 17 controls in `tests/test_test_cost_t1509.py` cover invalidation, doctored
  entries, failure-no-cache, split-vs-full equivalence, wall-time truth, the
  source fingerprint, tier policy and the stress split.

Collection evidence is still not execution evidence: the ledger's `VERIFIED`
status comes only from a recorded JUnit run plus matching module digests.

## T-1510 hardening — measurements

The T-1509 optimizations were kept; the fail-open paths found by the
independent audit were repaired in `tools/test_impact.py`,
`tools/test_tier.py`, `tools/test_perf.py` and
`tools/audit_mechanism_ledger.py`.

| Check | Measured |
|---|---:|
| Tier 0 on the dirty tree (239 changed Python files) | 3.2 s (`syntax:239`, `module-resolution:99`, `ruff:239`) |
| impact-selector controls (36 tests incl. git temp repos) | ~20 s |
| cost/tier/provenance controls (54 tests) | ~55 s |
| ledger/index controls (78 passed, 1 skipped) | 142.7 s |
| documented `--verify` on the final tree (22/22 VERIFIED) | 7.3 s |
| first collection answer after the inventory schema change | 80.9 s (one graph build + one full collection) |
| warm collection answer for 528 test files | 0.14-0.22 s |
| dependency digests for 528 files, graph warm | ~0.01 s |

The graph is built at most once per changed tree (~5 s); the whole-project
stat key then answers repeated questions without parsing or re-collecting.
That is the price of making the cache source-sensitive: a source edit pays
the graph and only the affected entries re-collect, instead of trusting a
stale count.

New controls (87 total across the two modules):

* CACHE01-12: source/helper-driven parametrization, conftest, pytest config,
  local plugin hooks, proven-independence reuse, inventory add/remove,
  failed-collection and corrupted-record refusal, cold/warm equivalence.
* TIER01-10: pyproject/conftest FULL, dynamic import, broad lane, no silent
  downgrade, stress inclusion, explicit incomplete lane, metadata/command
  parity, CI full plane, failing stress case detects under escalation.
* SUPPORT01-08: test-helper consumers, Qt helper, build script, impact
  metadata, selector/tier/ledger tool controls, unknown executable, docs-only
  decision.
* Baseline: committed-since-revision scope, rename expansion, unresolvable
  baseline escalation, no-changes-since-baseline decision.
* Ownership: deleted invariant/regression escalation, declared replacement
  proof, VALID/REPLACED_WITH_PROOF/STALE_UNRESOLVED categories.
* Empty selection: no zero-test success, docs-only decision, no bare pytest,
  no accidental full-plane run.
* PROV01-10: stable identity, source edit during run, untracked conftest/
  pytest config/helper/new source, XML substitution, old-XML relabelling,
  UNKNOWN provenance, historical readability.

## Full suite

`uv run python -m pytest tests/ tests_smoke/ -q -p no:randomly`

| Run | Tree | Result | Wall |
|---|---|---|---:|
| T-1505 run 4 (baseline) | pre-campaign | 8,381 passed, 34 skipped, 1 xfailed | 2,643 s |
| T-1509 run 1 | new tests + optimizations, before re-record | 8,418 passed, 5 failed (4 ledger drift, 1 patched-call signature) | 3,094 s |
| T-1509 run 2 | signature fixed + ledger recorded from run 1 | 8,420 passed, 3 failed (ledger drift from a mid-run test edit) | 2,378 s |
| **T-1509 run 3** | **final source/test bytes** | **8,423 passed, 34 skipped, 1 xfailed, 0 failed** | **2,486 s (41:26)** |
| T-1510 run 1 | T-1510 tools, before the CLI `--` fix; pytest ran configured `testpaths` | 8,478 passed, 34 skipped, 1 xfailed, 0 failed | 3,247 s (54:06) |
| **T-1510 run 2** | **final source/test/tool bytes, exact canonical command** | **8,481 passed, 34 skipped, 1 xfailed, 0 failed** | **2,525 s (42:04)** |

T-1510 run 1 is kept in the record but is superseded: its run record showed
that argparse had swallowed the trailing pytest arguments, so the command was
pytest's configured `testpaths` (the same complete plane, without `-q`), and
the fix changed the tool. Run 2 was executed on the final bytes with
`tests/ tests_smoke/ -q -p no:randomly`, source identity
`5551a5d222f9129d...`, `source_stable: true`, `provenance: BOUND`.

`test_perf_summary.json` for run 2 is at
`.saipen/evidence/t1510/test_perf_summary.json` (run record and XML hash next
to `.saipen/evidence/t1510/full_suite_run2.xml`; pytest 9.1.1, Python 3.12.13,
16 CPU, offscreen Qt).

T-1509 runs 1-2 were the expected failure discovery: new tests after a
recorded run make the ledger refuse to claim VERIFIED (that is the invented-
staleness rule working), and one red control monkeypatched a function with the
old one-argument signature. Both were corrected; the ledger was re-recorded
from T-1509 run 3 and still reports 22/22 domains VERIFIED with `--verify`
exit 0.

After T-1509 run 3 the only changed bytes were the **generated** ledger
artifact (`docs/audit/MECHANISM_COVERAGE.json` + its Markdown inventory). No
source or test byte changed. Their only consumer,
`tests/test_t1439_mechanism_ledger_red_controls.py`, was re-run on the final
artifact: 18 passed, 1 skipped, plus `tools/audit_mechanism_ledger.py --verify`
exit 0.

T-1510 run 2 is +58 passing cases over T-1509 run 3 (the new CACHE/TIER/
SUPPORT/baseline/ownership/PROV controls) and +39 s wall (1.6%, within the
machine/order variance seen between T-1509 runs). No product source changed in
T-1510; the diff is the four verification tools, their control modules, the
tier/provenance documentation and the CI lint scope. The only post-run edit is
this narrative report; source, test and tool bytes are the ones the run
record names.

Closure note: the work above is verified on the final tree, but `T-1510` is
BLOCKED_EXTERNAL at ticket DONE because the SRC-185 coverage gate demands an
authenticated `core-unit`/`focused-unit` execution carrier for 8 derived
test-execution clauses. This repository has no `tools/core_unit.py` or
`tools/focused_unit.py`, focused-unit accepts only `tools/test_*.py` while the
project plane is pytest under `tests/`, and the installed engine offers no
project bootstrap. 15 of 23 clauses are terminal; the real run record, XML,
report and journal evidence exist, but no carrier receipt was fabricated to
bridge the gap.
