# SAIHANDOFF XVI final audit (§15 contract) — 2026-12-13

Canonical candidate: integrate/0.8.76 @ a8ea41a (0.8.76)
(4adeed2 P0 fix -> 3e85531 lifecycle wiring -> 57b5a87/a8ea41a evidence).
Main worktree 263713f carries the same code changes uncommitted.

## §15 checklist

1. Incomplete maintenance cannot corrupt retained sets — PASS.
   prune_incomplete_sets no longer deletes referenced inventories
   (variant A: only positively unreferenced + byte-identical docs).
   Tests: test_xvi_hostile_t1612 §2 (5 tests), repro clean.
2. Protected components survive every cleanup path — PASS (tests:
   protected PARTIAL intact; dedup never touches referenced docs).
3. Inventory dedup preserves reference integrity — PASS (above).
4. Counter rollback cannot cause sequence reuse — PASS.
   Coherent-pair exception removed; unreadable scan always raises.
   Tests: coherent rollback + recovery.
5. Production incomplete lifecycle safe AND connected — PASS.
   Wired into publish_scheduled (FAILED + VERIFIED branches) behind
   keep_incomplete_max (default 0=off); per-profile anchors.
   Tests: test_xvi_lifecycle_t1613 (4 tests, both trees).
6. Scheduler recovers from corrupted timing metadata — PASS.
   _valid_schedule_stamp on last_success/next_retry, horizon 7d;
   bounded backoff shift. Tests §5.
7. Filesystem scan failures visible — PASS. os.walk onerror ->
   scan_state=partial. Tests §6.
8. Maintenance receipts describe actual outcomes — PASS.
   would_retire/bytes_planned on dry-run; before-state
   bytes_freed_estimate; FAILED state on failed retirement. Tests §7.
9. Historical retirement respects operator authority — PASS.
   T-1600 still WAIT_USER_DECISION; keep_incomplete_max default 0;
   no operator data touched; no scheduled backup re-enabled.
10. Startup optimization independent measured results — MEASURED.
    Stage breakdown both trees; no delta claimed; bottleneck named
    (window_create). Report t1614.
11. Editor latency independent measured results — MEASURED.
    p50/p95/p99 keystroke/paste/undo/preview/find/autosave, both
    trees. Report t1615.
12. CPU/RAM independent measured results — MEASURED.
    60 s idle 1.849%, WS 167.7 MB; retire != exit proven
    cross-process. Report t1616.
13. Native activation claims reflect profitable execution — PASS.
    Revalidated: 49 ACTIVATED all >=1.2x or documented; no slower
    route activated; DEFAULT_MODE stays python (decision recorded).
    Report t1617.
14. Authoritative integrated candidate identified+verified — PASS.
    integrate/0.8.76 @ a8ea41a; 58 tests green on that tree
    (lifecycle+xvi+xv+t1606).
15. Next AUDAPACK represents actual candidate — BLOCKED (external).
    Root cause named (exporter builds live tree); main export PASS
    (sha 6280e360, 0.8.73, fix present) is NOT the candidate.
    Integrate export needs: native 0.8.76 rebuild + untracked audit
    contracts in that worktree. Publication not performed.

## Genuine remaining blockers (human/external decisions)

- T-1600 WAIT_USER_DECISION (historical orphan retirement authority).
- keep_incomplete_max default: operator must opt in (>0) to enable
  incomplete-set retirement in production.
- Native 0.8.76 rebuild before any rust-default or packaged claim.
- AUDAPACK from integrate worktree (contracts + DELTA_RECEIPT there).
- Push/tag publication (main ahead 25/behind 13; integrate ahead 38+).

## Test counts (this campaign, final tree)

- test_xvi_hostile_t1612: 14 passed (RED 10F/4P before fix)
- test_xvi_lifecycle_t1613: 4 passed (RED 4F without wiring)
- test_xv_hostile_t1611: 27 passed (1 contract updated per XVI §2)
- seq/retention suites: 36 passed; backup broad: 209 passed
- native strict suites: 78 passed; python routing: 24 passed
- integrate final combined run: 58 passed
