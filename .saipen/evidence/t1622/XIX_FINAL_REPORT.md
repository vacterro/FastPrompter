# SAIHANDOFF XIX — final report (FastPrompter 0.8.76)

Date: 2026-12-14
Canonical candidate: `main` @ `8edec96`, version 0.8.76,
worktree `V:\___VAC\__K\__CODE\_PY\_FastPrompter`.
Machine-readable receipt: `.saipen/evidence/t1622/RELEASE_RECEIPT.json`

## SOURCE_REVIEW — PASS

* Subject identity is the recorded canonical one: `identity_problems: []`.
* Fresh audit export: `.saipen/evidence/t1622/export/FastPrompter_XIX.zip`,
  sha256 `c862c2fdf6de01db…`, 10,960 members, verdict **PASS**,
  `source_review_ready: true`, receipt digest agrees with the file.
* Independent archive audit (`audit_archive.py`): PASS, zero problems.
* Historical release executables are now excluded **by policy rule**, not by a
  one-off deletion: exporting them was forcing a 68 MiB historical binary to
  appear beside the current artifact (311 MB archive → 93 MB).

## CURRENT_VERIFICATION — FAIL (one gate), campaign areas PASS

Green and measured on this candidate:

| Gate | Result |
|---|---|
| ruff (src/tests/tests_smoke/tools) | PASS |
| compileall (src/tools/tests) | PASS |
| bandit `-ll` (Medium+) | PASS |
| sound allowlist | PASS (1295 files) |
| identity + native admission suites | PASS (59) |
| Wave B hostile native identity | PASS (19) |
| Wave C export coherence | PASS (11) |
| native parity/routing/unicode | PASS (485) |
| silo drag gesture/drop/capacity | PASS (10) |
| AI Limit Settings open contract | PASS (6) |
| font scale + Ctrl+/- | PASS (10) |
| packaged native probe | PASS (15/15) |

Red: the full `pytest tests/ tests_smoke/` run **aborted at 85 %** on a
pytest-timeout thread dump inside Qt teardown
(`conftest.py:298 app.setStyleSheet`). No final summary exists, so the gate
cannot be claimed PASS. See `WAVE_D_TRIAGE.md` for the mapping: of 18 failing
items, 10 reproduce on a pristine checkout at the pre-campaign HEAD, 4 pass in
isolation (load-sensitive), 1 was a real local publishing hazard that is now
repaired (untracked recovery archive carrying audio), and none was introduced
by this campaign.

## NATIVE_RUNTIME_IDENTITY — VERIFIED

* Rebuilt from this tree with frozen provenance:
  extension sha256 `b0aae5c28c472e2b…`, rust sources `7e7b9b6a…`,
  cargo.lock `42b8d419…`, toolchain `1.97.1|8bab26f4…|x86_64-pc-windows-gnu|stable`.
* `tools/subject_identity.native_identity` reports **verified**: the leaf
  extension behind the package wrapper was resolved without executing the
  wrapper, its digest bound, and an isolated `strict_rust` probe through the
  canonical admission contract proved native execution (`native_calls: 1`).
* The old model is dead: a 159-byte `fastprompter_native/__init__.py` wrapper
  now reports `present_unverified` with `extension: null`, never `present`.
* A 0.8.73 extension in a 0.8.76 tree now reports
  `mismatch / stale_native_version` — development admission tolerates the
  drift, a receipt does not.
* Per-route evidence: `tags_in_line` measured 1.392 / 1.296 / 1.427x in three
  independent trials, above the 1.20x gate, so it stays native.

## ARTIFACT_IDENTITY — PASS

* `build/FastPrompter.exe`, 72,158,720 bytes,
  sha256 `4c1a7e0bdf5bb501…`, `native_backend: included`.
* The build report's recorded digest equals the bytes on disk; the artifact
  gate accepted all 1295 audio entries.
* Native build identity embedded: `fastprompter-native/0.8.76/api1/u15.0.0/x86_64-windows/release`.

## PACKAGED_ACCEPTANCE — PASS (automated), interactive part not performed

15/15 checks PASS under `FASTPROMPTER_RUST_BACKEND=strict_rust` in an isolated
portable sandbox: start, writer mutex, second-instance handoff, portable data
root + database, schema, graceful shutdown, mutex release, marker persistence,
all adopted native families executed natively, relaunch, second graceful
shutdown, native receipt survives restart. The probe binds this exact EXE
digest.

**Not performed:** a human interactive session (typing, selection, drag with a
real mouse). No disposable interactive Windows session was available. The
three operator-reported defects were verified through real Qt event delivery
in an offscreen instance, not by hand.

## RELEASE_READINESS — NOT READY

Single blocker: the full-suite gate (`CURRENT_VERIFICATION` above). Every
other readiness input passes. This receipt never claims publication authority.

## PUBLICATION_STATE — UNPUBLISHED

Derived from git, not assumed: no remote branch contains HEAD and no tag points
at it. `0.8.76` was never published, so no immutable release identity needed
preserving; the version stays 0.8.76.

## HISTORICAL_COMPLETENESS — INCOMPLETE (unchanged, by design)

268 required evidence paths are absent on disk and 14 are privacy-excluded.
Not reconstructed, not re-hashed, no sealed log edited. Full accounting in
`WAVE_G_HISTORICAL_DEBT.md`. Two SAIPEN-engine defects are routed there with
their exact refusals (unreadable active receipt SRC-084; runtime home drift),
and the operator intake for this campaign is `PENDING_AUTHORITY`
(`BROKER_CLIENT_NOT_AUTHENTICATED`) — reported, never simulated as accepted.

## Deliverables

* Source: `8edec96` on `main`, clean worktree, canonical pointer recorded.
* Artifact: `build/FastPrompter.exe` = `4c1a7e0b…`, native included, probe PASS.
* AUDAPACK: `.saipen/evidence/t1622/export/FastPrompter_XIX.zip` = `c862c2fd…`, PASS.
* Receipts: `RELEASE_RECEIPT.json`, `NATIVE_IDENTITY_RECEIPT.json`,
  `AUDIT_EXPORT_RECEIPT.json`, `release/build_report.json`,
  `release/probe_release_result.json`.
* Evidence notes: `WAVE_D_TRIAGE.md`, `WAVE_G_HISTORICAL_DEBT.md`,
  `WAVE_H_AUDAPACK_HANDOFF.md`, `T1624_SILO_DRAG.md`.
