# XIX Wave G — historical debt separation (FastPrompter 0.8.76)

Date: 2026-12-14
Ticket: T-1622
Subject: canonical candidate `main` @ the commit this file is committed in,
version 0.8.76, worktree `V:\___VAC\__K\__CODE\_PY\_FastPrompter`.

## Why this file exists

The supplied XVIII AUDAPACK reported:

```
status=PROTOCOL_INCOMPLETE
authoritative_state=false
evidence_complete=false
```

with 282 missing required evidence paths (268 `evidence_absent_on_disk`,
14 privacy-policy exclusions). That is a statement about **history
completeness**, not about whether the current candidate works. This file keeps
the two apart so a release decision is never taken on a conflated verdict.

## The four domains, separated

| Domain | What it answers | Current status |
|---|---|---|
| Operational verification of the current candidate | Do the current tests, gates and artifact probes pass on these bytes? | See `CURRENT_VERIFICATION.json` |
| Historical evidence completeness | Are every evidence file older receipts name still on disk? | **NO — 268 absent, irrecoverable** |
| Privacy-excluded artifacts | Are some required paths deliberately excluded from an audit export? | **YES — 14 policy exclusions, by design** |
| Explicitly retired evidence | Was evidence retired on the record? | **YES — see the retired-receipt list below** |

## What caused the historical absence (measured, not guessed)

* `.saipen/LOG.md` records `RETIRE-SOURCE SRC-084 -- reason ORPHANED_RECEIPT`
  at E-4685 (30.10.26) and the shared retirement policy that followed.
* T-1608/T-1607 measured the older generation-body deletion mechanism:
  2571 distinct backup generation bodies were missing while manifests
  survived, and the audit named it as a mechanism that predates the current
  tree (git history begins at the squash `355b8b4`).
* T-1600's prune campaign was explicitly blocked at `WAIT_USER_DECISION`
  because reclaiming 7.2 G of orphan inventories needs whole-set retirement
  authority this campaign does not have.

None of these are re-creatable. Reconstructing them would fabricate evidence,
which the campaign contract forbids.

## What is deliberately NOT done here

* No deleted historical evidence is reconstructed, renamed or re-hashed.
* No sealed historical log is edited.
* No gate is relaxed to make the historical count look better.
* No operator loop is opened for evidence that has no bearing on the current
  release; the current candidate is verified on its own bytes.

## Engine-owned protocol defects routed to SAIPEN

Two defects are in the SAIPEN engine, not in this project, and were reported
with the exact refusals rather than worked around:

1. **Unreadable active receipt** — `saipen continue` refuses with
   `REFUSED_UNREADABLE`: *the queued Source projection is unreadable
   (ValueError: active receipt SRC-084 has no metadata)*. `source reconcile
   SRC-084 --confirm` refuses (`tombstone-authoritative recovery refused:
   strong proof does not agree`; contradictions name an *interrupted normal
   close*), `source retire SRC-084` refuses (`has no active metadata`), and
   `validate` reports `source receipts -- active receipt SRC-084 has no
   metadata`. The tombstone exists, the archive exists, the index still lists
   it as active: only the engine can settle that state.
2. **Runtime home drift** — the installed runtime (8.1.3, scheduled-source)
   and the project `saipen_home`
   (`_AI_STUFF_AGENTIC/_SAIPEN`, 8.1.3) are different installs; `intake`
   is not implemented by the runtime and the CLI answers `RUNTIME_DRIFT`.
   The project is driven through its own protocol home in this campaign.

## Intake truth

The operator task carrier for this campaign is present at
`.saipen/cache/operator-task/queue_01a27488-6d1c-7586-9b46-e8f98cb10a95/`
with `state: registration_failed`, `sealed: false`,
`disposition: PENDING_AUTHORITY`, and seal code
`BROKER_CLIENT_NOT_AUTHENTICATED` (the installed ingress hook is not the
shipped artifact of this SAIPEN generation). The original bytes remain
durable. No digest was guessed and no `saipen start` was brute-forced; the
engineering in this campaign runs on the operator's explicit instruction in
the same message, and the pending intake is reported, not simulated as
accepted.

## Standing policy

Historical completeness for this project stays **FAIL** until either the
missing evidence is found on a backup medium the operator names, or a
history-loss acceptance is recorded by the canonical SAIPEN authority. Until
then every release receipt must carry
`HISTORICAL_COMPLETENESS: INCOMPLETE` — never silently upgraded.
