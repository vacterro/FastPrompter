"""T-1520 — the native launch probe must not infer a handover from exit 0.

THE DEFECT
``_launch_probe`` classified a launch as HANDED_OFF whenever the writer mutex
existed before the launch and the child had exited — and then marked
``launch_hands_off_to_the_live_owner`` PASS on exit code 0 plus the absence of
a second window. The product exits zero for BOTH "the owner ACKed" and "the
owner stayed silent", so a frozen owner was recorded as a successful handover.

These controls drive the pure classifier, which is the part that was wrong,
with the exact event shapes the old probe produced.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"


def _load():
    spec = importlib.util.spec_from_file_location(
        "native_acceptance_t1520", TOOLS / "native_acceptance_t1519.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["native_acceptance_t1520"] = module
    spec.loader.exec_module(module)
    return module


native = _load()


def _detail(*, branch="EXITED", exit_code=0, receipt=None, window=None,
            child_alive_after=False):
    return {
        "branch": branch,
        "seconds": 1.0,
        "exit_code": exit_code,
        "window": window,
        "receipt": receipt or {},
        "child_alive_after": child_alive_after,
    }


# ==========================================================================
# the reported misclassification
# ==========================================================================

def test_exit_zero_with_no_ack_is_not_a_handover():
    """The exact recorded failure: owner socket seen, no ACK, still 'PASS'."""
    outcome = native.classify_launch(
        _detail(receipt={"request_show_calls": [False], "saw_server": True}),
        owner_existed=True)
    assert outcome == native.OWNER_UNRESPONSIVE
    assert outcome != native.AUTHENTICATED_HANDOFF_SUCCESS


def test_exit_zero_without_any_server_is_a_refused_handoff():
    outcome = native.classify_launch(
        _detail(receipt={"request_show_calls": [False], "saw_server": False}),
        owner_existed=True)
    assert outcome == native.HANDOFF_REFUSED


def test_exit_zero_without_an_owner_is_a_startup_failure():
    outcome = native.classify_launch(
        _detail(receipt={}), owner_existed=False)
    assert outcome == native.STARTUP_FAILURE


def test_only_a_real_ack_is_a_handover():
    outcome = native.classify_launch(
        _detail(receipt={"request_show_calls": [False, True],
                         "acknowledged": True, "saw_server": True}),
        owner_existed=True)
    assert outcome == native.AUTHENTICATED_HANDOFF_SUCCESS


def test_a_primary_launch_is_classified_from_the_window_not_the_receipt():
    outcome = native.classify_launch(
        _detail(branch="PRIMARY", exit_code=None,
                window=(0, 0, 1200, 700)),
        owner_existed=False)
    assert outcome == native.PRIMARY_LAUNCH_SUCCESS


def test_a_second_window_next_to_a_live_owner_is_a_startup_failure():
    outcome = native.classify_launch(
        _detail(receipt={"acknowledged": True}, window=(0, 0, 800, 600)),
        owner_existed=True)
    assert outcome == native.STARTUP_FAILURE


def test_a_nonzero_exit_is_a_startup_failure_even_with_an_ack():
    outcome = native.classify_launch(
        _detail(exit_code=3, receipt={"acknowledged": True}),
        owner_existed=True)
    assert outcome == native.STARTUP_FAILURE


def test_a_fatal_child_traceback_is_a_startup_failure():
    outcome = native.classify_launch(
        _detail(receipt={"fatal": "Traceback (most recent call last): ..."}),
        owner_existed=True)
    assert outcome == native.STARTUP_FAILURE


def test_a_child_that_never_exits_next_to_an_owner_is_a_refused_handoff():
    # The product blocks in its startup diagnostic when no server appears.
    outcome = native.classify_launch(
        _detail(branch=None, exit_code=None, receipt={}),
        owner_existed=True)
    assert outcome == native.HANDOFF_REFUSED


def test_a_child_that_never_exits_without_an_owner_is_a_startup_failure():
    outcome = native.classify_launch(
        _detail(branch=None, exit_code=None, receipt={}),
        owner_existed=False)
    assert outcome == native.STARTUP_FAILURE


# ==========================================================================
# the contract vocabulary the ticket requires is present and distinct
# ==========================================================================

def test_the_outcome_vocabulary_is_complete():
    assert {
        native.PRIMARY_LAUNCH_SUCCESS,
        native.AUTHENTICATED_HANDOFF_SUCCESS,
        native.SECOND_WRITER_PREVENTED,
        native.OWNER_UNRESPONSIVE,
        native.HANDOFF_REFUSED,
        native.STARTUP_FAILURE,
        native.DEFERRED,
    } == {
        "PRIMARY_LAUNCH_SUCCESS",
        "AUTHENTICATED_HANDOFF_SUCCESS",
        "SECOND_WRITER_PREVENTED",
        "OWNER_UNRESPONSIVE",
        "HANDOFF_REFUSED",
        "STARTUP_FAILURE",
        "DEFERRED",
    }


def test_the_receipt_harness_patches_the_route_the_product_really_uses():
    # `main_entry` imports `request_show` from `fastprompter.core.ipc_server`
    # at call time, so the harness must patch that exact attribute.
    assert "from fastprompter.core import ipc_server" in native._PROBE_HARNESS
    assert "ipc_server.request_show = recording" in native._PROBE_HARNESS
    assert "runpy.run_path" in native._PROBE_HARNESS
    assert "FastPrompter.pyw" in native._PROBE_HARNESS
