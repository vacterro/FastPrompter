# Publication-sequence counter recovery (db_backup)

---
scope: backup, retention, publication ordering
trigger: touching _read_publish_seq/_allocate_publish_seq, the .fp-publish-seq counter, latest_good ordering, or prune chronology in src/fastprompter/utils/db_backup.py
---

## Contract

Publication order is a persisted monotonic counter (`.fp-publish-seq`,
`{"schema": 1, "next": N}`) advanced under the package lock BEFORE the
manifest carrying the value is published (T-1602). A durable high-water
mirror (`.fp-publish-seq.hw`, `{"schema": 1, "high_water": N}`) is written
atomically with every allocation (XIII P0 / T-1606).

## Failure rule (XIII P0)

A missing, empty, malformed, wrong-schema, bool/negative/non-int, or
rolled-back counter must NEVER reset allocation to 1. `_read_publish_seq`
returning 0 on damage was the defect: allocation reconciles UPWARD from
the best available evidence, in order:

1. healthy counter at/above the high-water mirror -> plain O(1) advance,
   no manifest scan;
2. otherwise `_manifest_seq_high_water` = mirror file if valid, else a
   bounded scan of generation/set manifests (`_seq_owners_high_water`);
3. allocate `max(counter, high_water) + 1` and rewrite both files.

`_read_publish_seq` alone is diagnostic only (maintenance_status
`seq_recorded`); allocation never trusts it by itself.

## Contradictory chronology

The same sequence on DISTINCT publications (two generations, or a
generation and an unrelated set) is contradictory evidence:
`_chronology_conflicts` reports `conflicted_seqs`/`conflicted_owners`,
prune marks every claimant unit ambiguous (preserved as anchor, reported
in the `chronology` receipt block), and retention never ranks them.
Legitimate sharing is NOT a conflict: a set repeating its own component
generation's sequence, or several sets naming one shared generation.

Legacy unsequenced manifests stay ambiguous by stamp as before (T-1602);
counter damage does not change their treatment.

## Tests

`tests/test_publish_seq_recovery_t1606.py`: audit reproduction
(seq 1,2,3,4,corrupt->5), nine damage shapes, rolled-back counter,
torn-write leftover, duplicate-owner ambiguity, shared-generation
legitimacy, legacy manifests, copied root, 100-scenario stress with
independent publication order. Healthy-path no-scan guard monkeypatches
`_seq_owners_high_water` to raise.
