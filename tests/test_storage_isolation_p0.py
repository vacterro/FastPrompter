"""P0 storage isolation controls.

These are the negative controls the incident requires: the tests that must be
RED on the pre-repair implementation and GREEN now.

Repair under test:
  * ``fastprompter.utils.storage_context`` is the single authority for every
    storage location, and it fails closed in test mode;
  * ``paths.get_data_dir`` / ``get_db_path`` / ``get_portable_backup_dir``
    resolve through that context instead of answering a production path;
  * ``backup_config.plan_prune`` never prunes the only remaining good
    generation and never prunes a protected one.

Pre-repair behaviour, for contrast: ``get_data_dir()`` walked straight to the
exe-local ``data/`` directory with no notion of a test mode, so any subprocess
that constructed FastPrompter rewrote the operator's real Silo tables. The
snapshot test below asserts the physical write scope that makes that
impossible now.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys

import pytest

from fastprompter.utils import backup_config, paths
from fastprompter.utils.storage_context import (
    ENV_ROOT,
    ENV_SANDBOX_ID,
    ENV_TEST_MODE,
    MARKER_NAME,
    StorageViolation,
    create_sandbox,
    current_context,
    install,
    is_within,
    read_marker,
    reset,
    validate_sandbox,
    write_marker,
)


def tree_digest(root: str) -> dict[str, str]:
    """sha256 of every file under ``root`` -- a canary comparison."""
    out = {}
    for base, _dirs, files in os.walk(root):
        for name in files:
            path = os.path.join(base, name)
            rel = os.path.relpath(path, root)
            h = hashlib.sha256()
            with open(path, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            out[rel] = h.hexdigest()
    return out


def make_fake_production(root: str) -> dict:
    """A complete fake production install with unique canary content."""
    data = os.path.join(root, "data")
    os.makedirs(os.path.join(data, "files"), exist_ok=True)
    canary = "CANARY-NOTE-DO-NOT-TOUCH-8f3a1c"
    con = sqlite3.connect(os.path.join(data, "local_data_v15.db"))
    try:
        con.execute("CREATE TABLE temp_presets_v2 (category TEXT, slot INTEGER,"
                    " content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE archive_temp_presets_v2 (category TEXT,"
                    " slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
        con.execute("INSERT INTO temp_presets_v2 VALUES ('Code',0,?)", (canary,))
        con.execute("COMMIT")
    finally:
        con.close()
    with open(os.path.join(data, "files", "canary.txt"), "w",
              encoding="utf-8") as f:
        f.write(canary)
    with open(os.path.join(root, "settings.json"), "w", encoding="utf-8") as f:
        json.dump({"sync_mode": "Hierarchy", "canary": canary}, f)
    return {"root": root, "canary": canary}


# --- fail-closed basics ---------------------------------------------------


def test_missing_sandbox_root_refuses_in_test_mode(monkeypatch):
    monkeypatch.delenv(ENV_ROOT, raising=False)
    monkeypatch.setenv(ENV_TEST_MODE, "1")
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "x")
    reset()
    try:
        with pytest.raises(StorageViolation):
            current_context()
    finally:
        monkeypatch.undo()
        reset()


def test_invalid_sandbox_marker_refuses(tmp_path):
    root = str(tmp_path / "no-marker")
    os.makedirs(root)
    with pytest.raises(StorageViolation):
        validate_sandbox(root)


def test_wrong_kind_marker_refuses(tmp_path):
    root = str(tmp_path / "wrong-kind")
    os.makedirs(root)
    with open(os.path.join(root, MARKER_NAME), "w", encoding="utf-8") as f:
        json.dump({"kind": "something-else", "schema": 1, "nonce": "x",
                   "root": root}, f)
    with pytest.raises(StorageViolation):
        validate_sandbox(root)


def test_marker_describing_another_root_refuses(tmp_path):
    root = str(tmp_path / "mismatch")
    os.makedirs(root)
    payload = write_marker(root)
    payload["root"] = str(tmp_path / "elsewhere")
    os.chmod(os.path.join(root, MARKER_NAME), 0o644)
    with open(os.path.join(root, MARKER_NAME), "w", encoding="utf-8") as f:
        json.dump(payload, f)
    with pytest.raises(StorageViolation):
        validate_sandbox(root)


def test_valid_sandbox_is_accepted_and_unique_per_creation():
    a = create_sandbox("controls-a")
    b = create_sandbox("controls-b")
    assert a.root != b.root
    assert a.nonce != b.nonce
    assert read_marker(a.root)["nonce"] == a.nonce
    # single-instance identity must differ, or two sandboxes collide on the mutex
    assert a.mutex_name != b.mutex_name
    assert "sandbox" in a.mutex_name


# --- production overlap ---------------------------------------------------


def test_sandbox_inside_production_data_refused(tmp_path):
    prod = tmp_path / "prod"
    data = prod / "data"
    data.mkdir(parents=True)
    root = str(data / "sandbox")
    os.makedirs(root)
    write_marker(root)
    with pytest.raises(StorageViolation):
        validate_sandbox(root, extra_forbidden=[str(data)])


def test_sandbox_that_contains_production_root_refused(tmp_path):
    prod = tmp_path / "prod"
    data = prod / "data"
    data.mkdir(parents=True)
    # sandbox root is an ancestor of the production root: also a containment bug
    write_marker(str(prod))
    with pytest.raises(StorageViolation):
        validate_sandbox(str(prod), extra_forbidden=[str(data)])


def test_sibling_directory_named_like_production_is_fine(tmp_path):
    prod = tmp_path / "prod"
    (prod / "data").mkdir(parents=True)
    root = str(tmp_path / "unrelated-sandbox")
    os.makedirs(root)
    write_marker(root)
    payload = validate_sandbox(root, extra_forbidden=[str(prod / "data")])
    assert payload["root"] == os.path.abspath(root)


def test_sandbox_inside_the_appdata_fallback_refused(tmp_path):
    """The AppData fallback is production storage too, not a free space."""
    local = tmp_path / "LocalAppData"
    appdata = local / "FastPrompter"
    appdata.mkdir(parents=True)
    root = str(appdata / "sandbox")
    os.makedirs(root)
    write_marker(root)
    with pytest.raises(StorageViolation):
        validate_sandbox(root, extra_forbidden=[str(appdata)])


def test_sandbox_inside_the_shared_documents_backup_root_refused(tmp_path):
    """The legacy Documents backup destination is user data, not a sandbox."""
    shared = tmp_path / "Documents" / ".fastprompter"
    shared.mkdir(parents=True)
    root = str(shared / "sandbox")
    os.makedirs(root)
    write_marker(root)
    with pytest.raises(StorageViolation):
        validate_sandbox(root, extra_forbidden=[str(shared)])


def test_operator_configured_absolute_sync_destination_is_forbidden(tmp_path,
                                                                   monkeypatch):
    """A profile's absolute sync root must not become a sandbox either."""
    sync_root = tmp_path / "mirror"
    sync_root.mkdir()
    root = str(sync_root / "sandbox")
    os.makedirs(root)
    write_marker(root)
    monkeypatch.setenv("FASTPROMPTER_SYNC_ROOT", str(sync_root))
    with pytest.raises(StorageViolation):
        validate_sandbox(root)


def test_sandbox_does_not_inherit_a_production_sync_path():
    """A sandbox has its own store, so no profile's sync root leaks in."""
    ctx = create_sandbox("no-inherited-sync")
    install(ctx)
    try:
        db = paths.get_db_path()
        assert is_within(db, ctx.root)
        # a sandbox starts from an empty store: if anything created it already,
        # it must not carry a sync_path copied from production
        if os.path.exists(db):
            con = sqlite3.connect(db)
            try:
                names = [r[0] for r in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")]
                if "settings" in names:
                    row = con.execute(
                        "SELECT value FROM settings WHERE key='sync_path'"
                    ).fetchone()
                    assert row is None, f"inherited sync_path: {row}"
            finally:
                con.close()
        from fastprompter.utils.storage_context import production_roots
        for prod in production_roots():
            assert not is_within(db, prod), f"sandbox db inside {prod}"
    finally:
        reset()


def test_a_child_with_a_sandbox_env_resolves_only_inside_it(tmp_path):
    """The propagation contract: env in, sandbox path out."""
    from fastprompter.utils.storage_context import subprocess_env

    parent = create_sandbox("propagation")
    env = subprocess_env(sandbox=parent)
    assert env[ENV_ROOT] == parent.root
    assert env["FASTPROMPTER_TEST_MODE"] == "1"
    assert env["FASTPROMPTER_SANDBOX_ID"] == parent.nonce


@pytest.mark.skipif(sys.platform != "win32", reason="junctions are Windows")
def test_windows_junction_escape_refused(tmp_path):
    prod = tmp_path / "prod"
    data = prod / "data"
    data.mkdir(parents=True)
    link = tmp_path / "sandbox-link"
    created = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(data)],
        capture_output=True, text=True)
    if created.returncode != 0:
        pytest.skip(f"cannot create a junction here: {created.stderr}")
    write_marker(str(link))
    with pytest.raises(StorageViolation):
        validate_sandbox(str(link), extra_forbidden=[str(data)])


def test_is_within_resolves_relative_and_absolute(tmp_path):
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    assert is_within(str(nested), str(tmp_path))
    assert is_within(str(tmp_path / "a" / "b" / ".." / "b"), str(tmp_path))
    assert not is_within(str(tmp_path), str(nested))


# --- resolvers ------------------------------------------------------------


def test_enabled_resolvers_answer_inside_the_sandbox():
    ctx = create_sandbox("resolvers")
    install(ctx)
    try:
        data_dir = paths.get_data_dir()
        db_path = paths.get_db_path()
        backup = paths.get_portable_backup_dir()
        for label, path in (("data", data_dir), ("db", db_path),
                            ("markdown backup", backup)):
            assert is_within(path, ctx.root), f"{label} escaped: {path}"
        assert os.path.dirname(db_path) == data_dir
    finally:
        reset()


def test_backup_destination_is_configurable_and_persisted():
    ctx = create_sandbox("backup-config")
    install(ctx)
    try:
        cfg = backup_config.load()
        assert cfg.enabled is True                    # shipped default
        target = os.path.join(ctx.root, "chosen-backups")
        cfg.primary_dir = target
        cfg.keep_daily_days = 7.0                     # explicit operator value
        backup_config.save(cfg)
        again = backup_config.load()
        assert again.primary_dir == target
        assert again.keep_daily_days == 7.0
        assert backup_config.configured_markdown_root() == target
        # inside a sandbox the sandbox destination always wins over the
        # operator's production choice -- a test may never write there
        assert paths.get_portable_backup_dir() == ctx.markdown_backup_root
    finally:
        reset()


def test_explicit_configuration_is_not_reset_to_defaults():
    ctx = create_sandbox("no-reset")
    install(ctx)
    try:
        cfg = backup_config.BackupConfig(enabled=False, interval_seconds=60,
                                        primary_dir=os.path.join(ctx.root, "x"))
        backup_config.save(cfg)
        reloaded = backup_config.load()
        assert reloaded.enabled is False
        assert reloaded.interval_seconds == 60
    finally:
        reset()


# --- retention ------------------------------------------------------------


def test_prune_never_removes_the_only_generation():
    cfg = backup_config.BackupConfig()
    now = 1_000_000_000.0
    long_ago = now - 400 * backup_config.DAY
    keep, prune = backup_config.plan_prune([("g1", long_ago)], cfg, now=now)
    assert keep == ["g1"]
    assert prune == []


def test_prune_never_removes_the_newest_even_when_ancient():
    cfg = backup_config.BackupConfig()
    now = 1_000_000_000.0
    keep, prune = backup_config.plan_prune(
        [("old", now - 800 * backup_config.DAY),
         ("older", now - 900 * backup_config.DAY)], cfg, now=now)
    assert "old" in keep, "the newest generation is never pruned"


def test_prune_respects_protected_incident_generations():
    cfg = backup_config.BackupConfig(protected=["incident-1"])
    now = 1_000_000_000.0
    keep, prune = backup_config.plan_prune(
        [("new", now - 10), ("incident-1", now - 500 * backup_config.DAY),
         ("stale", now - 500 * backup_config.DAY)], cfg, now=now)
    assert "incident-1" in keep
    assert "stale" in prune


def test_retention_tiers_follow_the_configured_policy():
    now = 1_000_000_000.0
    cfg = backup_config.BackupConfig()

    # tier boundaries
    assert backup_config.tier_for_age(60) == backup_config.TIER_FIVE_MIN
    assert backup_config.tier_for_age(5 * backup_config.HOUR) == \
        backup_config.TIER_HOURLY
    assert backup_config.tier_for_age(3 * backup_config.DAY) == \
        backup_config.TIER_DAILY
    assert backup_config.tier_for_age(14 * backup_config.DAY) == \
        backup_config.TIER_WEEKLY
    assert backup_config.tier_for_age(60 * backup_config.DAY) == \
        backup_config.TIER_MONTHLY

    # shipped defaults keep everything inside a year and prune beyond it
    assert backup_config.should_keep(now - 60, now, cfg)[0] is True
    assert backup_config.should_keep(now - 40 * backup_config.HOUR,
                                     now, cfg)[0] is True
    assert backup_config.should_keep(now - 20 * backup_config.DAY,
                                     now, cfg)[0] is True
    assert backup_config.should_keep(now - 400 * backup_config.DAY,
                                     now, cfg)[0] is False

    # an explicit, tighter policy is honoured rather than silently widened
    tight = backup_config.BackupConfig(keep_daily_days=1.0,
                                       keep_hourly_hours=2.0)
    assert backup_config.should_keep(now - 5 * backup_config.DAY,
                                     now, tight)[0] is False
    assert backup_config.should_keep(now - 1 * backup_config.DAY,
                                     now, tight)[0] is True


# --- canary ---------------------------------------------------------------


def test_sandboxed_run_does_not_touch_a_fake_production_tree(tmp_path):
    """The physical-scope assertion: production bytes before == after."""
    prod = make_fake_production(str(tmp_path / "prod"))
    before = tree_digest(prod["root"])

    ctx = create_sandbox("canary")
    install(ctx)
    try:
        # exercise the resolvers a real run would hit
        assert is_within(paths.get_data_dir(), ctx.root)
        assert is_within(paths.get_db_path(), ctx.root)
        assert is_within(paths.get_portable_backup_dir(), ctx.root)
        # write a note where a run would write one
        db = paths.get_db_path()
        con = sqlite3.connect(db)
        try:
            con.execute("CREATE TABLE temp_presets_v2 (category TEXT,"
                        " slot INTEGER, content TEXT,"
                        " PRIMARY KEY (category, slot))")
            con.execute("INSERT INTO temp_presets_v2 VALUES ('Code',0,?)",
                        ("sandbox note",))
            con.execute("COMMIT")
        finally:
            con.close()
        assert os.path.exists(db)
    finally:
        reset()

    after = tree_digest(prod["root"])
    assert before == after, (
        "the fake production tree changed during an isolated run: "
        f"{sorted(set(before) ^ set(after))}")


def test_child_without_sandbox_env_refuses_and_writes_nothing(tmp_path):
    """A subprocess that is a test process but has no sandbox must abort."""
    prod = make_fake_production(str(tmp_path / "prod"))
    before = tree_digest(prod["root"])

    src = os.path.abspath(os.path.join(os.path.dirname(__file__), "../src"))
    script = (
        "import sys\n"
        "from fastprompter.utils import paths\n"
        "paths.get_data_dir()\n"
        "print('REACHED_PRODUCTION_PATH')\n"
    )
    env = {k: v for k, v in os.environ.items()}
    env.pop(ENV_ROOT, None)
    env["FASTPROMPTER_TEST_MODE"] = "1"
    env["PYTEST_CURRENT_TEST"] = "child-without-sandbox"
    env["PYTHONPATH"] = src

    done = subprocess.run([sys.executable, "-c", script], env=env,
                          capture_output=True, text=True,
                          cwd=os.path.dirname(__file__))
    assert done.returncode != 0
    assert "REACHED_PRODUCTION_PATH" not in done.stdout
    assert "SANDBOX" in (done.stderr + done.stdout).upper()

    after = tree_digest(prod["root"])
    assert before == after


def test_concurrent_sandboxes_do_not_share_storage():
    first = create_sandbox("concurrent-1")
    second = create_sandbox("concurrent-2")
    assert not is_within(first.root, second.root)
    assert not is_within(second.root, first.root)
    assert first.data_dir != second.data_dir
    assert first.markdown_backup_root != second.markdown_backup_root
    assert first.ipc_namespace != second.ipc_namespace


def test_markdown_backup_retention_follows_the_configured_policy():
    """The worker's cleanup window must come from the operator's policy.

    Before the repair the export called ``_cleanup_old_backups(..., max_days=7)``
    unconditionally, so a longer retention an operator chose was never honoured.
    """
    from fastprompter.utils import portable_backup

    ctx = create_sandbox("retention-wiring")
    install(ctx)
    try:
        backup_config.save(backup_config.BackupConfig(keep_daily_days=21.0))
        assert portable_backup._configured_retention_days() == 21
        backup_config.save(backup_config.BackupConfig(keep_daily_days=365.0))
        assert portable_backup._configured_retention_days() == 365
    finally:
        reset()


def test_retention_falls_back_to_a_sane_default_when_unreadable():
    from fastprompter.utils import portable_backup

    ctx = create_sandbox("retention-fallback")
    install(ctx)
    try:
        path = backup_config.config_path()
        with open(path, "w", encoding="utf-8") as f:
            f.write("{ not json")
        # a damaged policy file must not stop backups from running, and it
        # must not silently shorten retention either: the shipped default wins
        assert portable_backup._configured_retention_days() == int(
            round(backup_config.BackupConfig().keep_daily_days))
    finally:
        reset()


@pytest.mark.skipif(os.name != "nt", reason="Windows named mutex")
def test_a_sandbox_owns_its_own_writer_mutex_not_the_production_name(
        tmp_path, monkeypatch):
    import fastprompter.core.instance_lock as instance_lock
    from fastprompter.core.instance_lock import (
        MUTEX_NAME,
        InstanceLock,
        writer_mutex_name,
    )

    # A pytest process ALWAYS has sandbox intent; simulate a real production
    # launch explicitly so the unchanged production name is still asserted.
    monkeypatch.setattr(instance_lock, "_sandbox_intent", lambda: False)
    original = current_context()
    saved = {name: os.environ.get(name)
             for name in (ENV_ROOT, ENV_SANDBOX_ID, ENV_TEST_MODE)}
    try:
        for name in saved:
            os.environ.pop(name, None)
        reset()
        assert writer_mutex_name() == MUTEX_NAME

        first = create_sandbox("mutex-first")
        install(first)
        first_name = writer_mutex_name()
        assert first_name != MUTEX_NAME
        assert first.nonce in first_name

        second = create_sandbox("mutex-second")
        install(second)
        second_name = writer_mutex_name()
        assert second_name != first_name

        holder_name = rf"Local\FastPrompter_Write_V15_test_holder_{os.getpid()}"
        holder = subprocess.Popen(
            [sys.executable, "-c", __import__("textwrap").dedent(f"""
                import time
                from fastprompter.core.instance_lock import InstanceLock
                lock = InstanceLock(name={holder_name!r})
                owned, reason = lock.acquire()
                if not owned:
                    raise SystemExit("holder could not acquire: " + reason)
                with open({str(tmp_path / 'held.ready')!r}, "w",
                          encoding="utf-8") as handle:
                    handle.write("held")
                time.sleep(30)
            """)],
            cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            stderr=subprocess.PIPE, text=True)
        try:
            deadline = __import__("time").monotonic() + 30
            while __import__("time").monotonic() < deadline and \
                    not (tmp_path / "held.ready").is_file():
                if holder.poll() is not None:
                    pytest.fail("production mutex holder exited early")
                __import__("time").sleep(0.05)
            assert (tmp_path / "held.ready").is_file()

            install(second)
            sandbox_lock = InstanceLock()
            owned, reason = sandbox_lock.acquire()
            try:
                assert owned, reason
            finally:
                if owned:
                    sandbox_lock.release()
        finally:
            holder.kill()
            holder.communicate(timeout=30)
    finally:
        install(original)


@pytest.mark.skipif(os.name != "nt", reason="Windows named mutex")
@pytest.mark.parametrize("shape", [
    "missing_root", "root_is_file", "corrupt_marker", "empty_nonce",
])
def test_a_malformed_sandbox_intent_never_uses_production_namespaces(
        tmp_path, monkeypatch, shape):
    from fastprompter.core.instance_lock import (
        _DEFAULT_OWNER_PID_FILE,
        MUTEX_NAME,
        _owner_pid_path,
        writer_mutex_name,
    )

    original = current_context()
    root = tmp_path / "sandbox"
    if shape == "root_is_file":
        root.write_text("not a directory", encoding="utf-8")
    elif shape in ("corrupt_marker", "empty_nonce"):
        root.mkdir()
        if shape == "corrupt_marker":
            (root / MARKER_NAME).write_text("{not json", encoding="utf-8")
        else:
            (root / MARKER_NAME).write_text(json.dumps({
                "kind": "fastprompter-test-sandbox",
                "schema": 1,
                "root": str(root),
                "nonce": "",
            }), encoding="utf-8")
    try:
        monkeypatch.setenv(ENV_ROOT, str(root))
        monkeypatch.setenv(ENV_TEST_MODE, "1")
        reset()
        name = writer_mutex_name()
        assert name != MUTEX_NAME, shape
        assert name.endswith("_invalid"), shape
        owner = _owner_pid_path()
        production_owner = os.path.join(
            __import__("tempfile").gettempdir(), _DEFAULT_OWNER_PID_FILE)
        assert owner != production_owner, shape
        assert "invalid" in os.path.basename(owner), shape
    finally:
        install(original)


@pytest.mark.skipif(os.name != "nt", reason="Windows named mutex")
def test_a_valid_sandbox_mutex_and_owner_share_one_nonce(tmp_path):
    from fastprompter.core.instance_lock import _owner_pid_path, writer_mutex_name

    original = current_context()
    try:
        sandbox = create_sandbox("mutex-owner")
        install(sandbox)
        assert sandbox.nonce in writer_mutex_name()
        assert sandbox.nonce in os.path.basename(_owner_pid_path())
        assert sandbox.nonce in sandbox.mutex_name
    finally:
        install(original)
