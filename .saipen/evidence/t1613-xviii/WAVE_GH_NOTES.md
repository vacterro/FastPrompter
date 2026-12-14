# XVIII Wave G/H notes (2026-12-14)

## Wave G — T-1612 namespace collision

FastPrompter: `tests/test_xvi_hostile_t1612.py` (backup hostile regression,
T-1612 in this project's allocator). SAIPEN engine repo: T-1612 used for
authenticated Decision B delivery. Evidence here: this project's own
`.saipen/LOG.md` cites engine files as `tools/test_t1612_*` under engine
tickets (T-1508 runs), i.e. the number is reused across two independent
allocators/projects. No cross-write observed in this campaign: the engine
work is its own repository. Verdict: separate allocators sharing a display
number, not one ticket overwritten. Durable fix belongs to SAIPEN (stable
project+lineage qualified ids); FastPrompter-side mitigation applied:
test files carry their campaign (xvi/xviii) and subject receipts name the
worktree+HEAD, so a bare `T-1612` in a receipt is disambiguated by context.
No historical record mutated.

## Wave H — release convergence (accounting only)

Historical artifact `.saipen/evidence/t1619-night/release/FastPrompter-0.8.76.exe`
sha256 `bbc1fb55b7c2dd619b932b3b40bdcb65e691d4c27fc3da7fe595bbe70094204f`
(re-verified 2026-12-14). It predates the merged main head and is
Python-only per its build report; it is NOT re-claimed as the release
candidate for the merged tree. The stale `build/FastPrompter.exe`
(sha `5884ac02…`, 2026-12-12) that sat beside the historical receipt was
moved to `.saipen/evidence/t1613-xviii/stale-exe/` (preserved, not deleted)
because its presence made the recorded artifact identity false.

Full-suite / native rebuild / packaged-EXE verification were NOT executed
in this campaign segment: verifying them honestly requires a full run on
the merged candidate (the integrate tree's own full-suite logs name
`e0a33f2`, now an ancestor; the merged head is `5fbdbe9`+). Recorded as
remaining work, not as PASS. Fresh canonical export on the merged head:
`.saipen/evidence/t1613-xviii/export/` (verdict PASS, domains split,
release_readiness FAIL by construction).
