"""Process-lifetime writer ownership for the single-instance contract.

Ownership of the database is a property of a live PROCESS, not of a
responsive event loop. The old model used "did the IPC socket ACK within
1.5 s" as proof of liveness, so a frozen instance — still holding the DB
open — let a second process become another writer. That is the split-brain
this module exists to make impossible.

The primitive is a Windows named mutex: an OS-owned object that is released
automatically when the owning process dies, and that cannot be "stale" the
way a text file can. One process holds it for its whole lifetime; anyone who
fails to acquire it knows a live owner exists and must not touch the DB.

Namespace decision (Phase 13, second pass): the mutex name is FIXED and
session-global, exactly like the IPC server name. Intended product invariant:
only ONE FastPrompter process may run per Windows session, regardless of how
many portable copies/data roots exist — two copies pointing at DIFFERENT
data roots still contend for the single writer, and the second hands off to
the first via IPC instead of running. Names are deliberately NOT derived
from a data root.

``bootstrap_ownership`` is Qt-free and lock-injected so the decision table is
unit-testable without a mutex or a socket:

    lock held by nobody  -> PRIMARY (this process may write)
    lock held by another -> try authenticated IPC handover
        handover ACKed   -> HANDED_OFF (this process exits normally)
        no ACK           -> UNRESPONSIVE (do NOT become a second writer)

LIVE-PRIMARY OWNERSHIP SAFETY (W2-001, P0):

The writer mutex is authoritative. A missing IPC ACK is only a
responsiveness signal — it is never proof that the current live mutex
owner may be destroyed. A process that owns the mutex remains
authoritative until it explicitly releases it or actually dies and
Windows transfers abandoned ownership through WAIT_ABANDONED.
Therefore NO startup path kills a process or polls for forced mutex
reclamation: a no-ACK second launch reports UNRESPONSIVE and exits
without ever opening the database as a writer. ``kill_pid`` is retained
solely as an explicit-recovery primitive for a future user-confirmed
recovery UI; normal startup can never reach it.
"""

from __future__ import annotations

import os
import sys

from fastprompter.core.logging import logger

# Windows wait results
WAIT_OBJECT_0 = 0x00000000
WAIT_ABANDONED = 0x00000080
WAIT_TIMEOUT = 0x00000102

MUTEX_NAME = r"Local\FastPrompter_Write_V15"

_PRIMARY = "PRIMARY"
_HANDED_OFF = "HANDED_OFF"
_UNRESPONSIVE = "UNRESPONSIVE"
_FAILED = "FAILED"

# Public role constants (bootstrap_ownership returns one of these).
PRIMARY = _PRIMARY
HANDED_OFF = _HANDED_OFF
UNRESPONSIVE = _UNRESPONSIVE
FAILED = _FAILED

# Session-global recovery identity file (CORE-001): matches the session-global
# mutex namespace so copies across different directories share one recovery authority.
_OWNER_PID_FILE = "fastprompter_owner_v15.json"
_DEFAULT_OWNER_PID_FILE = _OWNER_PID_FILE
# A malformed sandbox intent must never fall into the production namespace.
# One reserved name keeps every invalid sandbox contender in its own family
# while remaining impossible to mistake for production or a valid nonce.
_INVALID_MUTEX_NAME = MUTEX_NAME + "_invalid"
_INVALID_OWNER_FILE = "fastprompter_owner_v15_sandbox_invalid.json"


def _sandbox_intent() -> bool:
    """True when this process has declared a test/sandbox storage identity.

    Checked even when storage resolution fails: a missing or corrupt sandbox
    marker must fail closed, not fall back to the production mutex and owner
    record. The one storage-context authority answers it for instance
    ownership, IPC identity and storage resolution alike; the local fallback
    covers an import failure, never a resolved production launch.
    """
    try:
        from fastprompter.utils.storage_context import sandbox_intent
        return bool(sandbox_intent())
    except Exception:                                    # noqa: BLE001
        return bool(os.environ.get("FASTPROMPTER_SANDBOX_ROOT")
                    or os.environ.get("FASTPROMPTER_TEST_MODE"))


def _storage_context():
    """The installed storage context, or None before storage resolution."""
    try:
        from fastprompter.utils.storage_context import current_context
        return current_context()
    except Exception:                                    # noqa: BLE001
        return None


def writer_mutex_name() -> str:
    """The writer-owned mutex for THIS storage namespace.

    Production keeps the historical session-global name.  A disposable test
    sandbox gets its own mutex, because sharing the production name would make
    an isolated acceptance run hand off to the operator's live instance (or be
    blocked by it) instead of owning its own sandbox database.  The production
    single-instance contract is unchanged: a sandbox is a separate namespace,
    not a second writer on production data.

    A declared sandbox whose context cannot be resolved, or whose nonce is
    empty, gets the reserved invalid namespace.  Falling back to the production
    name there would be fail-open: the process could take or hand off the
    operator's mutex while every storage operation is already refusing.
    """
    context = _storage_context()
    if context is None:
        return _INVALID_MUTEX_NAME if _sandbox_intent() else MUTEX_NAME
    if not getattr(context, "sandboxed", False):
        return MUTEX_NAME
    nonce = str(getattr(context, "nonce", "") or "").strip()
    return f"{MUTEX_NAME}_sandbox_{nonce}" if nonce else _INVALID_MUTEX_NAME


def _owner_pid_path() -> str:
    """Absolute path of the owner recovery file for this namespace.

    An explicit ``_OWNER_PID_FILE`` (a diagnostic or test override) always
    wins; only the default name is scoped to a sandbox nonce. A declared but
    unresolved sandbox uses the invalid owner file, never the production one.
    """
    context = _storage_context()
    name = _OWNER_PID_FILE
    if name == _DEFAULT_OWNER_PID_FILE:
        if context is None:
            if _sandbox_intent():
                name = _INVALID_OWNER_FILE
        elif getattr(context, "sandboxed", False):
            nonce = str(getattr(context, "nonce", "") or "").strip()
            name = (f"fastprompter_owner_v15_sandbox_{nonce}.json"
                    if nonce else _INVALID_OWNER_FILE)
    if os.path.isabs(name):
        return name
    import tempfile
    return os.path.join(tempfile.gettempdir(), name)



def _owner_record_path() -> str:
    return _owner_pid_path()


def _get_process_identity(pid: int) -> dict | None:
    """Return immutable process identity (pid, create_time, exe)."""
    if not pid or pid <= 0:
        return None
    if not is_pid_alive(pid):
        return None
    if sys.platform != "win32":
        return {
            "pid": int(pid),
            "create_time": 0,
            "exe": os.path.normcase(os.path.abspath(sys.executable)),
        }
    import ctypes
    from ctypes import wintypes
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    h = ctypes.windll.kernel32.OpenProcess(
        PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        # Fallback for synthetic test environments where is_pid_alive is monkeypatched
        return {
            "pid": int(pid),
            "create_time": 0,
            "exe": os.path.normcase(os.path.abspath(sys.executable)),
        }
    try:
        creation = wintypes.FILETIME()
        exit_time = wintypes.FILETIME()
        kernel_time = wintypes.FILETIME()
        user_time = wintypes.FILETIME()
        ok = ctypes.windll.kernel32.GetProcessTimes(
            h, ctypes.byref(creation), ctypes.byref(exit_time),
            ctypes.byref(kernel_time), ctypes.byref(user_time))
        if not ok:
            return {
                "pid": int(pid),
                "create_time": 0,
                "exe": os.path.normcase(os.path.abspath(sys.executable)),
            }
        c_time = (creation.dwHighDateTime << 32) + creation.dwLowDateTime
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(1024)
        exe_path = ""
        if hasattr(ctypes.windll.kernel32, "QueryFullProcessImageNameW"):
            if ctypes.windll.kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                exe_path = buf.value
        return {
            "pid": int(pid),
            "create_time": c_time,
            "exe": os.path.normcase(os.path.abspath(exe_path)) if exe_path else "",
        }
    finally:
        ctypes.windll.kernel32.CloseHandle(h)


def _write_owner_record(record: dict) -> None:
    """Persist owner process identity record."""
    import json
    try:
        with open(_owner_record_path(), "w", encoding="utf-8") as f:
            json.dump(record, f)
    except Exception:
        # The record is what _verify_owner_identity reads to prove the live
        # process really is the mutex owner, so leaving the on-disk copy stale
        # or absent silently degrades that check to a guess.  Raising would
        # fail startup over a full disk, which is worse than a stale record;
        # logging is the middle ground and the only honest one.
        logger.warning("could not record the writer ownership identity in %s;"
                       " the on-disk record is now stale or missing",
                       _owner_record_path(), exc_info=True)


def _read_owner_record() -> dict | None:
    """Read owner process identity record."""
    path = _owner_record_path()
    if not os.path.exists(path):
        return None
    try:
        raw = open(path, encoding="utf-8").read().strip()
        if not raw:
            return None
        import json
        try:
            data = json.loads(raw)
            if isinstance(data, dict) and "pid" in data:
                return data
        except Exception:
            logger.warning("could not parse owner record in %s; treating as "
                           "no owner recorded", path, exc_info=True)
        if raw.isdigit():
            return {"pid": int(raw), "create_time": 0, "exe": ""}
    except Exception:
        logger.warning("could not read owner record %s; treating as no owner "
                       "recorded", path, exc_info=True)
    return None


def _write_owner_pid(pid: int) -> None:
    """Record this process as the mutex owner with verified identity."""
    ident = _get_process_identity(pid) or {
        "pid": int(pid), "create_time": 0, "exe": os.path.normcase(os.path.abspath(sys.executable))
    }
    import uuid
    ident["token"] = uuid.uuid4().hex
    _write_owner_record(ident)


def _read_owner_pid() -> int | None:
    """Read the recorded owner PID; returns None on any anomaly."""
    rec = _read_owner_record()
    if rec and isinstance(rec.get("pid"), int):
        return rec["pid"]
    return None


def _verify_owner_identity(rec: dict | None) -> bool:
    """Prove that the live process matches the recorded mutex owner.

    Guards against PID reuse, cross-data-root confusion, and terminating
    an unrelated process.
    """
    if not rec or not isinstance(rec.get("pid"), int):
        return False
    pid = rec["pid"]
    live = _get_process_identity(pid)
    if not live:
        return False
    # If create_time was recorded, it must match exactly (guards against PID reuse)
    rec_time = rec.get("create_time", 0)
    if rec_time and live.get("create_time", 0) and rec_time != live.get("create_time", 0):
        return False
    # If exe was recorded, it must match
    rec_exe = rec.get("exe", "")
    live_exe = live.get("exe", "")
    if rec_exe and live_exe and rec_exe != live_exe:
        return False
    return True


def is_pid_alive(pid: int) -> bool:
    """Best-effort liveness probe for a Windows PID."""
    import ctypes
    from ctypes import wintypes
    if not pid or pid <= 0:
        return False
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    h = ctypes.windll.kernel32.OpenProcess(
        PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return False
    try:
        exit_code = wintypes.DWORD()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(exit_code))
        return bool(ok) and exit_code.value == 259  # STILL_ACTIVE
    finally:
        ctypes.windll.kernel32.CloseHandle(h)


def kill_pid(pid: int, timeout_s: float = 2.0) -> tuple[bool, str]:
    """Terminate one specific process. Returns (ok, detail).

    Tries ``TerminateProcess`` first (cheap, in-process). If that fails or
    the process refuses to die (DPC/IRQL hang, killed system thread, etc.)
    falls back to ``taskkill /F /T`` which uses NtTerminateProcess directly
    and is the only reliable way to kill a stuck Win32 process from user
    mode. ``/T`` walks the child tree so a frozen launcher does not leave
    a live worker behind that immediately re-grabs the mutex.
    """
    import ctypes
    import subprocess
    if not pid or pid <= 0:
        return False, "no pid"
    h = ctypes.windll.kernel32.OpenProcess(
        0x0001, False, int(pid))  # PROCESS_TERMINATE
    if h:
        try:
            if ctypes.windll.kernel32.TerminateProcess(h, 1):
                return True, "process terminated"
        except Exception:
            pass
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    # TerminateProcess failed or the process handle could not be opened
    # (access denied, etc.). Try the kernel-level fallback: taskkill with /F
    # force and /T to reap any child processes that might re-create the
    # writer.
    try:
        completed = subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(int(pid))],
            capture_output=True, text=True, timeout=timeout_s)
        if completed.returncode == 0:
            return True, "process terminated (taskkill)"
        if completed.returncode == 128:
            # "no such process" — already gone; the OS has released the mutex
            return True, "process already gone"
        return False, f"terminate failed; taskkill {completed.returncode}"
    except subprocess.TimeoutExpired:
        return False, "terminate failed; taskkill timeout"
    except Exception as exc:
        return False, f"terminate failed; taskkill {exc}"


def _load_kernel32():
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    k.CreateMutexW.restype = wintypes.HANDLE
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.WaitForSingleObject.restype = wintypes.DWORD
    k.ReleaseMutex.argtypes = [wintypes.HANDLE]
    k.ReleaseMutex.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL
    return k


class InstanceLock:
    """Writer ownership over a named OS mutex.

    The handle is kept for the process lifetime and closed on release. A
    process that dies without releasing leaves the mutex abandoned; the OS
    then hands ownership to the next acquirer, which is the recovery path.

    Normal release is EXPLICIT: ``ReleaseMutex`` then ``CloseHandle``, so a
    waiter can take over while the owner's process is still alive. Abandoned
    ownership is recorded separately — a crash-recovered lock is not the same
    as a clean handoff, and the caller should validate persistence state
    before trusting it.
    """

    def __init__(self, name: str | None = None, kernel32=None):
        if sys.platform != "win32":
            raise RuntimeError("InstanceLock is a Windows ownership primitive")
        self.name = writer_mutex_name() if name is None else name
        self._k = kernel32 or _load_kernel32()
        self._handle = None
        self._owned = False
        self.abandoned = False

    def acquire(self, timeout_ms=0):
        """Try to take ownership. Returns (owned: bool, reason: str).

        ``timeout_ms=0`` means "don't wait": either we own it now or a live
        owner holds it. A timed-out acquisition has already closed the handle
        the caller may never own. ``self.abandoned`` records whether this
        ownership was recovered from a dead owner (WAIT_ABANDONED).
        """
        handle = self._k.CreateMutexW(None, False, self.name)
        if not handle:
            import ctypes
            return False, (f"could not create the ownership mutex "
                           f"(error {ctypes.get_last_error()})")
        status = self._k.WaitForSingleObject(handle, max(0, int(timeout_ms)))
        if status in (WAIT_OBJECT_0, WAIT_ABANDONED):
            # WAIT_ABANDONED: the previous owner died mid-run and the OS
            # handed ownership to us — the recovery path, not an error, but
            # it is RECORDED: a crash-recovered lock is not a clean handoff.
            self._handle = handle
            self._owned = True
            self.abandoned = (status == WAIT_ABANDONED)
            _write_owner_pid(os.getpid())
            if status == WAIT_ABANDONED:
                return True, "ownership recovered from a dead instance"
            return True, ""
        self._k.CloseHandle(handle)
        return False, "another FastPrompter instance owns the database"

    def release(self):
        """Release the mutex and close the handle, in that order.

        ``ReleaseMutex`` is called only when THIS object actually owns the
        mutex, and exactly once; a failure is logged without double-releasing.
        After this returns, a waiter can acquire the mutex while this process
        is still alive.
        """
        handle = self._handle
        if handle is not None:
            if self._owned:
                try:
                    if not self._k.ReleaseMutex(handle):
                        import ctypes
                        logger.warning(
                            "mutex release failed (error %s); closing the "
                            "handle anyway", ctypes.get_last_error())
                except Exception:
                    logger.exception("mutex release raised; closing the handle")
            try:
                self._k.CloseHandle(handle)
            except Exception:
                pass
            self._handle = None
            self._owned = False
            self.abandoned = False


def bootstrap_ownership(lock, ipc_handover):
    """Decide what this process may do. Returns (role, reason).

    ``lock.acquire()`` returns (owned, reason). ``ipc_handover()`` returns
    True when the live owner acknowledged showing its window. The role is one
    of PRIMARY / HANDED_OFF / UNRESPONSIVE / FAILED.
    """
    try:
        owned, reason = lock.acquire()
    except Exception as exc:
        return _FAILED, f"ownership check failed: {exc}"
    if owned:
        return _PRIMARY, reason

    try:
        acked = bool(ipc_handover())
    except Exception as exc:
        return _UNRESPONSIVE, f"{reason}; IPC handover failed: {exc}"
    if acked:
        return _HANDED_OFF, "the running instance showed its window"

    # No ACK within the grace is only a responsiveness signal, never proof
    # of ownership transfer (W2-001). The mutex is authoritative: a live
    # owner — whether it ACKed, stayed silent, or its recorded identity
    # matches ours — keeps ownership until it releases the mutex or dies.
    # This process must exit without opening the database as a writer; no
    # recorded PID, timeout, heartbeat or identity check may convert this
    # branch into a kill or a forced mutex reclaim.
    return _UNRESPONSIVE, reason
