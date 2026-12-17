import copy
import itertools
import json
import os
import re
import sqlite3
import threading
import time

from fastprompter.core.default_profile import DEFAULT_PROFILE
from fastprompter.core.logging import logger
from fastprompter.utils.path_safety import unique_temp_path
from fastprompter.utils.paths import get_db_path, sqlite_read_uri

#: One canonical choice for how a pasted text-file path lands. The editor,
#: the settings combo, the settings loader/migration and the default-baking
#: tool all resolve through ``normalize_text_file_paste_style`` so a malformed
#: persisted value cannot mean "content" in one surface and "path" in another.
TEXT_FILE_PASTE_STYLES = ("content", "path")
TEXT_FILE_PASTE_DEFAULT = "path"


def normalize_text_file_paste_style(value) -> str:
    """The supported paste style, or the documented ``path`` fallback."""
    return value if isinstance(value, str) and \
        value in TEXT_FILE_PASTE_STYLES else TEXT_FILE_PASTE_DEFAULT


def coerce_int_setting(value, default: int = 0) -> int:
    """A persisted numeric setting as int, or its default for a non-number.

    Settings are written with ``str()`` and profile JSON can arrive without the
    SQL load-time coercion, so a caller that compares or indexes the raw value
    must not assume it is already an int (T-1558: a string ``last_tab_idx``
    crashed window initialisation with ``'<' not supported between int and
    str``).
    """
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


# Settings whose value is a list or a dict and must therefore be written as
# JSON. Everything else goes through str(), and a dict written that way comes
# back with single quotes — not valid JSON, so it reloads as a raw string and
# the setting is silently lost. That is what happened to `silo_type_all`: a
# silo's Table/Kanban type never survived a restart.
#
# This lived inline in TWO places, and they had already drifted apart
# (`window_presets` was in one of them only), which is how a key gets missed.
# One tuple now, used by both.
_JSON_SETTINGS = (
    "cats_order", "custom_colors", "timers",
    "silo_last_edited", "silo_last_edited_all",
    "pinned_silos", "pinned_silos_all",
    "silo_ticked", "silo_ticked_all",
    "silo_selected", "silo_selected_all",
    "silo_children", "silo_children_all",
    "silo_collapsed", "silo_collapsed_all",
    "silo_colors", "silo_colors_all",
    "silo_folders", "silo_folders_all",
    "archive_silo_folders", "archive_silo_folders_all",
    "silo_project_paths", "silo_project_paths_all",
    "archive_project_paths", "archive_project_paths_all",
    "silo_gaps", "silo_gaps_all", "silo_gap_names", "silo_gap_names_all",
    "silo_view_state_all", "silo_type_all", "silo_session_all",
    "productivity_timer",
    # {event: {file, enabled, volume}} — a dict, so it MUST be here. Written
    # with str() it comes back single-quoted, json.loads rejects it, and the
    # whole sound panel silently forgets every choice on restart (the exact
    # way silo_type_all was lost, H-653).
    "sound_events", "saved_sound_mappings",
    # Same trap, three more keys that were written with str(): silo_types is
    # the per-category dict behind silo_type_all, saved_sound_mappings is what
    # the CS-style toggle restores from, watcher_skills_extra is a list of
    # dicts (a list survives str() only while its ELEMENTS do — dicts do not),
    "silo_types", "custom_font_paths",
    "folder_trash_log", "hidden_categories", "window_presets",
    # {logical category: physical filesystem component} — a dict, so it MUST
    # be here or a str() write would reload it as a single-quoted string and
    # every category would be re-allocated a new physical folder.
    "category_file_dirs",
    # Sync-Project + per-silo file links: per-category dicts (config,
    # slot->file maps) and the user typecheck dictionary (a list).
    "project_sync", "project_sync_all",
    "project_sync_map", "project_sync_map_all",
    "silo_links", "silo_links_all",
    # Per-silo pack-with-options defaults (latest comment above), plus the
    # durable journal of a bundle whose metadata commit failed mid-way. A
    # dict; without JSON round-trip it reloads as a single-quoted string and
    # the retry journal is silently lost.
    "silo_bundle_meta_retry",
    # CORE-003: the pack-coverage ledger ({silo: [events]}). Without a JSON
    # codec it round-trips as one str() blob and CoverageStore.from_dict
    # sees a string instead of a dict.
    "silo_pack_coverage",
    "typo_user_words",
    # CORE-008: Temp Timer configuration is a dict. Without this it is written
    # with str() and reloads as a single-quoted string, discarding the user's
    # customisation on restart/profile reload.
    "temp_timer_settings",
    # CORE-006: the exact trashed-text -> File-Container folder association
    # (md basename -> folder name). A dict; without this it round-trips as a
    # single-quoted string and the restore-time linkage is lost.
    "trash_text_folder",
    # CORE-002: durable trash-restore idempotency markers (md basename -> True).
    # A dict; must round-trip as JSON or the post-commit consumed marker
    # reloads as a single-quoted string and TrashDialog crashes on .get().
    "trash_consumed",
    "sound_quick_bar",
    "interval_notifs",
    "limit_gauges_hidden_accounts",
    "limit_gauges_account_labels", "limit_gauges_account_names",
    "limit_gauges_account_order",
    "limit_notifications", "limit_notification_state",
    # Per-role AI-limit colour overrides (ui/limit_colors.py). A dict, so it
    # must round-trip as JSON or every override reloads as one str() blob and
    # the palette silently falls back to the theme.
    "limit_colors", "topbar_visibility",
    # Splitter geometries are lists in the shipped profile (and the live DB
    # stores them as JSON arrays), so they must round-trip as JSON, not str().
    "splitter_sizes", "splitter_sizes_left", "splitter_sizes_right",
    # T-1409: silo_id -> {canonical media path: first-seen epoch}. The Added
    # column's primary authority; without JSON round-trip every record reloads
    # as one str() blob and the column falls back to filesystem timestamps.
    "silo_media_first_seen",
    # T-1409: remembered Pack-with-options defaults, keyed by silo_id. The
    # per-file checkbox state is deliberately NOT stored here.
    "silo_bundle_defaults",
    # T-1411: per-silo persistent bundle history and fast hash cache.
    "silo_bundle_history",
    # T-1466: user-defined default table layout template. A dict, must
    # round-trip as JSON or the saved layout reloads as one str() blob.
    "table_default_layout",
    # T-1466 Duo/Quadro workspace layout: mode, pane assignments (stable
    # silo ids), split ratios. A dict, so it must round-trip as JSON or the
    # restored workspace silently reverts to Single mode.
    "workspace_layout_v1",
    # Profile-scoped unresolved workspace conflicts. The text and stable Silo
    # identity must survive restart even when every view document is released.
    "workspace_pending_conflicts",
    # File Container chest: {folder_key: {filename: slot_index}}. Sparse, stable
    # per-folder slot positions. Without JSON/codec, str(dict) round-trips as a
    # string and file_container._chest_saved_slots() crashes on .get() (P1).
    "silo_chest_order",
)

# Never stored in the settings table: they have tables of their own.
_SETTINGS_SKIP = ("categories", "temp_presets_all", "archive_temp_presets_all",
                  "temp_presets", "archive_temp_presets")

# CORE-003: settings keys of REMOVED subsystems. The loader ignores them and
# init_db deletes any row that still carries one, so a pre-CUT profile cannot
# keep feeding retired state (silo slot identity included) back into the app.
# Nothing may re-add a key here to the live data dict — the encoder would then
# write it straight back.
_RETIRED_SETTINGS = frozenset((
    "watcher_skills_extra", "watcher_queues", "watcher_queues_all",
))

# Every per-CATEGORY store. rename_category / del_category (main.py) move or
# delete the whole set in lockstep; a store left off this list keeps its data
# under the OLD project name after a rename, or leaves an orphan behind after
# a delete. Lives here (Qt-free) so the invariant test can assert it covers
# every live *_all key (T-758).
_PER_CATEGORY_STATE_KEYS = (
    "temp_presets_all", "archive_temp_presets_all",
    "pinned_silos_all", "silo_ticked_all", "silo_children_all",
    "silo_selected_all",
    "silo_collapsed_all", "silo_colors_all", "silo_folders_all",
    "archive_silo_folders_all", "silo_last_edited_all",
    "silo_project_paths_all", "archive_project_paths_all",
    "silo_gaps_all", "silo_gap_names_all",
    "silo_type_all", "silo_session_all", "silo_view_state_all",
    "project_sync_all", "project_sync_map_all", "silo_links_all",
)

# Flat active-category alias -> the _all store it aliases. ONE source of
# truth for rebinding: every category switch binds exactly this set, so a
# store left off here (or a rebinding hand-written elsewhere) is a drift bug.
# `silo_last_edited_all` is deliberately absent: its live alias is the
# instance attribute `self.silo_last_edited`, not a data key.
_PER_CATEGORY_ALIASES = (
    ("temp_presets", "temp_presets_all"),
    ("archive_temp_presets", "archive_temp_presets_all"),
    ("pinned_silos", "pinned_silos_all"),
    ("silo_ticked", "silo_ticked_all"),
    ("silo_selected", "silo_selected_all"),
    ("silo_children", "silo_children_all"),
    ("silo_collapsed", "silo_collapsed_all"),
    ("silo_colors", "silo_colors_all"),
    ("silo_gaps", "silo_gaps_all"),
    ("silo_gap_names", "silo_gap_names_all"),
    ("silo_folders", "silo_folders_all"),
    ("archive_silo_folders", "archive_silo_folders_all"),
    ("silo_project_paths", "silo_project_paths_all"),
    ("archive_project_paths", "archive_project_paths_all"),
    ("silo_types", "silo_type_all"),
    ("project_sync", "project_sync_all"),
    ("project_sync_map", "project_sync_map_all"),
    ("silo_links", "silo_links_all"),
)

# The natural empty value for a category's per-category store.
_ALIAS_EMPTY = {
    "temp_presets": [""] * 10,
    "archive_temp_presets": [],
    "pinned_silos": [],
    "silo_ticked": [],
    "silo_selected": [],
    "silo_collapsed": [],
    "silo_gaps": [],
    "silo_gap_names": {},
}

# T-1222: slot-owned per-category stores that can PROVE a silo exists even
# when its SQLite row is missing (every DB written before empty rows became
# persisted state carries only non-empty temp rows). Grouped by index space;
# the entry shapes mirror the _SILO_INDEX_STATE registry in main.py:
#   list stores  -> [idx, ...]
#   dict stores  -> {"idx": value}          (str/int slot keys)
#   children map -> {"idx": [kid, ...]}     (both sides are slots)
# The highest owned index + 1 is the minimum structural extent for the
# category. Used ONLY to extend a too-short list on load — never to shrink.
_NORMAL_EXTENT_KEYS = (
    "silo_gaps_all", "silo_gap_names_all",
    "pinned_silos_all", "silo_ticked_all", "silo_selected_all",
    "silo_collapsed_all", "silo_children_all", "silo_last_edited_all",
    "silo_colors_all", "silo_folders_all", "silo_project_paths_all",
    "silo_type_all", "silo_links_all", "project_sync_map_all",
)
# T-1222: silo_session_all is deliberately NOT an extent source. Its "slot"
# records where the user LAST WAS, and it is not a member of the
# _SILO_INDEX_STATE deletion/remap registry, so it can stay stale after
# trailing silos are intentionally deleted — treating it as structural
# evidence would resurrect deleted silos. Only slot-OWNED stores whose
# lifecycle is coupled to real silo existence may extend an extent.
_ARCHIVE_EXTENT_KEYS = ("archive_silo_folders_all", "archive_project_paths_all")


def _required_structural_extents(data, is_archive=False):
    """{category: minimum silo count} proven by persisted slot-owned
    metadata (T-1222).

    Fail closed on malformed values: only a valid integer index 0..99 may
    extend an extent. Absence of metadata never shrinks anything, and two
    distinct slots are never merged — the result is a lower bound only."""
    extents = {}

    def _bump(cat, idx):
        # bool is an int subclass; a True anchor is corruption, not slot 1
        if isinstance(idx, bool) or not isinstance(idx, int):
            return
        if 0 <= idx < 100:
            extents[cat] = max(extents.get(cat, 0), idx + 1)

    keys = _ARCHIVE_EXTENT_KEYS if is_archive else _NORMAL_EXTENT_KEYS
    for key in keys:
        store = data.get(key)
        if not isinstance(store, dict):
            continue
        for cat, entries in store.items():
            if isinstance(entries, list):
                for idx in entries:
                    _bump(cat, idx)
            elif isinstance(entries, dict):
                for k, v in entries.items():
                    try:
                        _bump(cat, int(k))
                    except (TypeError, ValueError):
                        continue
                    if isinstance(v, (list, tuple)):
                        for kid in v:
                            _bump(cat, kid)
    # silo_view_state_all keys both index spaces: "s<idx>" / "a<idx>"
    view = data.get("silo_view_state_all")
    if isinstance(view, dict):
        prefix = "a" if is_archive else "s"
        for cat, entries in view.items():
            if not isinstance(entries, dict):
                continue
            for k in entries:
                if (isinstance(k, str) and k.startswith(prefix)
                        and k[len(prefix):].isdigit()):
                    _bump(cat, int(k[len(prefix):]))
    return extents


def _recover_structural_extents(data):
    """Extend each category's silo lists to the extent its slot-owned
    metadata proves (T-1222). Never shrinks, never merges, capped at 100.

    Returns (temp_repaired, arc_repaired): True when a list grew. The caller
    must then mark the domain dirty so the next save writes the recovered
    empty rows explicitly — permanently repairing the DB."""
    repaired = []
    for is_archive, key in ((False, "temp_presets_all"),
                            (True, "archive_temp_presets_all")):
        fixed = False
        store = data.get(key)
        if not isinstance(store, dict):
            repaired.append(False)
            continue
        for cat, need in _required_structural_extents(data, is_archive).items():
            slots = store.get(cat)
            if isinstance(slots, list) and len(slots) < need:
                slots.extend([""] * (need - len(slots)))
                fixed = True
        repaired.append(fixed)
    return tuple(repaired)

# ONE decode codec contract per structured persisted key (P1-15):
# ``{key: (expected_top_level_type, correct_default, legacy_ast)}``.
#
# * ``expected`` — the ONLY top-level type a decoded value may have.
#   Syntactically valid JSON of the wrong type is REJECTED (folder_trash_log
#   is a list of (original, trashed) pairs; a dict would make every consumer
#   unpack a string and raise mid-restore) and the correct default is adopted
#   as a deep copy, so no two adoptions can ever share mutable state.
# * ``legacy_ast`` — rows written by old builds with str(dict)/str(list)
#   (single quotes, not JSON) additionally try ast.literal_eval, then fall
#   back to the default.
#
# Every key in the write-side ``_JSON_SETTINGS`` tuple MUST have exactly one
# entry here (an invariant test pins the two sets equal) — one codec truth,
# never duplicated per branch.
_STRUCTURED_CODECS = {
    "cats_order": (list, ["Code", "Text", "Misc"], False),
    "custom_colors": (dict, {}, True),
    "timers": (list, [], False),
    "silo_last_edited": (dict, {}, False),
    "silo_last_edited_all": (dict, {}, False),
    "pinned_silos": (list, [], False),
    "pinned_silos_all": (dict, {}, False),
    "silo_ticked": (list, [], False),
    "silo_ticked_all": (dict, {}, False),
    "silo_selected": (list, [], False),
    "silo_selected_all": (dict, {}, False),
    "silo_children": (dict, {}, False),
    "silo_children_all": (dict, {}, False),
    "silo_collapsed": (list, [], False),
    "silo_collapsed_all": (dict, {}, False),
    "silo_colors": (dict, {}, False),
    "silo_colors_all": (dict, {}, False),
    "silo_folders": (dict, {}, False),
    "silo_folders_all": (dict, {}, False),
    "archive_silo_folders": (dict, {}, False),
    "archive_silo_folders_all": (dict, {}, False),
    "silo_project_paths": (dict, {}, False),
    "silo_project_paths_all": (dict, {}, False),
    "archive_project_paths": (dict, {}, False),
    "archive_project_paths_all": (dict, {}, False),
    "silo_gaps": (list, [], True),
    "silo_gaps_all": (dict, {}, True),
    "silo_gap_names": (dict, {}, False),
    "silo_gap_names_all": (dict, {}, False),
    "silo_view_state_all": (dict, {}, False),
    "silo_type_all": (dict, {}, False),
    "silo_session_all": (dict, {}, False),
    "productivity_timer": (dict, {}, True),
    "sound_events": (dict, {}, False),
    "saved_sound_mappings": (dict, {}, True),
    "silo_types": (dict, {}, True),
    "custom_font_paths": (list, [], True),
    "folder_trash_log": (list, [], False),
    "hidden_categories": (list, [], False),
    "window_presets": (list, [], False),
    "category_file_dirs": (dict, {}, False),
    "project_sync": (dict, {}, False),
    "project_sync_all": (dict, {}, False),
    "project_sync_map": (dict, {}, False),
    "project_sync_map_all": (dict, {}, False),
    "silo_links": (dict, {}, False),
    "silo_links_all": (dict, {}, False),
    # The durable bundle-metadata retry journal: silo_id -> {stage, at, ...}.
    # A dict; without a structured codec it is written with str() and reloads
    # as a single-quoted string, so the journal is lost on every restart.
    "silo_bundle_meta_retry": (dict, {}, True),
    # CORE-003: pack-coverage ledger, dict silo_id -> event list. Must
    # round-trip as JSON or CoverageStore.from_dict receives a string.
    "silo_pack_coverage": (dict, {}, True),
    "typo_user_words": (list, [], False),
    # CORE-008: Temp Timer settings — a dict. legacy_ast=True so the 0.8.52
    # rows written as Python str(dict) (single-quoted) recover via
    # ast.literal_eval; a clean save then rewrites canonical JSON. Malformed or
    # wrong-type rows fall closed to {} without evaluation.
    "temp_timer_settings": (dict, {}, True),
    # CORE-006: trashed-text -> folder association. A dict keyed by trashed
    # .md basename; legacy_ast for safety, default {} on any failure.
    "trash_text_folder": (dict, {}, True),
    "limit_gauges_hidden_accounts": (list, [], False),
    "limit_gauges_account_labels": (dict, {}, False),
    "limit_gauges_account_names": (dict, {}, False),
    "limit_gauges_account_order": (list, [], False),
    "limit_notifications": (dict, {}, False),
    "limit_notification_state": (dict, {}, False),
    "limit_colors": (dict, {}, False),
    "topbar_visibility": (dict, {}, False),
    # Splitter geometries ship as lists (and live DBs store them as JSON
    # arrays), so they need canonical list codecs, not str() writes.
    "splitter_sizes": (list, [178, 1257], True),
    "splitter_sizes_left": (list, [], True),
    "splitter_sizes_right": (list, [], True),
    # CORE-002: durable trash-restore consumed markers. A dict keyed by .md
    # basename; legacy_ast so already-written single-quoted rows recover.
    "trash_consumed": (dict, {}, True),
    "sound_quick_bar": (list, [
        'file:newday.wav', 'file:tick_on.wav', 'file:tick_off.wav',
        'file:menu1.wav', 'file:chime_bell_ding1.wav', 'file:panel_open.wav',
        'file:pop.wav', 'file:click_soft.wav', 'file:timer_tick_pack.wav',
        'file:blip_b.wav'
    ], True),
    # Use the baked rule list for malformed/missing structured settings too;
    # a stale parallel four-rule codec used to disagree with fresh installs.
    "interval_notifs": (list, copy.deepcopy(
        DEFAULT_PROFILE.get("interval_notifs", [])), True),
    # T-1409 Pack Silo: silo_id -> {canonical media path: first-seen epoch}.
    # Record only -- nothing here owns or deletes media, so a wrong row costs a
    # worse sort, never data.
    "silo_media_first_seen": (dict, {}, True),
    # T-1409: the Shift+Click dialog's remembered choices (sort, destination,
    # portability, the two opt-ins). Never the per-file checkboxes.
    "silo_bundle_defaults": (dict, {}, True),
    # T-1411: per-silo managed bundle history and hash cache.
    "silo_bundle_history": (dict, {}, True),
    # T-1466: user-defined default table layout template for NEW tables.
    # Versioned dict: {version, columns, visible_rows, col_widths, row_heights,
    # manual_cols, manual_rows, word_wrap}. Global/profile scope — controls
    # NEW tables only; per-silo presentation is in silo_view_state_all.
    "table_default_layout": (dict, {}, True),
    # File Container chest: {folder_key: {filename: slot_index}}. Sparse, stable
    # slot positions per silo folder. legacy_ast=True so pre-fix rows written as
    # Python str(dict) (single quotes) recover via ast.literal_eval; a clean save
    # rewrites canonical JSON. Malformed/wrong-type rows fall to {} safely.
    "silo_chest_order": (dict, {}, True),
    # T-1466 Duo/Quadro workspace layout (ui/silo_workspace.py). Versioned
    # dict validated by normalize_layout(); malformed rows fall back to
    # Single mode per the migration contract, never raise.
    "workspace_layout_v1": (dict, {}, True),
    # Unresolved shared-view conflicts: silo_id -> base/local/remote text and
    # revision evidence. Malformed rows fail closed to an empty registry.
    "workspace_pending_conflicts": (dict, {}, False),
}


# String-list settings whose MEMBERS must all be strings. Other list codecs
# (timers, silo_gaps, custom_font_ids, watcher_skills_extra, window_presets)
# legitimately carry dicts/numbers, so this is deliberately key-specific — a
# generic string filter would corrupt them.
_STRING_LIST_KEYS = ("cats_order", "hidden_categories")

# Integer slot-index list settings (silo layout stores). Each member must be a
# non-negative int slot index, exactly as the per-silo index remap contract
# (main._SILO_INDEX_STATE "int_list") expects. A dict/string member here would
# make ``set(gaps)`` in prune_silo_gaps raise, so drop anything that is not a
# valid non-negative int.
_INT_LIST_KEYS = ("silo_gaps", "pinned_silos", "silo_ticked", "silo_collapsed",
                  "silo_selected")

# Natural per-category VALUE type of every dict-valued *_all store. A
# syntactically valid outer dict is not enough: each category member must
# itself carry the store's natural type before bind_active_category can
# safely alias it. List-backed stores are listed here with their member
# contract; everything else is dict-backed.
_PER_CATEGORY_VALUE_TYPES = {
    "temp_presets_all": (list, "str"),
    "archive_temp_presets_all": (list, "str"),
    "pinned_silos_all": (list, "int"),
    "silo_ticked_all": (list, "int"),
    "silo_selected_all": (list, "int"),
    "silo_collapsed_all": (list, "int"),
    "silo_gaps_all": (list, "int"),
    "silo_children_all": (dict, None),
    "silo_colors_all": (dict, None),
    "silo_gap_names_all": (dict, None),
    "silo_folders_all": (dict, None),
    "archive_silo_folders_all": (dict, None),
    "silo_project_paths_all": (dict, None),
    "archive_project_paths_all": (dict, None),
    "silo_type_all": (dict, None),
    "silo_session_all": (dict, None),
    "silo_view_state_all": (dict, None),
    "silo_last_edited_all": (dict, None),
    "project_sync_all": (dict, None),
    "project_sync_map_all": (dict, None),
    "silo_links_all": (dict, None),
}


def _normalize_member_list(value, member_type):
    """Filter a per-category list value by its declared member contract."""
    if member_type == "str":
        return [m for m in value if isinstance(m, str)]
    if member_type == "int":
        return [m for m in value if isinstance(m, int) and m >= 0]
    return value


def _is_valid_slot_key(key) -> bool:
    """Validate that key represents a valid slot index 0..99 (W2-004)."""
    if isinstance(key, int):
        return 0 <= key < 100
    if isinstance(key, str) and key.isdigit():
        return 0 <= int(key) < 100
    return False


def _is_safe_sync_rel(value) -> bool:
    """CORE-002: can ``value`` be a safe project-relative sync mapping?

    A mapping value is persisted state that later becomes a filesystem
    write target, so the codec rejects anything that is not a plain
    relative path: absolute, drive-qualified, backslash-separated, or
    containing ``..``/empty segments. Containment against the LIVE root is
    re-validated at resolution time (``project_sync.resolve_relative_path``);
    this pass only stops malformed data from crossing recovery as usable."""
    if not isinstance(value, str) or not value:
        return False
    if "\\" in value or value.startswith("/"):
        return False
    if re.match(r"^[A-Za-z]:", value):
        return False
    for seg in value.split("/"):
        if seg in ("", ".", ".."):
            return False
    return True


def _normalize_per_category_store(key, parsed, default):
    """Nested per-category normalization for dict-valued ``*_all`` stores.

    Every category member is validated against that store's natural
    per-category value type (list-backed stores get lists with their member
    contract, dict-backed stores get dicts); malformed members are dropped
    instead of crossing recovery as trusted-but-wrong-typed state. The outer
    container itself is left untouched, so intentionally heterogeneous stores
    keep their structure.
    """
    contract = _PER_CATEGORY_VALUE_TYPES.get(key)
    if contract is None or not isinstance(parsed, dict):
        return parsed
    value_type, member_type = contract
    cleaned = {}
    for cat, value in parsed.items():
        if not isinstance(value, value_type):
            logger.warning("per-category store %r carries a %s value for "
                           "category %r; dropping the member",
                           key, type(value).__name__, cat)
            continue
        if value_type is list:
            value = _normalize_member_list(value, member_type)
        elif key in ("project_sync_map", "project_sync_map_all"):
            # CORE-002 / W2-004: mapping values become write targets and keys
            # become slot numbers. Quarantine entries that are not valid slot
            # indices or safe relative paths.
            safe = {str(int(k)): v for k, v in value.items()
                    if _is_valid_slot_key(k) and _is_safe_sync_rel(v)}
            if len(safe) != len(value):
                logger.warning(
                    "per-category store %r carries %d invalid slot/path "
                    "mapping(s) for category %r; quarantining them",
                    key, len(value) - len(safe), cat)
                value = safe
        cleaned[cat] = value
    return cleaned


def _normalize_structured_list(key, parsed, default):
    """Keep only members that match the setting's established element contract.

    * ``cats_order`` / ``hidden_categories``: keep string members; an empty
      ``cats_order`` falls back to a deep copy of its canonical default so a
      fully corrupt order never becomes empty/lost.
    * ``silo_gaps`` / ``pinned_silos`` / ``silo_ticked`` / ``silo_collapsed``
      / ``silo_selected``:
      keep only valid non-negative integer slot indices.
    * anything else: returned untouched (heterogeneous lists such as
      ``window_presets`` / ``watcher_skills_extra`` keep their members).
    """
    if key in _STRING_LIST_KEYS:
        members = [m for m in parsed if isinstance(m, str)]
        if key == "cats_order" and not members:
            return copy.deepcopy(default)
        return members
    if key in _INT_LIST_KEYS:
        return [m for m in parsed if isinstance(m, int) and m >= 0]
    if key == "folder_trash_log":
        # W2-005: each member is an (original, trashed) pair of path strings.
        # Recovery consumers unpack every row, so a malformed member (bare
        # string, one-element seq, non-string pair, overlong seq) must be
        # dropped rather than crossing the boundary as trusted-but-malformed.
        out = []
        for m in parsed:
            if not isinstance(m, (tuple, list)) or len(m) < 2:
                continue
            orig, trashed = m[0], m[1]
            if isinstance(orig, str) and isinstance(trashed, str) and orig and trashed:
                out.append([orig, trashed])
        return out
    return parsed


def _decode_structured_setting(key, raw, expected, default, legacy_ast):
    """Decode one structured persisted row under its single codec contract.

    JSON first (the current write format). A syntactically valid JSON value
    of the WRONG top-level type is rejected and the correct deep-copied
    default is adopted — wrong-typed values corrupt every consumer.
    ``legacy_ast`` keys additionally try ast.literal_eval for rows written
    with str(dict)/str(list) by older builds. A fully undecodable row also
    adopts the default; the row is never promoted to a wrong type.

    After a successful top-level decode, key-specific MEMBER normalization
    runs (string-list settings drop non-string members, see
    ``_normalize_structured_list``): corrupt/partially-migrated/manually
    edited data is repaired to a usable value instead of crossing the
    recovery boundary as trusted-but-malformed state.
    """
    import ast
    parsed = None
    try:
        parsed = json.loads(raw)
    except Exception:
        parsed = None
    if parsed is None and legacy_ast:
        try:
            val = ast.literal_eval(raw)
            if isinstance(val, expected):
                return _normalize_decoded(key, val, default)
        except Exception:
            pass
    elif parsed is not None:
        if isinstance(parsed, expected):
            return _normalize_decoded(key, parsed, default)
        # Unpack double-encoded JSON strings (e.g. legacy or str-wrapped structured settings)
        if isinstance(parsed, str) and expected in (dict, list):
            try:
                second = json.loads(parsed)
                if isinstance(second, expected):
                    return _normalize_decoded(key, second, default)
            except Exception:
                pass
    if parsed is not None:
        logger.warning("structured setting %r is valid JSON of the wrong "
                       "top-level type (%s); adopting the correct default",
                       key, type(parsed).__name__)
    else:
        logger.warning("failed to parse structured setting %r; adopting "
                       "the correct default", key)
    return copy.deepcopy(default)


def _normalize_decoded(key, parsed, default):
    """Member + nested per-category normalization for a decoded setting."""
    res = _normalize_per_category_store(
        key, _normalize_structured_list(key, parsed, default), default)
    if key == "project_sync_map" and isinstance(res, dict):
        res = {str(int(k)): v for k, v in res.items()
               if _is_valid_slot_key(k) and _is_safe_sync_rel(v)}
    return res


def bind_active_category(data, category):
    """Bind every flat alias to `category`'s entry in its _all store.

    Mutates ``data`` in place and returns it. A missing per-category entry is
    created with the store's natural empty value (a fresh deep copy, so two
    categories can never share one list). A corrupted non-dict _all store is
    replaced rather than raising, mirroring the old str(dict)-guard. A
    malformed per-category VALUE (wrong natural type, or a list store whose
    members violate the member contract) is normalized to the store's natural
    empty value instead of being bound as a wrong-typed alias (CORE-003).
    """
    for flat, all_key in _PER_CATEGORY_ALIASES:
        store = data.get(all_key)
        if not isinstance(store, dict):
            store = {}
            data[all_key] = store
        if category not in store:
            store[category] = copy.deepcopy(_ALIAS_EMPTY.get(flat, {}))
        else:
            natural = _ALIAS_EMPTY.get(flat, {})
            contract = _PER_CATEGORY_VALUE_TYPES.get(all_key)
            value = store[category]
            if contract is not None:
                value_type, member_type = contract
                if isinstance(value, value_type):
                    if value_type is list:
                        value = _normalize_member_list(value, member_type)
                else:
                    value = None
                if value is None:
                    logger.warning("per-category store %r carries a %s value "
                                   "for category %r; binding the natural "
                                   "empty value instead",
                                   all_key, type(store[category]).__name__, category)
                    value = copy.deepcopy(natural)
                store[category] = value
        data[flat] = store[category]
    return data


def _encode_setting_value(key, value):
    """Single-key canonical codec, shared by full and partial settings paths."""
    if key in _JSON_SETTINGS:
        if isinstance(value, str):
            try:
                # If value is already valid JSON representing a structured type, avoid double-encoding
                parsed = json.loads(value)
                if isinstance(parsed, (dict, list)):
                    return value
            except Exception:
                pass
        return json.dumps(value)
    return str(value)


def _encode_settings(data):
    """{key: text} for the settings table, JSON where the value needs it."""
    return {k: _encode_setting_value(k, v)
            for k, v in data.items() if k not in _SETTINGS_SKIP}


# ---------------------------------------------------------------------------
# Schema migrations — versioned via PRAGMA user_version.
#
# A failed migration must never be read as a successful one: each step runs
# inside one transaction, bumps user_version only after every verification
# passed, and a failure rolls back and raises (the app then refuses to start
# loudly instead of operating on a half-migrated database).
# ---------------------------------------------------------------------------

CURRENT_SCHEMA_VERSION = 1

# Required on-disk schema per version, enforced by validate_database (for the
# version actually found) and re-checked as a postcondition after migration.
# Legacy-v0 is intentionally LOOSE: it only needs the base tables, because the
# migration PRODUCES the rest (last_edited column, temp_presets_v2,
# archive_temp_presets_v2). A v1 file that already claims version 1 but is
# missing those artifacts is malformed and must be rejected BEFORE it can be
# trusted as a restore/backup target — otherwise the validator passes, the load
# then throws OperationalError, and a startup backup can overwrite a good .bak
# with the broken file.
_REQUIRED_SCHEMA = {
    0: {
        # The base tables a legacy (unversioned) database must carry. The
        # migration PRODUCES temp_presets_v2 / archive_temp_presets_v2 and the
        # presets.last_edited column, so those are NOT required here; what IS
        # required is every column the migration and the loader actually READ
        # (T-807). A v0 whose silo table is missing the migration-required
        # slot/content columns must be rejected here rather than crashing the
        # migration at startup (or, once restored, the next startup).
        #
        # Note: a freshly built v1 database is still at user_version 0 before
        # its first migration, and carries temp_presets_v2 (not the legacy
        # temp_presets) — so the legacy silo tables below are OPTIONAL (checked
        # only when present), and the presence check is satisfied by either the
        # legacy or the _v2 silo table.
        "tables": {"presets", "settings"},
        "columns": {
            "presets": {"category", "slot", "name", "content"},
            "settings": {"key", "value"},
        },
        # Optional legacy silo tables: if present, they must carry the columns
        # the v0->v1 migration actually READS (slot, content), so a malformed
        # legacy silo table is rejected here instead of crashing the migration.
        # (The _v2 silo tables are PRODUCED by the migration and are not read
        # at v0.)
        "optional_columns": {
            "temp_presets": {"slot", "content"},
            "archive_temp_presets": {"slot", "content"},
        },
        "silo_tables": ("temp_presets", "temp_presets_v2"),
    },
    1: {
        "tables": {"presets", "settings", "temp_presets_v2",
                   "archive_temp_presets_v2"},
        "columns": {
            "presets": {"category", "slot", "name", "content", "last_edited"},
            "settings": {"key", "value"},
            "temp_presets_v2": {"category", "slot", "content"},
            "archive_temp_presets_v2": {"category", "slot", "content"},
        },
        # PRIMARY KEY invariants (T-807): a malformed v1 (e.g. a settings
        # table built without `key PRIMARY KEY`) passes the table/column check
        # but then lets `INSERT OR REPLACE INTO settings` create duplicate
        # logical keys, and the per-(category,slot) uniqueness the whole
        # persistence contract relies on is gone. Require the PK to cover
        # exactly these columns for every accepted v1 file.
        "primary_key": {
            "presets": {"category", "slot"},
            "settings": {"key"},
            "temp_presets_v2": {"category", "slot"},
            "archive_temp_presets_v2": {"category", "slot"},
        },
        "silo_tables": ("temp_presets_v2", "archive_temp_presets_v2"),
    },
}


class MigrationError(RuntimeError):
    """The database schema could not be migrated and was left untouched."""


class DatabaseOverflowError(RuntimeError):
    """A loaded silo/archive table carries a slot index >= 100.

    The persistence contract is exactly 100 slots per category (0..99). A row
    at slot 100+ is legacy corruption: clamping it onto slot 99 would silently
    COALESCE two distinct silos. We therefore fail closed — the in-memory state
    is never built and the on-disk database is left untouched (startup already
    took a .bak and nothing has been written yet), so the user can recover the
    file instead of losing a silo to a silent merge.
    """


class StartupSafetyUnavailableError(RuntimeError):
    """A mutating loader/durable path refused because the startup safety
    snapshot was not PUBLISHED within the bound.

    W6 (Ticket 01/03): a persistence safety barrier is successful only when
    the required artifact was actually published. FAILED/SUPERSEDED/TIMEOUT
    must never silently authorize mutation; the caller raises this controlled
    error and leaves the live database untouched.
    """


def _has_table(cur, name):
    return cur.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,)).fetchone() is not None


def _has_column(cur, table, column):
    for row in cur.execute(f"PRAGMA table_info({table})"):
        if row[1] == column:
            return True
    return False


def _ensure_t1227_tables(cur):
    """Create ONLY the additive T-1227 anchors (identity + history).

    Kept separate from the core schema on purpose: the save transaction may
    self-heal these additive tables on a foreign/minimal DB, but it must
    NEVER silently recreate a dropped CORE table — a missing core table is a
    real failure that has to propagate (fail-closed save)."""
    cur.execute(
        "CREATE TABLE IF NOT EXISTS silo_identity_v1 ("
        "category TEXT, is_archive INTEGER, slot INTEGER, silo_id TEXT, "
        "PRIMARY KEY (category, is_archive, slot))")
    cur.execute("CREATE UNIQUE INDEX IF NOT EXISTS silo_identity_v1_id "
                "ON silo_identity_v1 (silo_id)")
    cur.execute(
        "CREATE TABLE IF NOT EXISTS silo_text_history_v1 ("
        "seq INTEGER PRIMARY KEY AUTOINCREMENT, silo_id TEXT, "
        "before_content TEXT, after_content TEXT, before_hash TEXT, "
        "after_hash TEXT, timestamp REAL, reason TEXT)")
    cur.execute("CREATE INDEX IF NOT EXISTS silo_text_history_v1_silo "
                "ON silo_text_history_v1 (silo_id, seq)")


def _ensure_base_tables(cur):
    cur.execute("CREATE TABLE IF NOT EXISTS presets (category TEXT, slot INTEGER, name TEXT, content TEXT, PRIMARY KEY (category, slot))")
    cur.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
    cur.execute("CREATE TABLE IF NOT EXISTS temp_presets_v2 (category TEXT, slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
    cur.execute("CREATE TABLE IF NOT EXISTS archive_temp_presets_v2 (category TEXT, slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
    # T-1227: additive, version-free identity + history anchors. Both are
    # created with IF NOT EXISTS on every connection, so a v1 database from
    # an older build gains them on first open WITHOUT a schema-version bump
    # (a bump would refuse every future build's DBs to older restores). The
    # silo rows themselves stay in temp_presets_v2 — identity and history
    # are companions, never a replacement.
    _ensure_t1227_tables(cur)


def _merge_legacy_into_v2(cur, legacy_table, v2_table, first_category):
    """Fold a legacy global-silo table into its per-category ``_v2`` sibling
    WITHOUT losing any legacy row (CORE-006).

    * rows whose ``(category, slot)`` is free in ``_v2`` are inserted as-is;
    * a legacy row colliding with an identical ``_v2`` row is skipped (content
      already represented — coalesce);
    * a legacy row colliding with a DIFFERENT ``_v2`` row is moved to the
      lowest free slot in the category (deterministic, no overwrite);
    * if the category is full (0..99 all occupied) and a distinct legacy row
      still needs a home, raise ``MigrationError`` — the caller rolls the whole
      transaction back, leaving the v0 database untouched.
    """
    if (legacy_table, v2_table) not in (
            ("temp_presets", "temp_presets_v2"),
            ("archive_temp_presets", "archive_temp_presets_v2")):
        raise ValueError("unknown legacy migration table pair")
    rows = list(cur.execute(
        f"SELECT slot, content FROM {legacy_table}"))  # nosec B608 - closed table allowlist above
    if not rows:
        return
    existing = {}
    for cat, slot, content in cur.execute(
            f"SELECT category, slot, content FROM {v2_table}"):  # nosec B608 - closed table allowlist
        existing.setdefault(cat, {}).setdefault(slot, content)
    taken = set(existing.get(first_category, {}))
    for slot, content in rows:
        if slot in taken:
            if existing[first_category].get(slot) == content:
                continue  # identical — already represented, coalesce
            # distinct content: find the lowest free slot
            target = next((s for s in range(100) if s not in taken), None)
            if target is None:
                raise MigrationError(
                    f"migration from {legacy_table} could not place distinct "
                    f"content in category {first_category!r}: every slot "
                    f"0..99 is occupied and the legacy row at slot {slot} "
                    f"differs from the existing _v2 row — refusing to drop "
                    f"or overwrite user text")
            cur.execute(
                f"INSERT INTO {v2_table} (category, slot, content) "  # nosec B608 - closed table allowlist
                f"VALUES (?, ?, ?)", (first_category, target, content))
            taken.add(target)
        else:
            cur.execute(
                f"INSERT INTO {v2_table} (category, slot, content) "  # nosec B608 - closed table allowlist
                f"VALUES (?, ?, ?)", (first_category, slot, content))
            taken.add(slot)


def _migrate_v0_to_v1(conn, first_category):
    """Legacy (v0.8.x, unversioned) database -> version 1 schema.

    Creates the base tables, folds the pre-tab global silo tables into the
    per-category tables, adds the snippet ``last_edited`` column, then
    verifies the result and records schema version **1** — this migration's
    own edge, never a blindly-copied CURRENT_SCHEMA_VERSION. Each migration
    is deliberately self-contained so a later version bumps its own step.
    """
    cur = conn.cursor()
    _ensure_base_tables(cur)

    # Migration from global silos to Tab-based silos (defaulting to the first Tab).
    # CORE-006: a legacy v0 database may ALREADY carry a partially-populated
    # `temp_presets_v2` (a validator-legal partial-migration state). A bare
    # `INSERT OR IGNORE ... DROP temp_presets` would silently destroy any
    # legacy row whose slot collides with an existing _v2 row. Migrate
    # conflict-aware: identical content coalesces, distinct content moves to a
    # deterministic free slot, and a full _v2 table raises MigrationError so
    # the whole transaction rolls back with the v0 database untouched.
    if _has_table(cur, "temp_presets"):
        _merge_legacy_into_v2(cur, "temp_presets", "temp_presets_v2",
                              first_category)
        cur.execute("DROP TABLE temp_presets")

    if _has_table(cur, "archive_temp_presets"):
        _merge_legacy_into_v2(cur, "archive_temp_presets",
                              "archive_temp_presets_v2", first_category)
        cur.execute("DROP TABLE archive_temp_presets")

    if not _has_column(cur, "presets", "last_edited"):
        cur.execute("ALTER TABLE presets ADD COLUMN last_edited INTEGER")

    # Verify — a migration that did not actually produce the schema it claims
    # must not be recorded as successful.
    for table in ("presets", "settings", "temp_presets_v2",
                  "archive_temp_presets_v2"):
        if not _has_table(cur, table):
            raise MigrationError(f"schema table {table} is missing after migration")
    if not _has_column(cur, "presets", "last_edited"):
        raise MigrationError("presets.last_edited is missing after migration")

    cur.execute("PRAGMA user_version = 1")
    # Postcondition: the migrated database must satisfy the v1 requirement set,
    # or the migration silently produced a schema the loader cannot read.
    _assert_schema_requirements(cur, 1)


class UnsupportedSchemaVersion(MigrationError):
    """The database was written by a NEWER FastPrompter. Refused, untouched."""


def _migrate_schema(conn, first_category):
    """Bring the connected database up to CURRENT_SCHEMA_VERSION.

    Runs inside ONE explicit transaction. Python's sqlite3 opens implicit
    transactions only for DML, not for DDL, so ``with conn:`` would let a
    half-applied CREATE/ALTER commit on its own — hence the explicit
    BEGIN/ROLLBACK. On any failure it rolls back, logs the exact error and
    re-raises, so a half-migrated database is never used.

    A database at a version NEWER than this app understands is NOT "already
    migrated": it was written by a future FastPrompter, and this build must
    not read or write it. The dispatcher refuses it before any transaction
    opens, so the future database is never touched.
    """
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version == CURRENT_SCHEMA_VERSION:
        # CORE-003: a current user_version is NOT proof of a complete current
        # schema. A hand-trimmed or corrupted v1 can be missing required
        # tables/columns/PKs; without this preflight init_db would perform
        # loader-side writes before an incidental OperationalError surfaced
        # the structural invalidity. Assert the full contract before returning.
        _assert_schema_requirements(conn, version)
        return
    if version > CURRENT_SCHEMA_VERSION:
        raise UnsupportedSchemaVersion(
            f"database schema v{version} is newer than this build supports "
            f"(v{CURRENT_SCHEMA_VERSION}); refusing to open or write it")
    conn.execute("BEGIN IMMEDIATE")
    try:
        # each migration has its own exact edge and records its own version;
        # the dispatcher walks version -> version+1, monotonically
        if version < 1:
            _migrate_v0_to_v1(conn, first_category)
        # chain future migrations here:
        # if version < 2: _migrate_v1_to_v2(conn, ...)
        conn.execute("COMMIT")
    except MigrationError:
        _rollback_quietly(conn)
        logger.exception("database migration to schema v%d failed; the "
                         "database was rolled back and left untouched",
                         CURRENT_SCHEMA_VERSION)
        raise
    except Exception:
        _rollback_quietly(conn)
        logger.exception("database migration failed unexpectedly; the database "
                         "was rolled back and left untouched")
        raise


def _rollback_quietly(conn):
    try:
        conn.execute("ROLLBACK")
    except sqlite3.Error:
        pass


# GUI SQLite persistence lock budget. sqlite3's default busy wait is
# multi-second — long enough for Windows to report the app unresponsive when
# a writer contention happens on the autosave thread. An ordinary autosave
# must fail/defer within this budget and keep its dirty state (T04 / W2-P1-002).
_SQLITE_GUI_BUSY_TIMEOUT = 0.25  # seconds
_SQLITE_GUI_BUSY_TIMEOUT_MS = int(_SQLITE_GUI_BUSY_TIMEOUT * 1000)

# T-1232. The durability setting is a promise to the user, so it lives in one
# named constant instead of being retyped at every connect site.
#
# WAL + `synchronous=NORMAL` — what this used to be — does not fsync the
# write-ahead log at commit. A committed silo edit then survives the app
# crashing (the bytes are in the OS page cache) but NOT a power cut, a kernel
# panic, or a volume that disappears. That is a real trade, and for most apps
# the right one, but T-1227 built an entire crash-safety story on top of it —
# durable undo-before publication, same-transaction recovery predecessors,
# structural commits that must be on disk before the operation reports
# success — and every one of those sentences was true of the wrong failure
# mode. Worse, a crash test that kills the process would pass under NORMAL
# while proving nothing about the case the user actually hit.
#
# Measured on this project's own database (20 KB silo body + a settings row,
# 40 commits): median 0.12ms at NORMAL against 0.47ms at FULL, p95 0.22ms
# against 1.03ms. A third of a millisecond, on a path that already spends
# tens of milliseconds in Python, in exchange for the guarantee actually
# being the one the code claims. Not a hard call.
_SQLITE_SYNCHRONOUS = "FULL"


def connect_app_db(db_path):
    """Open the app database with the canonical pragmas.

    Every connection to the live database goes through here. Two sites used
    to carry their own copy of this block (the loader and the post-restore
    reopen), which is exactly the shape that lets one of them quietly drift
    off the durability contract the other advertises.
    """
    conn = sqlite3.connect(db_path, check_same_thread=False,
                           timeout=_SQLITE_GUI_BUSY_TIMEOUT)
    conn.execute(f'PRAGMA busy_timeout={_SQLITE_GUI_BUSY_TIMEOUT_MS};')
    conn.execute('PRAGMA journal_mode=WAL;')
    conn.execute(f'PRAGMA synchronous={_SQLITE_SYNCHRONOUS};')
    return conn
# W6 (Ticket 03): loader-side recovery (presets overflow, migration repair)
# waits for the startup safety snapshot at most this long before refusing to
# mutate. A background I/O hang must never become an infinite startup GUI
# hang on this path.
_STARTUP_RECOVERY_DEADLINE = 5.0  # seconds
# W6 (Ticket 05): error-path coordinator rollback on the GUI caller is
# bounded to this; on timeout the physical token is removed by a dedicated
# background cleanup task instead of blocking the caller.
_BACKUP_ROLLBACK_TIMEOUT = 0.05  # seconds
# W6 (Ticket 06): one global deadline for the whole shutdown drain, shared
# across every destination (not N x per-key).
_BACKUP_SHUTDOWN_BUDGET = 5.0  # seconds


def _remove_sqlite_family(base):
    """Remove a SQLite database file AND its WAL/SHM sidecars, best-effort.

    A WAL-mode database is a three-file family: ``base``, ``base-wal`` and
    ``base-shm``. ``os.replace`` of a temp candidate moves only the main
    file, orphaning the sidecars under the old random temp basename forever
    (T05). Every temporary SQLite publication path must clean the whole
    family, never just the main file."""
    _remove_quietly(base)
    _remove_quietly(base + "-wal")
    _remove_quietly(base + "-shm")


# T05: stale temp-sidecar scavenger. A random temp candidate created by
# this app has the shape ``<base>.<tag>-<uuid>.tmp`` and its WAL/SHM
# sidecars ``...tmp-wal`` / ``...tmp-shm``. After a crash between PREPARE
# and PUBLISH those sidecars can be orphaned (the main file was never
# swapped). The scavenger deletes ONLY unmistakable random temp sidecars
# whose corresponding temp MAIN file is absent — it never touches a live
# ``<db>-wal`` / ``<db>-shm`` and never deletes a main temp that a live
# worker may still be using.
_STALE_TEMP_SIDECAR_RE = re.compile(
    r"^(?P<main>.+\.(?:bak|restore)-[0-9a-f]{32}\.tmp)-(?:wal|shm)$")


_SCAVENGED_DIRS = set()


def _scavenge_stale_temp_sidecars_once(data_dir):
    """Run :func:`_scavenge_stale_temp_sidecars` once per data directory.

    Guards repeated ``init_db`` calls (profile switches) from re-scanning the
    same directory; a directory already scanned this process is skipped. A
    scan failure is swallowed — cleanup is best-effort and must never abort
    startup.
    """
    if data_dir in _SCAVENGED_DIRS:
        return
    try:
        _scavenge_stale_temp_sidecars(data_dir)
    except Exception:
        pass
    finally:
        _SCAVENGED_DIRS.add(data_dir)


def _scavenge_stale_temp_sidecars(data_dir):
    """Delete orphaned random-temp WAL/SHM sidecars in ``data_dir``.

    Conservative: only ``<base>.<tag>-<uuid>.tmp-wal/-shm`` where the
    matching main ``<base>.<tag>-<uuid>.tmp`` is absent are removed. A live
    temp candidate still in use keeps its main file, so its sidecars are
    never touched. Returns the number of files removed.
    """
    removed = 0
    try:
        names = os.listdir(data_dir)
    except OSError:
        return 0
    for name in names:
        m = _STALE_TEMP_SIDECAR_RE.match(name)
        if not m:
            continue
        main_path = os.path.join(data_dir, m.group("main"))
        if os.path.exists(main_path):
            continue  # live candidate family in use
        try:
            os.remove(os.path.join(data_dir, name))
            removed += 1
        except OSError:
            pass
    return removed


def _prepare_backup_candidate(source_conn, dest_path, validate=True):
    """PREPARE: copy ``source_conn`` into a unique validated temp candidate.

    This is the coordinator-lock-free half of the publish split: copying and
    validating can be slow, so it must never run while holding the tiny
    coordinator lock. The candidate is VALIDATED (opens, integrity, supported
    schema, mandatory tables) BEFORE publication so a recovery artifact is
    never published in a state a restore could not trust. Returns the temp
    path; on ANY failure the whole candidate family (main + ``-wal`` +
    ``-shm``) is removed and the exception propagates — the previous
    destination survives any failure up to the swap.

    ``validate`` may also be a CALLABLE ``validator(path)``: a pre-migration
    snapshot of a LEGACY database is not required to satisfy the post-migration
    restore contract (see ``_assert_snapshot_readable``), only to be a faithful
    readable copy of what is about to be rewritten.
    """
    tmp = unique_temp_path(dest_path, "bak")
    try:
        dest_conn = sqlite3.connect(tmp)
        try:
            with dest_conn:
                source_conn.backup(dest_conn)
        finally:
            dest_conn.close()
        if callable(validate):
            validate(tmp)
        elif validate:
            validate_database(tmp)
        return tmp
    except Exception:
        _remove_sqlite_family(tmp)
        raise


def _publish_backup_candidate(tmp, dest_path, key=None, generation=None):
    """PUBLISH: atomically swap the prepared candidate into place.

    When ``key``/``generation`` are given, the final ``os.replace`` happens
    INSIDE the coordinator lock so authorization and publication are
    indivisible: a generation revoked between PREPARE and PUBLISH can never
    overwrite the destination. Returns True only when the swap actually
    happened. On denial or failure the whole candidate family (main + WAL +
    SHM) is removed; the destination is untouched.
    """
    try:
        if key is not None:
            with _BACKUP_LOCK:
                if not _backup_publication_authorized_locked(key, generation):
                    return False
                os.replace(tmp, dest_path)
        else:
            os.replace(tmp, dest_path)
        return True
    finally:
        # on success the main file was renamed away (a no-op removal); its
        # WAL/SHM sidecars are orphaned under the old temp basename — drop
        # them. On failure/denial this removes the whole family (T05).
        _remove_sqlite_family(tmp)


def _backup_atomically(source_conn, dest_path, validate=True):
    """Copy ``source_conn`` to ``dest_path`` atomically and validated.

    Synchronous convenience wrapper over PREPARE + PUBLISH for callers that
    are NOT coordinated publishers (synchronous dispatch, restore safety
    snapshot, startup migration backup, backup dialog): the candidate is
    fully validated before the swap and the whole WAL/SHM family is cleaned
    on every path (T05).
    """
    tmp = _prepare_backup_candidate(source_conn, dest_path, validate=validate)
    _publish_backup_candidate(tmp, dest_path)


# PERF-001: periodic .bak refresh runs OFF the GUI/save critical path.
# One in-flight job per profile; a request arriving while a job runs sets the
# pending flag and the finishing job drains it (only the newest committed
# generation needs a refresh). Jobs never touch the caller's live connection:
# each opens its own short-lived source connection to the captured db_path,
# so a profile switch or concurrent save cannot corrupt the copy.
#
# T01: the coordinator separates two identities (P0-1):
#   * profile request/coalescing state (_BACKUP_PROFILE_PENDING /
#     _BACKUP_PROFILE_RUNNING) — avoids redundant work for the same logical
#     profile while a job runs.
#   * physical destination worker registry (_BACKUP_WORKERS, by canonical
#     destination key) — every physical worker is a unique token, registered
#     before its thread starts and retired in that worker's own finally.
#     The drain/shutdown API observes ONLY the physical registry, so two
#     overlapping workers (startup + periodic, or two periodics against the
#     same file) are visible, and revoking a generation cannot remove a
#     newer owner's liveness entry.
# T01/P0-2: the coordinator lock is created once at module import (eager),
# not lazily on first use, so concurrent first-callers can never race two
# lock instantiations.
_BACKUP_LOCK = threading.Lock()
_BACKUP_PROFILE_PENDING = {}     # profile_id -> bool
_BACKUP_PROFILE_RUNNING = {}      # profile_id -> bool
_BACKUP_WORKERS = {}              # dest_key -> set(worker_token)
_BACKUP_GENERATION = {}           # dest_key -> current generation
_BACKUP_REVOKED = {}              # dest_key -> bool (current generation revoked)
_BACKUP_DRAINING = {}             # dest_key -> bool (drain in progress)
_BACKUP_DRAIN_OUTCOMES = {}       # dest_key -> bool (last drain succeeded)
_BACKUP_TOKEN_SEQ = itertools.count(1)


def _backup_key(db_path):
    """Coordinator key = canonical destination identity (the live ``<db>``
    path whose ``.bak`` sibling is published), NOT the profile id: two logical
    owners can reach the same file via profile re-entry. Keying by destination
    lets an old worker be rejected against the CURRENT owner of the file."""
    return os.path.normcase(os.path.abspath(db_path))


def _backup_register_worker(db_path):
    """Allocate a unique token for a new physical backup worker."""
    key = _backup_key(db_path)
    if not _BACKUP_LOCK.acquire(blocking=False):
        return None, None, None
    try:
        if _BACKUP_DRAINING.get(key):
            return None, None, None
        gen = _BACKUP_GENERATION.get(key, 0) + 1
        _BACKUP_GENERATION[key] = gen
        _BACKUP_REVOKED.pop(key, None)
        token = next(_BACKUP_TOKEN_SEQ)
        _BACKUP_WORKERS.setdefault(key, set()).add(token)
        return key, gen, token
    finally:
        _BACKUP_LOCK.release()


def _backup_register_worker_bounded(db_path, timeout=_STARTUP_RECOVERY_DEADLINE):
    """W6: bounded retry for startup-path registration; falls back to
    try-lock refusal only after the deadline.  The caller (startup
    snapshot) can tolerate a bounded wait; a momentary coordinator
    contention must not turn into an instant SUPERSEDED."""
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        res = _backup_register_worker(db_path)
        if res[0] is not None:
            return res
        if time.monotonic() >= deadline:
            return res
        time.sleep(0.01)


def _backup_rollback_worker(key, generation, token, profile_id=None):
    """Roll back a reserved worker token WITHOUT blocking the GUI caller.

    W6 (Ticket 05): Thread.start failure happens on a GUI-reachable path.
    The rollback must not perform an unbounded coordinator acquisition —
    a contended lock would make the error path block, violating the "GUI
    never waits on coordinator" invariant exactly where it hurts most.
    The reservation is retired under a small bounded acquire; on timeout a
    dedicated cleanup task finishes the rollback in the background. No
    coordinator dict is touched outside the lock.
    """
    if key is None or generation is None or token is None:
        return
    if not _BACKUP_LOCK.acquire(timeout=_BACKUP_ROLLBACK_TIMEOUT):
        # do NOT touch coordinator state without the lock — hand the whole
        # rollback to a bounded cleanup task that converges under the lock.
        threading.Thread(
            target=_backup_rollback_task, args=(key, token, profile_id),
            daemon=True, name="fp-backup-rollback").start()
        return
    try:
        _backup_rollback_worker_locked(key, token, profile_id)
    finally:
        _BACKUP_LOCK.release()


def _backup_rollback_worker_locked(key, token, profile_id=None):
    """Retire ``token`` and clear the profile RUNNING/PENDING flags while
    the caller already holds the coordinator lock."""
    workers = _BACKUP_WORKERS.get(key)
    if workers is not None:
        workers.discard(token)
        if not workers:
            _BACKUP_WORKERS.pop(key, None)
    if profile_id is not None:
        prof_key = str(profile_id)
        if _BACKUP_PROFILE_RUNNING.get(prof_key):
            _BACKUP_PROFILE_RUNNING[prof_key] = False
            _BACKUP_PROFILE_PENDING[prof_key] = False


def _backup_rollback_task(key, token, profile_id):
    """Background cleanup for a rollback that could not acquire the lock on
    the GUI caller. Waits bounded for the coordinator, then retires the
    reservation. Converges even under prolonged contention."""
    deadline = time.monotonic() + max(1.0, _BACKUP_ROLLBACK_TIMEOUT * 20)
    while time.monotonic() < deadline:
        if _BACKUP_LOCK.acquire(timeout=_BACKUP_ROLLBACK_TIMEOUT):
            try:
                _backup_rollback_worker_locked(key, token, profile_id)
                _BACKUP_DRAINING.pop(key, None)
                return
            finally:
                _BACKUP_LOCK.release()
        time.sleep(0.005)
    # last resort: drop the ghost token under any acquisition we can get
    if _BACKUP_LOCK.acquire(timeout=_BACKUP_ROLLBACK_TIMEOUT):
        try:
            _backup_rollback_worker_locked(key, token, profile_id)
            _BACKUP_DRAINING.pop(key, None)
        finally:
            _BACKUP_LOCK.release()


def _backup_retire_worker(key, token):
    """Drop ``token`` from the destination's physical-worker registry."""
    if key is None or token is None:
        return
    with _BACKUP_LOCK:
        workers = _BACKUP_WORKERS.get(key)
        if workers and token in workers:
            workers.discard(token)
            if not workers:
                _BACKUP_WORKERS.pop(key, None)
                if _BACKUP_DRAINING.get(key):
                    _BACKUP_DRAINING.pop(key, None)
                    _BACKUP_REVOKED.pop(key, None)
                    _BACKUP_GENERATION.pop(key, None)


def _backup_request_backup(db_path, profile_id):
    """T01 / T02 / T03: ONE non-blocking atomic registration for a GUI
    backup request.

    Decides under a single coordinator acquisition whether to:
      * refuse (draining / already pending a run for this profile),
      * coalesce (another worker for this profile is already running; mark
        pending so it drains this request),
      * or accept (reserve a fresh generation + register a physical token).

    On any "coalesce" or "refuse" outcome the GUI returns immediately and
    the request stays eligible for a future autosave. The function never
    blocks on the coordinator after a try-lock failure — that is the
    pre-fix bug.

    Returns ``(key, generation, token)`` when accepted (caller MUST start a
    worker and retire the token in ``finally``), or ``None`` when coalesced
    or refused. The caller must still dispatch a worker to actually publish.
    """
    key = _backup_key(db_path)
    prof_key = str(profile_id)
    if not _BACKUP_LOCK.acquire(blocking=False):
        return None
    try:
        if _BACKUP_DRAINING.get(key):
            return None
        if _BACKUP_PROFILE_RUNNING.get(prof_key):
            _BACKUP_PROFILE_PENDING[prof_key] = True
            return None
        gen = _BACKUP_GENERATION.get(key, 0) + 1
        _BACKUP_GENERATION[key] = gen
        _BACKUP_REVOKED.pop(key, None)
        token = next(_BACKUP_TOKEN_SEQ)
        _BACKUP_WORKERS.setdefault(key, set()).add(token)
        _BACKUP_PROFILE_RUNNING[prof_key] = True
        _BACKUP_PROFILE_PENDING[prof_key] = False
        return (key, gen, token)
    finally:
        _BACKUP_LOCK.release()


def _backup_publication_authorized_locked(key, generation):
    """Same predicate as :func:`_backup_publication_authorized` but for code
    already inside the coordinator critical section. NEVER call
    ``_backup_publication_authorized`` from inside a worker that ALREADY
    holds the lock — a plain ``threading.Lock`` would self-deadlock.
    """
    if key is None or generation is None:
        return False
    if _BACKUP_REVOKED.get(key):
        return False
    if _BACKUP_DRAINING.get(key):
        return False
    return _BACKUP_GENERATION.get(key) == generation


def _backup_publication_authorized(key, generation):
    """True iff a worker holding ``generation`` may still publish to ``key``.

    Public form acquires the coordinator lock. Use this only from a thread
    that DOES NOT already hold it (the GUI / drain). For code paths that
    run inside the coordinator critical section, call
    :func:`_backup_publication_authorized_locked` instead.
    """
    with _BACKUP_LOCK:
        return _backup_publication_authorized_locked(key, generation)


def _revoke_backup_generation(db_path, timeout=0.05):
    """Permanently revoke every in-flight publisher for ``db_path``'s ``.bak``.

    T01/P0-3: BOUNDED_WAIT. GUI-reachable (profile switch, restore, shutdown)
    callers must never block on a wedged coordinator. Acquisition uses a
    small bounded timeout: if the lock is busy, the revocation is treated as
    best-effort and the caller proceeds. A subsequent drain will still see
    every physical worker (revocation is a flag, not a removal) and the
    destination's worker set drives truth.
    """
    key = _backup_key(db_path)
    acquired = _BACKUP_LOCK.acquire(timeout=max(0.0, timeout))
    if not acquired:
        return False
    try:
        _BACKUP_REVOKED[key] = True
        return True
    finally:
        _BACKUP_LOCK.release()


def _drain_db_backup(db_path, timeout=5.0):
    """Wait for the destination's in-flight backup workers to retire.

    T01/P0-1: enforces a real wall-clock deadline BEFORE the first lock
    acquisition so a wedged coordinator cannot defeat a declared timeout.
    Acquires the lock with the REMAINING budget every iteration. Refuses
    new workers, marks the current generation revoked, and waits for the
    destination's physical-worker set to be empty. Returns True when the
    registry is empty, False on timeout — and the timeout path leaves the
    draining/revoked state IN PLACE (a future drain can still see the
    workers, but new requests are refused until that drain completes).
    """
    key = _backup_key(db_path)
    deadline = time.monotonic() + timeout
    # 1) refuse new + revoke current — bounded
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return False
    if not _BACKUP_LOCK.acquire(timeout=remaining):
        return False
    try:
        _BACKUP_DRAINING[key] = True
        _BACKUP_REVOKED[key] = True
    finally:
        _BACKUP_LOCK.release()
    # 2) wait for the physical-worker set to be empty — bounded loop
    sleep_s = 0.01
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if _BACKUP_LOCK.acquire(blocking=False):
                try:
                    _BACKUP_DRAIN_OUTCOMES[key] = False
                finally:
                    _BACKUP_LOCK.release()
            return False
        if not _BACKUP_LOCK.acquire(timeout=min(remaining, sleep_s)):
            # still busy: count it as "did not retire this poll"
            sleep_s = min(sleep_s * 2, 0.1)
            continue
        try:
            workers = _BACKUP_WORKERS.get(key)
            if not workers:
                _BACKUP_DRAINING.pop(key, None)
                _BACKUP_REVOKED.pop(key, None)
                _BACKUP_GENERATION.pop(key, None)
                _BACKUP_DRAIN_OUTCOMES[key] = True
                return True
        finally:
            _BACKUP_LOCK.release()
        # brief sleep so a fast-completing worker is not CPU-pinned
        time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))


def _drain_all_db_backups(timeout=_BACKUP_SHUTDOWN_BUDGET):
    """Drain every tracked backup destination under ONE global deadline.

    Used during shutdown. W6 (Ticket 06): the budget is a single absolute
    wall-clock deadline shared across ALL destinations, not N x per-key —
    a 10-destination shutdown must not take 10 x the budget. On global
    expiry every still-live destination is publication-denied (revoked +
    draining) so no late worker can publish while teardown proceeds.
    Returns True only when every destination drained within the budget.
    """
    deadline = time.monotonic() + max(0.0, timeout)
    if not _BACKUP_LOCK.acquire(timeout=max(0.0, timeout)):
        return False
    try:
        keys = list(_BACKUP_WORKERS.keys())
    finally:
        _BACKUP_LOCK.release()
    all_ok = True
    remaining_keys = list(keys)
    for k in remaining_keys:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            all_ok = False
            break
        # reverse the key back to a real db_path: the canonical key is
        # normcase(abspath(db_path)), so for the drain we just pass it as
        # the same identifier — the helpers re-normalize identically.
        if not _drain_db_backup(k, remaining):
            all_ok = False
            # keep going — a per-destination timeout still denies that
            # destination, but the global budget may cover the rest
    # W6 (Ticket 06): regardless of how the loop exited (global budget
    # expired or all drained), any destination still holding physical
    # workers is publication-denied now — a late worker must never publish
    # once shutdown proceeds.
    _deny_all_publications(remaining_keys)
    return all_ok


def _deny_all_publications(keys):
    """Fail-closed: publication-denied for every still-live destination so no
    late worker can publish once the shutdown budget is exhausted."""
    if _BACKUP_LOCK.acquire(timeout=min(0.25, _BACKUP_ROLLBACK_TIMEOUT * 4)):
        try:
            for k in keys:
                if _BACKUP_WORKERS.get(k):
                    _BACKUP_REVOKED[k] = True
                    _BACKUP_DRAINING[k] = True
        finally:
            _BACKUP_LOCK.release()


def _backup_profile_finish(profile_id, key=None, token=None, generation=None):
    """Atomic terminal handoff for the periodic worker (W6 Ticket 04).

    Called at the end of every worker iteration. Under ONE coordinator
    acquisition it decides the terminal state, closing the Wave-5 orphan
    race where a request landing between the worker's final PENDING check
    and its RUNNING clear was left with ``pending=True, running=False,
    workers=0`` and no worker to consume it:

      * the destination was revoked/draining (or a newer owner took over) ->
        stop: clear RUNNING and PENDING, return False;
      * a PENDING request exists -> clear PENDING, KEEP RUNNING, return
        True (the caller loops and drains it);
      * nothing pending -> clear RUNNING and PENDING, return False.

    A caller must never observe RUNNING=True while PENDING is set for a
    worker that has already decided to exit.
    """
    prof_key = str(profile_id)
    with _BACKUP_LOCK:
        if generation is not None and not _backup_publication_authorized_locked(
                key, generation):
            _BACKUP_PROFILE_RUNNING[prof_key] = False
            _BACKUP_PROFILE_PENDING[prof_key] = False
            return False
        if _BACKUP_PROFILE_PENDING.get(prof_key):
            _BACKUP_PROFILE_PENDING[prof_key] = False
            return True
        _BACKUP_PROFILE_RUNNING[prof_key] = False
        _BACKUP_PROFILE_PENDING[prof_key] = False
        return False


def _schedule_periodic_backup(db_path, profile_id, on_published=None):
    """Refresh ``<db>.bak`` on a daemon thread; returns immediately.

    T01: ONE atomic non-blocking registration via
    :func:`_backup_request_backup` decides coalesce/accept/refuse under a
    single coordinator acquisition. On accept the destination generation is
    reserved, a unique physical-worker token is registered, and a daemon
    thread is spawned. The worker opens its OWN short-lived source
    connection (the caller's live ``self.conn`` is never shared across
    threads) and uses the prepare/publish split: PREPARE (copy + validate
    outside the lock) then PUBLISH (``_backup_publish_candidate_authorized``
    which holds the coordinator lock only for the final ``os.replace``).
    ``on_published`` fires ONLY after a successful swap.
    """
    accepted = _backup_request_backup(db_path, profile_id)
    if accepted is None:
        # coalesced (profile has a worker running) or refused (destination
        # draining). Either way the GUI stays eligible for a future save.
        return
    own_key, own_gen, token = accepted
    dest = db_path + ".bak"

    def _job():
        from fastprompter.core.logging import logger as _log
        try:
            while True:
                published = False
                try:
                    src = sqlite3.connect(db_path)
                    try:
                        try:
                            tmp = _prepare_backup_candidate(src, dest)
                        except Exception:
                            _log.exception("backup candidate preparation failed (%s)", dest)
                            tmp = None
                        if tmp is not None:
                            published = _backup_publish_candidate_authorized(
                                tmp, dest, own_key, own_gen)
                    finally:
                        src.close()
                except Exception:
                    _log.exception("background database backup failed (%s)", dest)
                if published and on_published is not None:
                    try:
                        on_published()
                    except Exception:
                        _log.exception("backup publish callback failed")
                # W6 (Ticket 04): atomic terminal handoff. One coordinator
                # acquisition decides "pending request -> loop again (we keep
                # RUNNING ownership)" vs "no pending / revoked -> clear RUNNING
                # and PENDING". A request that coalesces between our final
                # PENDING check and RUNNING clear can no longer be orphaned.
                if not _backup_profile_finish(
                        profile_id, own_key, token, generation=own_gen):
                    break
        finally:
            _backup_retire_worker(own_key, token)

    worker = threading.Thread(target=_job, daemon=True,
                              name="fastprompter-db-backup")
    try:
        worker.start()
    except Exception:
        _backup_rollback_worker(own_key, own_gen, token, profile_id)
        raise


def _backup_publish_candidate_authorized(tmp, dest_path, key, generation):
    """T01 / P0-2: prepare/publish split — the final ``os.replace`` runs
    INSIDE the coordinator lock so authorization and publication are
    indivisible. Returns True only when the swap actually happened; on
    refusal (revoked/draining/superseded) the candidate family is dropped
    untouched and False is returned.
    """
    try:
        with _BACKUP_LOCK:
            if not _backup_publication_authorized_locked(key, generation):
                return False
            os.replace(tmp, dest_path)
        # sidecar cleanup: the main file is gone (renamed to dest_path) but
        # its WAL/SHM sidecars are orphaned under the old temp basename.
        _remove_sqlite_family(tmp)
        return True
    except Exception:
        _remove_sqlite_family(tmp)
        raise


# T06: a compact, observable coordinator snapshot for watchdog/error logs.
# Returned structure is plain (str/int/list) so it round-trips through the
# existing logger without coupling to the lock state.
def backup_debug_state(db_path=None):
    """Immutable coordinator state snapshot for diagnostics.

    Keys:
      * destination       — canonical key (empty when no db_path supplied)
      * generation        — current destination generation (0 when no
        destination is registered)
      * revoked           — True if the current generation is revoked
      * draining          — True if a drain is currently in progress
      * physical_workers  — number of physical workers currently registered
      * profile_pending   — list of profile ids with a pending coalesced request
      * profile_running   — list of profile ids with a worker currently running
      * age_ms            — wall-clock ms since the module was imported (a
        cheap "is the coordinator still alive" signal — non-zero here means
        it has not been re-imported)
    """
    import time as _t
    if not _BACKUP_LOCK.acquire(blocking=False):
        return {"available": False, "reason": "lock_busy"}
    try:
        if db_path is None:
            destinations = list(_BACKUP_WORKERS.keys())
            return {
                "destinations": len(destinations),
                "physical_workers_total": sum(
                    len(s) for s in _BACKUP_WORKERS.values()),
                "profile_pending": sorted(
                    p for p, v in _BACKUP_PROFILE_PENDING.items() if v),
                "profile_running": sorted(
                    p for p, v in _BACKUP_PROFILE_RUNNING.items() if v),
                "draining": sorted(k for k, v in _BACKUP_DRAINING.items() if v),
                "revoked": sorted(k for k, v in _BACKUP_REVOKED.items() if v),
                "age_ms": int((_t.monotonic() - _BACKUP_MODULE_LOADED_AT) * 1000),
            }
        key = _backup_key(db_path)
        return {
            "destination": key,
            "generation": _BACKUP_GENERATION.get(key, 0),
            "revoked": bool(_BACKUP_REVOKED.get(key)),
            "draining": bool(_BACKUP_DRAINING.get(key)),
            "physical_workers": len(_BACKUP_WORKERS.get(key, set())),
            "profile_pending": sorted(
                p for p, v in _BACKUP_PROFILE_PENDING.items() if v),
            "profile_running": sorted(
                p for p, v in _BACKUP_PROFILE_RUNNING.items() if v),
            "age_ms": int((_t.monotonic() - _BACKUP_MODULE_LOADED_AT) * 1000),
        }
    finally:
        _BACKUP_LOCK.release()


_BACKUP_MODULE_LOADED_AT = time.monotonic()


# Mandatory tables for a database this app can load (the pre-migration v0.8.x
# schema carried `temp_presets`, the current schema carries `temp_presets_v2`).
# Superseded by the version-aware _assert_schema_requirements; kept only as a
# documentation anchor for the legacy v0.8.x shape.
_MANDATORY_TABLES = {"presets", "settings"}
_SILO_TABLES = ("temp_presets_v2", "temp_presets")


class RestoreError(RuntimeError):
    """A database could not be validated or restored; the live DB is intact."""


class FatalRestoreError(RestoreError):
    """The live database could not be left in a known-good state in-process.

    Raised when a restore cannot be published AND the live sidecars (WAL/SHM)
    cannot be rolled back. The caller must NOT reopen the live database (must
    not call init_db on it); the on-disk file is repaired out-of-band from the
    pre-restore safety snapshot, and the process should restart to reload it
    (T-808).

    ``repaired`` reports whether the out-of-band repair actually completed:
    True only when every live/quarantined sidecar that could replay was
    confirmed absent and the safety snapshot replaced the live main file
    (CORE-001). A False value means the repair itself failed and the caller
    must not present the database as repaired or resumable."""

    def __init__(self, *args, repaired=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.repaired = bool(repaired)


def _restore_live_from_safety(destination, safety, owned_quarantines=()):
    """Fail-closed repair of the live database from the pre-restore safety
    snapshot after a fatal rollback (T-808, CORE-001).

    The snapshot is a fully-consistent, validated copy (the SQLite backup API
    checkpoints the WAL into it), so moving it over the live destination
    yields a usable database for the next launch, even though this process
    will not reopen it.

    Returns True ONLY when the repair fully completed: every live/quarantined
    sidecar which could replay (a leftover ``-wal``/``-shm`` or their
    quarantine copies) was confirmed absent AND the safety snapshot was
    atomically moved over the live main file. On ANY failure — an unremovable
    sidecar, a failed replace, or a missing safety snapshot — the snapshot is
    preserved and False is returned, so the caller never reports the database
    as repaired when it is not.
    """
    try:
        if not safety or not os.path.isfile(safety):
            return False
        for sidecar in (destination + "-wal", destination + "-shm",
                        *owned_quarantines):
            if os.path.exists(sidecar):
                try:
                    os.remove(sidecar)
                except OSError:
                    # A sidecar that cannot be removed would replay stale
                    # frames into the repaired main file: refuse the repair
                    # rather than publish a corrupt incarnation.
                    return False
        os.replace(safety, destination)
        return True
    except OSError:
        return False


def _pk_columns(cur, table):
    """The set of column names that are part of ``table``'s PRIMARY KEY.

    ``PRAGMA table_info`` returns the pk flag in column 5 (1-based): zero for
    a non-key column, non-zero (1,2,3... for composite keys) for each PK
    column. The names are collected unordered — a PK is a set, not a sequence.
    """
    pk = set()
    for row in cur.execute(f"PRAGMA table_info({table})"):
        if row[5]:
            pk.add(row[1])
    return pk


def _assert_schema_requirements(cur, version):
    """Raise RestoreError unless ``cur`` satisfies the required schema for ``version``.

    Version-aware (T-807): a v0 (unversioned) database is required to carry
    the base tables and every column the migration+loader actually READ, so a
    v0 whose silo table is missing the migration-required slot/content columns
    is rejected here instead of crashing the migration (or, once restored, the
    next startup); a v1 file is additionally required to carry the PRIMARY KEY
    invariants, so a hand-trimmed v1 that lost `settings.key PRIMARY KEY` is
    rejected rather than silently duplicating logical settings keys at runtime.
    """
    req = _REQUIRED_SCHEMA.get(version)
    if req is None:
        return
    tables = {r[0] for r in cur.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    missing = req["tables"] - tables
    if missing:
        raise RestoreError(
            f"database (schema v{version}) is missing required tables: "
            f"{sorted(missing)}")
    # Optional tables: only checked when present.
    for table, cols in req.get("optional_columns", {}).items():
        if table not in tables:
            continue
        present = {r[1] for r in cur.execute(f"PRAGMA table_info({table})")}
        missing_cols = cols - present
        if missing_cols:
            raise RestoreError(
                f"database (schema v{version}) table {table!r} is present but "
                f"missing required columns: {sorted(missing_cols)}")
    if "silo_tables" in req and not (tables & set(req["silo_tables"])):
        raise RestoreError(
            f"database (schema v{version}) has no silo table "
            f"({', '.join(req['silo_tables'])})")
    for table, cols in req.get("columns", {}).items():
        present = {r[1] for r in cur.execute(f"PRAGMA table_info({table})")}
        missing_cols = cols - present
        if missing_cols:
            raise RestoreError(
                f"database (schema v{version}) table {table!r} is missing "
                f"required columns: {sorted(missing_cols)}")
    for table, pk in req.get("primary_key", {}).items():
        actual = _pk_columns(cur, table)
        if actual != pk:
            raise RestoreError(
                f"database (schema v{version}) table {table!r} has the wrong "
                f"PRIMARY KEY: expected {sorted(pk)}, found {sorted(actual)}")


def _assert_loader_rows(conn, exc=RestoreError):
    """Raise ``exc`` unless ``conn``'s persisted rows are loadable.

    The ONE read-only loadability contract shared by ``validate_database``
    (so a backup/restore candidate is rejected before it can replace a
    known-good artifact) and by normal startup (``exc`` = RestoreError from a
    restore/backup path, DatabaseOverflowError from the live loader). It
    mirrors the exact fatal invariants ``init_db`` enforces:

    * ``presets`` rows whose ``slot`` is not an int or is out of 0..99 are
      fatal only when the category has no free 0..99 slot to recover into
      (the loader relocates them; fatal only when full);
    * ``temp_presets_v2`` / ``archive_temp_presets_v2`` rows whose ``slot``
      is out of 0..99 are always fatal (the loader refuses to alias them).

    Never mutates ``conn``. Returns the number of recoverable presets moves
    on success.
    """
    try:
        rows = list(conn.execute(
            "SELECT rowid, category, slot, name, content FROM presets"))
    except sqlite3.Error as e:
        raise exc(f"cannot read presets rows: {e}")
    occupied = {}
    for _rid, cat, slot, _n, _c in rows:
        if isinstance(slot, int) and 0 <= slot < 100:
            occupied.setdefault(cat, set()).add(slot)
    used = {}
    unmigratable = []
    moves = 0
    for _rid, cat, slot, _n, _c in rows:
        if isinstance(slot, int) and 0 <= slot < 100:
            continue
        occ = occupied.setdefault(cat, set())
        usd = used.setdefault(cat, set())
        target = next((i for i in range(100) if i not in occ and i not in usd),
                      None)
        if target is None:
            unmigratable.append(f"{cat}@{slot}")
        else:
            usd.add(target)
            moves += 1
    if unmigratable:
        raise exc(
            "presets carries slot index >= 100 or <0 and the category is "
            "full (0..99) — placement would require merging two distinct "
            "snippets, so the database cannot load. Offending rows: "
            + ", ".join(unmigratable[:20]))
    for table in ("temp_presets_v2", "archive_temp_presets_v2"):
        # Version-aware: a legacy v0 file may not carry these tables yet — the
        # migration creates them empty. Only present tables are validated.
        present = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if table not in present:
            continue
        try:
            overflow = [
                f"{cat}@{slot}" for cat, slot in conn.execute(
                    "SELECT category, slot FROM " + table  # nosec B608 - literal tuple immediately above
                    + " WHERE slot < 0 OR slot >= 100")
            ]
        except sqlite3.Error as e:
            raise exc(f"cannot read {table} rows: {e}")
        if overflow:
            raise exc(
                f"{table} carries slot index >= 100 or <0 (legacy corruption); "
                "refusing to alias rows. Offending rows: "
                + ", ".join(overflow[:20]))
    return moves


def _remove_quietly(path):
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _same_file(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return (os.path.normcase(os.path.abspath(a))
                == os.path.normcase(os.path.abspath(b)))


def _aliases(a, b):
    """True when two pathnames denote the same physical file.

    ``_same_file`` answers for two EXISTING files. The safety-snapshot case
    needs the same judgement for a path that is about to be created, so a
    missing side falls back to a resolved, case-normalized comparison of the
    real parent plus the basename -- which is what catches the alternate
    spellings (``./live.db.prerestore.bak``) the restore dialog can hand in.
    """
    try:
        return os.path.samefile(a, b)
    except OSError:
        pass
    try:
        return (os.path.normcase(os.path.realpath(a))
                == os.path.normcase(os.path.realpath(b)))
    except OSError:
        return (os.path.normcase(os.path.abspath(a))
                == os.path.normcase(os.path.abspath(b)))


def _open_read_only(path):
    return sqlite3.connect(sqlite_read_uri(path), uri=True, timeout=2.0)


def _assert_snapshot_readable(path, max_user_version=CURRENT_SCHEMA_VERSION):
    """Prove a PRE-MIGRATION snapshot is a faithful readable copy.

    CORE-002 makes the pre-migration safety copy mandatory: if it cannot be
    published, the destructive migration must not run. That makes the check
    applied to the candidate a gate on STARTUP, so it must assert exactly what
    a recovery copy of a legacy file owes and nothing more — it opens, it
    passes integrity, and it is not from a future build.

    It deliberately does NOT run ``_assert_schema_requirements`` /
    ``_assert_loader_rows`` the way :func:`validate_database` does. Those are
    the contract for a database we would RESTORE FROM and then load; the
    snapshot's whole job is to preserve the pre-migration file as it is,
    including the legacy shape the migration is about to fix (a v0 without
    ``presets``, which ``_ensure_base_tables`` creates) and rows the loader
    fails closed on (out-of-range slots — refusing the snapshot there would
    destroy the only copy of exactly the data the user must recover).
    """
    if not isinstance(path, str) or not os.path.isfile(path):
        raise RestoreError("the pre-migration snapshot does not exist")
    try:
        conn = _open_read_only(path)
    except sqlite3.Error as exc:
        raise RestoreError(f"cannot open the snapshot as SQLite: {exc}")
    try:
        conn.execute("PRAGMA query_only=ON")
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
        except sqlite3.DatabaseError as exc:
            raise RestoreError(f"snapshot integrity check failed: {exc}")
        if not row or (row[0] != "ok"):
            raise RestoreError(f"snapshot integrity check failed: {row}")
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        except sqlite3.DatabaseError as exc:
            raise RestoreError(f"cannot read the snapshot schema version: {exc}")
        if version > max_user_version:
            raise RestoreError(
                f"snapshot schema v{version} is newer than this app supports "
                f"(v{max_user_version})")
        return int(version)
    finally:
        conn.close()


def validate_database(path, max_user_version=CURRENT_SCHEMA_VERSION):
    """Open a candidate database read-only and prove it is restorable.

    Returns ``(user_version, tables)``. Raises ``RestoreError`` when the file
    is not a database, fails integrity, is a schema version newer than this
    app supports, or lacks the mandatory tables. Never mutates the file.
    """
    if not isinstance(path, str) or not os.path.isfile(path):
        raise RestoreError("the backup file does not exist")
    try:
        conn = _open_read_only(path)
    except sqlite3.Error as exc:
        raise RestoreError(f"cannot open the backup as SQLite: {exc}")
    try:
        conn.execute("PRAGMA query_only=ON")
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
        except sqlite3.DatabaseError as exc:
            raise RestoreError(f"integrity check failed: {exc}")
        if not row or (row[0] != "ok"):
            raise RestoreError(f"integrity check failed: {row}")
        try:
            version = conn.execute("PRAGMA user_version").fetchone()[0]
        except sqlite3.DatabaseError as exc:
            raise RestoreError(f"cannot read the schema version: {exc}")
        if version > max_user_version:
            raise RestoreError(
                f"backup schema v{version} is newer than this app supports "
                f"(v{max_user_version}); refusing to downgrade the live data")
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        # version-aware: a v1 file missing v1 columns/tables is malformed and
        # must be rejected here, not discovered as an OperationalError at load.
        _assert_schema_requirements(conn, version)
        # CORE-001: the schema contract is not the whole loadability contract.
        # A structurally valid current-version database can still carry rows
        # (presets/temp/archive out-of-range slots) that init_db determinis-
        # tically refuses. Such a candidate must never be published over a
        # known-good backup, so the row invariants are enforced here too.
        _assert_loader_rows(conn)
        return int(version), tables
    finally:
        conn.close()


def restore_database(source, destination):
    """Validate and atomically replace ``destination`` with ``source``.

    On ANY failure before the atomic replace, ``destination`` is left
    byte-for-byte untouched and a ``RestoreError`` is raised. The caller must
    have closed any live connection to ``destination`` first (SQLite keeps
    the file locked while a connection is open).

    Pipeline: same-file guard -> validate source -> safety snapshot of the
    current destination -> build candidate via the SQLite backup API into a
    temp sibling -> validate the candidate -> atomic replace -> drop stale
    -wal/-shm of the old incarnation.
    """
    if not os.path.isfile(source):
        raise RestoreError("the backup file does not exist")
    if _same_file(source, destination):
        raise RestoreError("source and destination are the same file")
    if not os.path.isfile(destination):
        raise RestoreError("the live database does not exist")

    version, _ = validate_database(source)

    # pre-restore safety snapshot of the CURRENT (valid) live database — the
    # SQLite backup API so a not-yet-checkpointed WAL is included.
    #
    # W2-001 (audit/18): the safety pathname is DETERMINISTIC
    # (``<destination>.prerestore.bak``) and the UI offers ``*.bak`` files as
    # restore sources, so the user can select exactly the file this snapshot
    # is about to be written to. Publishing the snapshot there overwrote the
    # selected source BEFORE the candidate read it: the restore then reported
    # success while restoring the live data, and the older restore point was
    # gone. The selected source must be immutable for the whole operation, so
    # an aliasing request allocates a distinct, invocation-owned safety path
    # instead.
    preferred_safety = destination + ".prerestore.bak"
    if _aliases(preferred_safety, source):
        safety = unique_temp_path(preferred_safety, "safety")
    else:
        safety = preferred_safety
    try:
        src = _open_read_only(destination)
        try:
            _backup_atomically(src, safety)
        finally:
            src.close()
    except Exception as exc:
        raise RestoreError(
            f"could not snapshot the current database before restore: {exc}")

    # build the candidate into a unique temp sibling (CORE-002 + T05: a
    # fixed ".restoretmp" name is user data waiting to collide, and its
    # WAL/SHM sidecars must be cleaned as a family)
    temp = unique_temp_path(destination, "restore")
    try:
        sconn = _open_read_only(source)
        try:
            dconn = sqlite3.connect(temp)
            try:
                with dconn:
                    sconn.backup(dconn)
            finally:
                dconn.close()
        finally:
            sconn.close()
    except sqlite3.Error as exc:
        _remove_sqlite_family(temp)
        raise RestoreError(f"could not build the restore candidate: {exc}")

    # validate the CANDIDATE, not just the source: the copy is what lands
    try:
        validate_database(temp, max_user_version=CURRENT_SCHEMA_VERSION)
    except RestoreError:
        _remove_sqlite_family(temp)
        raise

    # Quarantine the live destination's WAL/SHM BEFORE the main-file swap. The
    # old -wal/-shm still carry the previous incarnation's uncheckpointed frames
    # and would replay INTO the freshly-swapped database (reverting it to old
    # data) if left under the live name. Rename, do not delete: a locked or
    # unremovable WAL must REFUSE publication, not be silently swallowed (the old
    # _remove_quietly here dropped the sidecar and returned success while a stale
    # WAL replayed source changes back into the restored DB).
    wal_path = destination + "-wal"
    shm_path = destination + "-shm"
    wal_q = unique_temp_path(wal_path, "quarantine")
    shm_q = unique_temp_path(shm_path, "quarantine")
    quarantined = []
    for live, q in ((wal_path, wal_q), (shm_path, shm_q)):
        if os.path.exists(live):
            try:
                os.replace(live, q)
                quarantined.append((live, q))
            except OSError as exc:
                # CORE-001: the quarantine of a later sidecar failed. The
                # already-quarantined sidecars must be rolled back so the old
                # incarnation stays usable — and every rollback is CHECKED.
                # If ANY rollback fails, the live incarnation is left without
                # its WAL/SHM and is no longer guaranteed consistent: that is
                # a FATAL state, not an ordinary refusal, because reopening it
                # could replay stale frames or lose committed data. Enter the
                # out-of-band repair path and report the truthful outcome.
                rollback_failed = False
                for live2, q2 in quarantined:
                    try:
                        os.replace(q2, live2)
                    except OSError:
                        rollback_failed = True
                _remove_sqlite_family(temp)
                if rollback_failed:
                    repaired = _restore_live_from_safety(
                        destination, safety,
                        owned_quarantines=tuple(q for _, q in quarantined))
                    raise FatalRestoreError(
                        f"could not quarantine live WAL/SHM ({exc}) and a "
                        f"quarantined sidecar could not be rolled back; the "
                        f"on-disk database was repaired from the safety "
                        f"snapshot (repaired={repaired}) — restart to reload "
                        f"a consistent database", repaired=repaired)
                raise RestoreError(f"could not quarantine live WAL/SHM: {exc}")

    try:
        os.replace(temp, destination)
    except OSError as exc:
        # Main swap failed. The previous main file is untouched, but its
        # WAL/SHM were quarantined under the live name. Restore them EXACTLY
        # so the previous incarnation is fully usable again — this is the
        # ordinary, recoverable failure path (the caller reopens the intact
        # live DB). The rollback is CHECKED (T-808): if ANY sidecar cannot be
        # restored we must not silently swallow it, because the live
        # incarnation would then be left without its WAL/SHM and could replay
        # or lose frames — the exact bug the quarantine was added to prevent.
        rollback_failed = False
        for live2, q2 in quarantined:
            try:
                os.replace(q2, live2)
            except OSError:
                rollback_failed = True
        _remove_sqlite_family(temp)
        if rollback_failed:
            # The live WAL/SHM could not be restored, so the live incarnation
            # is no longer guaranteed consistent. Do NOT pretend it is intact:
            # attempt an out-of-band repair from the pre-restore safety
            # snapshot (a fully-consistent, validated copy), then refuse to
            # reopen the live database in-process. The caller must NOT call
            # init_db on it — a restart reloads the repaired file. CORE-001:
            # report whether the repair actually completed.
            repaired = _restore_live_from_safety(
                destination, safety,
                owned_quarantines=tuple(q for _, q in quarantined))
            raise FatalRestoreError(
                f"the live database could not be replaced and its WAL/SHM "
                f"could not be restored; the on-disk database was repaired "
                f"from the safety snapshot (repaired={repaired}) — restart "
                f"to reload a consistent database", repaired=repaired)
        raise RestoreError(f"could not replace the live database: {exc}")

    # success: the new main file is in place and no old WAL/SHM remains under the
    # live name. Drop the quarantined old sidecars and the candidate's own orphan
    # sidecars best-effort (a leftover WAL here cannot replay into the swapped
    # main file because it is named after the temp, not the live destination).
    for _, q in quarantined:
        _remove_quietly(q)
    _remove_sqlite_family(temp)
    return int(version)


class _StartupBackupContext:
    """The safety-snapshot gate bound to ONE active database/profile.

    Owned by the active database generation, not by the ``FastPrompterState``
    object (T-818 follow-up, CORE-002). Each profile switch creates a fresh
    context so every profile gets its own ``ready`` Event and outcome flag,
    and a late background worker can only release/flag the exact context it
    was spawned for — never another (newer) profile's gate.

    Attributes:
        db_path: the database the snapshot is being taken of.
        gen:     a monotonically increasing generation id, set once at creation.
        ready:   Event released when the snapshot job finishes (success or not).
        outcome: an explicit named outcome — see OUTCOME_* below — so the
                 recovery policy can distinguish a real published safety copy
                 from a superseded-or-denied run that returned ready with no
                 swap (T03 / W2-P0-005). The previous "ready means anything"
                 ambiguity is what made a denied generation look like a
                 successful safety copy.
    """

    OUTCOME_NOT_REQUIRED = "NOT_REQUIRED"
    OUTCOME_PENDING = "PENDING"
    OUTCOME_PUBLISHED = "PUBLISHED"
    OUTCOME_SUPERSEDED = "SUPERSEDED"
    OUTCOME_FAILED = "FAILED"
    OUTCOME_TIMEOUT = "TIMEOUT"

    __slots__ = ("db_path", "gen", "ready", "outcome")

    def __init__(self, db_path, gen):
        self.db_path = db_path
        self.gen = gen
        self.ready = threading.Event()
        self.outcome = self.OUTCOME_PENDING

    @property
    def failed(self):
        """Backwards-compat shim: True for FAILED outcome only."""
        return self.outcome == self.OUTCOME_FAILED


class FastPrompterState:

    @property
    def last_save_had_silo_text(self):
        """PERF-004: whether the most recent save touched a silo-text domain
        (snippets/temp/archive). A settings-only persistence reports False so
        the caller can skip app->file sync for it."""
        return bool(getattr(self, "_last_save_had_silo_text", False))
    def __init__(self, profile_id=1):
        self.profile_id = profile_id
        self._lock = threading.Lock()
        self.reset_data()
        self.db_path = get_db_path(self.profile_id)
        self.conn = None
        self._db_dirty = False
        self._last_saved_presets = set()
        self._last_saved_temp = set()
        self._last_saved_arc = set()
        self._last_saved_settings = {}
        
        self._dirty_settings = 1
        self._dirty_snippets = 1
        self._dirty_temp = 1
        self._dirty_arc = 1
        
        self._saved_settings_gen = 0
        self._saved_snippets_gen = 0
        self._saved_temp_gen = 0
        self._saved_arc_gen = 0
        self._last_save_had_silo_text = False
        self._last_save_outcome = "NOOP"
        # PERF-003: exported-content generation for the portable Markdown
        # backup. Bumped only when a committed save changed a domain the
        # portable format actually exports (snippets/silos/archives, or the
        # project order); settings-only churn never bumps it, so the backup
        # scheduler can skip re-copying an unchanged project.
        self._exported_content_gen = 0
        # The settings keys THIS save committed (PERF-004 mirror dirty probe).
        self.last_save_settings_keys = []
        # PERF-002: the normal-temp SLOT INDICES this save changed, per
        # category. Sync-Project/per-silo links publish normal temp_presets;
        # a precise owner set lets the caller push only the affected slots
        # instead of re-digesting every bound silo after a single edit.
        self.last_save_temp_slots = {}
        self.last_save_had_temp_text = False
        # Throttle for the SQLite .bak safety copy, PER PROFILE: profiles have
        # different DB/.bak files, and one profile's recent backup must never
        # suppress another profile's (the old single scalar did exactly that
        # when switching profiles back-to-back).
        self._last_backup_time_by_profile = {}
        # CORE-002: the startup safety-snapshot gate is bound to the ACTIVE
        # database generation, not to this state object. `None` means no gate is
        # in force (small DB, old schema, or already launched). The first
        # mutating save waits on the current context's Event.
        self._startup_backup_ctx = None
        self._startup_backup_gen = 0
        self.init_db()

    @property
    def _startup_backup_ready(self):
        """Compatibility view: the current context's ``ready`` Event, or None."""
        return self._startup_backup_ctx.ready if self._startup_backup_ctx else None

    @property
    def _startup_backup_failed(self):
        return self._startup_backup_ctx.failed if self._startup_backup_ctx else False

    def reset_data(self):
        self.data = {
            "categories": {"Code": [None]*100, "Text": [None]*100, "Misc": [None]*100},
            "cats_order": ["Code", "Text", "Misc"],
            "temp_presets_all": {"Code": [""]*10, "Text": [""]*10, "Misc": [""]*10},
            "archive_temp_presets_all": {"Code": [], "Text": [], "Misc": []},
            "last_text": "", "last_tab_idx": 0, "last_geometry": "", "active_temp_slot": 0,
            "font_size": 11, "sidebar_font_size": 10, "preview_mode": "None", "paste_mode": "Plain", "tray_visible": "True", "global_hotkey": "Alt+X",
            "pie_menu_hotkey": "Shift+Alt+X", "lock_window_hotkey": "Alt+E", "always_on_top_hotkey": "Alt+S",
            "close_on_focus_loss": "True", "ctrl_c_closes": "True", "hk_italic": "Ctrl+I", "hk_underline": "Ctrl+U", "theme": "Default", "ui_scale": "1.00", "button_scale": "1.00", "window_locked": "False", "silo_last_edited": {}, "pinned_silos": [], "silo_last_edited_all": {}, "pinned_silos_all": {}, "silo_ticked": [], "silo_ticked_all": {}, "silo_selected": [], "silo_selected_all": {}, "silo_children": {}, "silo_children_all": {}, "silo_collapsed": [], "silo_collapsed_all": {}, "silo_gaps": [], "silo_gaps_all": {}, "silo_gap_names": {}, "silo_gap_names_all": {}, "hidden_categories": [], "silo_colors": {}, "silo_colors_all": {}, "silo_folders": {}, "silo_folders_all": {}, "archive_silo_folders": {}, "archive_silo_folders_all": {}, "silo_project_paths": {}, "silo_project_paths_all": {}, "silo_type_all": {}, "silo_session_all": {}, "archive_project_paths": {}, "archive_project_paths_all": {}, "folder_trash_log": [],
            "sidebar_right": "False", "sound_ui": "False", "sound_typewriter": "False", "sound_volume": "5", "portable_backup_enabled": "True", "language": "EN",
            "customize_toolbar": "False", "toolbar_order": "", "code_auto_gutter": "False",
            # {logical category: physical filesystem component} — stable
            # physical identity across category renames, allocated lazily.
            "category_file_dirs": {},
        }
        # The shipped look (T-695): the baked profile wins over the bare
        # literals above, which stay as the last-resort skeleton. copy.deepcopy
        # because the values are mutable and a module-level dict handed out by
        # reference would let one profile's edits leak into the next
        # reset_data() — and into every test that touches them.
        self.data.update(copy.deepcopy(DEFAULT_PROFILE))

    def switch_profile(self, new_profile_id, save_current=True):
        """Move to ``new_profile_id``'s database, transactionally.

        ``save_current`` defaults True for the state-level contract (a direct
        caller must commit its own data). The UI's ``change_profile`` passes
        ``save_current=False``: the WINDOW owns the final UI-aware save (it
        alone knows the live editor/widget state), so the state layer must not
        issue a hidden second write — two owners of pre-switch persistence
        double the backup/sync side effects for no safety gain.

        Atomicity (P0-1): the OLD profile must be left entirely intact
        (connection, id, path, data, dirty flag, backup authority) whenever
        the transition cannot complete. A failed final A save REFUSES the
        switch and returns False having changed nothing. A corrupt/loading B
        RESTORES A before re-raising, so State is never stranded bound to a
        half-initialised B while Main still holds A's data. Ownership of A's
        connection and A's backup generation are only retired after B has
        loaded successfully — W6 (Ticket 02): A's backup authority is part of
        the transaction, so a failed B transition must not leave A's startup
        safety gate revoked/poisoned (the Wave-5 early revocation made the
        restored A context finish SUPERSEDED).
        """
        if self.conn:
            if save_current:
                if not self.save_data_to_db(self.data.get("last_text", ""), force=True):
                    # Old-profile save failed: refuse to leave A at all.
                    return False
            old_conn = self.conn
            old_profile_id = self.profile_id
            old_db_path = self.db_path
            old_data = self.data
            old_dirty = self._db_dirty
            # CORE-002: the startup-backup gate is per-profile; keep A's context
            # so a failed B transition can restore A's gate and keep saving.
            old_ctx = self._startup_backup_ctx
            old_gen = self._startup_backup_gen
            # Tentatively point at B, but keep A's objects so we can restore.
            self.profile_id = new_profile_id
            self.db_path = get_db_path(new_profile_id)
            self._db_dirty = False
            self.reset_data()
            try:
                self.init_db()
            except Exception:
                # Restore A entirely before re-raising: State must never be
                # left bound to a B that failed to load. A's backup generation
                # was never revoked (revocation happens only at the commit
                # point below), so A's pending/restored safety gate stays valid.
                if self.conn is not old_conn:
                    try:
                        self.conn.close()
                    except Exception:
                        pass
                self.conn = old_conn
                self.profile_id = old_profile_id
                self.db_path = old_db_path
                self.data = old_data
                self._db_dirty = old_dirty
                self._startup_backup_ctx = old_ctx
                self._startup_backup_gen = old_gen
                raise
            # Success: only now retire A's connection AND A's backup authority
            # (commit point). A is the only destination whose .bak is being
            # retired here; revoking before B was known-good was the poison.
            try:
                old_conn.close()
            except Exception:
                pass
            try:
                _revoke_backup_generation(old_db_path)
            except Exception:
                pass
            return True
        else:
            self.profile_id = new_profile_id
            self.db_path = get_db_path(self.profile_id)
            self._db_dirty = False
            self.reset_data()
            self.init_db()
            return True

    def _get_db_version(self, path):
        """Read-only probe: return the PRAGMA user_version or None if unreadable."""
        try:
            conn = _open_read_only(path)
            try:
                row = conn.execute("PRAGMA user_version").fetchone()
                return row[0] if row else None
            finally:
                conn.close()
        except Exception:
            return None

    def _is_current_schema(self, path):
        """Read-only probe: is ``path`` already CURRENT_SCHEMA_VERSION with the
        mandatory tables? Returns False on any read error (treat an unknown
        file as needing a synchronous validated backup, never as skip-safe)."""
        try:
            conn = _open_read_only(path)
            try:
                version = conn.execute("PRAGMA user_version").fetchone()[0]
                if version != CURRENT_SCHEMA_VERSION:
                    return False
                tables = {r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'")}
                return _MANDATORY_TABLES <= tables
            finally:
                conn.close()
        except Exception:
            return False

    def startup_safety_status(self, wait_timeout=None):
        """W6 Ticket 01: canonical outcome-aware startup-safety query.

        Returns one of the :class:`_StartupBackupContext.OUTCOME_*` values.
        Use this from every mutating path; never infer safety from
        ``ready.is_set()`` alone.
        """
        ctx = self._startup_backup_ctx
        if ctx is None:
            return _StartupBackupContext.OUTCOME_NOT_REQUIRED
        if wait_timeout is not None and not ctx.ready.is_set():
            if not ctx.ready.wait(max(0.0, wait_timeout)):
                return _StartupBackupContext.OUTCOME_TIMEOUT
        if not ctx.ready.is_set():
            return _StartupBackupContext.OUTCOME_PENDING
        return ctx.outcome

    def _await_startup_safety_snapshot(self, timeout=_STARTUP_RECOVERY_DEADLINE):
        """Outcome-aware bounded wait for the startup safety snapshot.

        W6 (Ticket 01/03): a persistence safety barrier is successful ONLY
        when the required artifact was actually published. ``ready`` means
        the worker finished — not that safety exists. This helper returns
        the explicit context outcome and refuses to treat a completed
        FAILED/SUPERSEDED run as safe.

        Returns:
            OUTCOME_PUBLISHED / OUTCOME_NOT_REQUIRED -> caller may mutate
            OUTCOME_TIMEOUT -> deadline expired before completion
            OUTCOME_FAILED / OUTCOME_SUPERSEDED -> worker finished without
                publishing a validated artifact

        The live DB is untouched on every non-PUBLISHED result; the caller
        (loader recovery, durable save) decides the controlled failure.
        """
        ctx = self._startup_backup_ctx
        if ctx is None:
            return _StartupBackupContext.OUTCOME_NOT_REQUIRED
        if not ctx.ready.wait(timeout=max(0.0, timeout)):
            return _StartupBackupContext.OUTCOME_TIMEOUT
        return ctx.outcome

    def _await_startup_safety_snapshot_bounded(self, timeout=5.0):
        """Return explicit outcome for a bounded durable startup wait."""
        return self._await_startup_safety_snapshot(timeout=timeout)

    def _start_safety_snapshot_async(self, dest):
        """T-818 + CORE-002 + T03: produce the validated startup `.bak` snapshot
        on a single tracked background job instead of the startup thread.

        Each call creates a FRESH context bound to the current database/path, so
        every profile gets its own gate. The worker captures that context and
        only ever releases/flags it — a stale worker from an earlier profile can
        never publish into a newer profile's gate.

        The context records an EXPLICIT outcome (T03 / W2-P0-005): a worker
        that was denied publication (draining) or superseded by a newer
        generation returns ``ready`` with outcome SUPERSEDED — never a
        PUBLISHED-looking success. ``ready`` means only "the physical worker
        finished", and the recovery policy reads ``outcome`` separately.
        """
        import threading

        self._startup_backup_gen += 1
        ctx = _StartupBackupContext(self.db_path, self._startup_backup_gen)
        self._startup_backup_ctx = ctx
        src = self.db_path
        # CORE-003 + T01: the startup snapshot publishes into the SAME `.bak`
        # destination as the periodic worker, so it claims the same generation
        # authority via the physical-worker registry and aborts if a newer
        # owner takes over.
        own_key, own_gen, token = _backup_register_worker_bounded(src)
        dest_path = dest
        if own_key is None:
            ctx.outcome = _StartupBackupContext.OUTCOME_SUPERSEDED
            ctx.ready.set()
            return

        def run():
            try:
                import sqlite3

                c = sqlite3.connect(src)
                try:
                    try:
                        tmp = _prepare_backup_candidate(c, dest_path)
                    except Exception:
                        ctx.outcome = _StartupBackupContext.OUTCOME_FAILED
                        logger.exception(
                            "startup database backup (background) failed; "
                            "the live database is unaffected")
                        return
                    try:
                        if _backup_publish_candidate_authorized(
                                tmp, dest_path, own_key, own_gen):
                            ctx.outcome = (
                                _StartupBackupContext.OUTCOME_PUBLISHED)
                        else:
                            ctx.outcome = (
                                _StartupBackupContext.OUTCOME_SUPERSEDED)
                    except Exception:
                        ctx.outcome = _StartupBackupContext.OUTCOME_FAILED
                        logger.exception(
                            "startup database backup (background) failed; "
                            "the live database is unaffected")
                finally:
                    c.close()
            finally:
                _backup_retire_worker(own_key, token)
                ctx.ready.set()

        worker = threading.Thread(target=run, daemon=True,
                                  name="fp-startup-backup")
        try:
            worker.start()
        except Exception:
            _backup_rollback_worker(own_key, own_gen, token)
            ctx.outcome = _StartupBackupContext.OUTCOME_FAILED
            ctx.ready.set()
            raise

    def init_db(self):
        try:
            # CORE-002: each database generation owns its own startup-backup
            # gate; clear any carried-over context so only THIS init_db's
            # snapshot (if any) binds a gate for the now-active profile.
            self._startup_backup_ctx = None
            # T05: scavenge stale random-temp WAL/SHM sidecars once per data
            # directory on startup (crashed PREPARE/PUBLISH orphans). Runs
            # only once per dir so repeated init_db (profile switch) does not
            # re-scan.
            _scavenge_stale_temp_sidecars_once(os.path.dirname(self.db_path))
            backup_dest = self.db_path + ".bak"
            # T-818 / CORE-002: a pre-connect safety copy is mandatory BEFORE a
            # migration writes to a file whose schema we are about to change.
            # For an already-current-schema DB we move that validated snapshot
            # off the startup thread (see _start_safety_snapshot_async) when
            # size > 24576 without weakening migration safety or recoverability.
            # For a legacy non-current schema DB, the synchronous safety backup
            # is MANDATORY regardless of file size; if it fails, startup refuses
            # and destructive migration is NEVER executed.
            if os.path.exists(self.db_path):
                v = self._get_db_version(self.db_path)
                if v is not None and v > CURRENT_SCHEMA_VERSION:
                    # Future schema: do not touch or back up; _migrate_schema
                    # will raise UnsupportedSchemaVersion as required.
                    pass
                elif self._is_current_schema(self.db_path):
                    if os.path.getsize(self.db_path) > 24576:
                        self._start_safety_snapshot_async(backup_dest)
                elif v is not None and 0 <= v < CURRENT_SCHEMA_VERSION:
                    # Handoff §8: a migration is a high-risk operation and must
                    # be preceded by a PROTECTED checkpoint. The `.bak` below is
                    # single-slot — the next migration overwrites it — so it
                    # cannot be the only copy behind a schema change. A versioned
                    # generation is published first when it can be; the `.bak`
                    # remains the mandatory refusal gate, so startup never
                    # becomes dependent on the new path being writable.
                    try:
                        from fastprompter.utils.db_backup import checkpoint
                        checkpoint(self.db_path, "migration")
                    except Exception as exc:              # noqa: BLE001
                        # SRC-199 Wave E: a schema migration rewrites the
                        # store. The single-slot .bak is overwritten by the
                        # next migration, so it is not an adequate recovery
                        # point for a destructive operation. Refuse the
                        # migration while the legacy database is intact.
                        logger.error(
                            "pre-migration checkpoint could not be published "
                            "(%s); refusing the destructive schema migration",
                            exc, exc_info=True)
                        raise RuntimeError(
                            "pre-migration checkpoint failed; the schema "
                            "migration is refused and the database is "
                            "unchanged") from exc
                    src = sqlite3.connect(self.db_path)
                    try:
                        # validated as a faithful readable COPY, not as a
                        # post-migration restore candidate: the legacy shape
                        # (and any fail-closed row) is precisely what must be
                        # preserved here — see _assert_snapshot_readable.
                        _backup_atomically(src, backup_dest,
                                           validate=_assert_snapshot_readable)
                    finally:
                        src.close()

            self.conn = connect_app_db(self.db_path)

            # Versioned, transactional schema migrations. A failure here
            # raises (and rolls back), so a broken migration can never be
            # mistaken for a working one — startup refuses loudly instead.
            _migrate_schema(self.conn, self.data["cats_order"][0] if self.data.get("cats_order") else "Code")
            self.conn.commit()

            # CORE-003: the live schema may be structurally complete but still
            # carry rows that init_db deterministically refuses (fatal temp/archive
            # slot overflows). Catch that BEFORE any loader-side mutation writes
            # to the database — otherwise the recovery UPDATE below can race the
            # safety snapshot and the first mutation may land on a database that
            # the loader will then refuse.
            _assert_loader_rows(self.conn, exc=DatabaseOverflowError)

            cur = self.conn.cursor()

            # T-1222: the row-presence marker is scoped to THE database being
            # read. init_db() may run twice on one State (tests rebind
            # db_path), and a stale marker from the previous database would
            # strip the legacy floor off a database that never earned it.
            self.data.pop("silo_row_presence", None)

            _retired_rows = []
            _structured_rewrite = []   # (key, canonical_json) rows to re-encode
            for row in cur.execute('SELECT key, value FROM settings'):
                key, raw = row[0], row[1]
                if key in _STRUCTURED_CODECS:
                    # one codec contract per structured key (P1-15): wrong-
                    # type valid JSON and undecodable rows both fall back to
                    # the key's own correct default, never a foreign type
                    expected, default, legacy_ast = _STRUCTURED_CODECS[key]
                    self.data[key] = _decode_structured_setting(
                        key, raw, expected, default, legacy_ast)
                    # CORE-003: a row written with str(dict) decodes fine via
                    # ast, but its encoding then matches _last_saved_settings,
                    # so a later save sees no diff and the legacy blob stays
                    # on disk forever. Persist the canonical form now; the
                    # rewrite is idempotent for rows already canonical.
                    if legacy_ast:
                        canon = _encode_setting_value(key, self.data[key])
                        if raw != canon:
                            _structured_rewrite.append((key, canon))
                elif key in ('last_tab_idx', 'active_temp_slot', 'font_size',
                             'sidebar_font_size'):
                    try: self.data[key] = int(raw) if raw else 0
                    except (ValueError, TypeError): self.data[key] = 0
                elif key == "text_file_paste_style":
                    # A malformed/unsupported persisted value resolves to the
                    # documented path fallback here and the canonical row is
                    # rewritten, so editor, combo and bake cannot disagree.
                    style = normalize_text_file_paste_style(raw)
                    self.data[key] = style
                    if raw != style:
                        _structured_rewrite.append((key, style))
                elif key in ('ui_scale', 'window_locked', 'sidebar_right'):
                    self.data[key] = raw
                elif key == 'hide_font':
                    continue
                elif key in _RETIRED_SETTINGS:
                    _retired_rows.append(key)
                    continue
                else: self.data[key] = raw

            # CORE-003: retire removed Watcher subsystem settings. Only when a
            # row actually exists: an unconditional DELETE turns every load
            # (including a profile switch beside a live connection) into a
            # write, and a write here can lose the busy race and abort the
            # whole load. Best-effort by design — the loader already ignores
            # these keys and the encoder never writes them back, so a failed
            # delete costs nothing but a retry on the next start.
            if _retired_rows:
                placeholders = ",".join("?" * len(_retired_rows))
                try:
                    with self.conn:
                        cur.execute(
                            f"DELETE FROM settings WHERE key IN ({placeholders})",  # nosec B608 - only '?' placeholders; values bound separately
                            _retired_rows)
                except sqlite3.Error:
                    logger.warning("could not retire settings %s; they stay "
                                   "ignored on load and will be retried",
                                   sorted(set(_retired_rows)))

            # CORE-003: re-encode the legacy str() rows just decoded. Runs after
            # _assert_loader_rows so a recovery write can never race the safety
            # snapshot onto a database the loader would then refuse.
            if _structured_rewrite:
                try:
                    with self.conn:
                        cur.executemany(
                            "INSERT OR REPLACE INTO settings(key, value) VALUES (?, ?)",
                            _structured_rewrite)
                except sqlite3.Error:
                    logger.warning("could not re-encode legacy structured "
                                   "settings %s; they stay as-is and the "
                                   "next save retries",
                                   sorted({k for k, _ in _structured_rewrite}))

            # Migration: old codex_gauges -> provider-neutral limit_gauges.
            # Preserve the user's existing choice; new key wins if both set.
            if "limit_gauges" not in self.data and "codex_gauges" in self.data:
                self.data["limit_gauges"] = self.data["codex_gauges"]

            for cat in self.data['cats_order']:
                 if cat not in self.data['categories']: self.data['categories'][cat] = [None]*100

            # Safe recovery of out-of-range snippet rows (presets). Snippet
            # slots are pure array indexes — nothing cross-references them —
            # so moving an overflow row to a FREE 0..99 slot preserves the
            # data without aliasing (a free target can never coalesce two
            # distinct snippets). This is what the old buggy saver's
            # slot-100 writes need: without it the app refuses to start on
            # any DB that ever hit the bug. We only fail closed when the
            # category is genuinely full — then placement would require
            # coalescing and the DB is left untouched.
            _raw_presets = list(cur.execute(
                'SELECT rowid, category, slot, name, content, last_edited FROM presets'))
            _occupied_by_cat = {}
            for row in _raw_presets:
                _rowid, cat, slot, name, content, last_edited = row
                if not isinstance(slot, int) or slot < 0 or slot >= 100:
                    continue
                _occupied_by_cat.setdefault(cat, set()).add(slot)
            _unmigratable = []
            _preset_moves = []   # (rowid, cat, target_slot)
            _used_targets = {}
            for row in _raw_presets:
                _rowid, cat, slot, name, content, last_edited = row
                if isinstance(slot, int) and 0 <= slot < 100:
                    continue
                if cat not in self.data["categories"]:
                    self.data["categories"][cat] = [None]*100
                occupied = _occupied_by_cat.setdefault(cat, set())
                used = _used_targets.setdefault(cat, set())
                target = next((i for i in range(100)
                               if i not in occupied and i not in used), None)
                if target is None:
                    _unmigratable.append((cat, slot))
                    continue
                _preset_moves.append((_rowid, cat, target))
                used.add(target)
            if _unmigratable:
                raise DatabaseOverflowError(
                    "presets carries slot index >= 100 or <0 and the category is "
                    "full (0..99) — placement would require merging two distinct "
                    "snippets, so the database is left untouched. Offending rows: "
                    + ", ".join(f"{c}@{s}" for c, s in _unmigratable[:20]))
            if _preset_moves:
                # CORE-002: recovery writes are mutations of the live copy and
                # must not outrun the promised pre-mutation safety snapshot --
                # otherwise the eventual .bak can hold the already-repaired
                # state instead of the recoverable original.
                # W6 (Ticket 01/03): outcome-aware gate. `ready` means the
                # worker finished, NOT that safety was published. A bounded
                # wait must end PUBLISHED or the recovery is refused and the
                # DB row stays untouched.
                _recovery_outcome = self._await_startup_safety_snapshot()
                if _recovery_outcome not in (
                        _StartupBackupContext.OUTCOME_PUBLISHED,
                        _StartupBackupContext.OUTCOME_NOT_REQUIRED):
                    raise StartupSafetyUnavailableError(
                        f"cannot recover out-of-range preset rows: startup "
                        f"safety snapshot outcome={_recovery_outcome}; the "
                        f"database is left unchanged")
                logger.warning(
                    "recovering %d out-of-range snippet row(s) into empty slots: %s",
                    len(_preset_moves),
                    ", ".join(f"{cat}@{target}" for _rid, cat, target in _preset_moves))
                with self.conn:
                    for _rowid, _cat, _target in _preset_moves:
                        cur.execute(
                            'UPDATE presets SET slot=? WHERE rowid=?',
                            (_target, _rowid))

            for row in cur.execute('SELECT category, slot, name, content, last_edited FROM presets'):
                cat, slot, name, content, last_edited = row
                # CORE-004: a persisted snippet category is authoritative for
                # its own rows even when it is missing from cats_order (the
                # ordering metadata is not existence authority). Create a
                # backing category; visibility/order stay governed by
                # cats_order, so recovery never silently re-orders projects.
                if cat not in self.data["categories"]:
                    self.data["categories"][cat] = [None]*100
                if not isinstance(slot, int) or slot < 0 or slot >= 100:
                    continue
                self.data["categories"][cat][slot] = {"name": name, "text": content, "last_edited": last_edited or 0}

            # T-1222: the default ten are a floor for LEGACY databases only.
            # A database the row-presence saver has written carries the exact
            # extent in its rows (a shrunk project holds exactly its slots),
            # so seeding ten would resurrect phantom silos after a real
            # deletion. Without the marker the row set says nothing about
            # empty slots (the old saver dropped them), so the floor stays.
            exact_extent = self.data.get("silo_row_presence") == "1"
            temps = {cat: ([] if exact_extent else [""]*10)
                     for cat in self.data["cats_order"]}
            overflow = []
            db_temp_rows = set()
            for row in cur.execute('SELECT category, slot, content FROM temp_presets_v2 ORDER BY slot ASC'):
                cat, slot, content = row
                if cat not in temps: temps[cat] = [] if exact_extent else [""]*10
                if not isinstance(slot, int): continue
                # A slot outside 0..99 is legacy corruption. Clamping a
                # negative slot onto slot 0 (or slot 99 onto a distinct silo)
                # would silently ALIAS two distinct rows, so any out-of-range
                # slot is refused and the on-disk database is left untouched
                # (fail closed, one strict range validator for every loader).
                if slot < 0 or slot >= 100:
                    overflow.append((cat, slot))
                    continue
                db_temp_rows.add((cat, slot, content or ""))
                while len(temps[cat]) <= slot:
                    temps[cat].append("")
                temps[cat][slot] = content
            if overflow:
                raise DatabaseOverflowError(
                    "temp_presets_v2 carries slot index >= 100 (legacy corruption); "
                    "refusing to merge rows onto slot 99. Offending rows: "
                    + ", ".join(f"{c}@{s}" for c, s in overflow[:20]))
            self.data["temp_presets_all"] = {k: v[:100] for k, v in temps.items()}

            arc_temps = {cat: [] for cat in self.data["cats_order"]}
            arc_overflow = []
            db_arc_rows = set()
            for row in cur.execute('SELECT category, slot, content FROM archive_temp_presets_v2 ORDER BY slot ASC'):
                cat, slot, content = row
                if cat not in arc_temps: arc_temps[cat] = []
                if not isinstance(slot, int): continue
                if slot < 0 or slot >= 100:
                    arc_overflow.append((cat, slot))
                    continue
                db_arc_rows.add((cat, slot, content or ""))
                while len(arc_temps[cat]) <= slot:
                    arc_temps[cat].append("")
                arc_temps[cat][slot] = content
            if arc_overflow:
                raise DatabaseOverflowError(
                    "archive_temp_presets_v2 carries slot index >= 100 (legacy "
                    "corruption); refusing to merge rows onto slot 99. Offending "
                    "rows: " + ", ".join(f"{c}@{s}" for c, s in arc_overflow[:20]))
            self.data["archive_temp_presets_all"] = {k: v[:100] for k, v in arc_temps.items()}

            # Setup current tab proxies
            hidden = set(self.data.get("hidden_categories", []))
            visible = [c for c in self.data.get("cats_order", []) if c not in hidden]
            if not visible:
                visible = self.data.get("cats_order", [])
            active_cat = visible[min(coerce_int_setting(
                self.data.get("last_tab_idx", 0)), len(visible) - 1)] \
                if visible else "Code"
            if active_cat not in self.data["temp_presets_all"]:
                self.data["temp_presets_all"][active_cat] = (
                    [] if exact_extent else [""]*10)
            if active_cat not in self.data["archive_temp_presets_all"]: self.data["archive_temp_presets_all"][active_cat] = []
            self.data["temp_presets"] = self.data["temp_presets_all"][active_cat]
            self.data["archive_temp_presets"] = self.data["archive_temp_presets_all"][active_cat]

            if "active_temp_slot" not in self.data: self.data["active_temp_slot"] = 0

            self._db_dirty = False
            # the saved-markers reflect EXACTLY the rows the database held
            self._snapshot_state(temp_rows=db_temp_rows, arc_rows=db_arc_rows)

            # T-1222: conservative structural-extent recovery. A DB written
            # by the empty-row-dropping saver carries only non-empty temp
            # rows, so the default-10 loader above would reconstruct a
            # shrunken list and the gap anchors beyond it would then be
            # pruned as "fallen off the end". Slot-owned metadata proves the
            # real extent: extend (never shrink) each category to cover its
            # highest owned slot. The extension runs AFTER the saved-snapshot
            # on purpose — the recovered rows are not in the DB yet, and
            # keeping them out of _last_saved_temp/_last_saved_arc makes the
            # next save in that domain write them explicitly, permanently
            # repairing the database instead of leaning on recovery forever.
            temp_repaired, arc_repaired = _recover_structural_extents(self.data)
            if temp_repaired:
                self._dirty_temp = getattr(self, "_dirty_temp", 0) + 1
            if arc_repaired:
                self._dirty_arc = getattr(self, "_dirty_arc", 0) + 1

            # T-1227: backfill + validate the stable silo identity anchor.
            # Every persisted normal/archive row (INCLUDING empty rows —
            # T-1222: row presence is existence) must own exactly one
            # immutable silo_id. An old DB simply lacks them: migrate safely,
            # one ID per existing silo, no text rewritten. An ID that would
            # collide (impossible duplicate silo_id) is regenerated — content
            # is more important than identity metadata, and nothing is
            # deleted here.
            self._load_silo_identities()
        except MigrationError:
            # A failed migration must never be swallowed: refusing to start
            # loudly is what protects the half-migrated database.
            raise
        except Exception:
            # The startup .bak (taken before connecting) is preserved, and
            # the app refuses to boot on defaults that could then be saved
            # over a recoverable database. A DB we cannot read is a loud
            # failure, never a silent reset.
            logger.exception("database load failed; refusing to run on a "
                             "database that could not be read")
            raise

    # ------------------------------------------------------------------
    # T-1227 — stable silo identity anchor + committed-text history
    # ------------------------------------------------------------------

    def _new_silo_id(self):
        """A fresh immutable silo id. Never derived from text, title, folder
        or slot — a duplicate-content silo must get a DIFFERENT id."""
        import uuid
        return uuid.uuid4().hex

    def _load_silo_identities(self):
        """Load/validate/migrate the silo_identity_v1 anchor at startup.

        * every persisted (category, space, slot) row gets one silo_id;
        * empty rows get ids too (T-1222: empty IS an existing silo);
        * an id owned by TWO active slots is a hard integrity violation —
          the duplicate is regenerated (never deleted, content wins);
        * identity rows without a silo row (deleted silos) are dropped;
        * a successful migration marks the identity domain dirty so the
          first save persists the backfill in the SAME transaction family.
        """
        import sqlite3 as _sq

        try:
            rows = list(self.conn.execute(
                "SELECT category, is_archive, slot, silo_id "
                "FROM silo_identity_v1"))
        except _sq.Error:
            rows = []
        existing = {}
        for cat, is_arc, slot, sid in rows:
            if isinstance(cat, str) and isinstance(slot, int) \
                    and isinstance(sid, str) and sid:
                existing[(cat, 1 if is_arc else 0, slot)] = sid
        seen_ids = {}
        for key, sid in list(existing.items()):
            if sid in seen_ids:
                # impossible duplicate: regenerate, keep every row
                logger.error(
                    "silo_identity_v1 duplicate silo_id %s at %r and %r; "
                    "regenerating the newer one (content preserved)",
                    sid, seen_ids[sid], key)
                existing[key] = sid = self._new_silo_id()
            seen_ids[sid] = key

        live_slots = {}
        for is_arc, all_key in ((0, "temp_presets_all"),
                                (1, "archive_temp_presets_all")):
            for cat, slots in (self.data.get(all_key) or {}).items():
                for i in range(len(slots)):
                    if 0 <= i < 100:
                        live_slots[(cat, is_arc, i)] = True
        changed = False
        target = {}
        for key in live_slots:
            sid = existing.get(key)
            if sid is None:
                sid = self._new_silo_id()
                changed = True
            target[key] = sid
        if len(target) != len(existing):
            changed = True
        # CORE-002: do NOT commit identity backfill to disk here before the
        # startup safety snapshot is published. The repaired target mapping is
        # kept in memory, marked dirty, and committed through
        # _sync_silo_identities_locked() in the first save transaction under the
        # canonical snapshot barrier.
        self.silo_identities = target
        self._silo_id_dirty = changed
        return target

    def silo_id_for(self, category, is_archive, slot):
        """The stable id owning (category, space, slot), or None.

        Falls back to a deterministic PENDING id when the anchor has not
        been loaded yet, so callers can compare identities without None
        collisions. A PENDING id is never persisted as such."""
        ids = getattr(self, "silo_identities", None)
        if ids is None:
            return f"pending::{category!r}:{int(bool(is_archive))}:{int(slot)}"
        return ids.get((category, int(bool(is_archive)), int(slot)))

    def committed_silo_identities(self):
        """The identity mapping that pairs with the committed slot rows.

        CORE-001: text-history ownership diffs identities, so the previous
        side needs the identity map AS COMMITTED -- never the live map a
        structural operation may already have remapped. The post-commit
        marker is authoritative once this session has committed; before that
        (startup of a fresh session, or after a rolled-back save) the
        persisted anchor table IS the last commit. Returns a dict, or None
        when neither source is readable: the caller then queues nothing
        rather than pairing two different ownership epochs."""
        import sqlite3 as _sq
        saved = getattr(self, "_silo_ids_saved", None)
        if saved is not None:
            return dict(saved)
        if self.conn is None:
            return None
        try:
            rows = self.conn.execute(
                "SELECT category, is_archive, slot, silo_id "
                "FROM silo_identity_v1")
        except _sq.Error:
            return None
        out = {}
        for cat, is_arc, slot, sid in rows:
            if isinstance(cat, str) and isinstance(slot, int) \
                    and isinstance(sid, str) and sid:
                out[(cat, 1 if is_arc else 0, int(slot))] = sid
        return out

    def remap_silo_identities(self, category, is_archive, remap, drop=()):
        """Move identity anchors WITH their silos across a reorder, insert or
        delete (T-1227). ``remap(slot) -> new_slot`` for surviving slots;
        ``drop`` lists slots that were removed. Only the given
        (category, space) namespace is touched. Marks the identity domain
        dirty so the next save commits the new mapping atomically."""
        ids = getattr(self, "silo_identities", None)
        if ids is None:
            return
        is_arc = 1 if is_archive else 0
        drop = {int(s) for s in drop}
        moved = {}
        for (cat, arc, slot), sid in ids.items():
            if cat != category or arc != is_arc:
                moved[(cat, arc, slot)] = sid
                continue
            if slot in drop:
                continue
            try:
                new_slot = int(remap(slot))
            except Exception:
                new_slot = slot
            moved[(cat, arc, new_slot)] = sid
        if moved != ids:
            ids.clear()
            ids.update(moved)
            self._silo_id_dirty = True

    def swap_silo_identities(self, category, key_a, key_b):
        """Swap two identity anchors across spaces (T-1227 cross-space swap).

        ``key`` is ``(is_archive, slot)``. Used by ``swap_cross_temp_slots``,
        which exchanges content BETWEEN the normal and archive lists rather
        than shifting a single list."""
        ids = getattr(self, "silo_identities", None)
        if ids is None:
            return
        (arc_a, slot_a), (arc_b, slot_b) = key_a, key_b
        ka = (category, 1 if arc_a else 0, int(slot_a))
        kb = (category, 1 if arc_b else 0, int(slot_b))
        if ka == kb:
            return
        sa = ids.get(ka)
        sb = ids.get(kb)
        if sa is None and sb is None:
            return
        if sb is not None:
            ids[ka] = sb
        else:
            ids.pop(ka, None)
        if sa is not None:
            ids[kb] = sa
        else:
            ids.pop(kb, None)
        self._silo_id_dirty = True

    def move_silo_identity(self, src_cat, src_archive, src_slot,
                           dst_cat, dst_archive, dst_slot):
        """Move one identity anchor across categories/spaces (T-1227).

        Used by the cross-category silo transfer: the silo_id and its whole
        text-history chain follow the silo to its new (category, space, slot).
        The source key is dropped so the destination does not inherit a
        second anchor, and the domain is marked dirty for the next save txn."""
        ids = getattr(self, "silo_identities", None)
        if ids is None:
            return
        ska = (src_cat, 1 if src_archive else 0, int(src_slot))
        dka = (dst_cat, 1 if dst_archive else 0, int(dst_slot))
        if ska == dka:
            return
        sid = ids.pop(ska, None)
        if sid is None:
            return
        ids[dka] = sid
        self._silo_id_dirty = True

    def _sync_silo_identities_locked(self, cur):
        """Reconcile the identity table with the live slot extents INSIDE a
        save transaction. Called with the caller's cursor so identity
        commits atomically with the silo rows it describes (T-1227)."""
        ids = getattr(self, "silo_identities", None)
        if ids is None:
            return
        live = {}
        for is_arc, all_key in ((0, "temp_presets_all"),
                                (1, "archive_temp_presets_all")):
            for cat, slots in (self.data.get(all_key) or {}).items():
                for i in range(len(slots)):
                    live[(cat, is_arc, i)] = True
        # rows that vanished (deleted silos) leave the active identity map
        for key in list(ids):
            if key not in live:
                del ids[key]
        for key in live:
            if key not in ids:
                ids[key] = self._new_silo_id()
        if self._silo_id_dirty or ids != getattr(self, "_silo_ids_saved", None):
            cur.execute("DELETE FROM silo_identity_v1")
            cur.executemany(
                "INSERT OR REPLACE INTO silo_identity_v1 "
                "(category, is_archive, slot, silo_id) VALUES (?,?,?,?)",
                [(cat, is_arc, slot, sid)
                 for (cat, is_arc, slot), sid in ids.items()])
            self._silo_ids_saved = dict(ids)
            self._silo_id_dirty = False

    def record_silo_text_history(self, silo_id, before, after, reason):
        """Queue one committed-text transition into the next save txn.

        T-1227 §28: an overwrite that destroys the only copy of OLD must be
        impossible — the recovery transition and the new authoritative row
        commit in the SAME transaction. The queued pairs are drained by
        _save_data_to_db_locked inside its `with self.conn` block."""
        if not silo_id or before == after:
            return
        q = getattr(self, "_pending_silo_history", None)
        if q is None:
            q = self._pending_silo_history = []
        # T-1227: a failed save restores the consumed queue and the caller
        # re-derives the same diff on retry — coalesce the identical
        # transition instead of recording it twice.
        for row in q:
            if row[0] == silo_id and row[1] == (before or "") \
                    and row[2] == (after or ""):
                return
        import hashlib as _h
        def _digest(t):
            return _h.sha256((t or "").encode("utf-8",
                                             "surrogatepass")).hexdigest()
        q.append((silo_id, before or "", after or "",
                  _digest(before), _digest(after), reason))

    SILO_HISTORY_PER_SILO_CAP = 50
    SILO_HISTORY_TOTAL_CAP = 5_000

    def truncate_silo_text_history_after(self, silo_id, seq):
        """Queue removal of a DISCARDED redo branch (T-1227 §15).

        Standard editor semantics: after an undo to B the user commits D, so
        the old C branch must no longer be Ctrl+Y-reachable. Rows with
        ``seq > threshold`` for this silo are abandoned; they are deleted
        inside the same save transaction that commits D, BEFORE D is
        inserted (so D's own new seq survives). The threshold is the seq of
        the transition the cursor currently sits on (0 = drop all)."""
        if not silo_id:
            return
        q = getattr(self, "_pending_silo_history_truncate", None)
        if q is None:
            q = self._pending_silo_history_truncate = []
        q.append((silo_id, int(seq or 0)))

    def _drain_silo_history_locked(self, cur):
        """Persist queued text transitions + bound the history size."""
        import sqlite3 as _sq
        import time as _time
        # T-1227 §15: drop abandoned redo branches FIRST, so the new commit's
        # row (inserted below) is not caught by its own truncation.
        trunc = getattr(self, "_pending_silo_history_truncate", None)
        if trunc:
            for sid, threshold in trunc:
                cur.execute(
                    "DELETE FROM silo_text_history_v1 "
                    "WHERE silo_id=? AND seq>?", (sid, threshold))
            self._pending_silo_history_truncate = []
        q = getattr(self, "_pending_silo_history", None)
        if q:
            cur.executemany(
                "INSERT INTO silo_text_history_v1 "
                "(silo_id, before_content, after_content, before_hash, "
                "after_hash, timestamp, reason) VALUES (?,?,?,?,?,?,?)",
                [(sid, b, a, bh, ah, _time.time(), reason)
                 for (sid, b, a, bh, ah, reason) in q])
            self._pending_silo_history = []
        # bound: per-silo cap + global cap. Pruning runs ONLY after the new
        # authoritative commit (this IS the post-commit point of the txn).
        try:
            counts = list(cur.execute(
                "SELECT silo_id, COUNT(*), MIN(seq) FROM silo_text_history_v1 "
                "GROUP BY silo_id"))
            prune_seqs = []
            for sid, n, min_seq in counts:
                if n > self.SILO_HISTORY_PER_SILO_CAP:
                    rows = list(cur.execute(
                        "SELECT seq FROM silo_text_history_v1 WHERE silo_id=? "
                        "ORDER BY seq DESC LIMIT -1 OFFSET ?",
                        (sid, self.SILO_HISTORY_PER_SILO_CAP)))
                    prune_seqs.extend(r[0] for r in rows)
            total = sum(c for _s, c, _m in counts)
            if total > self.SILO_HISTORY_TOTAL_CAP:
                keep = self.SILO_HISTORY_TOTAL_CAP
                rows = list(cur.execute(
                    "SELECT seq FROM silo_text_history_v1 "
                    "ORDER BY seq DESC LIMIT -1 OFFSET ?", (keep,)))
                prune_seqs.extend(r[0] for r in rows)
            if prune_seqs:
                cur.executemany(
                    "DELETE FROM silo_text_history_v1 WHERE seq=?",
                    [(s,) for s in prune_seqs])
        except _sq.Error:
            # pruning is secondary: never fail the authoritative save over it
            logger.exception("silo text history pruning failed (kept)")

    def silo_text_history_for(self, silo_id):
        """The committed-text transition timeline of one silo, oldest first.
        Each entry: (seq, before, after, timestamp, reason)."""
        import sqlite3 as _sq
        try:
            return [tuple(r) for r in self.conn.execute(
                "SELECT seq, before_content, after_content, timestamp, "
                "reason FROM silo_text_history_v1 WHERE silo_id=? "
                "ORDER BY seq ASC", (silo_id,))]
        except _sq.Error:
            return []

    def validate_silo_lineage(self, dirty_slots=()):
        """Cross-check identity against text lineage. Reports, never repairs.

        The identity anchor is keyed by POSITION -- `(category, is_archive,
        slot)` -- so it is stable only for as long as every structural route
        remembers to call `remap_silo_identities`. That is exactly the kind of
        discipline this whole wave exists to stop relying on, and
        `_load_silo_identities` cannot catch a lapse: two ids cleanly SWAPPED
        produce no duplicate, no orphan, and no change in the row count, so
        every presence and uniqueness check passes while the mapping is
        wrong. The next save then persists the wrong mapping as authoritative,
        and persistent Ctrl+Z starts restoring one silo's history into
        another -- the recovery mechanism turning into a corruption mechanism.

        The check that does not depend on the remap: a silo's newest committed
        `after_hash` must be the hash of the text now sitting in the slot that
        its id maps to. One SHA256 per silo that has any history.

        Returns a list of mismatch dicts (empty when consistent). Slots named
        in `dirty_slots` -- edited since their last commit -- are expected to
        differ and are skipped.

        Deliberately NOT self-healing. There is no way to tell, from the
        outside, whether the identity moved or the text did, and guessing
        would risk relabelling the user's data. The caller's job is to fail
        closed on whatever this reports.
        """
        import hashlib
        import sqlite3 as _sq

        ids = getattr(self, "silo_identities", None)
        if not ids:
            return []
        try:
            rows = self.conn.execute(
                "SELECT h.silo_id, h.after_hash FROM silo_text_history_v1 h "
                "JOIN (SELECT silo_id, MAX(seq) AS seq "
                "      FROM silo_text_history_v1 GROUP BY silo_id) newest "
                "  ON h.silo_id = newest.silo_id AND h.seq = newest.seq")
            newest = {sid: after for sid, after in rows if after}
        except _sq.Error:
            return []
        if not newest:
            return []

        slot_of = {sid: key for key, sid in ids.items()}
        skip = {(c, int(bool(a)), int(s)) for c, a, s in dirty_slots}
        problems = []
        for sid, expected in newest.items():
            key = slot_of.get(sid)
            if key is None:
                # The silo was deleted; its history is retained on purpose.
                continue
            if key in skip:
                continue
            category, is_arc, slot = key
            store = ("archive_temp_presets_all" if is_arc
                     else "temp_presets_all")
            slots = (self.data.get(store) or {}).get(category)
            if slots is None or not (0 <= slot < len(slots)):
                continue
            text = slots[slot] or ""
            got = hashlib.sha256(
                text.encode("utf-8", "surrogatepass")).hexdigest()
            if got != expected:
                problems.append({
                    "silo_id": sid,
                    "category": category,
                    "is_archive": bool(is_arc),
                    "slot": slot,
                    "expected_after_hash": expected,
                    "actual_hash": got,
                    "actual_length": len(text),
                })
        return problems

    def latest_silo_history_seq(self):
        """The newest persisted history sequence, for action-order
        unification after restart (T-1227 §16)."""
        import sqlite3 as _sq
        try:
            row = self.conn.execute(
                "SELECT MAX(seq) FROM silo_text_history_v1").fetchone()
            return int(row[0] or 0)
        except _sq.Error:
            return 0

    def _snapshot_state(self, temp_rows=None, arc_rows=None):
        self._last_saved_presets = {(cat, i, item["name"], item["text"], item.get("last_edited", 0)) for cat, slots in self.data["categories"].items() for i, item in enumerate(slots) if item}
        # T-1222: row presence IS silo existence — every EXISTING slot is
        # represented, including content == "". The saved-markers must match
        # the DATABASE, though, not the in-memory lists: a fresh DB holds no
        # rows at all, and claiming the default ten as already saved would
        # make the first save skip exactly those rows. The loader therefore
        # passes the row sets it actually read; the in-memory derivation is
        # the fallback for callers that have no DB read to hand over.
        if temp_rows is None:
            temp_rows = {(cat, i, content or "") for cat, slots in self.data["temp_presets_all"].items() for i, content in enumerate(slots) if 0 <= i < 100}
        if arc_rows is None:
            arc_rows = {(cat, i, content or "") for cat, slots in self.data["archive_temp_presets_all"].items() for i, content in enumerate(slots) if 0 <= i < 100}
        self._last_saved_temp = temp_rows
        self._last_saved_arc = arc_rows
        self._last_saved_settings = _encode_settings(self.data)

    def mark_dirty(self, domain=None):
        if domain == "settings":
            self._dirty_settings = getattr(self, "_dirty_settings", 0) + 1
        elif domain == "snippets":
            self._dirty_snippets = getattr(self, "_dirty_snippets", 0) + 1
        elif domain == "temp":
            self._dirty_temp = getattr(self, "_dirty_temp", 0) + 1
        elif domain == "arc":
            self._dirty_arc = getattr(self, "_dirty_arc", 0) + 1
        else:
            self._db_dirty = True

    def history_needed(self, force=False) -> bool:
        """PERF-008: could this save contain a silo-text transition at all?

        The transition diff walks every category and every slot in BOTH
        spaces and resolves a silo identity for each row, so a persistence
        that cannot touch silo text still paid that whole traversal. A
        settings-only or snippet-only save is therefore skipped. ``force``,
        an unrelated generic dirty flag and a pending identity mutation still
        take the full diff: a caller that cannot name the domain is not
        permitted to certify that nothing moved.
        """
        if force or self._db_dirty:
            return True
        if getattr(self, "_silo_id_dirty", False):
            return True
        return (self._dirty_temp > self._saved_temp_gen
                or self._dirty_arc > self._saved_arc_gen)

    @property
    def has_pending_changes(self):
        return (
            self._db_dirty
            or getattr(self, "_dirty_settings", 1) > getattr(self, "_saved_settings_gen", 0)
            or getattr(self, "_dirty_snippets", 1) > getattr(self, "_saved_snippets_gen", 0)
            or getattr(self, "_dirty_temp", 1) > getattr(self, "_saved_temp_gen", 0)
            or getattr(self, "_dirty_arc", 1) > getattr(self, "_saved_arc_gen", 0)
        )

    def _sanitize_cat_name(self, name: str) -> str:
        """One safe filesystem component for a category name.

        Delegates to the shared codec so every export path uses the SAME
        deterministic, collision-resistant naming: a hostile or ambiguous
        name becomes a readable prefix plus a stable digest of the original,
        so two different project names can never overwrite each other."""
        from fastprompter.utils.path_safety import fs_component
        return fs_component(name, fallback="unnamed")[0]

    # _export_md_backup and its _safe_write helper lived here: a flat
    # ~/.fastprompter/ mirror of every snippet, silo and archive entry. It had
    # nine unit tests and NOT ONE production caller, which is worse than no
    # backup — it read like a safety net, in review and in the test list, while
    # writing nothing, ever. The dated per-project snapshots in
    # utils/portable_backup.py are the real thing and ARE wired into
    # save_data_to_db. `_sanitize_cat_name` above stays: backup_dialog borrows
    # it for the user-driven export. Removed 31.07.26 (T-633).

    def save_data_to_db(self, current_text, ui_settings=None, force=False, sync=False, durable=False):
        """Persist the current state; returns True ONLY on a clean result.

        Contract (P0-6): True means the database holds the latest state
        (either committed just now, or nothing had changed and the DB was
        already current). False means the write FAILED and the change is
        still dirty — the caller must not report a clean shutdown or release
        the ownership lock. The portable Markdown backup runs only after a
        clean commit, never after a failed one.

        PERF-002: ``force`` and ``durable`` are DIFFERENT axes. ``force=True``
        demands exhaustive reconciliation of every domain (repair, import,
        profile transition). ``durable=True`` only demands a synchronous
        commit of the KNOWN dirty generations before returning — an ordinary
        hide/click-out wants durability, not a full re-scan of state that did
        not change. Both flush the current text through the same authoritative
        path; they differ in whether clean domains are re-encoded anyway.
        """
        with self._lock:
            ok = self._save_data_to_db_locked(
                current_text, ui_settings, force, sync,
                durable=durable)
        if ok:
            # PERF-005 (corrective): a committed generation's deferred backup
            # content must be sourced from committed truth, never from the
            # live mutable data dict. The commit already built these row sets,
            # so retaining them costs no copy; they are replaced (never
            # mutated) by the next commit, and the generation label rides with
            # them.
            from fastprompter.utils.portable_backup import note_committed_view
            note_committed_view(
                self.profile_id, self._exported_content_gen,
                cats_order=tuple(self.data.get("cats_order") or ()),
                preset_rows=self._last_saved_presets,
                temp_rows=self._last_saved_temp,
                arc_rows=self._last_saved_arc)
        if ok and self.data.get("portable_backup_enabled", "True") == "True":
            from fastprompter.utils.portable_backup import run_portable_backup
            # PERF-003: the scheduler receives this profile's exported-content
            # generation so a settings-only save (unchanged export content,
            # already-represented generation, same calendar day) skips the
            # whole O(project) immutable snapshot instead of exporting
            # nothing that changed.
            run_portable_backup(self.data, profile_id=self.profile_id,
                                content_gen=self._exported_content_gen)
        if ok:
            # The versioned DB generation is concept B and is independent of the
            # Markdown export above. It honours the operator's own interval and
            # runs on a background thread: a 70 MB online backup takes about a
            # second and must never stall the commit or the window.
            try:
                from fastprompter.utils.db_backup import (
                    maybe_publish_scheduled,
                )
                maybe_publish_scheduled(self.db_path)
            except Exception:
                from fastprompter.core.logging import logger
                logger.warning("scheduled database backup could not be started",
                               exc_info=True)
        return bool(ok)

    def _dispatch_periodic_backup(self):
        """PERF-001: run the throttled .bak refresh, synchronously by default
        or on the background worker when the GUI opted in via
        ``self.background_backups = True``. The throttle timestamp advances
        ONLY on a successful publication in both modes.

        CORE-006: the completion callback is bound to the profile id
        CAPTURED at dispatch time, never to the mutable current profile at
        completion time — a background job for profile A finishing after the
        State switched to B must advance A's throttle, not stamp A's success
        under B."""
        if getattr(self, "background_backups", False):
            captured_profile_id = self.profile_id
            _schedule_periodic_backup(
                self.db_path, captured_profile_id,
                on_published=lambda pid=captured_profile_id:
                    self._on_backup_published(pid))
            return
        _backup_atomically(self.conn, self.db_path + ".bak")
        import time as _time
        self._last_backup_time_by_profile[self.profile_id] = _time.time()

    def _on_backup_published(self, profile_id=None):
        """Background-worker completion hook: the .bak swap succeeded.

        CORE-006: ``profile_id`` is the immutable key captured when the job
        was scheduled; only that profile's throttle advances."""
        import time as _time
        pid = self.profile_id if profile_id is None else profile_id
        self._last_backup_time_by_profile[pid] = _time.time()

    def _flag_semantic_mass_change(self, current_temp, current_arc,
                                   scan_temp, scan_arc):
        """Detect and report semantic mass destruction before it is committed.

        Compares non-empty content against the last COMMITTED snapshot, so a
        whole-list replacement (every damaged slot becoming an empty row) is
        visible, which a key-based delta cannot see. On a suspicious drop the
        newest backup generation is marked protected -- it predates this
        change, so it becomes a guaranteed recovery point -- and a structured
        warning is logged. The save is never blocked: the operator may be doing
        a legitimate bulk cleanup, and refusing legitimate edits to protect
        against corruption would be its own kind of data loss.
        """
        try:
            from fastprompter.utils.db_backup import (
                assess_content_collapse,
                assess_mass_change,
                protect_newest_generation,
                record_anomaly,
            )

            reports = []
            if scan_temp and self._last_saved_temp is not None:
                old_nonempty = {(c, i) for (c, i, txt) in self._last_saved_temp
                                if (txt or "").strip()}
                new_nonempty = {(c, i) for (c, i, txt) in current_temp
                                if (txt or "").strip()}
                verdict = assess_mass_change(len(old_nonempty - new_nonempty),
                                             len(new_nonempty))
                if verdict["suspicious"]:
                    verdict["plane"] = "normal silos"
                    reports.append(verdict)
                collapse = assess_content_collapse(
                    {(c, i): txt for (c, i, txt) in self._last_saved_temp},
                    {(c, i): txt for (c, i, txt) in current_temp})
                if collapse["suspicious"]:
                    collapse["plane"] = "normal silos (replacement)"
                    reports.append(collapse)
            if scan_arc and self._last_saved_arc is not None:
                old_nonempty = {(c, i) for (c, i, txt) in self._last_saved_arc
                                if (txt or "").strip()}
                new_nonempty = {(c, i) for (c, i, txt) in current_arc
                                if (txt or "").strip()}
                verdict = assess_mass_change(len(old_nonempty - new_nonempty),
                                             len(new_nonempty))
                if verdict["suspicious"]:
                    verdict["plane"] = "archive silos"
                    reports.append(verdict)
                collapse = assess_content_collapse(
                    {(c, i): txt for (c, i, txt) in self._last_saved_arc},
                    {(c, i): txt for (c, i, txt) in current_arc})
                if collapse["suspicious"]:
                    collapse["plane"] = "archive silos (replacement)"
                    reports.append(collapse)
            if not reports:
                return
            protected = protect_newest_generation()
            for report in reports:
                record_anomaly("suspicious mass note loss", {
                    **{k: v for k, v in report.items()
                       if k in ("plane", "removed", "remaining", "share",
                                "changed", "distinct_new_contents",
                                "thresholds")},
                    "protected_generation": (protected or {}).get("path"),
                })
            self._last_semantic_anomaly = {
                "reports": reports,
                "protected": protected,
            }
        except Exception:
            # Detection must never break a save. The guard is advisory.
            logger.warning("semantic anomaly check failed", exc_info=True)

    def _save_data_to_db_locked(self, current_text, ui_settings=None, force=False, sync=False, durable=False):
        if not self.conn:
            self._last_save_outcome = "FAILED"
            return False

        # PERF-002: durable and force are separate axes. durable=True
        # synchronously commits KNOWN dirty generations without forcing a full
        # scan of every domain — a no-op hide/click-out must not re-encode
        # every settings key just because force=True was historically required.
        # force=True still demands full reconciliation (repair/import/restore).
        full_scan = self._db_dirty or force
        scan_settings = full_scan or self._dirty_settings > self._saved_settings_gen or ui_settings
        scan_snippets = full_scan or self._dirty_snippets > self._saved_snippets_gen
        scan_temp = full_scan or self._dirty_temp > self._saved_temp_gen
        scan_arc = full_scan or self._dirty_arc > self._saved_arc_gen
        # PERF-004: expose whether THIS save touched a silo-text domain, so
        # the caller can skip app->file sync on a settings-only persistence.
        self._last_save_had_silo_text = bool(
            scan_snippets or scan_temp or scan_arc)

        if not (scan_settings or scan_snippets or scan_temp or scan_arc):
            self._last_save_outcome = "NOOP"
            return True

        # T03 / W2-P0-004 / W6 (Ticket 01): the startup safety-snapshot gate
        # is a hard pre-mutation recovery contract. The canonical query is
        # outcome-aware: `ready.is_set()` means the worker finished — NOT that
        # safety was published. A completed FAILED/SUPERSEDED/TIMEOUT run must
        # never silently authorize mutation (the Wave-5 gate only checked the
        # outcome while the Event was still pending, so a completed failure
        # sailed through).
        _status = self.startup_safety_status()
        if _status == _StartupBackupContext.OUTCOME_NOT_REQUIRED:
            pass  # no snapshot needed
        elif _status == _StartupBackupContext.OUTCOME_PUBLISHED:
            pass  # safety artifact actually published
        elif _status == _StartupBackupContext.OUTCOME_PENDING:
            if force or durable:
                _status = self.startup_safety_status(
                    wait_timeout=_STARTUP_RECOVERY_DEADLINE)
                if _status != _StartupBackupContext.OUTCOME_PUBLISHED:
                    logger.error(
                        "durable save refused: startup safety snapshot outcome=%s",
                        _status)
                    self._db_dirty = True
                    self._last_save_outcome = _status
                    return False
            else:
                # ordinary autosave: defer. The next autosave retries once
                # the snapshot is ready; dirty state is preserved.
                logger.info(
                    "autosave deferred: startup safety snapshot is still "
                    "running; retry on next tick")
                self._db_dirty = True
                self._last_save_outcome = "DEFERRED_STARTUP"
                return False
        else:
            # completed FAILED/SUPERSEDED/TIMEOUT — refuse mutation.
            logger.error(
                "save refused: startup safety snapshot outcome=%s", _status)
            self._db_dirty = True
            self._last_save_outcome = _status
            return False

        if ui_settings:
            self.data.update(ui_settings)
            # T-1639: ui_settings carries the DB text form ("17"); the runtime
            # value is the canonical int (T-1626). Overwriting the runtime
            # value with its serialized string made later int comparisons
            # fail depending on when an autosave happened to run.
            if "font_size" in ui_settings:
                try:
                    self.data["font_size"] = int(float(ui_settings["font_size"]))
                except (TypeError, ValueError):
                    pass

        self.data["last_text"] = current_text

        settings_to_save = []
        current_settings = None
        _settings_was_full = False
        if scan_settings:
            settings_gen_dirty = self._dirty_settings > self._saved_settings_gen
            need_full = full_scan or settings_gen_dirty
            if need_full:
                _settings_was_full = True
                current_settings = _encode_settings(self.data)
                settings_to_save = [(k, v) for k, v in current_settings.items() if k not in self._last_saved_settings or self._last_saved_settings[k] != v]
            elif ui_settings:
                # PERF-003: small UI patch while settings generation is clean —
                # encode only the supplied keys with the canonical codec.
                for k in ui_settings.keys():
                    if k in _SETTINGS_SKIP:
                        continue
                    if k not in self.data:
                        continue
                    enc = _encode_setting_value(k, self.data[k])
                    if k not in self._last_saved_settings or self._last_saved_settings[k] != enc:
                        settings_to_save.append((k, enc))
                # current_settings stays None to signal partial path
            else:
                current_settings = _encode_settings(self.data)
                settings_to_save = [(k, v) for k, v in current_settings.items() if k not in self._last_saved_settings or self._last_saved_settings[k] != v]

        to_insert_presets = set()
        to_delete_presets = set()
        if scan_snippets:
            # CORE-001: fail-closed 0..99 for normal snippets
            for cat, slots in self.data["categories"].items():
                for i, item in enumerate(slots):
                    if item is not None and (i < 0 or i >= 100):
                        logger.error("categories[%r][%d] outside 0..99; refusing save", cat, i)
                        self._db_dirty = True
                        return False
                if len(slots) > 100 and any(s is not None for s in slots[100:]):
                    logger.error("categories[%r] has >100 slots with data; refusing save", cat)
                    self._db_dirty = True
                    return False
            current_presets = {
                (cat, i, item["name"], item["text"], item.get("last_edited", 0))
                for cat, slots in self.data["categories"].items()
                for i, item in enumerate(slots)
                if item and 0 <= i < 100
            }
            to_insert_presets = current_presets - self._last_saved_presets
            old_preset_keys = {(tup[0], tup[1]) for tup in self._last_saved_presets}
            new_preset_keys = {(tup[0], tup[1]) for tup in current_presets}
            to_delete_presets = old_preset_keys - new_preset_keys

        to_update_temp = set()
        temp_to_delete = set()
        if scan_temp:
            # CORE-001: enforce 0..99 invariant BEFORE building the txn.
            # Any slot outside that range is save-side corruption. Since
            # T-1222 an EMPTY slot is persisted state too, so the check no
            # longer lets content == "" rows slip past it.
            for cat, slots in self.data["temp_presets_all"].items():
                for i, content in enumerate(slots):
                    if i < 0 or i >= 100:
                        logger.error("temp_presets_all[%r][%d] outside 0..99; refusing save", cat, i)
                        self._db_dirty = True
                        return False
            # T-1222: row presence IS silo existence. Every existing slot is
            # persisted, including content == "" — an empty silo is user
            # structure, not absence. (The old `if content` filter dropped
            # empty rows, so a 20-silo project reloaded as the default 10
            # and the gap anchors beyond slot 9 were then pruned away.)
            # Deltas keep the same distinction: non-empty <-> empty is an
            # UPDATE of the row; a list shrink (real deletion) is a DELETE.
            current_temp = {(cat, i, content or "") for cat, slots in self.data["temp_presets_all"].items() for i, content in enumerate(slots) if 0 <= i < 100}
            old_temp_keys = {(tup[0], tup[1]) for tup in self._last_saved_temp}
            new_temp_keys = {(tup[0], tup[1]) for tup in current_temp}
            temp_to_delete = old_temp_keys - new_temp_keys
            to_update_temp = current_temp - self._last_saved_temp

        arc_to_update = set()
        arc_to_delete = set()
        if scan_arc:
            for cat, slots in self.data["archive_temp_presets_all"].items():
                for i, content in enumerate(slots):
                    if i < 0 or i >= 100:
                        logger.error("archive_temp_presets_all[%r][%d] outside 0..99; refusing save", cat, i)
                        self._db_dirty = True
                        return False
            # T-1222: the archive keeps the same row-presence contract as the
            # normal silos — an archived empty silo still exists.
            current_arc = {(cat, i, content or "") for cat, slots in self.data["archive_temp_presets_all"].items() for i, content in enumerate(slots) if 0 <= i < 100}
            old_arc_keys = {(tup[0], tup[1]) for tup in self._last_saved_arc}
            new_arc_keys = {(tup[0], tup[1]) for tup in current_arc}
            arc_to_delete = old_arc_keys - new_arc_keys
            arc_to_update = current_arc - self._last_saved_arc

        changed = bool(settings_to_save or to_insert_presets or to_delete_presets
                       or to_update_temp or temp_to_delete or arc_to_update or arc_to_delete)
        # Handoff §7: a structurally perfect database can still have lost its
        # content. The November incident was a whole-list REPLACEMENT, so the
        # damaged slots became EMPTY ROWS -- an UPDATE, not a DELETE -- and a
        # key-based delta cannot see it. Compare non-empty content instead, and
        # when a single commit wipes most of a project, protect the newest
        # backup generation (it predates this change) and warn loudly. The edit
        # is still committed: this is detection, not a veto on bulk editing.
        if changed:
            # Only the planes actually scanned have a delta to compare; a
            # snippet-only save never built current_temp, and passing it would
            # raise UnboundLocalError and break the save.
            self._flag_semantic_mass_change(
                current_temp if scan_temp else set(),
                current_arc if scan_arc else set(),
                scan_temp, scan_arc)
        # T-1227: queued history transitions and an unsaved identity
        # backfill force the transaction even when the silo/settings deltas
        # are empty — the recovery predecessor must not wait for the next
        # "real" change.
        identity_pending = (
            getattr(self, "_silo_id_dirty", False)
            or getattr(self, "silo_identities", None) is not None
            and getattr(self, "silo_identities", {}) != getattr(self, "_silo_ids_saved", None))
        history_pending = bool(getattr(self, "_pending_silo_history", None))
        if not changed and (identity_pending or history_pending):
            changed = True
        # PERF-004: expose WHICH settings keys this save committed so the
        # one-way mirror can decide dirty routing without re-deriving it.
        self.last_save_settings_keys = [k for k, _v in settings_to_save]
        # PERF-002: the precise normal-temp owner set, per category. Snippet
        # and archive changes must NOT cause a normal-silo push.
        if scan_temp:
            by_cat = {}
            for cat, i, _c in to_update_temp:
                by_cat.setdefault(cat, set()).add(i)
            for cat, i in temp_to_delete:
                by_cat.setdefault(cat, set()).add(i)
            self.last_save_temp_slots = by_cat
            self.last_save_had_temp_text = bool(by_cat)
        else:
            self.last_save_temp_slots = {}
            self.last_save_had_temp_text = False
        if not changed:
            if scan_settings: self._saved_settings_gen = self._dirty_settings
            if scan_snippets: self._saved_snippets_gen = self._dirty_snippets
            if scan_temp: self._saved_temp_gen = self._dirty_temp
            if scan_arc: self._saved_arc_gen = self._dirty_arc
            self._db_dirty = False
            return True

        # The transactional delta runs SYNCHRONOUSLY under the caller-held
        # state lock. There is deliberately NO background executor: an async
        # writer dereferences self.conn / self.profile_id / self.db_path only
        # when its closure eventually executes, so a profile switch that
        # closes and replaces those objects before the executor drains lets
        # an old profile's save land in the NEW profile's database. Executing
        # here means the write is complete before switch_profile can touch
        # the connection (P0-1). The saved-snapshot markers and the dirty
        # flag advance ONLY after the transaction commits: on any failure the
        # previous snapshots and the dirty state are preserved unchanged, so
        # a retry recomputes every failed change and the previously committed
        # database stays valid (P0-2).
        # T-1227: the drain consumes the pending history/truncation queues
        # inside the transaction; snapshot them so a rolled-back save can
        # restore the exact recovery work instead of losing it.
        _hist_pending_before = list(
            getattr(self, "_pending_silo_history", None) or [])
        _trunc_pending_before = list(
            getattr(self, "_pending_silo_history_truncate", None) or [])
        try:
            with self.conn:
                cur = self.conn.cursor()
                # T-1227: a foreign/minimal DB may predate the additive
                # anchors; the save transaction self-heals ONLY these additive
                # tables. A dropped CORE table must still fail the save.
                _ensure_t1227_tables(cur)
                # T-1227: identity + history ride the SAME transaction as the
                # silo rows they describe. A committed content change without
                # its recovery predecessor must be impossible (§28).
                self._sync_silo_identities_locked(cur)
                self._drain_silo_history_locked(cur)
                if settings_to_save:
                    cur.executemany('INSERT OR REPLACE INTO settings (key, value) VALUES (?,?)', settings_to_save)
                if to_delete_presets:
                    cur.executemany('DELETE FROM presets WHERE category=? AND slot=?', list(to_delete_presets))
                if to_insert_presets:
                    cur.executemany('INSERT OR REPLACE INTO presets (category, slot, name, content, last_edited) VALUES (?,?,?,?,?)', list(to_insert_presets))
                if temp_to_delete or to_update_temp:
                    # T-1222: this database now speaks the row-presence
                    # contract — rows are the exact silo extent. Committed in
                    # the SAME transaction as the rows it describes, so the
                    # marker can never claim semantics the rows don't carry.
                    cur.execute('INSERT OR REPLACE INTO settings (key, value) VALUES (?,?)',
                                ("silo_row_presence", "1"))
                if temp_to_delete:
                    cur.executemany('DELETE FROM temp_presets_v2 WHERE category=? AND slot=?', list(temp_to_delete))
                if to_update_temp:
                    cur.executemany('INSERT OR REPLACE INTO temp_presets_v2 (category, slot, content) VALUES (?,?,?)', list(to_update_temp))
                if arc_to_delete:
                    cur.executemany('DELETE FROM archive_temp_presets_v2 WHERE category=? AND slot=?', list(arc_to_delete))
                if arc_to_update:
                    cur.executemany('INSERT OR REPLACE INTO archive_temp_presets_v2 (category, slot, content) VALUES (?,?,?)', list(arc_to_update))

            # commit succeeded: the in-memory delta is now the DB truth
            if scan_settings:
                if _settings_was_full and current_settings is not None:
                    self._last_saved_settings = current_settings
                elif settings_to_save:
                    for k, v in settings_to_save:
                        self._last_saved_settings[k] = v
                self._saved_settings_gen = self._dirty_settings
            if scan_snippets:
                self._last_saved_presets = current_presets
                self._saved_snippets_gen = self._dirty_snippets
            if scan_temp:
                self._last_saved_temp = current_temp
                self._saved_temp_gen = self._dirty_temp
                if to_update_temp or temp_to_delete:
                    # post-commit only: a rolled-back transaction must not
                    # leave the in-memory marker claiming semantics the DB
                    # does not carry
                    self.data["silo_row_presence"] = "1"
            if scan_arc:
                self._last_saved_arc = current_arc
                self._saved_arc_gen = self._dirty_arc
            self._db_dirty = False

            # PERF-003: advance the exported-content generation ONLY for
            # domains the portable Markdown format actually exports.
            if scan_snippets or scan_temp or scan_arc or any(
                    k == "cats_order" for k in self.last_save_settings_keys):
                self._exported_content_gen += 1

            import time
            now = time.time()
            if now - self._last_backup_time_by_profile.get(self.profile_id, 0.0) >= 60:
                # PERF-001: the full copy + validation is secondary to the
                # already-committed authoritative save above. GUI builds opt
                # into background dispatch (State.background_backups=True) so
                # a 12 MB copy+validate never stalls this save or State._lock.
                # Default stays the legacy SYNCHRONOUS path — identical
                # semantics, success-based throttle, deterministic for tests
                # and non-GUI consumers.
                try:
                    self._dispatch_periodic_backup()
                except Exception:
                    logger.exception("throttled database backup failed")
        except Exception:
            # ANY write failure (sqlite error or otherwise) must leave the
            # saved-snapshot markers and the dirty flag EXACTLY as they were:
            # the change stays eligible for a retry and no failed write is
            # ever reported as already persisted.
            logger.exception("database save failed; the change stays dirty "
                             "and will be retried")
            self._db_dirty = True
            self._last_save_outcome = "FAILED"
            # T-1227: the transaction rolled back, so the in-memory "already
            # saved" identity marker and the consumed recovery queues must be
            # restored/forced — otherwise a retry would skip the identity
            # rewrite and lose the transitions the drain had taken.
            self._pending_silo_history = _hist_pending_before
            self._pending_silo_history_truncate = _trunc_pending_before
            self._silo_ids_saved = None
            self._silo_id_dirty = True
            return False

        self._last_save_outcome = "COMMITTED"
        return True
