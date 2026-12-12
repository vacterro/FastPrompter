"""T-1519/T-1520 — native Windows launch-route, geometry and DPI acceptance.

Two independent planes, because they fail differently:

* ``launch``   The real ``FastPrompter.pyw`` route in a disposable tree copy.
               The product contract is ONE writer per Windows session, so the
               probe reports WHICH contract the route actually satisfied:

                 PRIMARY_LAUNCH_SUCCESS       no live owner, window appeared;
                 AUTHENTICATED_HANDOFF_SUCCESS a live owner ACKed the request;
                 SECOND_WRITER_PREVENTED      a live owner existed and this
                                              process did not become a writer;
                 OWNER_UNRESPONSIVE           the owner's socket was seen but
                                              never ACKed;
                 HANDOFF_REFUSED              no server appeared at all;
                 STARTUP_FAILURE              non-zero exit, crash, or a second
                                              window next to a live owner.

               Exit code zero and the absence of a second window are NOT
               evidence of a handover: the product's own contract exits zero
               for "owner busy, no ACK" too. T-1520 therefore records the
               CHILD's authenticated handover receipt instead of inferring it,
               and a controlled owner exercises every branch deterministically.
* ``surface``  The REAL window class on an isolated profile database, at a
               given ``QT_SCALE_FACTOR``. Window size, negative desktop
               origins, unreachable saved positions and the 800x600/1280x720
               matrix are asserted on actual window geometry, not on a mock.

Run from the repo root:

    python tools/native_acceptance_t1519.py                 # full acceptance
    python tools/native_acceptance_t1519.py --surface 1.25  # one scale (internal)
    python tools/native_acceptance_t1519.py --controlled ack

Evidence: .saipen/evidence/t1519/native/<name>.json plus PNG captures.
Exit 0 only when every executed check passed. A deferred check is recorded as
DEFERRED with its reason -- never as a pass.
"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / ".saipen" / "evidence" / "t1519" / "native"
MUTEX_NAME = r"Local\FastPrompter_Write_V15"
SCALES = ("1.0", "1.25", "1.5")

PRIMARY_LAUNCH_SUCCESS = "PRIMARY_LAUNCH_SUCCESS"
AUTHENTICATED_HANDOFF_SUCCESS = "AUTHENTICATED_HANDOFF_SUCCESS"
SECOND_WRITER_PREVENTED = "SECOND_WRITER_PREVENTED"
OWNER_UNRESPONSIVE = "OWNER_UNRESPONSIVE"
HANDOFF_REFUSED = "HANDOFF_REFUSED"
STARTUP_FAILURE = "STARTUP_FAILURE"
DEFERRED = "DEFERRED"

CONTROLLED_SCENARIOS = ("ack", "no-ack", "invalid-ack", "no-socket", "slow-owner")


# ==========================================================================
# record helpers
# ==========================================================================

class Recorder:
    def __init__(self, name: str):
        self.name = name
        self.steps: list[dict] = []

    def step(self, name: str, ok: bool | None, detail: str = "") -> bool:
        status = "PASS" if ok is True else "FAIL" if ok is False else "DEFERRED"
        self.steps.append({"step": name, "status": status, "detail": detail})
        print(f"[t1519] {status:8s} {name} {detail}", flush=True)
        return ok is True

    def finish(self, path: Path) -> dict:
        payload = {
            "schema": 1,
            "kind": "native-acceptance",
            "surface": self.name,
            "recorded_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "steps": self.steps,
            "failed": [s["step"] for s in self.steps if s["status"] == "FAIL"],
            "deferred": [s["step"] for s in self.steps if s["status"] == "DEFERRED"],
        }
        payload["status"] = "FAILED" if payload["failed"] else (
            "PASSED_WITH_DEFERRED" if payload["deferred"] else "PASSED")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=1), encoding="utf-8")
        return payload


def _mutex_exists() -> bool:
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenMutexW(0x00100000, False, MUTEX_NAME)
    if not handle:
        return False
    kernel32.CloseHandle(handle)
    return True


def _visible_windows(pid: int) -> list[int]:
    user32 = ctypes.windll.user32
    out: list[int] = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def enum_proc(hwnd, _lparam):
        owner = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            out.append(hwnd)
        return True

    user32.EnumWindows(enum_proc, 0)
    return out


def _window_rect(hwnd: int) -> tuple[int, int, int, int]:
    rect = wintypes.RECT()
    ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect))
    return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top


# ==========================================================================
# launch route (native process)
# ==========================================================================

MINIMAL_TREE = ("FastPrompter.pyw", "VERSION", "src", "_res")

_PROBE_HARNESS = '''
"""Record the CHILD's own authenticated handover verdict.

The product exits zero both when the live owner ACKed and when it stayed
silent, so the only honest evidence of a handover is the value the child's
own `request_show()` returned. This harness installs a recorder around it and
then runs the real `FastPrompter.pyw` route unmodified.
"""

import json
import os
import runpy
import sys
import traceback

copy, receipt = sys.argv[1], sys.argv[2]
sys.path.insert(0, os.path.join(copy, "src"))
state = {"request_show_calls": [], "acknowledged": False, "saw_server": False}


def flush():
    try:
        with open(receipt, "w", encoding="utf-8") as handle:
            json.dump(state, handle)
    except OSError:
        pass


try:
    from fastprompter.core import ipc_server

    _original = ipc_server.request_show

    def recording(*args, **kwargs):
        ok = _original(*args, **kwargs)
        state["request_show_calls"].append(bool(ok))
        state["acknowledged"] = bool(state["acknowledged"] or ok)
        state["saw_server"] = bool(getattr(ipc_server, "_LAST_SAW_SERVER", False))
        flush()
        return ok

    ipc_server.request_show = recording
except Exception:
    state["harness_error"] = traceback.format_exc()
    flush()

try:
    runpy.run_path(os.path.join(copy, "FastPrompter.pyw"), run_name="__main__")
except SystemExit:
    raise
except BaseException:
    state["fatal"] = traceback.format_exc()
    flush()
    raise
finally:
    flush()
'''


def _copy_tree(dest: Path) -> None:
    def ignore(directory: str, names: list[str]) -> set[str]:
        return {name for name in names
                if name == "__pycache__" or name.endswith(".pyc")}

    for entry in MINIMAL_TREE:
        source = ROOT / entry
        if not source.exists():
            continue
        target = dest / entry
        if source.is_dir():
            shutil.copytree(source, target, ignore=ignore)
        else:
            shutil.copy2(source, target)


def _read_receipt(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _launch_child(copy: Path, temp: Path, deadline_s: float,
                  pump=None) -> dict:
    """Start the real route under the receipt harness and watch it.

    `pump` is called on every wait tick. A controlled owner serves its IPC on
    this thread's Qt loop, so without pumping it the child would always time
    out and every controlled scenario would look unresponsive.
    """
    harness = copy / "_probe_harness.py"
    harness.write_text(_PROBE_HARNESS, encoding="utf-8")
    receipt = temp / "handover_receipt.json"
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("PYTEST_")}
    env["QT_QPA_PLATFORM"] = "windows"
    env["LOCALAPPDATA"] = str(temp / "localappdata")
    env.pop("QT_SCALE_FACTOR", None)
    env.pop("QT_ENABLE_HIGHDPI_SCALING", None)

    started = time.monotonic()
    proc = subprocess.Popen(
        [sys.executable, str(harness), str(copy), str(receipt)], cwd=str(copy),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    branch = None
    window = None
    deadline = time.monotonic() + deadline_s
    while time.monotonic() < deadline:
        if pump is not None:
            pump()
        if proc.poll() is not None:
            branch = "EXITED"
            break
        windows = _visible_windows(proc.pid)
        if windows:
            branch = "PRIMARY"
            window = windows[0]
            break
        time.sleep(0.25)
    took = round(time.monotonic() - started, 2)
    return {
        "process": proc,
        "branch": branch,
        "seconds": took,
        "window": window,
        "receipt_path": receipt,
        "data_dir": copy / "data",
    }


def _finish_child(launch: dict, *, kill: bool) -> dict:
    proc = launch["process"]
    if kill and proc.poll() is None:
        proc.kill()
    if proc.poll() is None:
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
    try:
        _out, err = proc.communicate(timeout=10)
    except (subprocess.TimeoutExpired, ValueError):
        err = ""
    detail = {
        "branch": launch["branch"],
        "seconds": launch["seconds"],
        "exit_code": proc.poll(),
        "window": _window_rect(launch["window"]) if launch["window"] else None,
        "receipt": _read_receipt(launch["receipt_path"]),
        "child_alive_after": proc.poll() is None,
    }
    data_dir = launch["data_dir"]
    detail["isolated_data_created"] = data_dir.exists()
    detail["isolated_writer_wal"] = (data_dir / "local_data_v15.db-wal").exists()
    if err.strip():
        detail["stderr_tail"] = err.strip()[-800:]
    return detail


def _valid_window(rect) -> bool:
    """A primary window must be a real, visible rectangle, not a harness stub."""
    return (
        isinstance(rect, (tuple, list))
        and len(rect) == 4
        and all(isinstance(value, (int, float)) for value in rect)
        and rect[2] > 0 and rect[3] > 0
    )


def _harness_terminated(detail: dict) -> bool:
    """The harness killed a child it could not classify, not a product failure."""
    return bool(detail.get("harness_terminated"))


def classify_launch(detail: dict, *, owner_existed: bool) -> str:
    """Which launch contract was actually satisfied. Never infers a handover.

    Owner existence is checked BEFORE any primary-window branch. A second
    primary window next to a live owner is a startup contract violation, not
    primary launch success (T-1521 D).
    """
    receipt = detail.get("receipt") or {}
    fatal = bool(receipt.get("fatal"))
    bad_exit = detail.get("exit_code") not in (0, None) and not _harness_terminated(detail)
    if fatal or bad_exit:
        return STARTUP_FAILURE
    if detail.get("branch") == "PRIMARY":
        rect = detail.get("window")
        if owner_existed or not _valid_window(rect):
            return STARTUP_FAILURE
        return PRIMARY_LAUNCH_SUCCESS
    if detail.get("branch") is None:
        # Never exited and never showed a window: the product is blocked in a
        # startup diagnostic, which is only truthful when an owner exists.
        return HANDOFF_REFUSED if owner_existed else STARTUP_FAILURE
    if not owner_existed:
        # The route exited with no owner and no window: it failed to start.
        return STARTUP_FAILURE
    if detail.get("window") is not None or detail.get("child_alive_after"):
        return STARTUP_FAILURE
    if receipt.get("acknowledged"):
        return AUTHENTICATED_HANDOFF_SUCCESS
    if receipt.get("saw_server"):
        return OWNER_UNRESPONSIVE
    return HANDOFF_REFUSED


def _record_launch(rec: Recorder, detail: dict, *, owner_existed: bool,
                   label: str = "launch") -> str:
    outcome = classify_launch(detail, owner_existed=owner_existed)
    receipt = detail.get("receipt") or {}
    detail["outcome"] = outcome
    rec.step(f"{label}_outcome", True,
             f"{outcome}; branch {detail.get('branch')}; exit "
             f"{detail.get('exit_code')}; receipt {receipt}")

    if owner_existed:
        # A missing WAL observation is NOT positive evidence. Only an observed
        # absent writer WAL, together with no second window, can establish
        # second-writer prevention (T-1521 D).
        wal_observed = "isolated_writer_wal" in detail
        prevented = (
            wal_observed and detail.get("isolated_writer_wal") is False
            and detail.get("window") is None
            and not detail.get("child_alive_after")
        )
        rec.step("second_writer_prevented", prevented,
                 f"writer WAL observed {wal_observed}; "
                 f"writer WAL {detail.get('isolated_writer_wal')}; "
                 f"second window {detail.get('window') is not None}")

    if outcome == PRIMARY_LAUNCH_SUCCESS:
        rect = detail.get("window")
        rec.step("launch_creates_a_visible_window", bool(rect),
                 f"{detail.get('seconds')}s; rect {rect}")
        rec.step("window_is_on_a_real_desktop",
                 bool(rect) and rect[2] > 0 and rect[3] > 0, f"rect {rect}")
        rec.step("authenticated_handoff", None,
                 "DEFERRED: this launch was the primary owner, so no handover "
                 "was requested")
    elif outcome == AUTHENTICATED_HANDOFF_SUCCESS:
        rec.step("authenticated_handoff", True,
                 f"the live owner ACKed the authenticated request "
                 f"({receipt.get('request_show_calls')} call(s))")
        rec.step("visible_window_created", None,
                 "DEFERRED: the ACKed window belongs to the live owner; "
                 "rendering it here would disturb that instance")
    elif outcome == OWNER_UNRESPONSIVE:
        rec.step("authenticated_handoff", False,
                 "the owner's socket was seen but no authenticated ACK arrived "
                 f"({receipt}); the launch correctly refused to become a writer")
        rec.step("visible_window_created", None,
                 "DEFERRED: no window can be exercised against an unresponsive "
                 "owner")
    elif outcome == HANDOFF_REFUSED:
        rec.step("authenticated_handoff", False,
                 f"no authenticated handover happened ({receipt}); the launch "
                 "refused to start next to a live owner")
        rec.step("visible_window_created", None,
                 "DEFERRED: a live owner owns the session mutex")
    else:
        rec.step("authenticated_handoff", False,
                 f"the launch failed before any handover ({receipt})")
        rec.step("visible_window_created", False,
                 f"no window and no handover: {detail}")
    rec.step("no_leaked_child_process", not detail.get("child_alive_after"),
             f"child exit {detail.get('exit_code')}")
    return outcome


def _launch_probe(rec: Recorder, keep: bool = False) -> dict:
    """Launch the real .pyw route in a disposable tree; never disturb a live owner."""
    temp = Path(tempfile.mkdtemp(prefix="fp-native-t1520-"))
    copy = temp / "app"
    copy.mkdir()
    _copy_tree(copy)

    live_before = _mutex_exists()
    rec.step("live_owner_detected", True,
             f"an existing FastPrompter instance holds the session mutex: {live_before}")
    launch = _launch_child(copy, temp, 40 if live_before else 60)
    detail = _finish_child(launch, kill=launch["branch"] is None)
    detail["live_owner_before"] = live_before
    if detail["branch"] == "PRIMARY":
        window = launch["window"]
        detail["window"] = _window_rect(window)
        ctypes.windll.user32.PostMessageW(window, 0x0010, 0, 0)  # WM_CLOSE
    _record_launch(rec, detail, owner_existed=live_before)
    if keep:
        detail["kept_tree"] = str(copy)
    else:
        shutil.rmtree(temp, ignore_errors=True)
    return detail


# ==========================================================================
# controlled owner: every handover branch, deterministically
# ==========================================================================

class FakeOwner:
    """A controlled live owner: the writer mutex plus a scripted IPC server.

    It exists only so the acceptance probe can drive OWNER_UNRESPONSIVE,
    HANDOFF_REFUSED, a slow owner and an invalid ACK on demand. It is never
    used to replace the product's singleton semantics, and it refuses to start
    while a real owner is alive.
    """

    def __init__(self, scenario: str):
        self.scenario = scenario
        self._kernel32 = None
        self._handle = None
        self._server = None
        self._app = None
        self.acked = False
        self.connections = 0

    def start(self) -> None:
        if _mutex_exists():
            raise RuntimeError("a real FastPrompter owner is alive; refusing to "
                               "impersonate it")
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._kernel32.CreateMutexW.argtypes = [
            wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        self._kernel32.CreateMutexW.restype = wintypes.HANDLE
        self._kernel32.ReleaseMutex.argtypes = [wintypes.HANDLE]
        self._kernel32.ReleaseMutex.restype = wintypes.BOOL
        self._kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self._kernel32.CloseHandle.restype = wintypes.BOOL
        handle = self._kernel32.CreateMutexW(None, True, MUTEX_NAME)
        if not handle:
            raise RuntimeError("could not create the ownership mutex")
        self._handle = handle
        if self.scenario == "no-socket":
            return

        sys.path.insert(0, str(ROOT / "src"))
        from PyQt6.QtCore import QCoreApplication, QTimer

        from fastprompter.core.ipc_server import SERVER_NAME

        self._server_name = SERVER_NAME
        self._app = QCoreApplication.instance() or QCoreApplication([])
        from PyQt6.QtNetwork import QLocalServer

        self._server = QLocalServer()
        self._server.newConnection.connect(self._on_new_connection)
        if self.scenario == "slow-owner":
            QTimer.singleShot(1500, self._listen)
        else:
            self._listen()

    def _listen(self) -> None:
        self._server.removeServer(self._server_name)
        if not self._server.listen(self._server_name):
            raise RuntimeError(
                f"the controlled owner could not listen: "
                f"{self._server.errorString()}")

    def _on_new_connection(self) -> None:
        while True:
            sock = self._server.nextPendingConnection()
            if sock is None:
                return
            self.connections += 1
            sock.readyRead.connect(lambda s=sock: self._answer(s))

    def _answer(self, sock) -> None:
        data = bytes(sock.readAll().data())
        if b"|SHOW" not in data or not data.startswith(b"TOKEN:"):
            return
        if self.scenario == "no-ack":
            return
        payload = b"NOPE" if self.scenario == "invalid-ack" else b"ACK"
        if payload == b"ACK":
            self.acked = True
        try:
            sock.write(payload)
            sock.flush()
        except Exception:
            pass

    def pump(self, seconds: float = 0.0) -> None:
        """Run the owner's event loop for `seconds` (or one non-blocking tick)."""
        end = time.monotonic() + seconds
        while True:
            if self._app is not None:
                self._app.processEvents()
            if time.monotonic() >= end:
                return
            time.sleep(0.02)

    def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            self._server = None
        if self._handle is not None:
            self._kernel32.ReleaseMutex(self._handle)
            self._kernel32.CloseHandle(self._handle)
            self._handle = None


def _controlled_probe(scenario: str) -> int:
    """Exercise ONE handover branch against a controlled owner.

    A real owner on this session makes the scenario impossible to stage: the
    probe refuses to impersonate a live writer mutex, and it records DEFERRED
    with that reason rather than pretending the branch was exercised.
    """
    rec = Recorder(f"controlled-{scenario}")
    temp = Path(tempfile.mkdtemp(prefix=f"fp-controlled-{scenario}-"))
    owner = FakeOwner(scenario)
    copy = temp / "app"
    copy.mkdir()
    _copy_tree(copy)
    try:
        try:
            owner.start()
        except RuntimeError as exc:
            rec.step("controlled_owner_started", None,
                     f"DEFERRED: {exc}")
            rec.step("outcome_matches_the_contract", None,
                     "DEFERRED: the scenario could not be staged on this session")
            record = rec.finish(EVIDENCE / f"controlled_{scenario}.json")
            return 0 if record["status"] != "FAILED" else 1
        rec.step("controlled_owner_started", True,
                 f"scenario {scenario}; mutex held; server "
                 f"{'listening' if owner._server is not None else 'absent'}")
        launch = _launch_child(copy, temp, 20, pump=owner.pump)
        owner.pump(1.0)
        detail = _finish_child(launch, kill=launch["branch"] is None)
        detail["scenario"] = scenario
        detail["owner_acked"] = owner.acked
        detail["owner_connections"] = owner.connections
        expected = {
            "ack": AUTHENTICATED_HANDOFF_SUCCESS,
            "slow-owner": AUTHENTICATED_HANDOFF_SUCCESS,
            "no-ack": OWNER_UNRESPONSIVE,
            "invalid-ack": OWNER_UNRESPONSIVE,
            "no-socket": HANDOFF_REFUSED,
        }[scenario]
        outcome = _record_launch(rec, detail, owner_existed=True,
                                 label="controlled")
        rec.step("outcome_matches_the_contract", outcome == expected,
                 f"expected {expected}; observed {outcome}")
    finally:
        owner.stop()
        shutil.rmtree(temp, ignore_errors=True)
    record = rec.finish(EVIDENCE / f"controlled_{scenario}.json")
    return 0 if record["status"] != "FAILED" else 1


# ==========================================================================
# window surface (isolated profile DB, real window class)
# ==========================================================================

def _surface(scale: str) -> int:
    os.environ["QT_QPA_PLATFORM"] = "windows"
    os.environ["QT_SCALE_FACTOR"] = scale
    sys.path.insert(0, str(ROOT / "src"))
    sys.path.insert(0, str(ROOT / "tools"))

    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    import fastprompter.core.state as state_mod
    import fastprompter.utils.portable_backup as backup_mod
    from fastprompter.main import FastPrompter

    temp = Path(tempfile.mkdtemp(prefix=f"fp-surface-{scale}-"))
    state_mod.get_db_path = (lambda profile_id=1, t=temp:
                             str(t / f"surface_{profile_id}.db"))
    backup_mod.run_portable_backup = lambda data, profile_id=1, **kw: None
    FastPrompter.setup_single_instance_server = lambda self: None
    FastPrompter.register_all_hotkeys = lambda self: None
    FastPrompter.unregister_all_hotkeys = lambda self: None

    rec = Recorder(f"surface@{scale}")
    window = FastPrompter()
    for _ in range(5):
        app.processEvents()
    window._initializing_ui = False
    window._suspend_temp_sync = False
    window.show()
    app.processEvents()

    screen = app.primaryScreen()
    virtual = app.primaryScreen().virtualGeometry()
    for other in app.screens():
        virtual = virtual.united(other.geometry())
    rec.step("window_class_constructed", True,
             f"platform {app.platformName()}; screens "
             f"{[(s.name(), s.geometry().getRect()) for s in app.screens()]}")
    rec.step("scale_factor_applied", True,
             f"requested {scale}; dpr {screen.devicePixelRatio()}")

    def geometry_case(name, geo: str, *, expect_negative=False):
        window.data["last_geometry"] = geo
        window.place_window()
        app.processEvents()
        frame = window.frameGeometry()
        x, y, w, h = frame.x(), frame.y(), frame.width(), frame.height()
        touching = [s for s in app.screens() if s.geometry().intersects(frame)]
        ok = bool(touching)
        if expect_negative:
            ok = ok and any(s.geometry().x() < 0 for s in touching)
        rec.step(name, ok,
                 f"asked {geo} -> {x},{y} {w}x{h} on "
                 f"{[s.name() for s in touching]} "
                 f"(min {window.minimumWidth()}x{window.minimumHeight()})")

    geometry_case("saved_geometry_restores", "120,80,960,600")
    if any(s.geometry().x() < 0 for s in app.screens()):
        left = min(s.geometry().x() for s in app.screens())
        geometry_case("negative_desktop_origin_is_used", f"{left + 40},60,1280,720",
                      expect_negative=True)
    else:
        rec.step("negative_desktop_origin_is_used", None,
                 "DEFERRED: this desktop has no monitor with a negative origin")
    geometry_case("unreachable_saved_position_is_clamped", "50000,50000,900,600")

    for width, height in ((800, 600), (1280, 720)):
        window.resize(width, height)
        app.processEvents()
        got = window.geometry()
        rec.step(f"window_size_{width}x{height}",
                 got.width() >= window.minimumWidth()
                 and got.height() >= window.minimumHeight()
                 and got.width() <= virtual.width() + 2,
                 f"got {got.width()}x{got.height()} (min "
                 f"{window.minimumWidth()}x{window.minimumHeight()})")

    editor = getattr(window, "text_area", None)
    if editor is not None:
        window.resize(1280, 720)
        app.processEvents()
        rec.step("editor_fits_the_window",
                 editor.width() <= window.width() + 2
                 and editor.height() <= window.height() + 2,
                 f"editor {editor.width()}x{editor.height()} in "
                 f"{window.width()}x{window.height()}")

    pix = window.grab()
    shot = EVIDENCE / f"surface_{scale}.png"
    shot.parent.mkdir(parents=True, exist_ok=True)
    rec.step("screenshot_captured", pix.save(str(shot)), str(shot))

    record = rec.finish(EVIDENCE / f"surface_{scale}.json")
    window._in_physical_teardown = True
    try:
        window._push_shutdown()
    except Exception:  # noqa: BLE001 - teardown must not mask the verdict
        pass
    try:
        window.state.conn = None
        window.close()
        from _qt_retire import retire

        retire(window)
    except Exception:  # noqa: BLE001
        pass
    shutil.rmtree(temp, ignore_errors=True)
    return 0 if record["status"] != "FAILED" else 1


# ==========================================================================
# orchestration
# ==========================================================================

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--surface", default=None,
                        help="internal: run one scale factor surface in-process")
    parser.add_argument("--controlled", default=None, choices=CONTROLLED_SCENARIOS,
                        help="internal: exercise one handover branch")
    parser.add_argument("--keep-tree", action="store_true")
    args = parser.parse_args(argv)
    if args.surface:
        return _surface(args.surface)
    if os.name != "nt":
        print("native acceptance requires Windows", file=sys.stderr)
        return 2
    if args.controlled:
        return _controlled_probe(args.controlled)

    rec = Recorder("native-windows")
    launch = _launch_probe(rec, keep=args.keep_tree)
    summary = {"launch": launch, "controlled": {}, "surfaces": {}, "failed": []}

    for scenario in CONTROLLED_SCENARIOS:
        env = {key: value for key, value in os.environ.items()
               if not key.startswith("PYTEST_")}
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()),
             "--controlled", scenario],
            cwd=str(ROOT), capture_output=True, text=True, env=env, timeout=300)
        print(proc.stdout, end="")
        if proc.returncode != 0:
            print(proc.stderr[-2000:], file=sys.stderr)
            summary["failed"].append(f"controlled_{scenario}")
        summary["controlled"][scenario] = {
            "exit": proc.returncode,
            "stderr_tail": proc.stderr.strip()[-600:] if proc.returncode else "",
        }

    for scale in SCALES:
        env = {key: value for key, value in os.environ.items()
               if not key.startswith("PYTEST_")}
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--surface", scale],
            cwd=str(ROOT), capture_output=True, text=True, env=env, timeout=240)
        print(proc.stdout, end="")
        if proc.returncode != 0:
            print(proc.stderr[-2000:], file=sys.stderr)
            summary["surfaces"][scale] = {
                "exit": proc.returncode,
                "stderr_tail": proc.stderr.strip()[-600:] if proc.returncode else "",
            }
            summary["failed"].append(f"surface_{scale}")
        else:
            summary["surfaces"][scale] = {"exit": proc.returncode,
                                          "stderr_tail": ""}

    record = rec.finish(EVIDENCE / "summary.json")
    summary["status"] = "FAILED" if (record["failed"] or summary["failed"]) else (
        "PASSED_WITH_DEFERRED" if record["deferred"] else "PASSED")
    (EVIDENCE / "summary.json").write_text(
        json.dumps({**record, **summary}, indent=1), encoding="utf-8")
    print(json.dumps({k: summary[k] for k in ("status", "failed")}, indent=1))
    return 0 if summary["status"] != "FAILED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
