"""XVI §2 repro: prune_incomplete_sets corrupts surviving PARTIAL sets.

3 PARTIAL sets, identical attachment content, distinct inventories.
Protect the set whose inventory is NOT first. Run maintenance.
Assert every surviving manifest still verifies PARTIAL (not CORRUPT).
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "src"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", "..", "tests"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "..", ".."))

from fastprompter.utils import db_backup, backup_config as bc


def make_db(path, n=3):
    import sqlite3
    con = sqlite3.connect(str(path))
    con.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    for i in range(n):
        con.execute("INSERT INTO t VALUES (?,?)", (i, f"row{i}"))
    con.commit()
    con.close()


tmp = tempfile.mkdtemp(prefix="xvi-p0-")
root = os.path.join(tmp, "b")
data = os.path.join(tmp, "src", "data")
os.makedirs(os.path.join(data, "files"))
with open(os.path.join(data, "files", "a.bin"), "wb") as f:
    f.write(b"A" * 10)
dbp = os.path.join(data, "local_data_v15.db")
make_db(dbp, 3)
with open(os.path.join(data, "local_data_v15_p2.db"), "wb") as f:
    f.write(b"not a database at all")

cfg = bc.BackupConfig(include_attachments=True, verify_after_write=True)
results = []
for _ in range(3):
    results.append(db_backup.publish_set(dbp, cfg=cfg, root=root))
print("states:", [r["state"] for r in results])
invs = [os.path.basename(r["attachments"]["inventory"]) for r in results if r.get("attachments")]
print("inventories:", invs)
assert len(set(invs)) == 3, "need 3 distinct inventories"

# verify all PARTIAL before
for r in results:
    v = db_backup.verify_set(root, r["set_id"])
    print("before", r["set_id"], v["state"])
    assert v["state"] == db_backup.PARTIAL, v

# protect the LAST set (inventory not first in enumeration)
target = results[-1]
marker = target["manifest"] + db_backup.PROTECTED_SUFFIX
open(marker, "w").write("protected\n")
print("protected:", target["set_id"], os.path.basename(target["attachments"]["inventory"]))

res = db_backup.prune_incomplete_sets(root, bc.BackupConfig())
print("maintenance:", {k: res.get(k) for k in ("retired", "duplicate_inventories_dropped", "refusals", "maintenance_state", "bytes_freed_estimate")})

bad = []
for r in results:
    if not os.path.isfile(r["manifest"]):
        continue
    v = db_backup.verify_set(root, r["set_id"])
    print("after", r["set_id"], v["state"], v.get("detail", "")[:120])
    if v["state"] == "CORRUPT":
        bad.append(r["set_id"])

if bad:
    print("P0 REPRODUCED: corrupted surviving sets:", bad)
    sys.exit(1)
print("P0 NOT reproduced (fixed)")
sys.exit(0)
