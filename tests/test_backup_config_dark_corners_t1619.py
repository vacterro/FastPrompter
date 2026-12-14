"""NIGHT HUNT 3/10: dark-corner inputs to the backup policy loader.

json.load accepts Infinity/NaN by default, and int(float('inf'))
raises OverflowError — NOT a ValueError. The policy loader caught
only (TypeError, ValueError), so one corrupt number in
backup_config.json / backup_status.json crashed load() on the
scheduler path instead of falling back to the dataclass default.
Also: bool is an int subclass (True became interval_seconds=1) and
negative retention ceilings were kept verbatim.

One checkpoint per defect: each test fails on the pre-fix loader.
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))

from fastprompter.utils import backup_config as bc  # noqa: E402


def _load_with(tmp_path, config=None, status=None):
    if config is not None:
        (tmp_path / bc.CONFIG_NAME).write_text(
            json.dumps(config), encoding="utf-8")
    if status is not None:
        (tmp_path / bc.STATUS_NAME).write_text(
            json.dumps(status), encoding="utf-8")
    return bc.load(str(tmp_path))


def test_infinite_interval_falls_back_to_default(tmp_path):
    cfg = _load_with(tmp_path, config={"interval_seconds": float("inf")})
    assert cfg.interval_seconds == 300
    assert cfg.enabled is True


def test_infinite_keep_ceiling_falls_back_to_default(tmp_path):
    cfg = _load_with(tmp_path, config={"keep_verified_max": float("inf"),
                                      "keep_incomplete_max": float("inf")})
    assert cfg.keep_verified_max == 0
    assert cfg.keep_incomplete_max == 0


def test_nan_and_infinite_retention_windows_fall_back(tmp_path):
    cfg = _load_with(tmp_path, config={"keep_five_min_hours": float("inf"),
                                      "keep_daily_days": float("nan")})
    assert cfg.keep_five_min_hours == 1.0
    assert cfg.keep_daily_days == 30.0


def test_negative_ceilings_clamp_to_off_interval_kept_for_scheduler_floor(tmp_path):
    cfg = _load_with(tmp_path, config={"keep_verified_max": -5,
                                      "keep_incomplete_max": -3,
                                      "interval_seconds": -5})
    assert cfg.keep_verified_max == 0
    assert cfg.keep_incomplete_max == 0
    # interval_seconds is floored by the scheduler (max(60, ...)); the
    # loader must not silently rewrite a duration the operator set.
    assert cfg.interval_seconds == -5


def test_bool_is_not_an_int_policy_value(tmp_path):
    cfg = _load_with(tmp_path, config={"interval_seconds": True,
                                      "keep_verified_max": True})
    assert cfg.interval_seconds == 300
    assert cfg.keep_verified_max == 0


def test_infinite_status_counter_falls_back_to_zero(tmp_path):
    cfg = _load_with(tmp_path, config={"enabled": True},
                     status={"consecutive_failures": float("inf"),
                             "last_retention_refusals": float("inf")})
    assert cfg.consecutive_failures == 0
    assert cfg.last_retention_refusals == 0


def test_note_failure_survives_infinite_persisted_counter(tmp_path):
    (tmp_path / bc.STATUS_NAME).write_text(
        json.dumps({"schema": 1, "last_success_utc": 1000.0,
                    "consecutive_failures": float("inf")}),
        encoding="utf-8")
    st = bc.note_failure(str(tmp_path), status="PARTIAL", error="x",
                         now=2000.0, interval_seconds=60)
    assert st["consecutive_failures"] == 1
    assert 0 < st["next_retry_utc"] - st["last_attempt_utc"] <= 3600
