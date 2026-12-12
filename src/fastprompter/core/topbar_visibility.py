"""Versioned, deterministic responsive policy for the main top bar.

Toolbar order and responsive visibility are deliberately separate settings.
This module contains no Qt code, so validation, migration and range selection
can be tested without constructing the application window.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass

from fastprompter.core import native_backend

VERSION = 1
RANGE_IDS = ("wide", "medium", "narrow", "ultra")
RULES = frozenset({"show", "auto", "hide"})
DETAILS = frozenset({"full", "compact"})


@dataclass(frozen=True)
class TopbarItem:
    token: str
    label: str
    group: str
    priority: int = 50
    configurable: bool = True
    action: bool = True
    compact: bool = False


def _item(token, label, group, priority=50, *, configurable=True,
          action=True, compact=False):
    return TopbarItem(token, label, group, priority, configurable, action, compact)


# Stable English labels are translated only at presentation time. Persistent
# identity is always ``token``.
TOPBAR_ITEMS = (
    _item("btn_sidebar_toggle", "Sidebar", "Access", 1000,
          configurable=False),
    _item("btn_settings_toggle", "Settings", "Access", 1000,
          configurable=False),
    _item("btn_pin_top", "Always on top", "Window", 55),
    _item("btn_line_nums", "Line numbers", "Editor", 45),
    _item("cat_combo", "Project list", "Projects", 100, action=False),
    _item("cat_numbox", "Project number tabs", "Projects", 100, action=False),
    _item("btn_new", "New", "Projects", 120),
    _item("btn_save", "Save", "Projects", 115),
    _item("btn_home", "Go to start", "Navigation", 35),
    _item("btn_end", "Go to end", "Navigation", 35),
    _item("btn_trash", "Trash", "Projects", 42),
    _item("btn_toggle_search", "Search", "Navigation", 48),
    _item("btn_toggle_snippets", "Snippets", "Projects", 46),
    _item("btn_arc_snip", "Archive current", "Projects", 38),
    _item("btn_toggle_archive", "Archive", "Projects", 38),
    _item("btn_project_folder", "Project folder", "Projects", 52),
    _item("btn_code_run", "Run code", "Projects", 54),
    _item("btn_project_run", "Run project", "Projects", 52),
    _item("btn_files", "Files", "Projects", 50),
    _item("btn_vision", "View mode", "Editor", 40),
    _item("btn_bold", "Bold", "Formatting", 30),
    _item("btn_italic", "Italic", "Formatting", 30),
    _item("btn_under", "Underline", "Formatting", 24),
    _item("btn_strike", "Strikethrough", "Formatting", 22),
    _item("btn_header", "Header", "Formatting", 34),
    _item("btn_quote", "Quote", "Formatting", 28),
    _item("btn_align_left", "Align left", "Formatting", 18),
    _item("btn_align_center", "Align center", "Formatting", 18),
    _item("btn_align_right", "Align right", "Formatting", 18),
    _item("btn_clear_fmt", "Clear formatting", "Formatting", 16),
    _item("btn_add_line", "Insert divider", "Editor", 26),
    _item("btn_bullet_toggle", "Bullets", "Formatting", 28),
    _item("btn_copy", "Copy all", "Editor", 32),
    _item("btn_clear", "Clear text", "Editor", 25),
    _item("analog_clock", "Analog clock", "Status", 96, action=False),
    _item("lbl_date", "Digital date and time", "Status", 98,
          action=False, compact=True),
    _item("lbl_timer", "Timer countdown", "Status", 90, action=False),
    _item("limit_gauges", "AI limit gauges", "Status", 94, action=False),
    _item("lbl_limit_timer", "AI reset countdown", "Status", 95, action=False),
    _item("_counter_sep", "Counter separator", "Status", 10,
          configurable=False, action=False),
    _item("lbl_line_count", "Line counter", "Status", 97, action=False),
    _item("lbl_token_count", "Token estimate", "Status", 72, action=False),
    _item("btn_settings_toggle_right", "Settings (right)", "Access", 60),
    _item("btn_help", "Help", "Access", 44),
    _item("btn_toolbar_reset", "Reset toolbar order", "Access", 1000,
          configurable=False),
    _item("btn_overflow", "More", "Access", 999,
          configurable=False),
)

ITEM_BY_TOKEN = {item.token: item for item in TOPBAR_ITEMS}


def _default_rule(item: TopbarItem, range_id: str) -> str:
    if not item.configurable:
        return "show"
    if range_id == "wide":
        return "show"
    if range_id == "medium":
        # Important information and project creation stay requested; compact
        # editor affordances yield deterministically if metrics demand it.
        return "show" if item.priority >= 90 else "auto"
    # At genuinely small widths physics decides among AUTO items by priority.
    # They remain recoverable in overflow when they are actions.
    return "show" if item.token in {"btn_new", "btn_save"} else "auto"


def _py_default_topbar_visibility() -> dict:
    items = {}
    for item in TOPBAR_ITEMS:
        row = {rid: _default_rule(item, rid) for rid in RANGE_IDS}
        row["priority"] = item.priority
        if item.compact:
            row["detail"] = {
                "wide": "full", "medium": "full",
                "narrow": "full", "ultra": "compact",
            }
        items[item.token] = row
    return {
        "version": VERSION,
        "breakpoints": [
            {"id": "ultra", "min": 0, "max": 599},
            {"id": "narrow", "min": 600, "max": 899},
            {"id": "medium", "min": 900, "max": 1279},
            {"id": "wide", "min": 1280, "max": None},
        ],
        "items": items,
    }


def _hashable_key(value):
    """Dict keys must be hashable; unhashable breakpoint ids are simply
    not lookup keys (an unhashable ``id`` can never equal a range id)."""
    try:
        hash(value)
    except TypeError:
        return None
    return value


def _membership(value, allowed) -> bool:
    """``value in allowed`` without raising on unhashable values."""
    if not isinstance(value, str):
        return False
    return value in allowed


def _py_valid_breakpoints(raw) -> list[dict]:
    defaults = _py_default_topbar_visibility()["breakpoints"]
    if not isinstance(raw, list):
        return defaults
    by_id = {}
    for entry in raw:
        if isinstance(entry, dict):
            key = _hashable_key(entry.get("id"))
            if key is not None:
                by_id[key] = entry
    try:
        narrow = int(by_id["narrow"]["min"])
        medium = int(by_id["medium"]["min"])
        wide = int(by_id["wide"]["min"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return defaults
    if not (200 <= narrow < medium < wide <= 10000):
        return defaults
    return [
        {"id": "ultra", "min": 0, "max": narrow - 1},
        {"id": "narrow", "min": narrow, "max": medium - 1},
        {"id": "medium", "min": medium, "max": wide - 1},
        {"id": "wide", "min": wide, "max": None},
    ]


def _py_normalize_topbar_visibility(raw) -> dict:
    """Merge valid user values over defaults; malformed data heals closed."""
    result = _py_default_topbar_visibility()
    if not isinstance(raw, dict) or raw.get("version") != VERSION:
        return result
    result["breakpoints"] = _py_valid_breakpoints(raw.get("breakpoints"))
    rows = raw.get("items")
    if not isinstance(rows, dict):
        return result
    for token, default_row in result["items"].items():
        incoming = rows.get(token)
        if not isinstance(incoming, dict):
            continue
        item = ITEM_BY_TOKEN[token]
        if item.configurable:
            for rid in RANGE_IDS:
                rule = incoming.get(rid)
                if _membership(rule, RULES):
                    default_row[rid] = rule
            try:
                default_row["priority"] = max(0, min(1000, int(
                    incoming.get("priority", default_row["priority"]))))
            except (TypeError, ValueError, OverflowError):
                pass
        if item.compact and isinstance(incoming.get("detail"), dict):
            for rid in RANGE_IDS:
                detail = incoming["detail"].get(rid)
                if _membership(detail, DETAILS):
                    default_row["detail"][rid] = detail
    return result


def _py_range_for_width(config: dict, effective_width: float) -> str:
    cfg = _py_normalize_topbar_visibility(config)
    try:
        width = max(0.0, float(effective_width))
    except (TypeError, ValueError, OverflowError):
        width = 0.0
    for entry in cfg["breakpoints"]:
        upper = entry["max"]
        if width >= entry["min"] and (upper is None or width <= upper):
            return entry["id"]
    return "ultra"


def _py_requested_tokens(config: dict, effective_width: float,
                         semantic: dict[str, bool]) -> tuple[str, dict[str, str]]:
    """Return active range and semantic+policy requested rules from scratch."""
    cfg = _py_normalize_topbar_visibility(config)
    rid = _py_range_for_width(cfg, effective_width)
    requested = {}
    for item in TOPBAR_ITEMS:
        if item.token == "btn_overflow":
            continue
        if semantic.get(item.token, True):
            rule = cfg["items"][item.token][rid]
            if rule != "hide":
                requested[item.token] = rule
    return rid, requested


def _native_text_ok(value) -> bool:
    if type(value) is not str:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def _classify_int(value):
    """(code, value): 0=Ok value, 1=Heal, 2=Overflow.

    Overflow covers non-finite floats AND ints too large for the i64
    boundary (a finite huge int must still classify, then clamp/heal
    exactly like the canon's unbounded int). The canon heals both
    (T-1594), so code 2 must never mean "raise" any more.
    """
    try:
        return 0, int(value)
    except OverflowError:
        return 2, 0
    except (TypeError, ValueError):
        return 1, 0


def _classify_width(value) -> float:
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError, OverflowError):
        return 0.0


def _bp_list(narrow, medium, wide):
    return [
        {"id": "ultra", "min": 0, "max": narrow - 1},
        {"id": "narrow", "min": narrow, "max": medium - 1},
        {"id": "medium", "min": medium, "max": wide - 1},
        {"id": "wide", "min": wide, "max": None},
    ]


def _rows_from_native(native_rows):
    items = {}
    for token, wide, medium, narrow, ultra, priority, detail in native_rows:
        row = {"wide": wide, "medium": medium, "narrow": narrow,
               "ultra": ultra, "priority": priority}
        if detail is not None:
            row["detail"] = {"wide": detail[0], "medium": detail[1],
                             "narrow": detail[2], "ultra": detail[3]}
        items[token] = row
    return items


def default_topbar_visibility() -> dict:
    # Adoption Policy 2.0 (T-1598): fresh bench 2026-12-12 measured the
    # public default path at 0.658x (topbar_bench.json) — rebuilding
    # 46 nested rows across the crossing costs more than the pure
    # Python table build. Python-intentional; normalize/requested/
    # range keep their measured-positive dispatch (1.15x/1.51x/1.43x).
    # The version-gate arm in normalize() therefore also answers from
    # the canon in rust modes — python-intentional in EVERY mode incl.
    # strict_rust (XI §4); never counted as native coverage.
    return native_backend.dispatch_to_python(
        "topbar_visibility.default",
        lambda: _py_default_topbar_visibility(),
        "adoption.python_intentional:default_0.658x")


def normalize_topbar_visibility(raw) -> dict:
    """Merge valid user values over defaults; malformed data heals closed."""
    if not isinstance(raw, dict) or raw.get("version") != VERSION:
        # Version gate short-circuits to defaults before any native
        # work in the canon; answer via the python-intentional default
        # arm (XI §4: deliberate Python routing, honest counters).
        return default_topbar_visibility()

    # Classify breakpoints exactly like the canon's int() calls.
    # Overflow (non-finite) heals to the defaults in both the canon and
    # Rust (T-1594): the wrapper passes bp_overflow=False with the three
    # values unset, and Rust heal_breakpoints returns the defaults.
    bp_overflow = False
    bp_vals = [None, None, None]
    bp_raw = raw.get("breakpoints")
    if isinstance(bp_raw, list):
        by_id = {}
        for entry in bp_raw:
            if isinstance(entry, dict):
                key = _hashable_key(entry.get("id"))
                if key is not None:
                    by_id[key] = entry
        for slot, rid in enumerate(("narrow", "medium", "wide")):
            entry = by_id.get(rid)
            if not isinstance(entry, dict) or "min" not in entry:
                continue
            code, val = _classify_int(entry["min"])
            if code == 2:
                bp_vals = [None, None, None]
                break
            elif code == 0:
                bp_vals[slot] = val

    rows_in = raw.get("items")
    # Always len(TOPBAR_ITEMS) entries: absent/non-dict rows are None
    # (heal to default); native_normalize zips strict.
    incoming = [None] * len(TOPBAR_ITEMS)
    if isinstance(rows_in, dict):
        for slot, item in enumerate(TOPBAR_ITEMS):
            inc = rows_in.get(item.token)
            if not isinstance(inc, dict):
                continue
            rules = []
            for rid in RANGE_IDS:
                rule = inc.get(rid)
                rules.append(rule if isinstance(rule, str) else None)
            pcode, pval = _classify_int(inc.get("priority",
                                                 item.priority))
            if pcode == 0 and not (-(10 ** 18) <= pval <= 10 ** 18):
                # Finite but outside the i64 boundary: the canon clamps
                # to [0, 1000]; classify as overflow so BOTH seats heal
                # (canon clamps, Rust keeps the default).
                pcode, pval = 2, 0
            detail = None
            det = inc.get("detail")
            if isinstance(det, dict):
                detail = tuple(
                    det.get(rid) if isinstance(det.get(rid), str) else None
                    for rid in RANGE_IDS)
            incoming[slot] = (tuple(rules), pcode, pval, detail)

    def native_normalize(native):
        healed_bp = native.topbar_heal_breakpoints(
            bp_vals[0], bp_vals[1], bp_vals[2], bp_overflow)
        if healed_bp is None:
            # Unreachable under the shipped binding (overflow always
            # arrives pre-healed above); keep the canon as the seat.
            return _py_normalize_topbar_visibility(raw)
        rows = []
        for item, inc in zip(TOPBAR_ITEMS, incoming, strict=True):
            if inc is None:
                continue
            (rules, pcode, pval, detail) = inc
            healed = native.topbar_heal_row(
                item.token, *rules, pcode, pval, detail)
            if healed is None:
                # Priority overflow on a configurable item heals: the
                # canon keeps the default priority (T-1594) — answer
                # from the canon rather than raising.
                return _py_normalize_topbar_visibility(raw)
            rows.append((item.token, healed))
        items = {}
        defaults = native.topbar_defaults()[1]
        default_items = _rows_from_native(defaults)
        for token, row in default_items.items():
            items[token] = row
        for token, healed in rows:
            wide, medium, narrow_r, ultra, priority, detail = healed
            row = items[token]
            row.update({"wide": wide, "medium": medium,
                        "narrow": narrow_r, "ultra": ultra,
                        "priority": priority})
            if detail is not None and "detail" in row:
                row["detail"] = {"wide": detail[0], "medium": detail[1],
                                 "narrow": detail[2], "ultra": detail[3]}
        return {"version": VERSION,
                "breakpoints": _bp_list(*healed_bp),
                "items": items}

    supported = not bp_overflow and all(
        inc is None or all(
            r is None or _native_text_ok(r) for r in inc[0])
        and (inc[3] is None or all(
            d is None or _native_text_ok(d) for d in inc[3]))
        for inc in incoming)
    return native_backend.dispatch(
        "topbar_visibility.normalize",
        lambda: _py_normalize_topbar_visibility(raw),
        native_normalize,
        unsupported_reason=None if supported else "topbar.raw")


def range_for_width(config: dict, effective_width: float) -> str:
    cfg = normalize_topbar_visibility(config)
    (narrow, medium, wide) = _bp_mins(cfg)
    width = _classify_width(effective_width)
    return native_backend.dispatch(
        "topbar_visibility.range_for_width",
        lambda: _py_range_for_width(config, effective_width),
        lambda native: native.topbar_range_for_width(
            narrow, medium, wide, width))


def _bp_mins(cfg):
    by_id = {e["id"]: e["min"] for e in cfg["breakpoints"]}
    return by_id["narrow"], by_id["medium"], by_id["wide"]


def requested_tokens(config: dict, effective_width: float,
                     semantic: dict[str, bool]) -> tuple[str, dict[str, str]]:
    """Return active range and semantic+policy requested rules from scratch."""
    if not isinstance(semantic, dict):
        return native_backend.dispatch(
            "topbar_visibility.requested",
            lambda: _py_requested_tokens(config, effective_width, semantic),
            lambda native: _py_requested_tokens(
                config, effective_width, semantic),
            unsupported_reason="topbar.semantic")
    cfg = normalize_topbar_visibility(config)
    (narrow, medium, wide) = _bp_mins(cfg)
    width = _classify_width(effective_width)
    rows = []
    for item in TOPBAR_ITEMS:
        row = cfg["items"][item.token]
        detail = row.get("detail")
        rows.append((
            row["wide"], row["medium"], row["narrow"], row["ultra"],
            row["priority"],
            (detail["wide"], detail["medium"], detail["narrow"],
             detail["ultra"]) if detail is not None else None))
    mask = [(item.token, bool(semantic.get(item.token, True)))
            for item in TOPBAR_ITEMS]

    def native_requested(native):
        rid = native.topbar_range_for_width(narrow, medium, wide, width)
        got = native.topbar_requested(rid, rows, mask)
        return rid, dict(got)

    supported = all(_native_text_ok(v) for row in rows for v in row[:4]) \
        and all(_native_text_ok(t) for t, _ in mask)
    return native_backend.dispatch(
        "topbar_visibility.requested",
        lambda: _py_requested_tokens(config, effective_width, semantic),
        native_requested,
        unsupported_reason=None if supported else "topbar.raw")


def clone_config(config: dict) -> dict:
    return copy.deepcopy(normalize_topbar_visibility(config))
