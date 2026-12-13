# T-1618 release identity (XVI §13)

Date: 2026-12-13

## Why AUDAPACK exported 0.8.73 not f35219f

`tools/build_audit_export.py` exports the LIVE working tree it is run
from (`REPO_ROOT = parent of tools/`). It has no branch selection.
The supplied archive was built from the main worktree, which is at
263713f / VERSION 0.8.73 with uncommitted changes. The integrate
candidate lives on branch `integrate/0.8.76` in a separate worktree
(f35219f at scout time). Exporting from main therefore necessarily
produces a 0.8.73 archive regardless of the integrate branch's state.
`--root` exists but the integrate tree lacks the untracked audit
contracts (`.saipen/PRIVACY_CLASSIFICATION.json`,
`.saipen/AUDAPACK_EXCLUDE.txt`, `.audapack/audit.json`) and the
DELTA_RECEIPT, so a cross-root export fails closed.

## Canonical candidate after convergence

| Field | Main worktree | Integrate worktree |
|---|---|---|
| Branch | main | integrate/0.8.76 |
| HEAD | 263713fcdbfc9956682beca6ee9a254bf4c4d10c | 4adeed2519ffad40df64e9726d8c843ca2b2f4bf |
| VERSION | 0.8.73 | 0.8.76 |
| pyproject version | 0.8.73 | 0.8.76 |
| Cargo version | 0.8.73 | 0.8.76 |
| db_backup.py sha256 | 7a663802084ff895934ffa1c28f563bb5289b680cb05c56e77cb68838c570296 | identical |

Commits on integrate beyond f35219f:

- 4adeed2 xvi: fix P0 incomplete-maintenance corruption, chronology
  rollback, scheduler stamps, scan partial, receipts (T-1612/T-1618)
  — 7 files: db_backup.py, backup_config.py,
  tools/classify_backup_orphans.py, tests/test_xv_hostile_t1611.py,
  tests/test_xvi_hostile_t1612.py (new), repro + profile evidence.

Verification on the integrate tree (4adeed2 content):
tests/test_xvi_hostile_t1612.py + tests/test_xv_hostile_t1611.py
41 passed; seq suites (t1606/t1610/retention_ordering) 29 passed;
P0 repro clean (0 dropped, all PARTIAL).

## Remaining blockers (genuine, external to this tree)

1. Native artifact identity: `.venv` carries
   fastprompter_native-0.8.73; integrate 0.8.76 needs a native rebuild
   before any packaged candidate claim. Not rebuilt in T-1618.
2. AUDAPACK export of the integrate candidate requires the untracked
   audit contracts + a fresh DELTA_RECEIPT generated inside that
   worktree. The tool fails closed without them (by design).
3. Publication (push/tag) not performed: main is ahead 25 / behind 13
   vs origin/main; integrate is ahead 35. No force operations taken.

## Verdict

No artifact containing the P0 regression exists on the canonical
candidate: 4adeed2 carries the repaired prune_incomplete_sets.
The next AUDAPACK must be built from the integrate worktree at
4adeed2 (or a descendant) after blockers 1-2 are resolved; an
export from main at 263713f would again produce a 0.8.73 archive
that does not represent the candidate.
