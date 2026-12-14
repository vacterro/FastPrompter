# Test Tiers and Verification Cost Policy (T-1509 / T-1510)

**Goal: fewer wasted runs, never weaker evidence.**

The release plane (`tests/` + `tests_smoke/`) is ~8,400 tests / ~44 minutes on
an idle machine. Running it after every patch is not verification, it is
repetition. The tiers below change **when** a check runs; they never change
what passing means. Tier 3 remains the authority for a release decision.

## The five tiers

| Tier | Lane | Command | What it proves |
|---|---|---|---|
| 0 | Static preflight | `uv run python tools/test_tier.py 0` | Changed Python compiles, resolves as a module under `src/`, and passes scoped ruff. No Qt window is constructed. |
| 1 | Changed code | `uv run python tools/test_tier.py 1` | The impact planner's conservative selection, stress-marked cases excluded. |
| 2 | Integration | `uv run python tools/test_tier.py 2` | Tier 1 plus every app-constructing test and every smoke test, stress excluded. |
| 3 | Release | `uv run python tools/test_tier.py 3` | The complete plane: `pytest tests/ tests_smoke/ -q -p no:randomly`. Nothing excluded. |
| 4 | Stress | `uv run python tools/test_tier.py 4` | Only `@pytest.mark.stress` cases: 20/50/100-cycle dialog lifecycle loops. |

`tools/test_tier.py` accepts `--dry-run` (print the command, run nothing),
`--json`, `--failures <junit.xml>`, `--base <verified-revision>`, and trailing
pytest arguments after `--`.

**Tiers 1 and 2 are advisory lanes for development. Tier 3 is the release
gate and must be green on the exact final tree.** A green Tier 1/2 run is not
a release PASS and must never be recorded as one.

### Escalation is binding (T-1510)

The effective execution tier is never lower than the planner's required tier:

```text
effective = max(requested, required)      # tiers 1..3
```

Requesting tier 1 for a `pyproject.toml`, root `conftest.py`, selector-policy
or unknown-executable change executes the FULL plane, prints the promotion,
and reports `requested_tier`, `required_tier`, `effective_tier` and
`escalated` in `--json`. Tier 4 is a targeted stress lane outside the release
hierarchy: it is not silently promoted, and it reports
`verification incomplete` when the plan requires the FULL plane.

An empty selection is a **decision, not a command**. The runner refuses to
emit a bare `pytest` (which would discover the whole plane) and reports:

* `NO_TESTS_JUSTIFIED` — an allowed documentation/protocol-only change; exit 0,
  explicitly not a test PASS;
* `UNVERIFIED_CHANGE` — selection cannot be justified; exit 2, no run.

### Mandatory static checks (T-1510)

Tier 0 runs the ruff **console script next to the running interpreter** (or
`ruff` on PATH). `python -m ruff check` in this environment prints nothing and
returns 1 on findings, so it was silently hiding results; and a missing ruff is
now a Tier 0 FAILURE, not a skipped step. `--json` lists every check that
actually ran (`syntax:N`, `module-resolution:N`, `ruff:N`).

### Process-isolated hot spots

A test that applies 15 themes x 3 scales repolishes every widget the **shared
process** has ever created. The theme x scale clipping matrix therefore runs in
`tests_smoke/_theme_matrix_child.py`: a fresh QApplication, a fresh temp data
root, one window, and a built-in squeezed-button control. The assertions are
the same; only the accumulated process history is removed. Measured: ~18 s in
the child against 133-200 s inside the full suite.

The 100-cycle timer dialog stress already ran in its own process for the same
reason. When a test's cost is dominated by global repolish or accumulated Qt
state, isolate the test — never weaken it.

## Change-impact selection (`tools/test_impact.py`)

The planner derives the test set from the tree, not from a remembered list:

* changed and new test files are always selected (they are the oracle);
* a changed source module selects every test file with a parsed import edge to
  it, plus the tests of its transitive dependents;
* a changed **test-support** module (`tests/_qt_retire.py`, `tests/helper.py`)
  selects the tests that import it, transitively through other helpers;
* owned regression tests come from `tools/test_impact_owners.json`;
* `tests/test_index_module_completeness_t1453.py` is a critical invariant and
  always runs;
* a changed tool selects its own controls (impact selector, tier runner,
  performance/provenance tool, ledger generator) and release/build validation;
* `--failures <junit.xml>` re-selects the files that failed last time.

It fails closed. Escalation is explicit and dynamic:

* a **hub** in the dependent closure (`main.py`, shared Qt infrastructure,
  `theme/themes.py`, ...) upgrades the plan to **BROAD INTEGRATION**: every
  test that imports `fastprompter.main` plus every smoke test;
* a changed **conftest/pytest configuration**, selector policy
  (`tools/test_impact_owners.json`), developer/build tool or unknown
  executable upgrades to the **FULL** plane;
* a dynamic import (`importlib.import_module` / `__import__`) or a module with
  no static test edge upgrades to **FULL**;
* a missing owned test or invariant is **STALE_UNRESOLVED** unless the owners
  file declares an existing replacement; it escalates instead of silently
  disappearing (`VALID` / `REPLACED_WITH_PROOF` / `STALE_UNRESOLVED`);
* documentation/protocol-only changes produce an explicit
  `NO_TESTS_JUSTIFIED` decision; an unjustified empty selection is
  `UNVERIFIED_CHANGE` (exit 2).

### Verified baseline (T-1510)

`git status` alone cannot see changes already committed after the last verified
revision. Pass the revision explicitly:

```
uv run python tools/test_impact.py --base <verified-revision>
uv run python tools/test_tier.py 1 --base <verified-revision>
```

The plan unions changes since that revision with staged, unstaged and relevant
untracked changes, expands renames/copies, and prints the baseline it compared.
An unresolvable baseline escalates to FULL rather than guessing. A clean
worktree without a baseline is **UNVERIFIED_CHANGE**: clean is not verified.
A full PASS belongs to one exact source identity; a later source change
invalidates that PASS for the changed tree.

Usage:

```
uv run python tools/test_impact.py                    # plan for the current tree
uv run python tools/test_impact.py --json             # machine-readable plan
uv run python tools/test_impact.py --base origin/main
uv run python tools/test_impact.py --run -- -x        # plan, then execute it
uv run python tools/test_impact.py --changed src/fastprompter/core/state.py
```

The plan prints what it selected and, under `UNRESOLVED COVERAGE`, what it
could not resolve. Uncertainty selects more tests, never fewer.

## Collection inventory (mechanism ledger)

`tools/audit_mechanism_ledger.py` collects test counts with
`pytest --collect-only`. A per-file inventory (`.saipen/cache/test_collection/`,
gitignored) now answers repeated questions without a new collection pass.

A cached per-file count is accepted only when **everything that can change
collection** is identical:

* the file's own content digest;
* its collection dependency closure — every project module reachable through
  module-level imports and `pytest_plugins` (a source or helper edit that
  changes `@pytest.mark.parametrize` values therefore invalidates the count);
* every conftest plus that conftest's own import closure;
* pytest configuration (`pyproject.toml`, `pytest.ini`, `setup.cfg`,
  `tox.ini`) and the effective child environment (including `PYTHONPATH=src`);
* the interpreter, pytest and its plugin versions, and the repository root.

An edit invalidates exactly the entries that could observe it. A module-level
dynamic import, an unparsable file, or an unresolved dependency makes an entry
`UNCERTAIN`: it is never reused. A conftest with an UNCERTAIN closure falls
back to a whole-tree Python digest, and any change invalidates everything.

Fail-closed rules:

* a non-zero collector exit is a `CollectionError`, never a partial inventory;
* a missing/ambiguous summary, a parsed nodeid total that disagrees with the
  summary, or a summary that names unrequested files is a `CollectionError`
  (a deselection summary like `1/2 tests collected` is read as the 1 case that
  would actually run);
* only `test_*.py` files are submitted to pytest; helper modules are counted
  as zero without being collected;
* nothing is cached on failure, and a malformed, pre-T-1510 or non-hex
  inventory record is rejected on read.

**Collection evidence is not execution evidence.** The inventory can size a
plan. It can never mark a test as passing, and the ledger's `VERIFIED` status
still comes only from a recorded run whose module digests match the tree.

## Performance report and run provenance (`tools/test_perf.py`)

```
uv run python tools/test_perf.py .saipen/evidence/t1505/full_suite_run4.xml
uv run python tools/test_perf.py --out test_perf_summary.json run-a.xml run-b.xml
uv run python tools/test_perf.py --execute-junit out.xml -- tests/ -q
uv run python tools/test_perf.py --record out.xml.run.json --require-provenance out.xml
```

Reports counts, the runner's own wall time (never the sum of testcase times),
the slowest tests/modules, flaky failures across multiple runs, and a source
identity.

**A report-time fingerprint describes the tree NOW, not the tree that produced
the XML.** A JUnit result is attributed only through an immutable run record:
`--execute-junit` captures the source identity before pytest starts, the exact
command/environment, the exit code and the XML hash, then captures the identity
again and records whether the tree moved mid-run. `provenance.state` is:

* `BOUND` — the XML hash and source identity match a stable run;
* `INVALID_SOURCE_CHANGED_DURING_RUN` — readable, but not attributable;
* `UNKNOWN` — no run record; the report stays readable but never claims a
  source identity.

Substituting the XML (a different hash), or asking for
`--require-provenance` without a record, is refused. An old XML cannot be
relabelled as a current-source run: `source_matches_current_tree` is separate
from the historical identity.

The untracked half of the fingerprint content-hashes every file that can affect
collection/execution/build/runtime/policy — including an untracked root
`conftest.py`, `pytest.ini`, a test helper and new source files. Protocol
memory (`.saipen/`), build outputs, caches, archives and logs are excluded by an
explicit content-independent policy; the JUnit artifact and its run record are
excluded from the stability comparison because the run itself writes them.

Collection time and fixture setup/teardown are reported as null unless
`--collect` measures them in this invocation; an invented zero would be worse
than an honest null.

## Parallelism

The suite is **not** parallelized. It shares one `QApplication`, global Qt
state, SQLite profiles and process-global workers; `pytest-xdist -n auto` is
not demonstrably safe and a worker crash could hide a failure. This is a
decision, not an omission: `tests/test_test_cost_t1509.py` fails if a tier
command gains `-n` or an xdist dependency. If parallelism is ever retried, it
must be a two-worker pilot with isolated temp/DB roots and a repeated
comparison against the serial baseline.

## Working recipe

**After a small patch:** Tier 0, then Tier 1 with `--base <last-verified-rev>`.
If Tier 1 escalates to FULL (the report says `escalated: true`), the required
plane runs; do not claim the cheap lane verified a FULL requirement.

**After a coherent wave:** Tier 2 (integration).

**Before a release decision:** Tier 3 on the exact final tree, once. Record the
JUnit XML through the provenance path
(`tools/test_perf.py --execute-junit <xml> -- tests/ tests_smoke/`) so the
result is bound to one source identity. Re-record the mechanism ledger from
that XML with `uv run python tools/audit_mechanism_ledger.py --record <xml>`.

**If Tier 3 fails:** reproduce each failure alone and in its minimal
order-dependent context. Do not immediately repeat all 8,000 tests.

**If any source or test changes after a green Tier 3:** the complete PASS no
longer describes the tree. The run record's `source_matches_current_tree` is
false; re-run the affected tiers and run Tier 3 once more on the final bytes.

## What must not change

* No test is deleted because it is slow; no end-to-end test is downgraded to
  a mock; no skip/xfail is added to hide a failure.
* The complete release plane stays complete: every `test_*.py` file under
  `tests/` and `tests_smoke/` runs in Tier 3.
* Historical acceptance loops keep their iteration counts. Tiers 1/2 skip
  stress-marked cases only; Tier 3 and Tier 4 still execute them.
* An old PASS is never reused after the tree changes.
* A required test or invariant that disappears is never silently dropped from
  the plan: it escalates unless a replacement is declared and exists.
* An empty selection never becomes a test PASS and never runs a bare pytest.
