# SAIPEN 8.x detachment inventory (FastPrompter)

Date: 2026-12-15
Decision: SAIPEN 8.x is retired as the development authority (SAIPEN REBIRTH
0.0.1). FastPrompter must develop, test, build, verify and release without a
functioning legacy SAIPEN installation, while the historical `.saipen/`
records stay on disk, untouched, read-only.

This document is the working inventory required by SAIHANDOFF XXIII §4.
No legacy authorization, queue, receipt index, capsule or conformance state
was bypassed or falsified: the dependency is being removed, not worked around.

## Classification legend

- **Runtime-critical** — needed for the product to run.
- **Development-only** — local dev workflow.
- **Verification-related** — tests, gates, audit.
- **Historical** — legacy archive, kept read-only.
- **Removable** — no product value left.
- **Requires migration** — value exists but path/mechanism is legacy; migrate
  incrementally, keep compatibility while migrating.

## Inventory

| Dependency surface | Location(s) | Classification | Finding | Action | Status |
|---|---|---|---|---|---|
| Runtime imports (`src/`) | `src/fastprompter/**` | Runtime-critical | Zero imports of `saipen_engine` / `saipen` modules; no runtime code reads `.saipen/` state. | Keep clean. `venv_health` repair backup moved out of `.saipen/evidence` to `build/venv-repair`. | Done |
| Product runtime strings | `core/i18n/*.py` | Historical | Legacy "SAIPEN Viewer / Integration" translation keys exist as strings only; no engine calls. | Leave strings (i18n parity); no behavioural dependency. | Recorded |
| Build scripts | `tools/build.py`, `tools/native_build.py`, `tools/verify_sound_allowlist.py`, `tools/audit_release_artifact.py` | Development-only | No SAIPEN references; explicit Nuitka pin, deterministic report to `build/`. | Keep independent. | Verified clean |
| Release gates / receipts | `tools/release_gates.py`, `tools/release_receipt_xix.py`, `tools/release_provenance.py`, `tools/release.py`, `release.cmd` | Verification-related | Gate registry runs canonical project commands (`compileall`, `ruff`, `bandit`, `sound_allowlist`, full `pytest`); no legacy authority needed. Evidence default path was `.saipen/evidence/release/gates`. | Default evidence dir migrated to `build/evidence/release/gates`; receipt reader still accepts legacy `.saipen/evidence` records as read-only fallback. | Migrated |
| AUDAPACK status output | `tools/audapack_status.py` | Verification-related | Default output path `.saipen/evidence/release/audapack-status.json`. | Default output moved to `build/evidence/release/audapack-status.json`; reader accepts legacy path as fallback. | Migrated |
| Audit export policy inputs | `.saipen/AUDAPACK_EXCLUDE.txt`, `.saipen/PRIVACY_CLASSIFICATION.json`, `.audapack/audit.json`, `tools/build_audit_export.py`, `tools/audit_privacy_membership.py` | Verification-related (compat retained) | Export reads privacy classification + exclude rules from `.saipen/` data files and historical `DELTA_RECEIPT` from `.saipen/evidence/t1524`. These are plain project policy data, NOT a SAIPEN installation dependency; the archive stays read-only. | Keep reading as data for the current release; migration target `policy/audit/` deferred (no product/release regression risk taken now). | Classified: requires migration (non-blocking) |
| Legacy conformance validator shim | `tools/validate.py` | Removable | Delegated to the live SAIPEN engine (`saipen_engine`) to grade legacy protocol conformance. | Retired: file removed. | Retired |
| Core-unit family entry | `tools/core_unit.py`, `tools/saipen_engine_path.py`, `tools/test_core_unit_entry.py` | Removable | Resolved a live SAIPEN install to run the legacy protocol core-unit family. | Retired: files removed; ordinary tests use pytest directly. | Retired |
| Legacy state snapshot helper | `tools/saipen_snapshot.py` | Historical / Removable | Snapshots `.saipen/{STATE,BOARD,LOG}`; only for legacy protocol memory. | Retired: file removed; archive untouched. | Retired |
| Legacy engine test bindings | `tests/_saipen_engine.py`, `tests/test_t1515_validate_shim_launcher.py`, `tests/test_release_receipt_commit_key_t1373.py`, `tests/test_t1358_cohort_publication.py`, `tests/test_t1371_cohort_discharge.py`, `tests/test_t1375_cohort_c001_discharge.py` | Removable | Tests exercised the retired shim / SAIPEN closure engine; skipped without a live install. | Retired: files removed with the engine-bound tools. Product test population untouched. | Retired |
| Remaining `.saipen` test fixtures | e.g. `tests/test_audit_export_coherence_t1623.py`, `tests/test_release_gate_registry_t1630.py`, `tests/test_build_input_identity_t1631.py` | Verification-related | Fixtures create temp project roots containing `.saipen/...` data paths (evidence/policy layouts) to exercise audit/subject tools; no engine import, no live install needed. | Compatibility retained; each fixture is isolated in `tmp_path`. | Recorded |
| Subject identity metadata | `tools/subject_identity.py` (`saipen_identity`) | Verification-related | Reads `.saipen/STATE.md` if present as an optional fingerprint field; returns `{"present": False}` otherwise. | Keep optional (historical provenance only) — absence is already handled. | Verified optional |
| Git hooks | `.git/hooks/*` | Development-only | Only `.sample` files; nothing installed. | None needed. | Clean |
| Pre-commit | `.pre-commit-config.yaml` | Development-only | ruff + generic YAML/conflict/large-file hooks; no SAIPEN. | Keep. | Clean |
| CI workflow | `.github/workflows/ci.yml` | Development-only | compileall, ruff, bandit, sound allowlist, pytest — no SAIPEN steps/env. | Keep; it is the canonical gate set mirrored in `tools/release_gates.py`. | Clean |
| Environment variables | `SAIPEN_*` | Removable | After tool retirement no project tool/test reads `SAIPEN_*`; only `tests/test_paths.py` mentions an unrelated `validate_saitranslate` wrapper. | No env dependency remains. | Retired |
| CLI integrations | `saipen` CLI | Removable | No script invokes the `saipen` launcher / `saipen-local` anymore. | None required. | Retired |
| Agent instructions | `AGENTS.md` | Development-only | Previously mandated SAIPEN protocol/commands/BOOT.md/STATE as the repo's bootstrap. | Rewritten as standalone project instructions (commands, layout, safety, quality). | Migrated |
| Task lifecycle / memory | `.saipen/STATE.md`, `BOARD.md`, `LOG.md`, `extensions/`, `evidence/` | Historical | Legacy protocol memory; not updated by this product-first work and not read by the product or the build/release path. | Kept archived and read-only; unchanged history preserved (no deletion, no rewriting). | Archived |
| Release-version syncing | `tools/sync_release_version.py` | Development-only | Synced two legacy translation-kitchen README files under `.saipen/saitranslate/kitchen/`. | Dropped legacy surfaces from the sync list (root README mirrors remain). | Migrated |
| External infrastructure | SAIPEN install / broker / origin authority | Removable | No build/test/release step requires a running SAIPEN install, broker or queue admission. | Operator-level retirement decision applied here. | Retired |

## Verification of detachment

- `grep -rn "saipen_engine\|saipen\.cmd\|SAIPEN_" src tools tests tests_smoke .github`
  returns no engine/launcher/env usages after retirement (remaining matches are
  prose comments or unrelated `validate_saitranslate`).
- `rg -n "saipen" src/` finds only translation strings for the historical
  SAIPEN-viewer label text.
- Product tests: `uv run pytest tests/ tests_smoke/ -q` collects and runs
  without the SAIPEN engine (sandboxed via `fastprompter.utils.storage_context`).
- Build/release: `tools/build.py` -> `tools/probe_release.py` ->
  `tools/release_provenance.py` -> `tools/release.py` contain no SAIPEN
  references and need only the repo's own uv environment.
- `.saipen/` contents (including the 859 historical sets / ~7.2 GB archive)
  were NOT deleted, moved or edited by this detachment.

## Remaining limitations (explicit)

- Verification tools and their unit fixtures still use `.saipen/...` path
  conventions as *data* (privacy policy, legacy evidence layout fixtures).
  They do not require a SAIPEN installation; moving those policy inputs to a
  neutral `policy/` tree is a follow-up migration, deliberately not bundled
  into the product-first release to avoid breaking the audit-export contract
  during the release window.
- Legacy `.saipen` protocol records remain incomplete by their own rules
  (deselected authority, absent historical evidence, etc.). They are archived
  history and must not gate current product correctness or release.
