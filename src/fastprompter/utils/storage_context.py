"""Canonical FastPrompter storage context.

Every storage location the application writes to is derived from one immutable
``StorageContext``. In production the context is the legacy layout (exe-local
``data/`` with an AppData fallback, a home-Documents backup folder, the
configured sync root). Under test the context is a positively identified
sandbox directory and NOTHING may resolve outside it.

The rule that makes this safe is fail-closed: if test mode is active and a
valid sandbox identity is absent, resolution raises ``StorageViolation``
instead of quietly answering a production path. A quiet fallback is what turns
a GUI test into a data-loss incident.

This module is stdlib-only and must stay importable before any module that
resolves or caches a path, including from a bare pytest conftest.

Layout of a sandbox root (created by :func:`create_sandbox`)::

    <root>/sandbox.json          marker: kind, schema, root, nonce, created
    <root>/data/                 database root (local_data_v15*.db lives here)
    <root>/data/files/           File Container root
    <root>/data/audio/           operator audio
    <root>/data/profiles.json    profile registry
    <root>/backups/markdown/     human-readable Markdown export
    <root>/backups/full/         versioned disaster-recovery generations
    <root>/sync/                 one-way disk mirror output
    <root>/recovery/             recovery artifacts
    <root>/logs/                 logs and crash evidence
    <root>/ipc/                  IPC namespace (single-instance lock files)
    <root>/tmp/                  temporary files
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass, field

ENV_ROOT = "FASTPROMPTER_SANDBOX_ROOT"
ENV_TEST_MODE = "FASTPROMPTER_TEST_MODE"
ENV_SANDBOX_ID = "FASTPROMPTER_SANDBOX_ID"

MARKER_NAME = "sandbox.json"
MARKER_KIND = "fastprompter-test-sandbox"
MARKER_SCHEMA = 1

_FALSY = frozenset({"", "0", "false", "no", "off", "none"})


class StorageViolation(RuntimeError):
    """Raised when storage cannot be resolved safely.

    In test mode this means the sandbox is missing or invalid; the process must
    not continue, because continuing would write to the operator's real data.
    """


def _truthy(value: str | None) -> bool:
    return value is not None and value.strip().lower() not in _FALSY


def test_mode_active() -> bool:
    """True when this process is a test process and therefore sandbox-bound.

    Three independent signals, because each one alone is evadable: an explicit
    switch, pytest's own per-test marker, and pytest being imported at all.
    """
    if _truthy(os.environ.get(ENV_TEST_MODE)):
        return True
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return True
    return "pytest" in sys.modules


def sandbox_intent() -> bool:
    """True when the process DECLARED a test/sandbox identity.

    This is deliberately checked even when the declared root is missing,
    corrupt or carries an empty nonce: a malformed sandbox launch must fail
    closed in the reserved invalid namespace, never fall back to production
    mutex, owner, IPC or token names. One authority answers this question for
    instance ownership, IPC identity and storage resolution alike.
    """
    return bool(os.environ.get(ENV_ROOT)) or test_mode_active()


def _real(path: str) -> str:
    """Absolute, symlink- and junction-resolved path.

    ``os.path.realpath`` resolves Windows junctions and symlinks, which is what
    stops an escape that merely looks contained by string comparison.
    """
    try:
        return os.path.normcase(os.path.realpath(os.path.abspath(path)))
    except (OSError, ValueError):
        return os.path.normcase(os.path.abspath(path))


def is_within(child: str, parent: str) -> bool:
    """True when ``child`` is ``parent`` or lives underneath it, after resolving
    links."""
    c = _real(child)
    p = _real(parent).rstrip(os.sep)
    return c == p or c.startswith(p + os.sep)


def _exe_dir() -> str:
    """Directory of the running program (project root when run from source)."""
    if "__compiled__" in globals():
        return os.path.dirname(os.path.abspath(sys.argv[0]))
    here = os.path.abspath(__file__)
    # src/fastprompter/utils/storage_context.py -> project root
    return os.path.abspath(os.path.join(os.path.dirname(here), "..", "..", ".."))


def production_roots() -> list[str]:
    """Every directory a production install may keep user data in.

    Deliberately side-effect free: nothing is created here. The list is used
    only to decide whether a sandbox would overlap real data.
    """
    roots = [os.path.join(_exe_dir(), "data")]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        roots.append(os.path.join(local, "FastPrompter"))
    home = os.path.expanduser("~")
    roots.append(os.path.join(home, ".fastprompter"))
    roots.append(os.path.join(home, "Documents", ".fastprompter"))
    roots.append(os.path.join(home, "AppData", "Local", "FastPrompter"))
    return roots


def overlay_roots() -> list[str]:
    """Operator-chosen destinations that are equally forbidden to a sandbox.

    Not enumerable in general (a sync root is a setting), so the caller may
    pass extra roots to :func:`validate_sandbox`.
    """
    out = []
    for name in ("FASTPROMPTER_SYNC_ROOT", "FASTPROMPTER_BACKUP_ROOT"):
        value = os.environ.get(name)
        if value:
            out.append(value)
    return out


@dataclass(frozen=True)
class StorageContext:
    """One immutable description of where this process may write."""

    root: str
    sandboxed: bool = False
    nonce: str = ""

    # resolved locations
    data_dir: str = ""
    db_dir: str = ""
    files_root: str = ""
    audio_dir: str = ""
    profile_registry_path: str = ""
    markdown_backup_root: str = ""
    full_backup_root: str = ""
    sync_output_root: str = ""
    recovery_dir: str = ""
    logs_dir: str = ""
    ipc_namespace: str = ""
    temp_dir: str = ""

    extra: Mapping[str, str] = field(default_factory=dict)

    @property
    def mutex_name(self) -> str:
        """Single-instance identity, unique per sandbox.

        Production keeps the historical IPC server name so an already-running
        instance of the same family still answers a second launch; a sandbox
        must never collide with it, or a test launch would hand over to the
        operator's real window.
        """
        if self.sandboxed:
            nonce = str(self.nonce or "").strip()
            if not nonce:
                return "FastPrompter_Server_V15_sandbox_invalid"
            return f"FastPrompter_Server_V15_sandbox_{nonce}"
        return "FastPrompter_Server_V15"

    def as_dict(self) -> dict:
        return {
            "root": self.root,
            "sandboxed": self.sandboxed,
            "nonce": self.nonce,
            "data_dir": self.data_dir,
            "db_dir": self.db_dir,
            "files_root": self.files_root,
            "audio_dir": self.audio_dir,
            "profile_registry_path": self.profile_registry_path,
            "markdown_backup_root": self.markdown_backup_root,
            "full_backup_root": self.full_backup_root,
            "sync_output_root": self.sync_output_root,
            "recovery_dir": self.recovery_dir,
            "logs_dir": self.logs_dir,
            "ipc_namespace": self.ipc_namespace,
            "temp_dir": self.temp_dir,
            "mutex_name": self.mutex_name,
        }

    def assert_contained(self, path: str, what: str = "path") -> str:
        """Refuse a location that escapes the sandbox."""
        if not self.sandboxed:
            return path
        if not is_within(path, self.root):
            raise StorageViolation(
                f"{what} {path!r} resolves outside the test sandbox "
                f"{self.root!r}; refusing to write outside an isolated root")
        return path

    def admit(self, path: str, what: str = "path") -> str:
        """Canonical admission for a physical side effect.

        A sandbox may only touch its own root, with one deliberate exception:
        a PYTEST process is also allowed to use disposable OS-temperature
        scratch space, because that is what pytest hands it and writing there
        cannot reach operator data. The exception is not granted to a merely
        sandboxed application process (a copied settings file must not turn
        ``ENV_ROOT`` into licence to write anywhere), and a path that resolves
        into ANY production root is refused even under the temp tree.
        """
        if not path:
            raise StorageViolation(f"{what} is empty; refusing to use it")
        if not self.sandboxed:
            return path
        for prod in list(production_roots()) + list(overlay_roots()):
            if prod and is_within(path, prod):
                raise StorageViolation(
                    f"{what} {path!r} resolves into the production root "
                    f"{prod!r}; a sandboxed process may not touch it")
        if is_within(path, self.root):
            return path
        pytest_process = (os.environ.get("PYTEST_CURRENT_TEST") is not None
                          or "pytest" in sys.modules)
        if pytest_process and is_within(path, tempfile.gettempdir()):
            return path
        raise StorageViolation(
            f"{what} {path!r} resolves outside the test sandbox "
            f"{self.root!r}; refusing to write outside an isolated root")


# --- marker handling ------------------------------------------------------


def _marker_path(root: str) -> str:
    return os.path.join(root, MARKER_NAME)


def write_marker(root: str, nonce: str | None = None,
                 label: str = "pytest") -> dict:
    """Create the sandbox identity file. It is made read-only afterwards."""
    nonce = nonce or secrets.token_hex(16)
    payload = {
        "kind": MARKER_KIND,
        "schema": MARKER_SCHEMA,
        "root": os.path.abspath(root),
        "nonce": nonce,
        "label": label,
        "pid": os.getpid(),
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    os.makedirs(root, exist_ok=True)
    path = _marker_path(root)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2)
    try:
        os.chmod(path, 0o444)
    except OSError:
        pass
    return payload


def read_marker(root: str) -> dict:
    """Return the validated marker payload for ``root`` or raise."""
    path = _marker_path(root)
    if not os.path.isdir(root):
        raise StorageViolation(
            f"test mode is active but the sandbox root {root!r} does not exist")
    if not os.path.isfile(path):
        raise StorageViolation(
            f"test mode is active but the sandbox root {root!r} carries no "
            f"{MARKER_NAME}; refusing to fall back to production storage")
    try:
        with open(path, encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, ValueError) as e:
        raise StorageViolation(
            f"the sandbox marker {path!r} is unreadable: {e}") from e
    if not isinstance(payload, dict):
        raise StorageViolation(f"the sandbox marker {path!r} is not an object")
    if payload.get("kind") != MARKER_KIND:
        raise StorageViolation(
            f"the sandbox marker {path!r} has kind {payload.get('kind')!r}, "
            f"expected {MARKER_KIND!r}")
    if payload.get("schema") != MARKER_SCHEMA:
        raise StorageViolation(
            f"the sandbox marker {path!r} has schema {payload.get('schema')!r}, "
            f"expected {MARKER_SCHEMA}")
    if not payload.get("nonce"):
        raise StorageViolation(f"the sandbox marker {path!r} carries no nonce")
    recorded = payload.get("root")
    if recorded and _real(recorded) != _real(root):
        raise StorageViolation(
            f"the sandbox marker {path!r} describes root {recorded!r}, not "
            f"{root!r}")
    return payload


def validate_sandbox(root: str, extra_forbidden: list[str] | None = None) -> dict:
    """Validate a sandbox root completely; return its marker payload."""
    payload = read_marker(root)
    if os.path.isfile(root):
        raise StorageViolation(f"the sandbox root {root!r} is a file")

    forbidden = list(production_roots()) + list(overlay_roots()) + \
        list(extra_forbidden or [])
    for prod in forbidden:
        if not prod:
            continue
        if is_within(root, prod):
            raise StorageViolation(
                f"the sandbox root {root!r} resolves inside the production "
                f"root {prod!r}; a test sandbox may never contain real data")
        if is_within(prod, root):
            raise StorageViolation(
                f"the sandbox root {root!r} contains the production root "
                f"{prod!r}; refusing to treat user data as a sandbox")
    return payload


# --- context construction -------------------------------------------------


def _build_context(root: str, sandboxed: bool, nonce: str) -> StorageContext:
    def j(*parts: str) -> str:
        return os.path.join(root, *parts)

    return StorageContext(
        root=os.path.abspath(root),
        sandboxed=sandboxed,
        nonce=nonce,
        data_dir=j("data"),
        db_dir=j("data"),
        files_root=j("data", "files"),
        audio_dir=j("data", "audio"),
        profile_registry_path=j("data", "profiles.json"),
        markdown_backup_root=j("backups", "markdown"),
        full_backup_root=j("backups", "full"),
        sync_output_root=j("sync"),
        recovery_dir=j("recovery"),
        logs_dir=j("logs"),
        ipc_namespace=j("ipc"),
        temp_dir=j("tmp"),
    )


def _ensure_layout(ctx: StorageContext) -> None:
    for path in (ctx.data_dir, ctx.files_root, ctx.audio_dir,
                 ctx.markdown_backup_root, ctx.full_backup_root,
                 ctx.sync_output_root, ctx.recovery_dir, ctx.logs_dir,
                 ctx.ipc_namespace, ctx.temp_dir):
        os.makedirs(path, exist_ok=True)


def create_sandbox(label: str = "pytest",
                   base_dir: str | None = None,
                   parent_root: str | None = None) -> StorageContext:
    """Create a fresh, uniquely named sandbox and return its context.

    A new root per session or subprocess is what keeps two concurrent runs
    from sharing (and corrupting) one storage area.
    """
    prefix = f"fp-sandbox-{label}-"
    if parent_root:
        os.makedirs(parent_root, exist_ok=True)
        root = tempfile.mkdtemp(prefix=prefix, dir=parent_root)
    elif base_dir:
        os.makedirs(base_dir, exist_ok=True)
        root = tempfile.mkdtemp(prefix=prefix, dir=base_dir)
    else:
        root = tempfile.mkdtemp(prefix=prefix)
    payload = write_marker(root, label=label)
    ctx = _build_context(root, sandboxed=True, nonce=payload["nonce"])
    _ensure_layout(ctx)
    validate_sandbox(root)
    return ctx


def production_context() -> StorageContext:
    """The unlocked production context descriptor.

    Only for diagnostics and for the production path resolution itself; the
    concrete directories are computed by :mod:`fastprompter.utils.paths`.
    """
    root = _exe_dir()
    return _build_context(root, sandboxed=False, nonce="")


_current: StorageContext | None = None


def install(ctx: StorageContext) -> StorageContext:
    """Install ``ctx`` as this process's storage authority and export it."""
    global _current
    if ctx.sandboxed:
        os.environ[ENV_ROOT] = ctx.root
        os.environ[ENV_SANDBOX_ID] = ctx.nonce
        os.environ[ENV_TEST_MODE] = "1"
    else:
        os.environ.pop(ENV_ROOT, None)
        os.environ.pop(ENV_SANDBOX_ID, None)
    _current = ctx
    return ctx


def reset() -> None:
    """Forget the resolved context (test helper)."""
    global _current
    _current = None


def current_context() -> StorageContext:
    """Resolve, validate and cache this process's storage context.

    Fail-closed: in test mode a missing or invalid sandbox raises instead of
    answering a production path.
    """
    global _current
    if _current is not None:
        # The context is immutable for the process lifetime. A late change of
        # the declared identity is a transition between production and a
        # sandbox (or between two sandboxes) and must be resolved explicitly
        # with reset()/install(), never by quietly serving the wrong root.
        requested = os.environ.get(ENV_ROOT)
        explicit_test = _truthy(os.environ.get(ENV_TEST_MODE))
        if _current.sandboxed:
            # Cheap identity check first: the common case is the very same
            # root string, and realpath() on Windows walks the filesystem
            # (~0.2 ms per pair). get_data_dir() calls this thousands of
            # times while a dialog opens, so only pay for resolution when
            # the spellings actually differ.
            same_root = False
            if requested:
                if os.path.normcase(os.path.abspath(requested)) == \
                        os.path.normcase(os.path.abspath(_current.root)):
                    same_root = True
                else:
                    same_root = _real(requested) == _real(_current.root)
            if requested and not same_root:
                raise StorageViolation(
                    "the storage context was already resolved as sandbox "
                    f"{_current.root!r}; refusing a late switch to "
                    f"{requested!r}")
            if not requested and not explicit_test and not test_mode_active():
                raise StorageViolation(
                    "the storage context was already resolved as sandbox "
                    f"{_current.root!r} but the environment no longer "
                    "declares a test identity; refusing a silent production "
                    "transition")
        else:
            if requested or explicit_test:
                raise StorageViolation(
                    "the storage context was already resolved as production "
                    f"{_current.root!r}; refusing a late sandbox transition "
                    "without reset()/install()")
        return _current

    requested = os.environ.get(ENV_ROOT)
    if requested:
        # An explicit root is a promise: validate it even outside pytest.
        payload = validate_sandbox(requested)
        _current = _build_context(requested, sandboxed=True,
                                  nonce=payload["nonce"])
        _ensure_layout(_current)
        return _current

    if test_mode_active():
        raise StorageViolation(
            "test mode is active but no test sandbox is configured: "
            f"{ENV_ROOT} is unset. Refusing to resolve production storage "
            "for a test process. Set it to an isolated root (see "
            "fastprompter.utils.storage_context.create_sandbox) before "
            "importing anything that resolves paths.")

    _current = production_context()
    return _current


def subprocess_env(base: Mapping[str, str] | None = None,
                   sandbox: StorageContext | None = None) -> dict:
    """Environment for a child process that must inherit this storage identity.

    Headless Qt mode and a different working directory are not isolation; the
    child has to be told which sandbox it owns.
    """
    env = dict(base if base is not None else os.environ)
    ctx = sandbox or _current
    if ctx is not None and ctx.sandboxed:
        env[ENV_ROOT] = ctx.root
        env[ENV_SANDBOX_ID] = ctx.nonce
        env[ENV_TEST_MODE] = "1"
    return env


def require_sandbox() -> StorageContext:
    """Return the current context, insisting that it is a sandbox."""
    ctx = current_context()
    if not ctx.sandboxed:
        raise StorageViolation(
            "this operation requires an isolated sandbox; the current "
            f"context is production ({ctx.root!r})")
    return ctx
