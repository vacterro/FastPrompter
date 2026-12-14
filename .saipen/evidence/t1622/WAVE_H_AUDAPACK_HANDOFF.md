# XIX Wave H — AUDAPACK handoff (FastPrompter 0.8.76)

Date: 2026-12-14
Ticket: T-1622
Prepared by: this project session (engineering owner)
Consumer: AUDAPACK / SAIPEN engine owners

This is a request to the AUDAPACK side, not a claim about its internals. Each
item names measured facts from the FastPrompter tree and the decision the
project has already taken where it has authority.

## 1. Measured size facts (2026-12-14)

| Path | Size | Git status |
|---|---|---|
| `.saipen/` total | ~4.1 GiB | partially tracked |
| `.saipen/recovery/` | 2.9 GiB | untracked, now container-ignored |
| `.saipen/evidence/` | 1.2 GiB | tracked selectively |
| `.saipen/archive/` | 13 MiB | tracked |
| `.saipen/evidence/t1606` | 474 MiB | evidence |
| `.saipen/evidence/t1613-xviii` | 367 MiB | evidence |
| `.saipen/evidence/t1618` | 129 MiB | evidence |
| `.saipen/evidence/t1619-night/release/FastPrompter-0.8.76.exe` | 71,298,048 B | evidence executable |
| `.saipen/evidence/t1613-xviii/stale-exe/FastPrompter-5884ac02.exe` | 72,095,744 B | evidence executable |
| repo-root `sync.ffs_db` | ~800 KiB | untracked |
| repo-root `trace.jsonl` | ~110 KiB | untracked |

The two historical executables alone are ~136.75 MiB, matching the audit
report. The supplied XVIII archive was ~321.5 MiB compressed with ~256.5 MiB
of `.saipen`.

## 2. Historical binary evidence disposition — REQUEST

Both EXEs are **historical**. Neither is a deliverable of the current
candidate, and the XIX contract says a historical executable must not be
presented as the current one. They are kept because receipts reference them
by digest.

Proposal (needs AUDAPACK agreement):

1. Receipts reference them by path + SHA-256 only; the bytes are excluded from
   audit exports.
2. A small `HISTORICAL_BINARIES.json` (path, bytes, sha256, build report,
   superseded-by) replaces the payloads in the archive.
3. The local copies stay on disk for forensic re-verification.
4. Never delete them as "size cleanup"; that would destroy evidence the
   current receipts name.

Project-side fact: `.saipen/AUDAPACK_EXCLUDE.txt` already excludes
`.saipen/recovery/**/trace.jsonl`; there is no rule yet for historical EXEs,
so an export policy decision is required before excluding them.

## 3. Receipt-based artifact references — REQUEST

Current receipts embed absolute paths (`V:\...`, `V:/...`) into JSON. Proposal:
artifact references carry `{rel_path, sha256, bytes, recorded_utc, kind}` and
the absolute path is optional metadata, so an archive stays portable and a
reader can verify identity without the origin machine.

## 4. Canonical subject pointer export — ALREADY IMPLEMENTED HERE

`.saipen/CANONICAL.json` (schema 1,
`kind: fastprompter-canonical-subject`) is written atomically by
`tools/subject_identity.py --record`, carries worktree, branch, head,
lineage policy and version, and every export now fails closed when the tree is
not that subject or its descendant. The fresh export receipt embeds it. This
is the pointer format this project can support; AUDAPACK may consume it as-is.

## 5. Current candidate evidence retention — DECIDED HERE

Current-candidate evidence (identity receipts, full-suite receipts, native
receipts, packaged probes, the fresh AUDAPACK) is retained regardless of size.
Nothing in this campaign removes required current evidence to shrink an
archive.

## 6. Explicit historical debt reporting — IMPLEMENTED HERE

`WAVE_G_HISTORICAL_DEBT.md` (same directory) separates operational
verification from historical completeness and records the 268 absent + 14
privacy-excluded paths as **FAIL / irrecoverable** rather than silently
repairing them.

## 7. `sync.ffs_db` export necessity — REQUEST, with a fact

The repo-root `sync.ffs_db` is an untracked FreeFileSync database. It is not a
source input, not evidence a receipt names, and not part of any release. It
appears to exist because a folder-sync tool ran over the worktree. It should
not be exported by default; the project asks AUDAPACK to confirm it is not
contract-required, after which the project will ignore it locally.

## 8. `trace.jsonl` export necessity — REQUEST, with a fact

The repo-root `trace.jsonl` (110 KiB, 2026-12-14) is a local runtime trace, not
source and not a receipt input. `.saipen/AUDAPACK_EXCLUDE.txt` already excludes
recovery traces; the root copy has no rule. Proposal: exclude local traces
generically (`**/trace.jsonl` outside a named evidence directory) rather than
per-project.

## 9. Accurate compact audit exports — REQUEST

The project's own exporter (`tools/build_audit_export.py`) is fail-closed and
now coherent (XIX Wave C): subject sampled before and after the write, member
digests recomputed from the finished ZIP, explicit refusal on any drift, and
privacy-membership validation on the final file. AUDAPACK's generic packer does
not need to reproduce that policy, but it must not weaken it: an AUDAPACK
export of this project should consume the project receipt
(`AUDIT_EXPORT_RECEIPT.json`) as the authority for membership and subject.

## 10. Non-negotiable constraints restated

* Never remove required current evidence to reduce size.
* Never weaken the privacy policy to make an evidence path a member.
* Never present a historical EXE as the current artifact.
* Never fabricate or re-hash missing historical evidence.
