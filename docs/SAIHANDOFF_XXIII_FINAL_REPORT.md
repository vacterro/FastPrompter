# SAIHANDOFF XXIII — Final Report (FastPrompter 0.8.76)

Date: 2026-12-16
Scope: UI latency/layout recovery, startup "flashbang" removal, legacy SAIPEN 8.x
detachment, release verification, Windows packaging and publication.

## 1. Outcome

FastPrompter 0.8.76 is independently developable, testable, buildable and
releasable from this repository. The legacy SAIPEN 8.x protocol is no longer
the development authority; the `.saipen/` tree was preserved read-only and its
history was not rewritten or deleted. Full inventory and classification:
`docs/SAIPEN_DETACHMENT.md`.

The three reported UI defects are repaired and verified on Windows:

- AI Limit Settings opened in ~7 s -> now lazily builds only the visible page,
  uses a memoised data-dir, and an identity-stamped off-GUI sound catalog.
- Sound Settings opened in ~7 s -> now builds its event rows in short
  time-sliced turns (12 ms budget per turn) so the event loop paints between
  chunks; warm catalog is prepared off the GUI thread.
- Main Settings was broken at 960x600 / 65% scale -> settings tab pages are
  scroll viewports bounded to the real window height; the editor is preserved
  and groups are reachable by scrolling.
- Startup/dialog white "flashbang" -> `cat_combo`/`cat_numbox` are only made
  visible after the header layout parents them, the application palette
  follows the active theme before any widget is painted, and the main window is
  polished before `show()`.

## 2. Measured UI results (Windows runtime, isolated profile copy)

Measured on the real Windows Qt runtime against an isolated copy of the
operator profile (65% scale, Golden Default, EST, Verdana 10); the live profile
was never touched.

| Surface / metric | Before (operator report) | After (measured) | Target |
|---|---:|---:|---:|
| AI Limit Settings open, warm paint | ~7000 ms | p95 ~93 ms (cold < 500 ms) | <= 200 ms warm, <= 500 ms cold |
| Sound Settings open | ~7000 ms | warm ~180-200 ms (cold < 500 ms), no GUI slice >= 50 ms | <= 200 ms warm, <= 500 ms cold |
| Main Settings open | clipped/overlapped | first open 136 ms (build 109 ms), warm p95 ~44 ms | <= 150 ms |
| Main Settings tab switch | — | p95 < 35 ms | <= 100 ms |
| Dialog close | — | < 50 ms | <= 100 ms |

Supporting changes: lazy `LimitSettingsDialog` tabs; lazy Problip page;
`_SettingsScroll` viewport + `_settings_panel_budget`; fixed-height FlowLayout
cache; settings-group QSS hoisted into the app stylesheet; localized button
labels no longer use fixed widths (`Muuda…`, `Редактировать…`, `Automaatne`).
The exact acceptance record is in `build/ui_acceptance_t1639/` (66 captures).

## 3. Layout accessibility and lifecycle

Live Windows visual/layout acceptance covered:

- widths 800, 960, 1280, 1920 and constrained height 1280x540;
- Windows DPI 100% / 125% / 150% (isolated child processes);
- application scale 65% and 100%;
- locales EST / EN / RU;
- Golden Default plus Vintage Dark alternative theme;
- Verdana 10 and 11.

Result: 0 layout, overlap, clipping or text-truncation problems. Screenshots
are in `build/ui_acceptance_t1639/` (`width_*`, `dpi_1.25_*`,
`dpi_1.5_*`, `lang_*`, `theme_vintage_dark_*`, `dialog_limit_*`,
`dialog_sound_*`, `base_*`).

100 open/close lifecycle cycles:
widget count stayed 875 after warm-up; threads settled 12 -> 4; RSS stayed
216.7 -> 227.2 MB (well under the 120 MB growth threshold). Evidence:
`build/ui_acceptance_t1639/lifecycle.log` (TOTAL PROBLEMS: 0).

## 4. Quality gates and verification

Authoritative gate evidence: `build/evidence/release/gates/`.

| Gate | Result |
|---|---|
| compileall | PASS |
| ruff | PASS |
| bandit Medium+ | PASS |
| sound allowlist | PASS (1295 audio entries match source tree) |
| full pytest (`tests/ tests_smoke/ -q`) | PASS — 10475 passed, 27 skipped, 1 xfailed, 2 warnings in 39:55 |

Subject-bound gate evidence: `build/evidence/release/gates/full_suite.json`
(status PASS, expected collection 10503, executed 10503, subject head
`2eaee2b4f58f6f03199cddfaf91c829e2d8e48a9`, build input fingerprint
`build-input-v1:e58be8a3b7589c1d2e129a4462cd3c4814c0ec77377966fb0f21167be0e80887`).
The 27 skips are environment/platform-gated controls; the single strict xfail
is the documented T-1471 shared-document layout limitation.

Mechanism ledger: regenerated from the bound JUnit run
`build/evidence/t1639/full_suite_gate.xml` (record provenance `BOUND`,
source stable, exit 0). Result: 22/22 domains `VERIFIED`, 467 test files,
7457 mapped tests; `python tools/audit_mechanism_ledger.py --verify` passes
and the freshness controls pass. Acceptance remains `PARTIAL` for
DOMAIN_18_USAGE_LIMITS (usage-limit visual claims are not promoted to
ACCEPTED).

Verification hardening included in this release: module-level Qt isolation
retires leaked top-level windows and restores `QApplication` typography
between test modules; reporting-only `--junitxml` in `PYTEST_ADDOPTS` is
selection-neutral for complete-plane validation; module-level NumPy skips are
collected per test so collection and run counts agree; `test_tier08` uses a
deterministic temporary repository; the teardown probe measures its own widget
tree; theme QSS keeps prose comments outside the stylesheet string.

## 5. Artifact and packaged acceptance

- Artifact: `build/FastPrompter.exe`, size 72,276,480 bytes, SHA-256
  `d5b0681a56f77182ec5272f12a7f31e31aabad85431ffe540496bffa445cce1a`.
- Build source: `build/build_report.json` records `source_head`
  `1634ba4dec8d39f2ba002b5f1d5c5d82c22d3734`; toolchain Python 3.12.13,
  Nuitka 4.2.1 (pin enforced), PyQt6 6.11.0, UPX off; build input
  fingerprint `build-input-v1:e58be8a3b7589c1d2e129a4462cd3c4814c0ec77377966fb0f21167be0e80887`.
- Native backend included: `fastprompter_native.pyd` SHA-256
  `b0aae5c28c472e2b2ed097f3dffaa7c797bf604db8a6aeac3105af8a1cc22cac`,
  Rust source digest `7e7b9b6aaec481b96cbb3cd3bd12b3c13ccae69f4c6344c7e820fbe93590ddcc`,
  toolchain `1.97.1|8bab26f4f68e0e26f0bb7960be334d5b520ea452|x86_64-pc-windows-gnu|stable`.
- Artifact allowlist gate: PASS, 1295 audio entries match the source tree.
- Packaged release probe (`tools/probe_release.py --sandbox --native`):
  15/15 checks PASS (`ok=true`, `sandboxed=true`, `native=true`), recorded
  `2026-12-16T08:54:36Z` in `build/probe_release_result.json`; includes
  single-instance handoff, portable DB creation, graceful close, native
  strict-mode family execution and post-restart persistence.

## 6. Audit export and publication

- Fresh compact audit export produced by `tools/build_audit_export.py` under
  the external audit inbox (`V:/___VAC/__K/__CODE/_AI_STUFF_AGENTIC/__TO_AUDIT/`);
  local receipt: `build/evidence/t1639/AUDIT_EXPORT_RECEIPT.json`.
- Release receipt: `build/release_receipt.json` (bind VERSION / commit / EXE
  SHA-256 / ProductVersion) and XIX receipt: `build/evidence/t1639/RELEASE_RECEIPT.json`.
- Publication uses the project's authorized draft-first mechanism
  `tools/release.py` (GitHub release `v0.8.76`, target
  `https://github.com/vacterro/FastPrompter/releases/tag/v0.8.76`). Publication
  is performed after this report commit so the report is part of the released
  tree; the actual publication result is recorded in the final operator
  message and `build/evidence/t1639/PUBLICATION_STATE.json`.

## 7. Limitations (explicit)

- No interactive human acceptance was performed on the operator's own display;
  visual acceptance used real Windows Qt rendering in automated captures.
- The 27 skipped tests are environment/platform-gated (not failures); the one
  strict xfail is the known shared-document per-pane wrap limitation T-1471.
- 100-cycle lifecycle and the 15-check packaged probe are the bounded
  acceptance runs; no multi-hour soak was performed.
- Audit export policy inputs still read `.saipen/` data files read-only
  (`AUDAPACK_EXCLUDE.txt`, `PRIVACY_CLASSIFICATION.json`,
  `DELTA_RECEIPT.json`) as documented in `docs/SAIPEN_DETACHMENT.md`; moving
  them to a neutral `policy/` tree is a non-blocking follow-up.
- Legacy `.saipen/` protocol records remain archived and incomplete by their
  own rules; they do not gate product correctness or release.
