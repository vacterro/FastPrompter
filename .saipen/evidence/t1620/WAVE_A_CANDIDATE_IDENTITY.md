# Wave A — authoritative candidate identity (XVI)

Date: 2026-12-14
Task: T-1620

## 1. Verdict on the supplied archive

The archive was a faithful copy of the **main** worktree, not of the repaired
candidate. That is why its production files were old while its tests were new.

| Claim in the audit | Checked here | Result |
|---|---|---|
| exported db_backup.py `f7f19aec…` | `sha256sum` main worktree | MATCH — archive is main |
| "repaired" `7a663802…` | `git show 4adeed2:src/fastprompter/utils/db_backup.py` | MATCH — that hash is the **integrate** tree, not main |
| 11 hostile + 4 lifecycle failed | audit reproduction command on main | REPRODUCED: 15 failed, 3 passed |
| same command on the candidate | audit reproduction command on `integrate/0.8.76` | **18 passed** |

The T-1618 report (`.saipen/evidence/t1618/release_identity.md`) listed
`7a663802…` under a "Main worktree" column. The hash was correct; the column was
wrong. Main has always been `f7f19aec…` at 263713f.

## 2. Worktree inventory (2026-12-14)

| Worktree | Branch | HEAD | VERSION | Role |
|---|---|---|---|---|
| `V:/___VAC/__K/__CODE/_PY/_FastPrompter` | `main` | `263713fcdbfc` | 0.8.73 | operator tree; 196 dirty/untracked entries; historical |
| `V:/_TEMP_/fp-integrate-0876-t1618` | `integrate/0.8.76` | `29de0be53164` | 0.8.76 | **canonical candidate** |
| `…/.claude/worktrees/goofy-ardinghelli-e0383b` | detached | `59cf8523a56c` | (none) | old experiment |
| `V:/_TEMP_/fp-integrate-0876-t1618` (old registration) | — | — | — | registered path whose directory was deleted; pruned |

`integrate/0.8.76` lineage: `45acee4` (Rust campaign merge) → `5829778`
(0.8.76) → `96c906b` (build) → `fc737a9` (night hunt 10/10) → `29de0be`
(this wave). It is ahead of `origin/main` (83ab9b0, 0.8.75) by 47 commits.

`main` and `integrate/0.8.76` diverge at `355b8b4`. The same work appears on
both sides as differently rebased commits; `integrate/0.8.76` additionally
carries the T-1612/T-1613 repairs, the Rust campaign and the night-hunt work.

Critical source hashes:

| Tree | db_backup.py sha256 |
|---|---|
| main @263713f | `f7f19aecd51900b9cbc825601307b2a6eeed68c1979b0b7a09cac00a23ccc8d0` |
| integrate @4adeed2 | `7a663802084ff895934ffa1c28f563bb5289b680cb05c56e77cb68838c570296` |
| integrate @fc737a9..29de0be | `60b3de72c5dd14a0a396a15d51c7223c8f53c7ac0e420aef74431b8e9946d31b` |

(db_backup.py changed again in `3e85531`, which wired the opt-in incomplete-set
lifecycle into the scheduled path — same file, later content.)

## 3. Why the AUDAPACK contained old files with new tests

Three independent causes, all measured:

1. **The exporter has no candidate selection.** `tools/build_audit_export.py`
   derives `REPO_ROOT` from its own path and enumerates `git ls-files` in that
   worktree. Run from main, it exports main. The previous export receipt names
   the archive `audit_main_263713f.zip` — the tool recorded what it did.
2. **main carried the new tests but not the new code.** The T-1612/T-1613 test
   files exist on main; the implementations they exercise (`keep_incomplete_max`,
   variant-A inventory ownership, chronology fail-closed, receipt truth,
   bounded scheduler stamps) exist only on `integrate/0.8.76`. main is therefore
   a tree in which the tests are red by construction.
3. **The shared `.venv` hides it.** The project virtualenv installs an editable
   finder that resolves `fastprompter` to the **main** worktree from any
   directory. A pytest run started in the integrate worktree silently executed
   main's source: the same 18 tests read as 13 failed / 5 passed instead of 18
   passed. Any evidence produced that way describes main while naming integrate.

Cause 3 is repaired in this tree: `tests/conftest.py` now refuses to start when
`fastprompter` resolves outside the tree under test, and the canonical worktree
has its own `.venv`.

## 4. Convergence decision

`integrate/0.8.76` is the single authoritative development and release
candidate. Its worktree is restored at the path every earlier receipt names
(`V:/_TEMP_/fp-integrate-0876-t1618`), and `.saipen/CANONICAL.json` records it.

main is **not** rewritten. It holds the operator's uncommitted work and its own
`.saipen` memory; rewriting a live checkout is destructive and was not
authorized. It is now a historical branch: an export from it fails closed with
the canonical worktree named in the error.

Uncommitted operator changes preserved: main's working tree is untouched
(`git stash` was not used; no file was removed).

## 5. Repairs landed while converging

- `tools/subject_identity.py` — the subject record and the fail-closed check.
- `tools/build_audit_export.py` — the receipt carries the subject; an archive
  whose subject is not the recorded candidate is refused unless
  `--allow-noncanonical` is given, and that override is recorded.
- `tests/conftest.py` — linked-worktree import guard.
- `tests/test_subject_identity_t1620.py` — 12 controls, green.
- Five contract-required public files committed (they were untracked on main, so
  the canonical tree could not build a compliant export at all).

## 6. What is still not proven

- The canonical candidate has no artifact of its own: the preserved
  `FastPrompter-0.8.76.exe` (`bbc1fb55…`) was built at `96c906b` and is
  Python-only.
- Native extension is absent from every tree (`native.present = false`).
- Full-suite accounting, native release, desktop acceptance and backup hygiene
  remain open (waves D–I).
