"""Backup maintenance driver: one truthful prune pass (XII §4).

Replaces the evidence-local T-1600 driver, which returned exit code 0 for
every outcome -- BUSY, refusals and a failed latest_good all masqueraded
as success. This driver:

* measures the backup root BEFORE (bytes, files, bodies, manifests),
* runs ONE full-graph ``db_backup.prune`` under the package lock
  (bounded wait; BUSY is reported with its owner, never bypassed),
* measures AFTER, verifies latest_good still resolves and deep-verifies,
* writes a structured receipt (JSONL) even on failure,
* exits non-zero unless the maintenance outcome is explicitly accepted:

  0  COMPLETED (no refusals, latest_good deep-verifies)
  2  BUSY (another owner holds the package lock; nothing was deleted)
  3  COMPLETED_WITH_REFUSALS (finished, but units were refused)
  4  FAILED (retirement rolled back, no anchor, or latest_good broken)

Retention stays the engine's tier policy PLUS its non-negotiable anchors
(deep-verified last-good per profile, protected units, last complete
package, suspects, ambiguous legacy units). "Newest 20 verified sets" is
a ceiling the tiers enforce, never permission to delete an anchor.

Usage:
    uv run python tools/prune_backups.py [--root PATH] [--dry-run]
        [--lock-timeout SECONDS] [--receipt PATH]
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from fastprompter.utils import db_backup  # noqa: E402
from fastprompter.utils.backup_config import BackupConfig  # noqa: E402

EXIT_OK = 0
EXIT_BUSY = 2
EXIT_REFUSALS = 3
EXIT_FAILED = 4

DEFAULT_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "data", "backups", "db"))
DEFAULT_RECEIPT = os.path.join(
    os.path.dirname(__file__), "..", ".saipen", "evidence", "t1600",
    "prune_receipt.jsonl")

# Tightened tiers: the space contract. Anchors above always win.
CFG = BackupConfig(keep_five_min_hours=1.0, keep_hourly_hours=24.0,
                   keep_daily_days=7.0, keep_weekly_weeks=2.0,
                   keep_monthly_months=1.0)


def measure(root: str) -> dict:
    total = 0
    files = 0
    for cur, _dirs, names in os.walk(root):
        for name in names:
            try:
                total += os.path.getsize(os.path.join(cur, name))
                files += 1
            except OSError:
                pass
    return {
        "bytes": total,
        "files": files,
        "db_bodies": len(glob.glob(os.path.join(root, "*.db"))),
        "db_set_manifests": len(glob.glob(os.path.join(root, "db_set.*.json"))),
        "attachment_inventories": len(glob.glob(os.path.join(
            root, "attachments", "inventory.*.json"))),
    }


def classify(res: dict, latest_good_ok: bool, latest_good_deep_ok: bool) -> int:
    """Map one prune outcome to a truthful exit code."""
    state = res.get("maintenance_state")
    if state == "BUSY":
        return EXIT_BUSY
    if not latest_good_ok or not latest_good_deep_ok:
        return EXIT_FAILED
    if state == "FAILED":
        return EXIT_FAILED
    if state == "COMPLETED_WITH_REFUSALS" or res.get("refusals"):
        return EXIT_REFUSALS
    if state == "COMPLETED":
        return EXIT_OK
    return EXIT_FAILED


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=DEFAULT_ROOT)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--lock-timeout", type=float, default=300.0)
    parser.add_argument("--receipt", default=DEFAULT_RECEIPT)
    args = parser.parse_args(argv)

    root = os.path.abspath(args.root)
    before = measure(root)
    status_before = db_backup.maintenance_status(root)
    t0 = time.time()
    res = db_backup.prune(root, CFG, dry_run=args.dry_run,
                          lock_timeout=args.lock_timeout)
    elapsed = round(time.time() - t0, 1)
    after = measure(root)

    good = db_backup.latest_good(root)
    deep_ok = False
    if good is not None:
        verdict = db_backup.verify(str(good.get("path") or ""))
        deep_ok = bool(verdict[0]) if isinstance(verdict, tuple) else False
    code = classify(res, good is not None, deep_ok)

    record = {
        "schema": "fastprompter-prune-receipt/2",
        "ts_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "root": root,
        "dry_run": bool(args.dry_run),
        "elapsed_s": elapsed,
        "maintenance_state": res.get("maintenance_state"),
        "maintenance_started_utc": res.get("maintenance_started_utc"),
        "maintenance_finished_utc": res.get("maintenance_finished_utc"),
        "status_before": status_before["maintenance_state"],
        "lock_owner": res.get("lock_owner", ""),
        "committed": res.get("committed"),
        "retired_units": list(res.get("retired_units") or []),
        "selected_units": list(res.get("selected_units") or []),
        "pruned_generations": len(res.get("pruned") or []),
        "kept_generations": len(res.get("kept") or []),
        "refusals": [str(r)[:220] for r in (res.get("refusals") or [])],
        "before": before,
        "after": after,
        "freed_bytes": before["bytes"] - after["bytes"],
        "latest_good": good.get("id") if isinstance(good, dict) else None,
        "latest_good_deep_verified": deep_ok,
        "exit_code": code,
    }
    os.makedirs(os.path.dirname(os.path.abspath(args.receipt)), exist_ok=True)
    with open(args.receipt, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")
    print(json.dumps(record, indent=1))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
