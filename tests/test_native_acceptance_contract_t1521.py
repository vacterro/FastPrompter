"""T-1521 wave D — truthful native launch classification.

``classify_launch`` used to return PRIMARY_LAUNCH_SUCCESS as soon as branch was
PRIMARY, before checking whether an owner already existed. A second primary
window next to a live owner was therefore reported as a successful primary
launch. Second-writer prevention also relied on a single post-exit WAL
observation, which cannot distinguish a harness-side artifact from a real
writer.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))


@pytest.fixture(scope="module")
def native():
    spec = importlib.util.spec_from_file_location(
        "native_acceptance_t1521", TOOLS / "native_acceptance_t1519.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_existing_owner_with_primary_window_is_startup_failure(native):
    outcome = native.classify_launch(
        {"branch": "PRIMARY", "exit_code": None,
         "window": (0, 0, 800, 600)},
        owner_existed=True,
    )
    assert outcome == native.STARTUP_FAILURE
    assert outcome != native.PRIMARY_LAUNCH_SUCCESS


def test_primary_without_owner_and_valid_window_is_success(native):
    outcome = native.classify_launch(
        {"branch": "PRIMARY", "exit_code": None,
         "window": (3, 7, 800, 600)},
        owner_existed=False,
    )
    assert outcome == native.PRIMARY_LAUNCH_SUCCESS


@pytest.mark.parametrize("window", [None, (0, 0, 0, 0), (0, 0, -20, 100), (10,)])
def test_primary_with_missing_or_invalid_window_is_startup_failure(
    native, window,
):
    outcome = native.classify_launch(
        {"branch": "PRIMARY", "exit_code": None, "window": window},
        owner_existed=False,
    )
    assert outcome == native.STARTUP_FAILURE


def test_fatal_receipt_is_startup_failure(native):
    outcome = native.classify_launch(
        {"branch": "EXITED", "exit_code": 0, "receipt": {"fatal": "traceback"}},
        owner_existed=False,
    )
    assert outcome == native.STARTUP_FAILURE


def test_nonzero_exit_is_startup_failure(native):
    outcome = native.classify_launch(
        {"branch": "EXITED", "exit_code": 0xC0000409, "receipt": {}},
        owner_existed=False,
    )
    assert outcome == native.STARTUP_FAILURE


def test_authenticated_ack_beats_wal_artifact(native):
    outcome = native.classify_launch(
        {"branch": "EXITED", "exit_code": 0,
         "receipt": {"acknowledged": True},
         "isolated_writer_wal": True},
        owner_existed=True,
    )
    assert outcome == native.AUTHENTICATED_HANDOFF_SUCCESS


def test_invalid_ack_is_refused(native):
    outcome = native.classify_launch(
        {"branch": "EXITED", "exit_code": 0,
         "receipt": {"request_show_calls": [False], "saw_server": True}},
        owner_existed=True,
    )
    assert outcome == native.OWNER_UNRESPONSIVE
    assert outcome != native.AUTHENTICATED_HANDOFF_SUCCESS


def test_timeout_without_owner_is_startup_failure(native):
    outcome = native.classify_launch(
        {"branch": None, "exit_code": None, "receipt": {}},
        owner_existed=False,
    )
    assert outcome == native.STARTUP_FAILURE


def test_timeout_with_owner_is_handoff_refused(native):
    outcome = native.classify_launch(
        {"branch": None, "exit_code": None, "receipt": {}},
        owner_existed=True,
    )
    assert outcome == native.HANDOFF_REFUSED


def test_unexpected_isolated_database_without_positive_evidence_is_not_a_pass(
    native,
):
    outcome = native.classify_launch(
        {"branch": "EXITED", "exit_code": 0,
         "receipt": {}, "isolated_data_created": True,
         "isolated_writer_wal": True},
        owner_existed=True,
    )
    assert outcome != native.PRIMARY_LAUNCH_SUCCESS
    assert outcome != native.AUTHENTICATED_HANDOFF_SUCCESS


def test_second_writer_prevention_requires_positive_wal_absence(native):
    class Rec(native.Recorder):
        pass

    rec = Rec("control")
    detail = {"branch": "EXITED", "exit_code": 0, "receipt": {},
              "isolated_writer_wal": False, "window": None,
              "child_alive_after": False, "isolated_data_created": True}
    native._record_launch(rec, detail, owner_existed=True, label="control")
    prevention = [step for step in rec.steps
                  if step["step"] == "second_writer_prevented"]
    assert len(prevention) == 1
    assert prevention[0]["status"] == "PASS"

    rec2 = Rec("control2")
    detail2 = dict(detail, isolated_writer_wal_override=None)
    detail2.pop("isolated_writer_wal")
    native._record_launch(rec2, detail2, owner_existed=True, label="control")
    prevention2 = [step for step in rec2.steps
                   if step["step"] == "second_writer_prevented"]
    assert prevention2[0]["status"] == "FAIL"
