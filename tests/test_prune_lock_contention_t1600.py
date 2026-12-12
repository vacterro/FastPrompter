"""XI §2: backup-package lock contention is bounded and informative.

A second process must (a) wait at most the bounded timeout, (b) learn
WHO owns the package from the refusal, and (c) delete nothing. The OS
byte-range lock is never bypassed by removing the lock file.
Within one process the lock stays re-entrant.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))


from fastprompter.utils import db_backup
from fastprompter.utils.backup_config import BackupConfig


def test_lock_stamp_names_the_owner(tmp_path):
    root = str(tmp_path / "backups")
    os.makedirs(root)
    with db_backup.package_lock(root, timeout=5.0):
        stamp = db_backup._lock_owner_stamp(
            os.path.join(root, ".fp-package.lock"))
        assert f"pid={os.getpid()}" in stamp
        # The sibling .owner file is the contention channel (Windows
        # refuses reads of the locked file itself).
        assert os.path.exists(os.path.join(root, ".fp-package.owner"))


def test_cross_process_contention_reports_busy_with_owner(tmp_path):
    root = str(tmp_path / "backups")
    os.makedirs(root)
    holder = textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, r"{os.path.abspath('src')}")
        from fastprompter.utils import db_backup
        with db_backup.package_lock(r"{root}", timeout=30.0):
            print("HELD", flush=True)
            time.sleep(60)
    """)
    with open(tmp_path / "holder.py", "w", encoding="utf-8") as f:
        f.write(holder)
    proc = subprocess.Popen(
        [sys.executable, str(tmp_path / "holder.py")],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        assert proc.stdout.readline().strip() == "HELD"
        # Bounded wait: refuses fast, names the owner, deletes nothing.
        result = db_backup.prune(root, BackupConfig(), dry_run=True,
                                 lock_timeout=1.0)
        assert result["maintenance_state"] == "BUSY"
        assert f"pid={proc.pid}" in result["lock_owner"]
        assert result["pruned"] == []
        assert result["kept"] == []
        # The lock file itself is untouched (no bypass-by-deletion).
        assert os.path.exists(os.path.join(root, ".fp-package.lock"))
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_package_lock_reentrant_same_process(tmp_path):
    root = str(tmp_path / "backups")
    os.makedirs(root)
    with db_backup.package_lock(root, timeout=5.0):
        with db_backup.package_lock(root, timeout=5.0):
            pass
