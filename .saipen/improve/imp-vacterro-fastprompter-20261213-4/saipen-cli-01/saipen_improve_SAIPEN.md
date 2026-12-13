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
