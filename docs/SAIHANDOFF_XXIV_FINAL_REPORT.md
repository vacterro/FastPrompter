# SAIHANDOFF XXIV — Final Report (FastPrompter 0.8.77)

Date: 2026-12-16
Scope: final product acceptance and settlement, build-input reconciliation,
Sound Settings immediate-interaction verification/repair, live acceptance and
publication.

## 1. Outcome

FastPrompter 0.8.77 is released from a clean tree whose production inputs match
the verified artifact. The SAIHANDOFF XXIII repairs are accepted unchanged and
were not reopened. Version 0.8.76 stays published and immutable; the Sound
Settings interaction repair required source changes, so the version-bump
policy was followed across VERSION, pyproject.toml, FastPrompter.pyw, uv.lock,
rust/Cargo.toml and rust/Cargo.lock.

## 2. 0.8.76 build-input fingerprint reconciliation

- Recorded build-input fingerprint:
  `build-input-v1:e58be8a3b7589c1d2e129a4462cd3c4814c0ec77377966fb0f21167be0e80887`
  (1,573 files).
- External archive `FastPrompter_16.12.26-T11-22-50.zip` (SHA-256
  `313fde417910b1cbfab7c3011160d19a77abf63b257421ec29c05be4810281c8`,
  7,763 members) yields the canonical export-derived fingerprint
  `build-input-v1:4ac37d284a419239553acf51d71b6b2267570f3f48a2b7df27e5d488b1c4e8b4`
  over 1,571 files.
- Exact cause: the compact tracked-file audit export omits two git-ignored
  generated inputs inside the `src/fastprompter` build tree:
  `src/fastprompter/sound.zip` (29,960,348 bytes, SHA-256
  `d5c80eebf7f35ec16aaf47318e1de403f48ba4d4a59b3acddf8880e7315a452c`) and
  `src/fastprompter/core/default_profile.py.bake.lock` (0 bytes, SHA-256
  `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`).
- All 1,571 exported files match the canonical hashes (zero per-file diffs).
  Adding the two excluded files reproduces the recorded fingerprint exactly.
  Production inputs did not change after the build; no evidence was
  invalidated and no rebuild was done for documentation.
- Authenticated 1,573-entry inventory:
  `build_input_reconciliation_0876.json` in the XXIV evidence bundle.

## 3. Sound Settings immediate interaction (measured and repaired)

Measured on the real Windows Qt runtime with isolated profiles (531 packaged
sounds and a realistic 1,818-sound profile: 531 packaged + 1,287 synthetic
addon WAVs). Defects were reproduced before repair:

| Control | Before | After (0.8.77) |
|---|---:|---:|
| Open + immediately type in filter (69 events) | 2,167 ms GUI stall (builds all rows) | 0.2 ms, built rows stay 1 |
| Filter correctness while rows stream | n/a (forced full build) | 3 visible matches, 0 mismatches |
| Deferred row slice max, 1,818 sounds | 65–84 ms | 16.7–19.4 ms |
| Immediate close (`done`) | 11.2 ms; 21 slices kept building hidden rows | 17.6 ms; 0 slices after close |
| Library refresh during active streaming | 2,977 ms (forces full build) | 2.4 ms; settled refresh 15.6 ms |
| Immediate tab switch, worst tab (Ambience) | 111–129 ms | 70.9 ms (median 57.7 ms) |
| Open before startup catalog warm completes | 579 ms ctor / 789 ms paint | 189.5 ms ctor / 416.3 ms paint |
| Warm open | ~230–383 ms ctor at 1,818 sounds | 85.7 ms open (ctor 33.2 ms) |

Repairs (only reproduced/clearly demonstrated defects):

- `src/fastprompter/ui/sound_settings_dialog.py`: `_apply_filter` no longer
  forces a synchronous full build and applies the active filter to rows as
  they stream in; `reload_sound_library` no longer forces a full build and
  swaps a detached rebuilt model onto combos (avoiding a per-row signal
  storm); the deferred row timer is dialog-owned, single-shot and cancelled on
  `done`/`closeEvent`; the shared combo model is attached after parenting and
  the initial row is built after the Events tab is inserted; lazy hub-page
  construction swaps run with app filters suspended.
- `src/fastprompter/core/sound_library.py`: one re-entrant catalog lock
  serializes the startup warm thread and early dialog opens.
- `tests/test_audio_hub_latency.py`: updated to the new non-blocking filter
  contract, plus close-cancellation and refresh-non-blocking regression
  controls (two tests added).
- Test isolation hardening (discovered by full-suite gate runs, unrelated to
  product behavior): `tests/test_usage_limits_shutdown.py` now scopes its
  sweep-thread assertion to threads started by the service under test and
  waits for all queued futures before asserting cancellation.

## 4. Verification gates and audit ledger

Clean clone `V:\_TEMP_\fp-xxiv-clone`, branch `main`, final verified subject:
build-input `build-input-v1:2d74adc89788664451d8a1849d9bcb0d2bacb01019276b2a62dbae928ee2dcc7`
(1,573 files), verification-input
`verification-input-v1:8b7599af9331585b2bfa014262b58f3b2287060edae0aadaf993312c8dfd79b0`.

- compileall PASS
- ruff PASS
- bandit Medium+ PASS
- sound allowlist PASS
- full pytest PASS — **10,477 passed, 27 skipped, 1 xfailed, 2 warnings in
  52:34** (gate evidence in `build/evidence/release/gates/`).
- Mechanism ledger re-derived truthfully (`MAPPED`) before the run, then
  recorded from the real passing JUnit run `build/evidence/xxiv/full_suite_gate.xml`:
  22/22 domains VERIFIED, 7,459 mapped tests over 467 test files.
  `tools/audit_mechanism_ledger.py --verify` passes.

Why the clone: the primary worktree was being modified concurrently by another
session (uncommitted changes to limit-UI files, CHANGELOG and an untracked
test); those changes were not touched and are not part of this release. The
clone was reconstructed with the exact tested working-tree bytes so the build
and verification input fingerprints match the gate evidence.

## 5. Artifact and packaged acceptance

- EXE: `build/FastPrompter.exe`, 72,288,256 bytes, SHA-256
  `3e5642c6d5b92dd947eb70b94400aaa55f7dba4d0db3aaac66eb4d698ce3c489`.
- Build report: Nuitka 4.2.1 (pin enforced), Python 3.12.13, PyQt6 6.11.0,
  UPX off, native backend included. `fastprompter_native.pyd` SHA-256
  `24ffaead931373db61ce6b9d75f5f46bd36bdfc09c03e98f33cfec103065916b`,
  Rust source digest `e84ab33081d036de1f564b4bb2087efa418ab0e33b448349e94d50fbcc4921e4`,
  Cargo.lock digest `b2ce13bd02f4b3841bfa569cefd3291cb288789fc413f1299e6b306e3f3eee48`,
  toolchain `1.97.1|8bab26f4f68e0e26f0bb7960be334d5b520ea452|x86_64-pc-windows-gnu|stable`,
  app/native version 0.8.77.
- Packaged release probe (`tools/probe_release.py --sandbox --native`):
  15/15 checks PASS (`ok=true`, `sandboxed=true`, `native=true`, recorded
  2026-12-16T17:03:12Z in `build/probe_release_result.json`), binding the same
  EXE SHA-256.

## 6. Live acceptance and lifecycle

- Operator-facing launch path: the Startup shortcut targets repository source
  `FastPrompter.pyw`; no separate installed EXE exists outside `build/`.
  `build/xxiv/installed_launch_acceptance.json` records the source/artifact
  input agreement (build-input fingerprint `2d74adc…`) and an isolated launch
  of the real `.pyw` entry: process alive, window titled "FastPrompter",
  portable database created, graceful WM_CLOSE exit code 0. The primary
  worktree shortcut target is currently dirty from the concurrent session, so
  it must be synced/restarted before the operator's next live run picks up
  0.8.77; the live process started before this work was left untouched.
- Accepted XXIII measurements (unchanged): AI Limit warm p95 ~93 ms, Sound
  Settings warm ~180–200 ms, Main Settings warm p95 ~44 ms, 100-cycle
  lifecycle stable, packaged probe 15/15.
- XXIV bounded longer-session resource test (`build/xxiv/soak_resource_test.json`):
  240 s, 570 cycles of open -> immediate filter -> tab switches -> close plus
  periodic library refresh and Main Settings toggles in an isolated sandbox
  with 1,287 synthetic addon WAVs. RSS 206.0 -> 249.1 MB (+43.1 MB, threshold
  120 MB), top-level widgets 967 -> 968, threads 11 -> 4, zero errors; dialogs
  retired with receiver-scoped deferred deletes.
- Representative privacy-safe before/after screenshots are in the bundle:
  the before settings capture is cropped above the editor snippet region;
  after captures were rendered from a fresh sandbox containing only packaged
  defaults.

## 7. Publication and evidence

- v0.8.76 remains PUBLISHED and immutable (tag commit
  `2576c6cec5a5c2593f712fd9604a91fc8ba37055`, asset SHA-256
  `d5b0681a56f77182ec5272f12a7f31e31aabad85431ffe540496bffa445cce1a`), verified
  against GitHub after v0.8.77 publication.
- v0.8.77 was published draft-first through `tools/release.py`; the release
  tag points at the commit containing this report and the release receipt
  binds version, commit, EXE SHA-256 and ProductVersion. Actual publication
  state for both releases is recorded in the bundle as
  `current/publication_state.json`.
- Compact standalone audit evidence bundle:
  `V:\___VAC\__K\__CODE\_AI_STUFF_AGENTIC\__TO_AUDIT\FastPrompter_0.8.77_XXIV_EVIDENCE_*.zip`,
  with receipt `build/evidence/xxiv/AUDIT_EVIDENCE_BUNDLE_RECEIPT.json`.
  It contains current gate receipts and logs, machine-readable test summary,
  build report, packaged acceptance result, release receipt, current
  build-input inventory, publication state, UI timing summary, lifecycle and
  soak measurements, installed-launch acceptance, screenshots and the 0.8.76
  authenticated reconciliation inventory. No EXEs or operator data are
  included.

## 8. Limitations

- The 27 skipped tests are environment/platform-gated; the single strict xfail
  is the documented T-1471 shared-document layout limitation.
- The primary workspace worktree carries another concurrent session's
  uncommitted changes and was intentionally left untouched; the release was
  produced from the clean clone at the exact verified commit.
- The installed operator-facing path is a source launcher, not an installed
  EXE; the packaged EXE is verified separately by the 15/15 sandbox probe.
