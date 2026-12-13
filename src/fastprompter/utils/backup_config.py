"""Configurable backup policy for FastPrompter.

Replaces the previous hardcoded policy — one home/Documents directory, one
canonical daily folder, a same-day generation overwritten on the next run, and
a fixed seven-day cleanup. That design cannot recover from same-day corruption:
the evidence proves it, because today's ``.bak`` already carried the damage.

Two files, deliberately separate:

* ``backup_config.json`` — the OPERATOR'S POLICY. Only the settings dialog
  writes it, one revision at a time.
* ``backup_status.json`` — RUNTIME OUTCOME (last success, last attempt, last
  error). Backup workers write only this file.

The split exists because a worker that captured a policy snapshot at the start
of a slow backup used to save that whole obsolete snapshot when it finished,
silently reverting an interval or secondary destination the operator had
changed meanwhile. A worker must never be able to write policy at all.

Configuration lives beside the database rather than inside it, so the backup
worker can decide what to do before the database is open, and so a damaged
database can never take its own backup policy with it.

Retention is real bucketing: dense recent snapshots, then one representative
per hour, per day, per ISO week, per calendar month. A protected generation (an
incident snapshot, a pre-migration checkpoint, a pre-restore safety copy) is
exempt from every tier.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field

CONFIG_NAME = "backup_config.json"
STATUS_NAME = "backup_status.json"
SCHEMA = 2

HOUR = 3600.0
DAY = 24 * HOUR
WEEK = 7 * DAY
MONTH = 30 * DAY

TIER_FIVE_MIN = "five_min"
TIER_HOURLY = "hourly"
TIER_DAILY = "daily"
TIER_WEEKLY = "weekly"
TIER_MONTHLY = "monthly"

#: Fields that describe the operator's policy and may be persisted in
#: ``backup_config.json``. ``last_*`` fields are runtime outcome and are kept in
#: ``backup_status.json`` instead.
_POLICY_FIELDS = (
    "schema", "enabled", "primary_dir", "secondary_dir", "interval_seconds",
    "backup_on_change", "keep_five_min_hours", "keep_hourly_hours",
    "keep_daily_days", "keep_weekly_weeks", "keep_monthly_months",
    "keep_verified_max", "keep_incomplete_max",
    "include_attachments", "include_audio", "verify_after_write",
    "protected", "policy_revision",
)

_STATUS_FIELDS = (
    "last_success_utc", "last_error", "last_attempt_utc", "last_status",
    "last_set_id", "last_retention_refusals", "last_retention_utc",
    "consecutive_failures", "next_retry_utc",
)

_STATUS_LOCK = threading.Lock()


@dataclass
class BackupConfig:
    """Operator's backup policy. Every value is configurable."""

    schema: int = SCHEMA
    enabled: bool = True

    # destinations: primary is required, secondary is an independent copy
    primary_dir: str = ""
    secondary_dir: str = ""

    # scheduling
    interval_seconds: int = 300            # only when content changed
    backup_on_change: bool = True

    # retention
    keep_five_min_hours: float = 1.0
    keep_hourly_hours: float = 48.0
    keep_daily_days: float = 30.0
    keep_weekly_weeks: float = 12.0
    keep_monthly_months: float = 12.0
    # Newest-N verified-set ceiling (T-1603). 0 = off (tiers only). When >0,
    # prune keeps at most this many deep-verified SETS by publication order;
    # protected/anchor/ambiguous/suspect/last-complete units always win and
    # are reported as extras, never counted against the ceiling.
    keep_verified_max: int = 0
    # Incomplete-set (PARTIAL/FAILED) retention ceiling (XVI STREAM A,
    # T-1613). 0 = off: prune_incomplete_sets is not wired into the
    # scheduled path and nothing incomplete is retired by maintenance.
    # When >0, the scheduled path keeps at most this many newest
    # incomplete sets PER PROFILE as recovery anchors (protected sets
    # never counted, VERIFIED sets never candidates) and retires the
    # rest transactionally. Default 0: enabling destructive historical
    # retention is an explicit operator policy decision (T-1600
    # boundary), never a silent upgrade.
    keep_incomplete_max: int = 0

    # behaviour
    include_attachments: bool = True
    include_audio: bool = False
    verify_after_write: bool = True

    protected: list[str] = field(default_factory=list)

    # Monotonic revision of the POLICY file. A settings save increments it so a
    # concurrent reader can tell that policy changed under it; a status update
    # never touches it.
    policy_revision: int = 0

    # ---- runtime outcome (read from backup_status.json, never policy) ----
    last_success_utc: float = 0.0
    last_error: str = ""
    last_attempt_utc: float = 0.0
    last_status: str = ""
    last_set_id: str = ""
    last_retention_refusals: int = 0
    last_retention_utc: float = 0.0
    # XIV §6 retry admission: failures never advance last_success, but a
    # persistent PARTIAL/FAILED capture must not become an unbounded
    # publish-per-autosave loop. consecutive_failures counts back-to-back
    # non-VERIFIED scheduled outcomes (reset only by a VERIFIED set);
    # next_retry_utc is the earliest time the next attempt is due.
    consecutive_failures: int = 0
    next_retry_utc: float = 0.0

    # ---- destinations -------------------------------------------------
    def resolved_primary(self) -> str:
        if self.primary_dir:
            return self.primary_dir
        return ""

    def resolved_secondary(self) -> str:
        return self.secondary_dir or ""

    # ---- serialization -------------------------------------------------
    def policy_dict(self) -> dict:
        """The policy fields only — the exact content of the policy file."""
        data = asdict(self)
        return {k: data[k] for k in _POLICY_FIELDS if k in data}

    def status_dict(self) -> dict:
        data = asdict(self)
        return {k: data[k] for k in _STATUS_FIELDS if k in data}

    def to_dict(self) -> dict:
        """Complete object (policy + current runtime outcome) for callers
        that want one snapshot; ``save`` deliberately persists policy only."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> BackupConfig:
        known = {f for f in cls.__dataclass_fields__}
        clean = {}
        for key, value in (data or {}).items():
            if key not in known:
                continue
            # NIGHT HUNT 3/10: persisted JSON can carry Infinity/NaN
            # (json.load accepts them by default) and int(float('inf'))
            # raises OverflowError, which is NOT a ValueError — the old
            # except missed it and load() crashed the scheduler path
            # instead of falling back to the default. bool is an int
            # subclass, so True silently became interval_seconds=1.
            # Non-finite numbers and bools-as-numbers are dropped to
            # the dataclass default; negative retention ceilings clamp
            # to 0 (off) except interval_seconds, which is a duration
            # the scheduler already floors at 60 s via max(60, ...).
            if isinstance(value, bool) and not isinstance(
                    cls.__dataclass_fields__[key].default, bool):
                continue
            default = cls.__dataclass_fields__[key].default
            # a value the operator set explicitly is never silently reset
            try:
                if isinstance(default, bool):
                    clean[key] = bool(value)
                elif isinstance(default, float):
                    number = float(value)
                    if number != number or number in (float("inf"),
                                                      float("-inf")):
                        continue
                    clean[key] = number
                elif isinstance(default, int):
                    number = int(value)
                    if key != "interval_seconds":
                        number = max(0, number)
                    clean[key] = number
                elif isinstance(default, str):
                    clean[key] = str(value)
                elif isinstance(default, list):
                    clean[key] = list(value)
            except (TypeError, ValueError, OverflowError):
                continue
        return cls(**clean)


def config_path(data_dir: str | None = None) -> str:
    if data_dir is None:
        from fastprompter.utils.paths import get_data_dir
        data_dir = get_data_dir()
    return os.path.join(data_dir, CONFIG_NAME)


def status_path(data_dir: str | None = None) -> str:
    if data_dir is None:
        from fastprompter.utils.paths import get_data_dir
        data_dir = get_data_dir()
    return os.path.join(data_dir, STATUS_NAME)


def _atomic_write_json(path: str, payload: dict) -> None:
    """Durable, collision-free publication of one JSON document.

    The temporary name carries pid + random suffix: two workers finishing at
    the same millisecond must never share a scratch file, and a previous
    crash's leftover can never be mistaken for the live document.
    """
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def _read_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def load_status(data_dir: str | None = None) -> dict:
    """Runtime outcome produced by backup workers, or {} when never written."""
    return _read_json(status_path(data_dir))


def load(data_dir: str | None = None) -> BackupConfig:
    """Read policy, then overlay runtime outcome from the status file.

    A legacy policy file that still carries ``last_success_utc`` is honoured
    only when no status file exists, so the first upgraded run does not lose
    its throttle history.

    A policy file that EXISTS but cannot be parsed is quarantined and read as
    ``enabled=False``. Silently substituting shipped defaults would re-enable
    destructive maintenance under a policy the operator never chose.
    """
    path = config_path(data_dir)
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
        cfg = BackupConfig.from_dict(raw if isinstance(raw, dict) else {})
    except FileNotFoundError:
        cfg = BackupConfig()
    except (OSError, ValueError) as e:
        try:
            os.replace(path, f"{path}.corrupt-"
                              f"{time.strftime('%Y%m%dT%H%M%SZ')}")
        except OSError:
            pass
        cfg = BackupConfig(enabled=False)
        cfg.last_error = ("the backup policy file was unreadable and has "
                          f"been quarantined: {e}")
        return cfg
    status = load_status(data_dir)
    if status:
        # NIGHT HUNT 3/10: same OverflowError hole as from_dict —
        # int(float('inf')) from a corrupt status file must fall back
        # to 0, not escape load() (the scheduler reads this on every
        # autosave tick).
        try:
            cfg.last_success_utc = float(status.get("last_success_utc") or 0.0)
        except (TypeError, ValueError, OverflowError):
            cfg.last_success_utc = 0.0
        cfg.last_error = str(status.get("last_error") or "")
        try:
            cfg.last_attempt_utc = float(status.get("last_attempt_utc") or 0.0)
        except (TypeError, ValueError, OverflowError):
            cfg.last_attempt_utc = 0.0
        cfg.last_status = str(status.get("last_status") or "")
        cfg.last_set_id = str(status.get("last_set_id") or "")
        try:
            cfg.last_retention_refusals = int(
                status.get("last_retention_refusals") or 0)
        except (TypeError, ValueError, OverflowError):
            cfg.last_retention_refusals = 0
        try:
            cfg.last_retention_utc = float(
                status.get("last_retention_utc") or 0.0)
        except (TypeError, ValueError, OverflowError):
            cfg.last_retention_utc = 0.0
        try:
            cfg.consecutive_failures = max(
                0, int(status.get("consecutive_failures") or 0))
        except (TypeError, ValueError, OverflowError):
            cfg.consecutive_failures = 0
        try:
            cfg.next_retry_utc = float(status.get("next_retry_utc") or 0.0)
        except (TypeError, ValueError, OverflowError):
            cfg.next_retry_utc = 0.0
    return cfg


def save(cfg: BackupConfig, data_dir: str | None = None) -> str:
    """Persist the POLICY durably: write beside, fsync, then replace.

    Runtime outcome is deliberately NOT written here — a worker completing a
    backup must not be able to revert a policy change the operator made while
    the backup ran. Use :func:`update_status` for outcome.
    """
    path = config_path(data_dir)
    cfg.policy_revision = int(cfg.policy_revision or 0) + 1
    _atomic_write_json(path, cfg.policy_dict())
    return path


def update_status(data_dir: str | None = None, **fields) -> dict:
    """Merge runtime outcome into ``backup_status.json``.

    Read-modify-write under one process lock plus a unique temporary name, so
    two workers finishing together cannot lose one another's fields. Only
    known status fields are accepted; anything else is ignored rather than
    letting a worker smuggle policy into the status file.
    """
    clean = {k: v for k, v in fields.items() if k in _STATUS_FIELDS}
    if not clean:
        return load_status(data_dir)
    path = status_path(data_dir)
    with _STATUS_LOCK:
        payload = _read_json(path)
        payload.setdefault("schema", 1)
        payload.update(clean)
        _atomic_write_json(path, payload)
    return payload


def note_attempt(data_dir: str | None = None, status: str = "",
                 error: str = "") -> dict:
    return update_status(data_dir, last_attempt_utc=time.time(),
                         last_status=status, last_error=error)


def note_success(data_dir: str | None = None, set_id: str = "") -> dict:
    now = time.time()
    return update_status(data_dir, last_attempt_utc=now,
                         last_success_utc=now, last_status="VERIFIED",
                         last_error="", last_set_id=set_id,
                         consecutive_failures=0, next_retry_utc=0.0)


def note_failure(data_dir: str | None = None, status: str = "",
                 error: str = "", *, now: float | None = None,
                 interval_seconds: int = 300) -> dict:
    """Record one non-VERIFIED scheduled outcome + bounded retry admission.

    ``last_success_utc`` is deliberately untouched: a failure must never
    masquerade as a verified recovery point. The retry gate is
    exponential backoff from the ordinary interval, capped at one hour:
    attempt N waits ``min(interval * 2**(N-1), 3600)`` -- EVERY interval
    converges to the 3600 s cap (the old ``2**min(N-1, 4)`` exponent
    cap silently converged a 60 s interval to 960 s instead, XV §6).
    A persistent capture failure therefore yields at most ~24
    attempts/day for any configuration, while recovery is never
    suppressed indefinitely. A VERIFIED set resets the counter
    (note_success).

    XV §7 concurrency contract: the whole read-modify-write runs
    UNDER ``_STATUS_LOCK`` -- the previous shape read the counter
    before entering ``update_status``'s lock, so two concurrent
    failures both incremented from the same base and one increment
    was lost. And a failure timestamped BEFORE the recorded last
    success (a stale worker reporting late) must not resurrect the
    failure counter or clear a newer success: it is a no-op that
    returns the current status unchanged.
    """
    moment = time.time() if now is None else float(now)
    interval = max(60, int(interval_seconds or 300))
    path = status_path(data_dir)
    with _STATUS_LOCK:
        payload = _read_json(path)
        payload.setdefault("schema", 1)
        try:
            last_success = float(payload.get("last_success_utc") or 0.0)
        except (TypeError, ValueError, OverflowError):
            last_success = 0.0
        if moment < last_success:
            # Stale worker: its attempt predates a success already
            # recorded. Overwriting would resurrect failures behind a
            # verified recovery point. Refuse, visibly in the return.
            return payload
        try:
            failures = max(
                0, int(payload.get("consecutive_failures") or 0))
        except (TypeError, ValueError, OverflowError):
            failures = 0
        failures += 1
        # XVI §5: the RESULT is capped at 3600, but the intermediate
        # must be bounded too -- a corrupt persisted counter like 10**9
        # would otherwise compute an astronomically wide shift before
        # min() ever saw it. Any exponent past the cap is equivalent.
        exponent = min(failures - 1, 12)
        backoff = min(interval * (1 << exponent), 3600)
        payload.update({
            "last_attempt_utc": moment,
            "last_status": status,
            "last_error": error,
            "consecutive_failures": failures,
            "next_retry_utc": moment + backoff,
        })
        _atomic_write_json(path, payload)
    return payload


def configured_markdown_root(data_dir: str | None = None) -> str:
    """Operator-chosen Markdown export root, or '' when never chosen."""
    return load(data_dir).resolved_primary()


# --- retention ------------------------------------------------------------


def tier_for_age(age_seconds: float) -> str:
    """Which retention tier a generation of this age belongs to."""
    if age_seconds < HOUR:
        return TIER_FIVE_MIN
    if age_seconds < DAY:
        return TIER_HOURLY
    if age_seconds < WEEK:
        return TIER_DAILY
    if age_seconds < MONTH:
        return TIER_WEEKLY
    return TIER_MONTHLY


def tier_keep_seconds(cfg: BackupConfig) -> dict[str, float]:
    return {
        TIER_FIVE_MIN: cfg.keep_five_min_hours * HOUR,
        TIER_HOURLY: cfg.keep_hourly_hours * HOUR,
        TIER_DAILY: cfg.keep_daily_days * DAY,
        TIER_WEEKLY: cfg.keep_weekly_weeks * WEEK,
        TIER_MONTHLY: cfg.keep_monthly_months * MONTH,
    }


def _bucket_key(tier: str, generation_ts: float):
    """The representative slot a generation competes for inside its tier."""
    import datetime
    t = time.gmtime(generation_ts)
    if tier == TIER_HOURLY:
        return (t.tm_year, t.tm_yday, t.tm_hour)
    if tier == TIER_DAILY:
        return (t.tm_year, t.tm_yday)
    if tier == TIER_WEEKLY:
        year, week, _day = datetime.datetime.fromtimestamp(
            generation_ts, datetime.UTC).isocalendar()
        return (year, week)
    if tier == TIER_MONTHLY:
        return (t.tm_year, t.tm_mon)
    return None


def _tier_limit(age: float, cfg: BackupConfig) -> tuple[str, float]:
    """(tier, configured limit) for an age.

    The tier is the age BAND (fixed boundaries); the limit is how long THAT
    band is kept. A tighter per-tier policy must never be widened by a looser
    neighbouring tier — that was the contract the first implementation broke.
    """
    tier = tier_for_age(age)
    return tier, tier_keep_seconds(cfg)[tier]


def should_keep(generation_ts: float, now: float, cfg: BackupConfig,
                generation_id: str = "", protected: set[str] | None = None,
                is_newest: bool = False) -> tuple[bool, str]:
    """Decide whether ONE generation survives, ignoring bucket competition.

    Refusals are explicit so a caller can log why a file survived: an
    accidental delete is unrecoverable, an accidental keep costs disk.
    """
    protected = protected or set()
    if generation_id and (generation_id in protected
                          or generation_id in cfg.protected):
        return True, "protected incident/checkpoint generation"
    if is_newest:
        return True, "newest generation is never pruned"
    age = now - generation_ts
    if age < 0:
        return True, "timestamp in the future; keep rather than guess"
    tier, limit = _tier_limit(age, cfg)
    if age <= limit:
        return True, f"within {tier} retention"
    return False, f"older than {tier} retention ({limit / HOUR:.1f}h)"


def _order_key(rank) -> tuple:
    """Authoritative newest-first key for one ``plan_prune`` entry.

    Entries are ``(id, ts)`` or ``(id, ts, seq)``. A persisted publication
    sequence outranks every timestamp: equal second-resolution stamps are
    routine (rapid publishes, frozen clocks, rollback), and a random nonce
    tie-break is not chronological evidence (T-1602). Entries without a
    sequence sort below every sequenced entry at equal timestamps so an
    ambiguous legacy peer can never displace a proven-newest unit.
    """
    seq = rank[2] if len(rank) > 2 else None
    if isinstance(seq, bool) or not isinstance(seq, int):
        seq = -1
    return (rank[1], seq)


def plan_prune(generations: list[tuple[str, float]], cfg: BackupConfig,
               now: float | None = None,
               protected: set[str] | None = None) -> tuple[list[str], list[str]]:
    """Split ``[(generation_id, ts[, seq]), ...]`` into (keep, prune).

    The newest generation is always kept and pruning refuses to proceed at
    all if it would leave nothing behind. Inside each tier exactly one
    representative survives: the newest generation of that hour/day/week/month.
    """
    now = time.time() if now is None else now
    ordered = sorted(generations, key=_order_key, reverse=True)
    if not ordered:
        return [], []
    newcomer = set(cfg.protected or ())
    newcomer.update(protected or ())
    newest_id = ordered[0][0]

    keep, prune = [], []
    occupied: set = set()
    for entry in ordered:
        gen_id, ts = entry[0], entry[1]
        if gen_id == newest_id:
            keep.append(gen_id)
            continue
        if gen_id in newcomer:
            keep.append(gen_id)
            continue
        age = now - ts
        if age < 0:
            # A clock rollback or a future timestamp is evidence we cannot
            # reason about; keeping one generation costs disk, deleting the
            # wrong one costs recovery.
            keep.append(gen_id)
            continue
        tier, limit = _tier_limit(age, cfg)
        if age > limit:
            prune.append(gen_id)
            continue
        if tier == TIER_FIVE_MIN:
            keep.append(gen_id)            # dense recent coverage
            continue
        bucket = (tier, _bucket_key(tier, ts))
        if bucket in occupied:
            prune.append(gen_id)           # a newer generation owns this slot
            continue
        occupied.add(bucket)
        keep.append(gen_id)

    if not keep:
        return [gen_id for gen_id, _ in ordered], []
    return keep, prune
