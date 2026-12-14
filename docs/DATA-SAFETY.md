# Data safety

What FastPrompter guarantees about your notes, how each guarantee is enforced,
and how to verify it. Written after the November 2026 data-loss incident, whose
cause was a GUI test writing into a real installation.

---

## 1. A test can never reach your data

Every storage location resolves through one authority,
`fastprompter/utils/storage_context.py`. In test mode it **fails closed**: if a
valid sandbox identity is missing, resolving a path raises `StorageViolation`
instead of answering a production path. There is no silent fallback.

A sandbox carries a marker file with a nonce, and validation resolves
symlinks and Windows junctions before deciding containment — so a sandbox that
resolves inside production, or that contains production, is refused. Each
subprocess gets its own fresh sandbox; the single-instance IPC name and token
file are per-sandbox too, so a test launch can neither hand over to your window
nor overwrite its token.

Verified by `tests/test_storage_isolation_p0.py` (27 controls) and
`tests/test_incident_replay_p0.py`, which replays the **verbatim** contaminating
script against a complete fake-production install. That test requires both
halves: the fixture must actually execute and write its sandbox, and the fake
production tree must be byte-identical afterwards.

## 2. Content loss is detected, not just file corruption

A structurally perfect SQLite file can hold destroyed notes — `quick_check` was
clean throughout the incident. Two signals run on every commit:

* **mass clear** — one commit removes ≥5 non-empty notes *and* ≥half of the
  project's non-empty notes;
* **content collapse** — ≥5 notes replaced and their new bodies collapse to one
  or two distinct values. This is what a list-replacement fixture looks like,
  and it fires even when the note *count* is unchanged.

The comparison is on non-empty content against the last committed snapshot, not
on row keys: a whole-list replacement turns damaged slots into empty rows, which
is an UPDATE, not a DELETE.

On a positive verdict the newest backup generation is marked **protected** (it
predates the change) and a `SEMANTIC ANOMALY` warning is logged. The edit still
commits — blocking legitimate bulk work to guard against corruption would be its
own kind of data loss. Covered by `tests/test_semantic_anomaly_p0.py`.

## 3. Backups say honestly what they contain

`coverage_inventory()` writes a versioned coverage statement into every backup
set: profile databases, registry, normal and archived silos, snippets, settings,
colours and tags, ordering, revision history, stable identities, hierarchy, sync
configuration, backup configuration, attachments, local files, user audio,
recovery metadata — each marked included or not, mandatory or optional, with the
reason when absent.

`complete` means every mandatory item is present, and the manifest says plainly
that **a database-only package is not a complete application backup**.

`recover_into_clean_installation()` proves the other half: a generation is
restored into an empty directory the source never touched, verified, and
reported back with its note, archive, settings, history and identity counts.

## 4. Backups are cheap and stay cheap

Attachment bodies are content-addressed under `attachments/blobs/<sha256>`;
a generation is a small inventory mapping relative path to blob hash. Inventory
files are independent, so pruning an old generation cannot break a newer one,
and a blob is deleted only when no retained inventory references it.

Measured with `tools/backup_benchmark.py` (3 profiles, 300 notes, 300 files):

| Measurement | Value |
|---|---|
| multi-profile set publish | ~105 ms |
| verify one generation | ~2 ms |
| clean-install recovery of one profile | ~8 ms |
| attachment publish, cold | 1560 ms |
| attachment publish, unchanged | 125 ms |
| attachment replication factor | **1.00×** |

The replication factor is the one that matters on disk: the attachment tree is
stored once no matter how many generations are kept, and identical bodies share
one blob.

## 5. Generations are versioned, verified and protected

Every generation is an online-backup snapshot, validated with `quick_check` and
`integrity_check` **before** publication, with a SHA-256 manifest written last,
under a unique name that is never reused. A partial or unverified generation is
never published under a final name.

Retention has tiers (five-minute, hourly, daily, weekly, monthly) and will not
remove the only remaining generation or one marked protected. A superseded
generation is retained as a `.keep-` sibling rather than deleted, which is what
makes same-day corruption recoverable.

`checkpoint(reason)` publishes a protected pre-operation generation for
migrations, upgrades, restores, imports, mass deletions, mass replacements and
profile removal, and raises when it cannot. It is wired into the manual restore
path and into schema migration.

## 6. Recovery cannot silently discard newer content

`tools/incident_apply_recovery.py` is an admission gate, not a copy with a
question. It refuses unless: the candidate's hash matches what was reviewed; a
fresh WAL-inclusive snapshot is semantically identical to the candidate's
source; no FastPrompter process is running and an exclusive maintenance lock is
obtainable; and a protected safety generation has been published and verified.
A second run is a deliberate no-op.

If production changed since the candidate was built, it says so: recovery is not
blocked, it is out of date — rebuild and re-review. Thirteen controls in
`tests/test_recovery_admission_p0.py`.

## 7. The Backup & Recovery Center

One surface, five concepts that are never conflated:

| | Concept |
|---|---|
| A | the authoritative database |
| B | versioned disaster-recovery generations |
| C | human-readable Markdown export |
| D | one-way disk sync (a mirror, not a backup) |
| E | Silo package retention (unrelated to backups) |

It shows where the data is, when the last backup succeeded, when the next is
due, how many generations exist, how much space they occupy, and whether
protection is healthy. Per-note recovery is additive — the note returns as a new
Silo, so nothing else rolls back.

## 8. How to check any of this yourself

```
python tools/backup_benchmark.py                      # measure the subsystem
python tools/native_acceptance_sync.py                # real-window sync acceptance
python -m pytest tests/test_storage_isolation_p0.py   # isolation controls
python -m pytest tests/test_semantic_anomaly_p0.py    # loss detection
python -m pytest tests/test_db_backup_center_p0.py    # backup engine
python -m pytest tests/test_recovery_admission_p0.py  # recovery admission
```

## 9. What is deliberately not claimed

* No software is incapable of future failure. What is claimed is layers:
  prevention (isolation), detection (anomaly signals), preservation (protected
  generations) and tested recovery (admission + clean-install verification).
* Deletions made through the ordinary save path are transactional and journaled
  per Silo, but a full-copy checkpoint is **not** taken on that hot path — it
  would fire during normal editing. Restore and migration are the paths that
  take one.
* Restoring a note into its **original** stable identity is not implemented;
  per-note recovery adds a new Silo.
