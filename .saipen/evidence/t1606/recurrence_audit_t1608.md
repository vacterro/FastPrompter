# T-1608 recurrence audit — how generation bodies vanished while manifests survived

Date: 2026-12-13. Baseline: `.saipen/evidence/t1606/orphan_classification_deep.json`
(866 sets: 2 recoverable, 5 partial_recoverable, 857 missing_bodies, 2 protected).

## Measured shape of the damage

- 2,571 distinct generation bodies referenced by surviving set manifests
  do not exist on disk; exactly 20 bodies survive, all stamped
  2026-12-11 between 15:45Z and 20:16Z.
- The newest surviving set was created 2026-12-11T20:26:47Z. Every set
  created after that window is missing_bodies. No set created after
  2026-12-11T20:26Z exists at all, yet a set was due every 300 s with
  autosave — production continued, publication did not (live
  `data/backup_config.json` now has `enabled: false`).
- 419 of the 857 orphans carry historical manifest state VERIFIED, but
  deep verification returns CORRUPT (missing bodies). Historical labels
  are not current truth.
- Inventories survive: 862 on disk, 860 referenced, 851 present for
  missing_bodies sets. Set manifests survive: 866/866. Only generation
  bodies (.db files) are gone.
- No `.fp-publish-seq` counter file and no publish_seq in any manifest:
  the entire accumulation predates the T-1602 counter (2026-12-12).

## Current-tree deletion census (src/fastprompter/utils/db_backup.py)

Every `os.remove`/`shutil.rmtree` site was classified:

- Retirement (`_retire_units`, quarantine transaction): whole units —
  set manifest + generation bodies + manifests + inventory move
  together (`_unit_components` db_backup.py:5051); rollback restores
  all; interrupted transactions recover on the next pass. Cannot
  orphan by construction.
- Retention recovery (`_recover_retention_locked`): restores
  quarantined components or clears committed quarantine; ambiguous
  state preserved verbatim.
- Blob prune (`prune_attachment_blobs`): deletes only blobs proven
  unreferenced by every retained inventory of a readable+bound set;
  fail-closed on any malformed/unowned inventory.
- All other sites: staging leftovers, rollback copies, intent/marker
  files, publish cleanup of never-published staging files. None touch
  a published generation body.
- UI/other tools: backup_dialog restore rollback uses its own saved
  snapshots; tools delete only their own staging/scratch.

Conclusion: NO supported path in the current tree can delete a
generation body while leaving its owning set. The damage producer is
historical and unrecoverable from git: `db_backup.py` enters this
repository's history at the 2026-12-12 squash snapshot (355b8b4)
already in transactional form; the accumulating code (Nov 30 – Dec 11)
was never committed. The T-1600 verdict reached the same boundary
from the other side: bodies "deleted by earlier retention while
manifests survived".

## Survivor pattern identifies the historical mechanism

The 20 survivors are exactly the newest ~7 sets (6 full bodies are
83 MB profile stores, 14 are 36 KB profile stores, 1 lost body in the
15:49 set). That is the fingerprint of a per-generation retention
age/TTL sweep that kept the newest anchor(s) per profile and deleted
older generation FILES individually — without retiring the set
manifests that referenced them, and without touching inventories.
Per-generation deletion is also the only shape consistent with
inventories surviving untouched: no whole-set transaction ever ran
over this root before 2026-12-12.

## Remaining live risk found and closed

`_prune_attachment_inventories` (db_backup.py) was a legacy age-based
deleter with no production callers left, but still exported and
callable: it deleted inventories by mtime alone, orphaning their sets
(the mirror half of the historical shape). It now refuses every
deletion (returns []); inventories retire only inside the whole-set
transaction. Regression: tests/test_orphan_lifecycle_t1608.py.

## Growth bounds after the fix

1. Publish writes set manifest + generations + one inventory per set;
   with scheduled retention running the full ``prune`` pass after each
   successful VERIFIED publish (publish_scheduled, db_backup.py:6516),
   whole-unit retirement bounds every component class together.
2. The historical per-generation sweep no longer exists anywhere in
   the tree (census above); the one remaining split-lifecycle deleter
   is inert.
3. Inventory reuse already exists (``_previous_attachment_inventory``
   content-addressed reuse hint in store_attachments); identical
   content does not write a new 8.5 MB inventory. No capture-witness
   weakening was needed or made: PARTIAL sets remain PARTIAL.

## Explicitly NOT done here

- No destructive retirement of the 857 orphans (Stage B remains
  T-1600 WAIT_USER_DECISION).
- No claim about which historical binary/commit deleted the bodies:
  that code is not in this repository's history and cannot be named
  honestly beyond the mechanism shape above.
