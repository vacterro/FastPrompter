"""T-1545 Wave B RED reproduction of the pre-repair foundation defects.

Each probe embeds the exact pre-repair logic (native_backend.py:84-107, the
hashtags/clipboard eligibility early-returns, and the raw `f"{type}: {exc}"`
diagnostic formatting). It demonstrates the defect and prints RED; the fixed
implementation is covered by tests/test_native_foundation_t1545.py (GREEN).

Synthetic sentinels only; no user document is read.
"""

from __future__ import annotations

import json
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

SENTINEL = "SENTINEL-DOC-7f3a#private C:\\Users\\operator\\secret.txt"


def b1_old_loader() -> bool:
    """The original load_native published _LOAD_ATTEMPTED before importing."""
    lock = threading.Lock()
    state = {"native": None, "attempted": False, "error": ""}
    release = threading.Event()
    entered = threading.Event()

    def slow_import():
        entered.set()
        release.wait(10)
        return object()

    def old_load_native():
        if state["attempted"]:
            return state["native"]
        with lock:
            if state["attempted"]:
                return state["native"]
            state["attempted"] = True
            try:
                module = slow_import()
            except Exception as exc:                    # noqa: BLE001
                state["error"] = f"{type(exc).__name__}: {exc}"
                state["native"] = None
                return None
            state["native"] = module
            return module

    loader_result = {}
    loader = threading.Thread(
        target=lambda: loader_result.update(value=old_load_native()))
    loader.start()
    assert entered.wait(5)
    observed = old_load_native()          # reader while the import is running
    release.set()
    loader.join(10)
    print(f"B1 reader_during_import_returned=None? {observed is None} "
          f"(loader got a module: {loader_result['value'] is not None})")
    return observed is None


def b2_old_strict_path() -> bool:
    """The original wrapper returned Python before dispatch was consulted."""
    from fastprompter.core import hashtags

    def sequence_ok(value):
        return value is None or (
            isinstance(value, (list, tuple))
            and all(item is None or isinstance(item, str) for item in value))

    call = ["#test", 42]
    if not sequence_ok(call):                # exact pre-repair early return
        result = hashtags._py_collect_all(call)
        print(f"B2 strict_rust result={result!r}; raised=False")
        return True
    raise AssertionError("probe no longer exercises the old branch")


def b3_old_diagnostics() -> bool:
    """The original record interpolated the raw exception message."""
    try:
        raise RuntimeError(f"cannot load at {SENTINEL}")
    except Exception as exc:                        # noqa: BLE001
        load_error = f"{type(exc).__name__}: {exc}"
    blob = json.dumps({"load_error": load_error})
    leaked = ("SENTINEL-DOC" in load_error
              and "secret.txt" in load_error)
    print(f"B3 raw_message_retained={leaked}")
    print(f"B3 status={blob[:120]}...")
    return leaked


def main() -> int:
    red = {
        "B1_loader_false_none": b1_old_loader(),
        "B2_strict_python_without_diagnostic": b2_old_strict_path(),
        "B3_private_text_exported": b3_old_diagnostics(),
    }
    print("RED=" + json.dumps(red, sort_keys=True))
    return 0 if all(red.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
