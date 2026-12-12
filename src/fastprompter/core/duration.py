"""Human duration and clock-time parsing.

Accepts what people actually type when they want to be reminded:

    "4 days 11 hours"   "4d 11h"    "90m"      "1h30"
    "2 недели 3 дня"    "45 мин"    "1.5h"     "0:45"
    "18:30"             "tomorrow 9:00"        "завтра 09:00"

Returns either a timedelta (a delay from now) or a datetime (an absolute
moment). Anything unparseable returns None rather than guessing — a timer
that silently fires at the wrong moment is worse than one that refuses to
be created.
"""

from __future__ import annotations

import datetime
import re

from fastprompter.core import native_backend

# Longest-first so "months" can't be eaten by "mo", and Russian stems are
# truncated to what survives every case ending ("недел|я|и|ю").
_UNITS: list[tuple[tuple[str, ...], float]] = [
    (("weeks", "week", "wk", "w", "недел"), 7 * 24 * 3600),
    (("days", "day", "d", "дней", "дня", "день", "д"), 24 * 3600),
    (("hours", "hour", "hrs", "hr", "h", "часов", "часа", "час", "ч"), 3600),
    (("minutes", "minute", "mins", "min", "m", "минут", "мин", "м"), 60),
    (("seconds", "second", "secs", "sec", "s", "секунд", "сек", "с"), 1),
]

_UNIT_LOOKUP: dict[str, float] = {}
for _names, _secs in _UNITS:
    for _n in _names:
        _UNIT_LOOKUP[_n] = _secs

# number + optional unit word
_PART_RE = re.compile(
    r"(\d+(?:[.,]\d+)?)\s*([a-zA-Zа-яА-ЯёЁ]*)",
    re.UNICODE,
)
_CLOCK_RE = re.compile(r"^\s*(\d{1,2})\s*[:.]\s*(\d{2})\s*$")
# "2026-08-10", optionally followed by a time — the shape the timer dialog's
# date picker emits. Deliberately ISO only: "12.03" would be a coin toss
# between 12 March and 12:03, and this parser already owns "12.03" as a time.
_DATE_ISO_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})[\st]*")
_HM_SHORTHAND_RE = re.compile(r"^\s*(\d{1,2})\s*[hч]\s*(\d{1,2})\s*$", re.IGNORECASE)

_TOMORROW = ("tomorrow", "tmr", "завтра")
_TODAY = ("today", "сегодня")

MAX_SECONDS = 365 * 24 * 3600  # a year; beyond that it's a typo, not a timer


def _match_unit(word: str) -> float | None:
    w = word.lower()
    if not w:
        return None
    if w in _UNIT_LOOKUP:
        return _UNIT_LOOKUP[w]
    # prefix match for inflected Russian ("недели", "минуток")
    for names, secs in _UNITS:
        for n in names:
            if len(n) > 1 and w.startswith(n):
                return secs
    return None


def _py_parse_duration(text: str) -> datetime.timedelta | None:
    """"4 days 11 hours" -> timedelta. None if nothing usable."""
    if not text:
        return None
    s = text.strip().lower()
    if not s:
        return None

    # "1h30" / "2ч15" - bare trailing number means minutes
    m = _HM_SHORTHAND_RE.match(s)
    if m:
        h, mins = int(m.group(1)), int(m.group(2))
        if mins >= 60:
            return None
        return datetime.timedelta(hours=h, minutes=mins)

    total = 0.0
    matched = False
    last_end = 0
    pending: float | None = None
    for m in _PART_RE.finditer(s):
        # reject junk between the parts ("4 days blah 2h")
        between = s[last_end:m.start()].strip(" ,;+&\t")
        if between and between not in ("and", "и"):
            return None
        last_end = m.end()

        value = float(m.group(1).replace(",", "."))
        unit = _match_unit(m.group(2))
        if unit is None:
            if m.group(2):
                return None  # a word we don't know - refuse, don't guess
            # bare number: remember it, resolve after the loop
            if pending is not None:
                return None  # "4 5" is not a duration
            pending = value
            matched = True
            continue
        total += value * unit
        matched = True

    trailing = s[last_end:].strip(" ,;+&\t")
    if trailing and trailing not in ("and", "и"):
        return None
    if not matched:
        return None

    if pending is not None:
        # a lone number means minutes ("45"), but "1h 30" means 30 minutes too
        total += pending * 60
    if total <= 0 or total > MAX_SECONDS:
        return None
    return datetime.timedelta(seconds=round(total))


def _py_parse_when(text: str, now: datetime.datetime | None = None) -> datetime.datetime | None:
    """Absolute target time: "18:30", "tomorrow 9:00". None if not one."""
    if not text:
        return None
    now = now or datetime.datetime.now()
    s = text.strip().lower()

    # An explicit calendar date, which is exactly what the dialog's own
    # "Use Picker" button writes ("2026-08-10 11:00") — and which this
    # parser used to reject, so the timer answered "Not a time I understand"
    # to a string the timer itself had just produced.
    m = _DATE_ISO_RE.match(s)
    if m:
        try:
            day = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
        rest = s[m.end():].strip()
        if not rest:
            hour = minute = 0
        else:
            mt = _CLOCK_RE.match(rest)
            if not mt:
                return None
            hour, minute = int(mt.group(1)), int(mt.group(2))
            if hour > 23 or minute > 59:
                return None
        # No day_offset and no "already passed -> tomorrow" bump: a dated
        # moment is that moment, whether or not it is in the past.
        return datetime.datetime.combine(day, datetime.time(hour, minute))

    day_offset = 0
    for word in _TOMORROW:
        if s.startswith(word):
            day_offset = 1
            s = s[len(word):].strip()
            break
    else:
        for word in _TODAY:
            if s.startswith(word):
                s = s[len(word):].strip()
                break

    m = _CLOCK_RE.match(s)
    if not m:
        return None
    hour, minute = int(m.group(1)), int(m.group(2))
    if hour > 23 or minute > 59:
        return None

    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    target += datetime.timedelta(days=day_offset)
    # a bare time that already passed today means tomorrow
    if day_offset == 0 and target <= now:
        target += datetime.timedelta(days=1)
    return target


def resolve_target(text: str, now: datetime.datetime | None = None,
                   prefer_past: bool = False) -> datetime.datetime | None:
    """Turn whatever the user typed into an absolute moment.

    `prefer_past` is for anchors rather than deadlines: when someone says a
    usage window "started at 09:20" they mean the 09:20 that has already
    happened, and "5h" means five hours ago, not five hours from now.
    """
    now = now or datetime.datetime.now()
    when = parse_when(text, now)
    if when is not None:
        if prefer_past and when > now:
            when -= datetime.timedelta(days=1)
        return when
    delta = parse_duration(text)
    if delta is not None:
        return now - delta if prefer_past else now + delta
    return None


def _py_format_remaining(seconds: float, short: bool = False,
                         minutes: bool = False) -> str:
    """Human countdown: "4d 11h", "2h 05m", "45s", "now".

    ``minutes=True`` keeps the minute field whatever the magnitude, so a
    long timer reads "4d 11h 05m" rather than "4d" — it overrides ``short``,
    which exists to shrink the label in a dense header.
    """
    seconds = int(max(0, seconds))
    if seconds <= 0:
        return "now"
    d, rem = divmod(seconds, 24 * 3600)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d:
        if minutes:
            return f"{d}d {h}h {m:02d}m"
        return f"{d}d {h}h" if not short else f"{d}d"
    if h:
        return f"{h}h {m:02d}m" if not short or minutes else f"{h}h"
    if m:
        return f"{m}m {s:02d}s" if not short or minutes else f"{m}m"
    return f"{s}s"


def _native_text_ok(value) -> bool:
    if type(value) is not str:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def parse_duration(text: str) -> datetime.timedelta | None:
    """"4 days 11 hours" -> timedelta. None if nothing usable."""
    def native_secs(native):
        secs = native.duration_parse_duration_secs(text)
        return None if secs is None else datetime.timedelta(seconds=secs)

    return native_backend.dispatch(
        "duration.parse_duration",
        lambda: _py_parse_duration(text),
        native_secs,
        unsupported_reason=None
        if _native_text_ok(text) else "duration.text")


def parse_when(text: str, now: datetime.datetime | None = None) -> datetime.datetime | None:
    """Absolute target time: "18:30", "tomorrow 9:00". None if not one."""
    if not text:
        return None
    now = now or datetime.datetime.now()
    if now.tzinfo is not None:
        # Aware `now`: the scalar boundary carries naive fields only;
        # stay on the canon (its replace/+timedelta keeps tzinfo).
        return native_backend.dispatch(
            "duration.parse_when",
            lambda: _py_parse_when(text, now),
            lambda native: _py_parse_when(text, now),
            unsupported_reason="duration.now_tz")
    now_parts = (now.year, now.month, now.day, now.hour, now.minute, now.second)

    def native_parts(native):
        parts = native.duration_parse_when_parts(text, now_parts)
        if parts is None:
            return None
        y, mo, d, h, mi, sec = parts
        return datetime.datetime(y, mo, d, h, mi, sec)

    return native_backend.dispatch(
        "duration.parse_when",
        lambda: _py_parse_when(text, now),
        native_parts,
        unsupported_reason=None
        if _native_text_ok(text) else "duration.text")


def format_remaining(seconds: float, short: bool = False,
                     minutes: bool = False) -> str:
    """Human countdown: "4d 11h", "2h 05m", "45s", "now".

    ``minutes=True`` keeps the minute field whatever the magnitude, so a
    long timer reads "4d 11h 05m" rather than "4d" — it overrides ``short``,
    which exists to shrink the label in a dense header.
    """
    # Adoption Policy 2.0 (T-1598): measured public speedup 0.668x
    # (rust/migration/reports/duration_bench.json) — the crossing costs
    # more than the divmod chain it replaces. Python-intentional; the
    # Rust kernel remains covered by direct-export parity.
    return native_backend.dispatch_to_python(
        "duration.format_remaining",
        lambda: _py_format_remaining(seconds, short, minutes),
        "adoption.python_intentional:format_remaining_0.668x")


# Ready-made choices for the dropdown, so nobody has to type at all.
PRESETS: list[tuple[str, str]] = [
    ("5 minutes", "5m"),
    ("15 minutes", "15m"),
    ("30 minutes", "30m"),
    ("1 hour", "1h"),
    ("2 hours", "2h"),
    ("4 hours", "4h"),
    ("5 hours", "5h"),
    ("8 hours", "8h"),
    ("12 hours", "12h"),
    ("1 day", "1d"),
    ("2 days", "2d"),
    ("4 days 11 hours", "4d 11h"),
    ("1 week", "1w"),
]
