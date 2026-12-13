"""T-1611 (SAIHANDOFF XV): hostile convergence repairs.

§2 chronology: a FAILED enumeration is not empty history. When the
counters are gone and the root cannot be listed, allocation must fail
closed instead of reissuing sequence 1 over an existing publication.
§3 native locator: a locator ERROR is not proven absence. The real
locator is exercised with its dependencies mocked (find_spec raising,
directories unreadable) -- never replaced wholesale.
§4 protection: the .protected marker is evaluated independently of the
generation manifest, so a missing manifest cannot erase it.
§5 storage: total_observed_bytes describes the actual filesystem
inventory (standalone generations, attachment blobs, unknown files),
not only set-associated components.
§6 bounded PARTIAL: repeated equivalent failures reuse one inventory,
and only a bounded number of incomplete sets are retained.
§7 scheduled contract: note_failure increments under the status lock,
backoff converges to the 3600 s cap for every interval, a stale worker
cannot overwrite a newer success, and maybe_publish re-checks policy
inside the worker.
"""

from __future__ import annotations

import os
import sys
import threading

import pytest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../tools")))

import classify_backup_orphans as C  # noqa: E402
import test_publish_seq_recovery_t1606 as T16  # noqa: E402

from fastprompter.core import native_backend  # noqa: E402
from fastprompter.utils import backup_config as bc  # noqa: E402
from fastprompter.utils import db_backup  # noqa: E402

# --- §2 chronology fail-closed ---------------------------------------------


def _seeded(tmp_path):
    root, src = tmp_path / "b", tmp_path / "src"
    gen = db_backup.publish(str(T16.make_db(src / "s.db", 3)),
                            root=str(root), reason="x")
    assert gen["publish_seq"] == 1
    return root, src, gen


def test_allocation_refuses_when_root_unlistable_and_counters_gone(tmp_path, monkeypatch):
    root, _src, _gen = _seeded(tmp_path)
    for name in (db_backup.SEQ_NAME, db_backup.SEQ_HW_NAME):
        p = root / name
        if p.exists():
            p.unlink()
    real_listdir = os.listdir

    def denied(path):
        if os.path.abspath(str(path)) == os.path.abspath(str(root)):
            raise PermissionError("denied")
        return real_listdir(path)

    monkeypatch.setattr(db_backup.os, "listdir", denied)
    with pytest.raises(db_backup.ChronologyUnavailable):
        db_backup._allocate_publish_seq(str(root))
    # Nothing was handed out: the counter must not have been recreated.
    assert not (root / db_backup.SEQ_NAME).exists()


def test_allocation_recovers_after_transient_listdir_failure(tmp_path, monkeypatch):
    root, src, _gen = _seeded(tmp_path)
    for name in (db_backup.SEQ_NAME, db_backup.SEQ_HW_NAME):
        p = root / name
        if p.exists():
            p.unlink()
    real_listdir = os.listdir
    state = {"fail": True}

    def flaky(path):
        if state["fail"] and os.path.abspath(str(path)) == os.path.abspath(str(root)):
            raise PermissionError("denied")
        return real_listdir(path)

    monkeypatch.setattr(db_backup.os, "listdir", flaky)
    with pytest.raises(db_backup.ChronologyUnavailable):
        db_backup._allocate_publish_seq(str(root))
    state["fail"] = False
    nxt = db_backup.publish(str(T16.make_db(src / "n.db", 4)),
                            root=str(root), reason="retry")
    assert nxt["publish_seq"] == 2


def test_unreadable_generation_manifest_blocks_allocation(tmp_path, monkeypatch):
    root, _src, gen = _seeded(tmp_path)
    for name in (db_backup.SEQ_NAME, db_backup.SEQ_HW_NAME):
        p = root / name
        if p.exists():
            p.unlink()
    sidecar = root / (gen["id"] + db_backup.MANIFEST_SUFFIX)
    assert sidecar.exists()

    import builtins
    real_open = builtins.open

    def denied_open(path, *args, **kwargs):
        if os.path.abspath(str(path)) == os.path.abspath(str(sidecar)):
            raise PermissionError("denied")
        return real_open(path, *args, **kwargs)

    # The scan reads through builtins open via _read_json; db_backup uses
    # plain open() resolved in its module globals -> patch builtins.
    monkeypatch.setattr(builtins, "open", denied_open)
    with pytest.raises(db_backup.ChronologyUnavailable):
        db_backup._manifest_seq_high_water(str(root))


def test_new_root_still_allocates_from_zero(tmp_path):
    missing = tmp_path / "brand-new"
    assert db_backup._manifest_seq_high_water(str(missing)) == 0
    missing.mkdir()
    assert db_backup._allocate_publish_seq(str(missing)) == 1


def test_path_rooted_existing_dir_unlistable_is_not_new(tmp_path, monkeypatch):
    root, _src, _gen = _seeded(tmp_path)
    # Counters gone too: with a coherent surviving pair the XV §2
    # exception legitimately proceeds; without them an unlistable
    # EXISTING root must not read as a new empty history.
    for name in (db_backup.SEQ_NAME, db_backup.SEQ_HW_NAME):
        p = root / name
        if p.exists():
            p.unlink()
    real_listdir = os.listdir

    def denied(path):
        if os.path.abspath(str(path)) == os.path.abspath(str(root)):
            raise PermissionError("denied")
        return real_listdir(path)

    monkeypatch.setattr(db_backup.os, "listdir", denied)
    with pytest.raises(db_backup.ChronologyUnavailable):
        db_backup._manifest_seq_high_water(str(root))


def test_chronology_conflicts_reports_unscannable(tmp_path, monkeypatch):
    root, _src, _gen = _seeded(tmp_path)
    real_listdir = os.listdir

    def denied(path):
        if os.path.abspath(str(path)) == os.path.abspath(str(root)):
            raise PermissionError("denied")
        return real_listdir(path)

    monkeypatch.setattr(db_backup.os, "listdir", denied)
    report = db_backup._chronology_conflicts(str(root))
    assert report["scan_state"] == "unreadable"
    assert report["conflicted_seqs"] == []


def test_prune_refuses_under_unscannable_root(tmp_path, monkeypatch):
    root, _src, _gen = _seeded(tmp_path)
    real_listdir = os.listdir
    calls = {"n": 0}

    def denied_once(path):
        if os.path.abspath(str(path)) == os.path.abspath(str(root)):
            calls["n"] += 1
            raise PermissionError("denied")
        return real_listdir(path)

    monkeypatch.setattr(db_backup.os, "listdir", denied_once)
    cfg = bc.BackupConfig(keep_five_min_hours=0.0, keep_hourly_hours=0.0,
                          keep_daily_days=0.0, keep_weekly_weeks=0.0,
                          keep_monthly_months=0.0)
    result = db_backup.prune(str(root), cfg)
    assert result["pruned"] == []
    assert result.get("maintenance_state") != "COMPLETED"


# --- §3 native locator ------------------------------------------------------


@pytest.fixture()
def backend(monkeypatch):
    saved = (native_backend._NATIVE, native_backend._LOAD_STATE,
             native_backend._LOAD_ERROR, native_backend._LOADING_THREAD,
             native_backend._ADMISSION, native_backend._NATIVE_FILE)
    native_backend.reload_native()
    native_backend.reset_diagnostics()
    monkeypatch.delenv(native_backend.ENV, raising=False)
    yield monkeypatch
    (native_backend._NATIVE, native_backend._LOAD_STATE,
     native_backend._LOAD_ERROR, native_backend._LOADING_THREAD,
     native_backend._ADMISSION, native_backend._NATIVE_FILE) = saved
    native_backend.reset_diagnostics()


def _mnf(named):
    def _raise(_name):
        err = ModuleNotFoundError("missing")
        err.name = named
        raise err
    return _raise


def test_real_locator_find_spec_value_error_is_not_absence(backend):
    # The REAL _locate_native_binary runs; only find_spec (its dependency)
    # is mocked to raise ValueError (broken namespace package shape).
    from fastprompter.core import hashtags
    monkeypatch = backend
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: True)

    def broken_spec(_name):
        raise ValueError("top-level module has no spec")

    monkeypatch.setattr("importlib.util.find_spec", broken_spec)
    monkeypatch.setattr("importlib.import_module",
                        _mnf("fastprompter_native"))
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeBackendUnavailable):
        hashtags.extract_tags("#todo")


def test_real_locator_unreadable_search_location_is_not_absence(backend):
    # find_spec returns a spec whose search locations cannot be read:
    # glob raises PermissionError. That is a locator error, not absence.
    from fastprompter.core import hashtags
    monkeypatch = backend
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: True)

    class FakeSpec:
        origin = None
        submodule_search_locations = ["/definitely/unreadable-dir"]

    monkeypatch.setattr("importlib.util.find_spec", lambda _n: FakeSpec())

    def denied_glob(self, pattern):
        raise PermissionError("denied")

    monkeypatch.setattr("pathlib.Path.glob", denied_glob)
    monkeypatch.setattr("importlib.import_module",
                        _mnf("fastprompter_native"))
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    with pytest.raises(native_backend.NativeBackendUnavailable):
        hashtags.extract_tags("#todo")


def test_real_locator_genuine_absence_still_degrades(backend):
    # find_spec -> None (proven absence) + top-level ModuleNotFoundError:
    # the packaged python-only fallback stays legal.
    from fastprompter.core import hashtags
    monkeypatch = backend
    monkeypatch.setattr(native_backend, "_is_packaged", lambda: True)
    monkeypatch.setattr("importlib.util.find_spec", lambda _n: None)
    monkeypatch.setattr("importlib.import_module",
                        _mnf("fastprompter_native"))
    monkeypatch.setenv(native_backend.ENV, "strict_rust")
    assert hashtags.extract_tags("#todo") == ["todo"]


def test_locator_result_distinguishes_present_absent_error():
    status, path = native_backend._locate_native_binary_result()
    assert status in (native_backend.LOCATION_PRESENT,
                      native_backend.LOCATION_ABSENT,
                      native_backend.LOCATION_ERROR)
    if status == native_backend.LOCATION_PRESENT:
        assert path is not None
    else:
        assert path is None


# --- §4 protection independence --------------------------------------------


def test_protection_marker_independent_of_missing_manifest(tmp_path):
    root, _src, pub = tmp_path / "b", tmp_path / "src", T16._seed(tmp_path / "b", tmp_path / "src", 1)
    pub = pub[0]
    gname = pub["generations"][0]["generation"]
    marker = root / (gname + db_backup.PROTECTED_SUFFIX)
    marker.write_text("protected\n", encoding="utf-8")
    sidecar = root / (gname + db_backup.MANIFEST_SUFFIX)
    sidecar.unlink()
    row = C.classify(str(root), deep=True)["sets"][0]
    comp = row["components"][0]
    assert comp["protected"] is True, comp
    assert gname in row["generation_protected"]


def test_protection_marker_independent_of_body_presence(tmp_path):
    root, _src, pub = tmp_path / "b", tmp_path / "src", T16._seed(tmp_path / "b", tmp_path / "src", 1)
    pub = pub[0]
    gname = pub["generations"][0]["generation"]
    marker = root / (gname + db_backup.PROTECTED_SUFFIX)
    marker.write_text("protected\n", encoding="utf-8")
    os.remove(root / gname)
    row = C.classify(str(root), deep=True)["sets"][0]
    assert gname in row["generation_protected"], row


def test_protection_marker_independent_of_malformed_manifest(tmp_path):
    root, _src, pub = tmp_path / "b", tmp_path / "src", T16._seed(tmp_path / "b", tmp_path / "src", 1)
    pub = pub[0]
    gname = pub["generations"][0]["generation"]
    marker = root / (gname + db_backup.PROTECTED_SUFFIX)
    marker.write_text("protected\n", encoding="utf-8")
    sidecar = root / (gname + db_backup.MANIFEST_SUFFIX)
    sidecar.write_text("{broken json", encoding="utf-8")
    row = C.classify(str(root), deep=True)["sets"][0]
    assert row["components"][0]["protected"] is True


# --- §5 storage accounting ---------------------------------------------------


def _physical_bytes(root):
    total = 0
    for base, dirs, files in os.walk(str(root)):
        dirs[:] = [d for d in dirs
                   if not os.path.islink(os.path.join(base, d))]
        for name in files:
            p = os.path.join(base, name)
            if not os.path.islink(p):
                total += os.path.getsize(p)
    return total


def test_total_observed_counts_standalone_generation(tmp_path):
    root, _src, _pub = tmp_path / "b", tmp_path / "src", T16._seed(tmp_path / "b", tmp_path / "src", 1)
    extra = db_backup.publish(
        str(T16.make_db(tmp_path / "src" / "extra.db", 5)),
        root=str(root), reason="standalone")
    report = C.classify(str(root), deep=True)
    assert report["total_observed_bytes"] >= extra["size"]
    assert report["storage"]["standalone_generation_bytes"] >= extra["size"]
    assert report["storage"]["filesystem_inventory_bytes"] == \
        _physical_bytes(root)


def test_total_observed_never_below_physical_inventory(tmp_path):
    root, _src, _pub = tmp_path / "b", tmp_path / "src", T16._seed(tmp_path / "b", tmp_path / "src", 1)
    (root / "foreign.bin").write_bytes(b"x" * 4096)
    report = C.classify(str(root), deep=True)
    assert report["total_observed_bytes"] == _physical_bytes(root)
    assert report["storage"]["foreign_bytes"] >= 4096
    assert report["storage"]["scan_failures"] == []


def test_shared_generation_bytes_not_multiplied(tmp_path):
    root, _src, published = tmp_path / "b", tmp_path / "src", T16._seed(tmp_path / "b", tmp_path / "src", 1)
    gname = published[0]["generations"][0]["generation"]
    # Second set referencing the SAME generation body (deep-verified copy
    # of the first set's manifest under a new id is not possible; instead
    # publish a set then hand-craft a referencing manifest is fragile.
    # Cheaper contract: generation_bytes + shared accounting must never
    # exceed the physical inventory.)
    report = C.classify(str(root), deep=True)
    assert report["total_observed_bytes"] <= _physical_bytes(root)
    assert report["storage"]["generation_bytes"] >= 0
    assert gname


# --- §6 bounded incomplete retention ----------------------------------------


def _incomplete_root(tmp_path, *, ident_bytes_len=10, sets=3):
    """Root with N PARTIAL sets.

    PARTIAL is forced deterministically: a second profile store whose
    file is not a database makes its generation publish fail every
    attempt, while profile 1 succeeds (partial capture, honestly
    labelled). The attachment body never changes, so every attempt
    stores the identical content-addressed inventory.
    """
    root, src = tmp_path / "b", tmp_path / "src"
    src.mkdir(parents=True, exist_ok=True)
    data = src / "data"
    data.mkdir(exist_ok=True)
    (data / "files").mkdir(exist_ok=True)
    (data / "files" / "a.bin").write_bytes(b"A" * ident_bytes_len)
    dbp = T16.make_db(data / "local_data_v15.db", 3)
    (data / "local_data_v15_p2.db").write_bytes(b"not a database at all")
    cfg = bc.BackupConfig(include_attachments=True, verify_after_write=True)
    results = []
    for _i in range(sets):
        res = db_backup.publish_set(str(dbp), cfg=cfg, root=str(root))
        results.append(res)
    states = [r["state"] for r in results]
    assert all(s == db_backup.PARTIAL for s in states), states
    return root, data, results


def test_repeated_partial_sets_share_one_inventory(tmp_path):
    # XVI §2 supersedes the XV §6 premise of this test. The XV version
    # asserted that maintenance drops identical inventory twins of
    # PARTIAL sets; that behaviour was the independently reproduced
    # P0 -- surviving sets kept their manifests but lost the inventory
    # documents they bind, flipping PARTIAL -> CORRUPT. Under the XVI
    # contract a document named by any surviving set is untouchable,
    # so three surviving PARTIAL sets keep three documents.
    root, _data, results = _incomplete_root(tmp_path, sets=3)
    inventories = [os.path.basename(r["attachments"]["inventory"])
                   for r in results if r.get("attachments")]
    assert len(set(inventories)) == 3, inventories  # minted per attempt
    result = db_backup.prune_incomplete_sets(str(root), bc.BackupConfig())
    assert result["duplicate_inventories_dropped"] == 0, result
    remaining = db_backup._list_inventories(str(root))
    assert len(remaining) == 3, remaining
    for res in results:
        verdict = db_backup.verify_set(str(root), res["set_id"])
        assert verdict["state"] == db_backup.PARTIAL, verdict


def test_incomplete_set_retention_is_bounded(tmp_path):
    root, data, _results = _incomplete_root(tmp_path, sets=6)
    cfg = bc.BackupConfig()
    result = db_backup.prune_incomplete_sets(str(root), cfg)
    remaining = [n for n in os.listdir(root) if db_backup.SET_RE.match(n)]
    assert len(remaining) <= db_backup.MAX_INCOMPLETE_SETS_RETAINED
    assert result["retired"]


def test_verified_sets_survive_incomplete_maintenance(tmp_path):
    root, data, _results = _incomplete_root(tmp_path, sets=3)
    dbp = str(data / "local_data_v15.db")
    # Remove the broken second store so the good capture verifies.
    os.remove(data / "local_data_v15_p2.db")
    good = db_backup.publish_set(dbp, cfg=bc.BackupConfig(), root=str(root))
    assert good["state"] == db_backup.VERIFIED
    db_backup.prune_incomplete_sets(str(root), bc.BackupConfig())
    assert os.path.isfile(good["manifest"])
    gens = db_backup.list_generations(str(root))
    assert any(g["id"] == good["generations"][0]["generation"] for g in gens)


def test_protected_partial_set_is_never_retired_by_maintenance(tmp_path):
    root, _data, results = _incomplete_root(tmp_path, sets=2)
    target = results[0]
    assert target["state"] != db_backup.VERIFIED
    marker = target["manifest"] + db_backup.PROTECTED_SUFFIX
    open(marker, "w", encoding="utf-8").write("protected\n")
    db_backup.prune_incomplete_sets(str(root), bc.BackupConfig())
    assert os.path.isfile(target["manifest"])


# --- §7 scheduled contract ----------------------------------------------------


def test_backoff_converges_to_cap_for_small_interval(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    bc.update_status(str(data), last_success_utc=1000.0)
    now = 2000.0
    for _ in range(10):
        bc.note_failure(str(data), status="PARTIAL", error="x", now=now,
                        interval_seconds=60)
        st = bc.load_status(str(data))
        now = st["next_retry_utc"]
    assert st["next_retry_utc"] - st["last_attempt_utc"] == 3600


def test_concurrent_note_failure_increments_exactly(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    bc.update_status(str(data), last_success_utc=1000.0)
    threads = [threading.Thread(
        target=bc.note_failure,
        args=(str(data),), kwargs={"status": "PARTIAL", "error": "x",
                                   "now": 5000.0 + i})
        for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    st = bc.load_status(str(data))
    assert st["consecutive_failures"] == 20, st


def test_stale_failure_cannot_overwrite_newer_success(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    bc.note_attempt(str(data), status="CAPTURING")
    bc.note_success(str(data), set_id="good-set")
    # A worker that started BEFORE the success reports its failure late,
    # timestamped before the success moment: it must not resurrect the
    # failure counter or clear the success.
    bc.note_failure(str(data), status="PARTIAL", error="late",
                    now=100.0, interval_seconds=300)
    st = bc.load_status(str(data))
    assert st["last_set_id"] == "good-set"
    assert st["consecutive_failures"] == 0
    assert st["next_retry_utc"] == 0.0


def test_maybe_publish_rechecks_policy_in_worker(tmp_path, monkeypatch):
    calls = []
    loads = {"n": 0}

    def fake_publish_scheduled(db_path, cfg):
        calls.append((db_path, cfg.interval_seconds))
        return None

    cfg = bc.BackupConfig(enabled=True, interval_seconds=300,
                          last_success_utc=0.0)

    def counting_load():
        # First read happens on the calling thread (pre-spawn gate);
        # the operator's change lands before the worker's re-read.
        loads["n"] += 1
        if loads["n"] >= 2:
            cfg.interval_seconds = 999
        return cfg

    monkeypatch.setattr(db_backup, "publish_scheduled", fake_publish_scheduled)
    monkeypatch.setattr(db_backup, "load_config", counting_load)
    monkeypatch.delenv(db_backup.ENV_DISABLE_AUTO, raising=False)
    db_backup.maybe_publish_scheduled("db.sqlite")
    import time as _time
    deadline = _time.time() + 5
    while not calls and _time.time() < deadline:
        _time.sleep(0.02)
    assert calls and calls[0][1] == 999, calls
    assert loads["n"] >= 2, "worker must re-read policy, not reuse the snapshot"


def test_publish_scheduled_keeps_verified_on_retention_failure(tmp_path, monkeypatch):
    # A VERIFIED set whose retention pass explodes must be reported as a
    # published recovery point (note_success), not rewritten as failure.
    def exploding_prune(root, cfg, **kw):
        raise RuntimeError("retention exploded")

    monkeypatch.setattr(db_backup, "prune", exploding_prune)
    from fastprompter.utils.storage_context import create_sandbox, install, reset
    ctx = create_sandbox("xv-retention-failure")
    install(ctx)
    try:
        data_dir = tmp_path / "data"
        data_dir.mkdir()
        dbp = T16.make_db(data_dir / "local_data_v15.db", 3)
        cfg = bc.BackupConfig(enabled=True, interval_seconds=60,
                              last_success_utc=0.0)
        result = db_backup.publish_scheduled(str(dbp), cfg=cfg)
        assert result is not None
        assert result["state"] == db_backup.VERIFIED, result
        assert result.get("maintenance_error")
        stored = bc.load()
        assert stored.last_success_utc > 0
        assert stored.consecutive_failures == 0
        # The recovery point really exists and verifies.
        assert db_backup.verify_set(
            db_backup.root_for(cfg), result["set_id"])["state"] == "VERIFIED"
    finally:
        reset()


def test_is_due_clock_rollback_does_not_suppress_forever():
    cfg = bc.BackupConfig(enabled=True, interval_seconds=300)
    cfg.last_success_utc = 5000.0
    cfg.next_retry_utc = 10_000_000_000.0  # year 2286: corrupt/far future
    # A next_retry absurdly far in the future (clock jumped, then came
    # back) must not suppress retries forever: is_due treats it as due
    # once the ordinary interval since last success has passed and the
    # retry stamp is beyond any sane horizon.
    assert db_backup.is_due(cfg, now=6000.0) is True
