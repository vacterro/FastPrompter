agent: saipen-cli-01
role: core
model_or_runtime: unknown
project: vacterro-fastprompter
saipen_version: 8.1.3
protocol_fingerprint: sha256:ea1747a16ca2cbaa194fc336c16fb70cba6d962821722e769d51ed05fb6e3da5
source_head: cbd6c4efec54427a91838f94742648553d7ce2bd
source_tree_fingerprint: git-delta-v1:9a2cc5c7e345726bd90797797e92c4cc96bb0f95328bbe72f62552820a6a282c
discovery_model: git-delta-v1
context_scope: SAIPEN audit, phase DONE
context_available: partial
report_status: draft

## RUN 1

run_source_head: b8079960f06d862bb2a9932d37bb0082ffc35e4b
run_source_tree_fingerprint: git-delta-v1:e1bbf86a160f9b829fbf42a1753df1ca5451d2f61fb33f37dac5fb3949c62784

IMP-001 [P0] [LOGIC_ERROR] [proven] [fix] seq mirror rollback reuses sequence
expected: allocation after snapshot-rollback of counter+mirror = 5 above manifest high-water 4
actual: allocation returned 2 reusing handed-out sequences
evidence: test_rolled_back_high_water_mirror_never_wins_over_manifests RED assert 2 == 5 then GREEN after max(scan,counter,mirror) fix b807996/d393812

IMP-002 [P1] [LOGIC_ERROR] [proven] [fix] shared generation launders duplicate publish_seq
expected: two sets sharing one body with same seq both ambiguous
actual: neither flagged ambiguous explained-by-sharing
evidence: test_two_sets_sharing_one_generation_are_both_ambiguous RED then GREEN after exact-exclusive-ownership rule

IMP-003 [P1] [LOGIC_ERROR] [proven] [fix] submodule absence degrades as top-level absence
expected: strict_rust refuses when package locatable but submodule missing
actual: ModuleNotFoundError alone degraded to Python fallback
evidence: test_packaged_submodule_absence_still_raises GREEN after locator conjunction

IMP-004 [P2] [LOGIC_ERROR] [proven] [fix] dead queue stub chain main/editor
expected: no zero-reference helpers on production surface
actual: queue helpers had zero refs in main.py and editor.py
evidence: grep census 0 refs each; removed; 88 queue tests pass

IMP-005 [P2] [LOGIC_ERROR] [proven] [fix] legacy unsequenced test order-sensitive
expected: deterministic pass in full battery
actual: failed once in 34-test battery on integration passed isolated and 34/34 on rerun
evidence: integration battery run1 line 287 fail; rerun 34 passed; owner follow-up not reproduced deterministically

## RUN 2

run_source_head: a9d799c2f928e836f6932519dbb48a8c3aa1560a
run_source_tree_fingerprint: git-delta-v1:228ab5ad685622b097066c505373f90070af8a5b67affc2bea56c24bcfe3546c

IMP-006 [P2] [LOGIC_ERROR] [proven] [fix] final-tree confirmation of RUN-1 fixes
expected: XIII battery green on current HEAD a9d799c tree
actual: 39 passed main and 34 passed integration rerun; AUDAPACK v3 PASS d18c068b
evidence: main b807996 + integration d393812 cherry-picks; batteries exec logs 39 passed and 34 passed; AUDAPACK sha256 d18c068bde48ae4357ad0cd7b08d17423943f08a07552ecae9a16aa7e73ebf5d

## RUN 3

run_source_head: 89ad38b42b97a5e8b9b7d70d6bd1f4df9f1c4584
run_source_tree_fingerprint: git-delta-v1:342c671d8f814b78b008c649c27ae89c38a5fecb476429586fe68589424d4d3b

IMP-007 [P0] [LOGIC_ERROR] [proven] [fix] coherent joint rollback of both seq files continues allocating low
expected: allocation after coherent rollback of counter+mirror to equal low pair still reconciles above manifest high-water (seq 5)
actual: next allocations returned 2 then 3, reusing handed-out sequences; conflict detection alone did not restore chronology
evidence: test_rolled_back_high_water_mirror_never_wins_over_manifests with repaired-publish assertion 3 > 4 FAILED under coherence-trust rule; GREEN after always-reconcile max(scan,counter,mirror) 89ad38b/d393812-successor; scan cost measured 0.22 ms empty root, 104-120 ms at 866 manifests

IMP-008 [P2] [OTHER] [suspected] [ticket] IMP-005 legacy test order sensitivity not reproduced in cycle 2
expected: deterministic battery pass or attributable precondition failure
actual: 39/39 battery pass plus 3 isolated passes; no reproduction
evidence: cycle-2 battery 39 passed 135s; isolated x3 passed; precondition assertion added to test_legacy_unsequenced_manifests_survive_counter_damage; close as non-reproducible unless it recurs with precondition evidence

IMP-009 [P2] [OTHER] [observed] [ticket] untracked third-party sounds pollute sound folder and fail allowlist gate
expected: sound folder carries only manifested redistributable WAVs; verify_sound_allowlist exits 0
actual: 522 wav files on disk vs 51 tracked manifest entries; 2022-dated game-asset names (BATTLE00.wav etc.) plus NEWDAY.wav.mp3 and info.txt; gate exits 1
evidence: uv run python tools/verify_sound_allowlist.py exit=1 with UNEXPECTED FILE lines; tracked set 51 files; tests test_sound_ref_integrity 49 passed (gate is tree-hygiene, not runtime); deletion NOT performed - operator asset decision (audio may be user library)

IMP-010 [P3] [OTHER] [observed] [note] build artifact version skew: EXE ProductVersion 0.8.75.0 vs source 0.8.73 main / 0.8.76 candidate
expected: artifact identity matches source under review
actual: build/FastPrompter.exe 0.8.75.0 dated Dec 12 23:52 predates XIII changes; stale receipt risk known since T-1599
evidence: PowerShell ProductVersion 0.8.75.0; pyproject 0.8.73; VERSION 0.8.73; candidate 0.8.76; no fresh EXE built this cycle (push/CI blocked on workflow scope)
