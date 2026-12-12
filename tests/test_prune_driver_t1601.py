"""T-1601 Wave B: maintenance status + truthful driver exit codes.

Pins the XII §4 contract on synthetic roots only: a historical lock stamp
from a dead pid reads IDLE (never BUSY); a live holder reads BUSY; an
interrupted retirement intent reads RECOVERING; and the driver maps
COMPLETED / COMPLETED_WITH_REFUSALS / BUSY / broken-latest_good to
distinct exit codes with a receipt written either way.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import threading
import time
from pathlib import Path

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))
sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../tools")))

import prune_backups

from fastprompter.utils import db_backup


def make_db(path: Path, notes: int = 3) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path))
    try:
        con.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, body TEXT)")
        for i in range(notes):
            con.execute("INSERT INTO notes (body) VALUES (?)", (f"note-{i}",))
        con.commit()
    finally:
        con.close()
    return path


def _seed(root: Path, src_dir: Path, count: int = 3) -> None:
    root.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        res = db_backup.publish_set(str(make_db(src_dir / f"s{i}.db", 2 + i)),
                                     root=str(root), reason=f"s{i}")
        assert res["state"] == "VERIFIED", res


def test_historical_owner_stamp_is_idle_not_busy(tmp_path):
    root = tmp_path / "b"
    _seed(root, tmp_path / "src", 1)
    (root / ".fp-package.lock").write_text("pid=999999\n", encoding="utf-8")
    (root / ".fp-package.owner").write_text(
        "pid=999999 2026-01-01T00:00:00Z\n", encoding="utf-8")
    status = db_backup.maintenance_status(str(root))
    assert status["lock_active"] is False
    assert status["maintenance_state"] == "IDLE"
    assert status["seq_recorded"] >= 1


def test_live_lock_holder_is_busy(tmp_path):
    root = tmp_path / "b"
    _seed(root, tmp_path / "src", 1)

    def hold():
        with db_backup.package_lock(str(root), timeout=30.0):
            time.sleep(3.0)

    thread = threading.Thread(target=hold, daemon=True)
    thread.start()
    deadline = time.time() + 10
    status = {}
    while time.time() < deadline:
        status = db_backup.maintenance_status(str(root))
        if status["lock_active"]:
            break
        time.sleep(0.1)
    assert status["lock_active"] is True, status
    assert status["maintenance_state"] == "BUSY"
    assert status["lock_owner_pid"] == os.getpid()
    thread.join(timeout=10)


def test_prepared_intent_reports_recovering(tmp_path):
    root = tmp_path / "b"
    _seed(root, tmp_path / "src", 1)
    txn = root / db_backup.RETIREMENT_DIR / "txn-test"
    txn.mkdir(parents=True)
    (txn / db_backup.RETIREMENT_INTENT).write_text(
        json.dumps({"schema": db_backup.RETIREMENT_SCHEMA,
                    "txn": "txn-test", "state": "prepared", "units": []}),
        encoding="utf-8")
    status = db_backup.maintenance_status(str(root))
    assert status["maintenance_state"] == "RECOVERING"
    assert status["transactions"] == [{"txn": "txn-test", "state": "prepared"}]


def test_driver_exit_codes_are_truthful(tmp_path):
    assert prune_backups.classify({"maintenance_state": "BUSY"}, True, True) == 2
    assert prune_backups.classify(
        {"maintenance_state": "COMPLETED_WITH_REFUSALS"}, True, True) == 3
    assert prune_backups.classify(
        {"maintenance_state": "COMPLETED"}, True, True) == 0
    assert prune_backups.classify(
        {"maintenance_state": "COMPLETED"}, False, True) == 4
    assert prune_backups.classify(
        {"maintenance_state": "COMPLETED"}, True, False) == 4
    assert prune_backups.classify(
        {"maintenance_state": "FAILED"}, True, True) == 4


def test_driver_dry_run_writes_receipt_and_deletes_nothing(tmp_path):
    root = tmp_path / "b"
    _seed(root, tmp_path / "src", 3)
    before = sorted(p.name for p in root.glob("db_set.*.json"))
    receipt = tmp_path / "receipt.jsonl"
    code = prune_backups.main(["--root", str(root), "--dry-run",
                               "--receipt", str(receipt),
                               "--lock-timeout", "30"])
    assert code in (0, 3), code
    assert sorted(p.name for p in root.glob("db_set.*.json")) == before
    record = json.loads(receipt.read_text(encoding="utf-8").splitlines()[-1])
    assert record["schema"] == "fastprompter-prune-receipt/2"
    assert record["dry_run"] is True
    assert record["latest_good"] is not None
    assert record["exit_code"] == code
