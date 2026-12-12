//! PyO3 boundary for the FastPrompter incremental Rust migration.
//!
//! Only pure functions are exposed here. The Python package imports this
//! module lazily and never requires it for the Python-only build.

use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyString};

use fastprompter_core::clipboard_tsv as tsv;
use fastprompter_core::code_detection as cdet;
use fastprompter_core::hashtags as core;
use fastprompter_core::identity as ident;
use fastprompter_core::link_tokens as lt;
use fastprompter_core::markdown_refs as md;
use fastprompter_core::qt_text_coords as qt;
use fastprompter_core::rich_preview as rp;
use fastprompter_core::silo_bundle as sbundle;
use fastprompter_core::silo_index as sidx;
use fastprompter_core::silo_kanban as kanban;
use fastprompter_core::silo_region as region;
use fastprompter_core::silo_table as table;
use fastprompter_core::themes as th;
use fastprompter_core::timers as tm;
use fastprompter_core::typecheck as tc;

/// Compile-time build provenance as
/// `(source_sha256, cargo_lock_sha256, toolchain_id, profile)`.
///
/// Empty strings mean the artifact was built without `tools/native_build.py`
/// and cannot support a packaging manifest.
#[pyfunction]
fn native_build_provenance() -> (String, String, String, String) {
    (
        fastprompter_core::BUILD_SOURCE_SHA256.to_string(),
        fastprompter_core::BUILD_CARGO_LOCK_SHA256.to_string(),
        fastprompter_core::BUILD_TOOLCHAIN_ID.to_string(),
        fastprompter_core::BUILD_PROFILE_ID.to_string(),
    )
}

/// The ABI baseline this extension declares to the Python admission check.
const NATIVE_ABI: &str = "abi3-py312";

/// `(kind, label, destination, start, end, target_start, target_end, action,
/// normalized)` — one native link token.
type LinkTokenRow = (
    String,
    String,
    String,
    usize,
    usize,
    usize,
    usize,
    String,
    String,
);

/// `(first, last, text, done)` — one native Kanban card.
type KanbanCardRow = (usize, usize, String, bool);

/// `(wide, medium, narrow, ultra)` — one topbar rule quadruple.
type RuleQuad = (String, String, String, String);

/// `(wide, medium, narrow, ultra)` as optional per-range detail.
type DetailQuad = (
    Option<String>,
    Option<String>,
    Option<String>,
    Option<String>,
);

/// `(rules, priority, detail?)` — one healed topbar row crossing the
/// PyO3 boundary (`topbar_heal_row` return / `topbar_requested` input).
type HealedRowTuple = (String, String, String, String, i64, Option<RuleQuad>);

/// `(y, mo, d, h, mi, s)` — one limits timestamp stamp.
type Stamp6 = (i64, i64, i64, i64, i64, i64);

/// `(code, raw, int_value, float_value)` — one voice-store threshold row.
type VoiceRow = (i64, Option<String>, Option<i64>, Option<f64>);

/// `(token, rules, priority, detail?)` — one topbar default row.
type TopbarDefaultRow = (
    String,
    String,
    String,
    String,
    String,
    i64,
    Option<RuleQuad>,
);

/// `(heading, name, end, cards)` — one native Kanban column.
type KanbanColumnRow = (usize, String, usize, Vec<KanbanCardRow>);

type CodeCandidateRow = (String, String, usize, usize, f64, String, bool);

/// `(raw, path_or_none, kind, is_image, doc_index, link_start, link_end,
/// target_start, target_end, needs_fragment_check, fragment_candidate)`
/// — one resolved local ref (pure part; the fragment `os.path.exists`
/// branch stays Python-side).
type LocalRefRow = (
    String,
    Option<String>,
    String,
    bool,
    usize,
    usize,
    usize,
    usize,
    usize,
    bool,
    Option<String>,
);

/// `(first_block, last_block, rows, aligns, has_header)` — one parsed table.
type SiloTableRow = (usize, usize, Vec<Vec<String>>, Vec<String>, bool);

/// The profile this extension was compiled with. A packaged application
/// requires `release`; a development checkout accepts either.
const BUILD_PROFILE: &str = if cfg!(debug_assertions) {
    "debug"
} else {
    "release"
};

/// Distinct tags in first-seen order, lowercased.
#[pyfunction]
fn extract_tags(text: Option<String>) -> Vec<String> {
    core::extract_tags(text.as_deref())
}

/// `[(lowercase tag, start, end)]` on one line, char offsets.
#[pyfunction]
fn tags_in_line(line: Option<String>) -> Vec<(String, usize, usize)> {
    core::tags_in_line(line.as_deref().unwrap_or(""))
}

/// The tag under a cursor column (inclusive of `#` and the end), or None.
#[pyfunction]
fn tag_at(line: Option<String>, column: i64) -> Option<String> {
    core::tag_at(line.as_deref(), column)
}

/// Every line carrying `tag` across silos, as dicts with `silo/name/line/text`.
#[pyfunction]
fn find_occurrences<'py>(
    py: Python<'py>,
    tag: Option<String>,
    silos: Vec<Option<String>>,
    names: Option<Vec<Option<String>>>,
) -> PyResult<Bound<'py, PyList>> {
    let silo_refs: Vec<Option<&str>> = silos.iter().map(|value| value.as_deref()).collect();
    let name_refs: Option<Vec<Option<&str>>> = names
        .as_ref()
        .map(|values| values.iter().map(|value| value.as_deref()).collect());
    let hits = core::find_occurrences(tag.as_deref(), &silo_refs, name_refs.as_deref());
    let out = PyList::empty(py);
    for hit in hits {
        let entry = PyDict::new(py);
        entry.set_item("silo", hit.silo)?;
        entry.set_item("name", hit.name)?;
        entry.set_item("line", hit.line)?;
        entry.set_item("text", hit.text)?;
        out.append(entry)?;
    }
    Ok(out)
}

/// `{tag: number of lines carrying it}` across every silo.
#[pyfunction]
fn collect_all<'py>(py: Python<'py>, silos: Vec<Option<String>>) -> PyResult<Bound<'py, PyDict>> {
    let silo_refs: Vec<Option<&str>> = silos.iter().map(|value| value.as_deref()).collect();
    let out = PyDict::new(py);
    for (tag, count) in core::collect_all(&silo_refs) {
        out.set_item(tag, count)?;
    }
    Ok(out)
}

/// Encode one TSV cell (quoted only when required).
#[pyfunction]
fn encode_cell(cell: Option<String>) -> String {
    tsv::encode_cell(cell.as_deref())
}

/// Encode a grid as a TSV payload.
#[pyfunction]
fn encode_grid(rows: Vec<Vec<Option<String>>>) -> String {
    tsv::encode_grid(&rows)
}

/// `(rows, columns)` of a TSV payload without materialising cells.
#[pyfunction]
fn scan_shape(payload: String) -> (usize, usize) {
    tsv::scan_shape(&payload)
}

/// The rectangular grid a TSV payload describes.
#[pyfunction]
fn decode_grid(payload: String) -> Vec<Vec<String>> {
    tsv::decode_grid(&payload)
}

/// True when any cell holds a line break.
#[pyfunction]
fn has_multiline_cell(grid: Vec<Vec<String>>) -> bool {
    tsv::has_multiline_cell(&grid)
}

/// Every Markdown link/image reference as
/// `(is_image, link_start, link_end, target_start, target_end, doc_index)`.
/// Spans are Python `str` (Unicode scalar) indices.
#[pyfunction]
fn find_markdown_refs(text: &str) -> Vec<(bool, usize, usize, usize, usize, usize)> {
    md::find_markdown_refs(text)
        .into_iter()
        .map(|r| {
            (
                r.is_image,
                r.link_start,
                r.link_end,
                r.target_start,
                r.target_end,
                r.doc_index,
            )
        })
        .collect()
}

/// Every link token in one block as
/// `(kind, label, destination, start, end, target_start, target_end, action,
/// normalized)`. Spans are Python `str` (Unicode scalar) indices.
#[pyfunction]
fn link_tokens_tokenize_block(text: &str, in_code: bool) -> Vec<LinkTokenRow> {
    lt::tokenize_block(text, in_code)
        .into_iter()
        .map(|token| {
            (
                token.kind.to_string(),
                token.label,
                token.destination,
                token.span.0,
                token.span.1,
                token.target_span.0,
                token.target_span.1,
                token.action.to_string(),
                token.normalized,
            )
        })
        .collect()
}

/// The parsed SiloKanban board as
/// `(heading, name, end, [(card_first, card_last, text, done)])` per column.
#[pyfunction]
fn silo_kanban_parse(lines: Vec<String>) -> Vec<KanbanColumnRow> {
    kanban::parse(&lines)
        .columns
        .into_iter()
        .map(|column| {
            (
                column.heading,
                column.name,
                column.end,
                column
                    .cards
                    .into_iter()
                    .map(|card| (card.first, card.last, card.text, card.done))
                    .collect(),
            )
        })
        .collect()
}

/// The table containing `index`, or None, as
/// `(first_block, last_block, rows, aligns, has_header)`.
#[pyfunction]
fn silo_table_parse(
    lines: Vec<String>,
    index: i64,
    mask: Option<Vec<bool>>,
) -> Option<SiloTableRow> {
    table::parse(&lines, index, mask.as_deref()).map(|parsed| {
        (
            parsed.first_block,
            parsed.last_block,
            parsed.rows,
            parsed.aligns,
            parsed.has_header,
        )
    })
}

/// `(first, last)` of the first markdown table, or None.
#[pyfunction]
fn silo_region_table(lines: Vec<String>) -> Option<(usize, usize)> {
    region::table_region(&lines)
}

/// `(first, last)` of the kanban board, or None.
#[pyfunction]
fn silo_region_board(lines: Vec<String>) -> Option<(usize, usize)> {
    region::board_span(&lines)
}

/// UTF-16 code units in `text` (Qt's idea of its length).
#[pyfunction]
fn qt_units(text: &str) -> usize {
    qt::qt_units(text)
}

/// Python code-point index -> Qt UTF-16 position.
#[pyfunction]
fn py_to_qt(text: &str, index: i64) -> usize {
    qt::py_to_qt(text, index)
}

/// Qt UTF-16 position -> Python code-point index (mid-pair maps to the char).
#[pyfunction]
fn qt_to_py(text: &str, position: i64) -> usize {
    qt::qt_to_py(text, position)
}

/// Convert a complete list of Python code-point spans into Qt UTF-16 spans.
#[pyfunction]
fn convert_spans_py_to_qt(text: &str, spans: Vec<(i64, i64)>) -> Vec<(usize, usize)> {
    qt::convert_spans(text, &spans)
}

/// The verified, normalized provider fingerprint or "".
#[pyfunction]
fn identity_fingerprint(value: Option<String>, verified: bool) -> String {
    ident::fingerprint(value.as_deref(), verified)
}

/// True when a provider identity provably moved between two verified readings.
#[pyfunction]
fn identity_changed(
    old_value: Option<String>,
    old_verified: bool,
    new_value: Option<String>,
    new_verified: bool,
) -> bool {
    ident::identity_changed(
        old_value.as_deref(),
        old_verified,
        new_value.as_deref(),
        new_verified,
    )
}

/// `[(fingerprint, [cache_key, ...])]` in first-occurrence order.
#[pyfunction]
fn identity_groups(entries: Vec<(String, Option<String>, bool)>) -> Vec<(String, Vec<String>)> {
    ident::group_by_identity(&entries)
}

/// Distinct proven identities plus one per unresolved entry.
#[pyfunction]
fn identity_unique_count(entries: Vec<(String, Option<String>, bool)>) -> usize {
    ident::unique_identity_count(&entries)
}

/// `[(cache_key, canonical cache key)]` for proven shared identities.
#[pyfunction]
fn identity_duplicates(entries: Vec<(String, Option<String>, bool)>) -> Vec<(String, String)> {
    ident::duplicate_report(&entries)
}

/// The logical identity of one cached reading.
#[pyfunction]
fn identity_scope_key(
    provider_id: String,
    account_key: String,
    value: Option<String>,
    verified: bool,
) -> String {
    ident::cache_scope_key(&provider_id, &account_key, value.as_deref(), verified)
}

/// Flagged typo spans `[(word, start, end)]` for a whole document, from a
/// dictionary-pool snapshot (`pool` words + cached `script_counts`).
/// Pool words cross as borrowed `&str` (no per-word allocation/copy on
/// the Rust side); the core builds a `HashSet<&str>` over them.
#[pyfunction]
fn typecheck_find_unknown<'py>(
    text: &str,
    pool: Vec<Bound<'py, PyString>>,
    script_counts: Vec<(String, i64)>,
    limit: i64,
) -> PyResult<Vec<(String, usize, usize)>> {
    let words: Vec<std::borrow::Cow<'_, str>> = pool
        .iter()
        .map(|word| word.to_str().map(std::borrow::Cow::Borrowed))
        .collect::<Result<_, _>>()?;
    let pool: Vec<&str> = words.iter().map(|word| word.as_ref()).collect();
    Ok(tc::find_unknown(text, &pool, &script_counts, limit))
}

/// Every detected code candidate in one `detect_all` batch crossing as
/// `(language, source, start, end, confidence, reason, ambiguous)`. Spans
/// are Python `str` (Unicode scalar) indices.
#[pyfunction]
fn code_detection_detect_all(
    text: &str,
    caret_pos: Option<i64>,
    sel_start: Option<i64>,
    sel_end: Option<i64>,
) -> Vec<CodeCandidateRow> {
    cdet::detect_all(text, caret_pos, sel_start, sel_end)
        .into_iter()
        .map(|c| {
            (
                c.language,
                c.source,
                c.start,
                c.end,
                c.confidence,
                c.reason,
                c.ambiguous,
            )
        })
        .collect()
}

/// Diagnostic: the Unicode data version the parity tables were generated from.
#[pyfunction]
fn unicode_data_version() -> &'static str {
    fastprompter_core::unicode_compat::PYTHON_UNICODE_VERSION
}

/// Diagnostic: Python-regex `\w` membership for one scalar value.
#[pyfunction]
fn is_word_codepoint(codepoint: u32) -> bool {
    char::from_u32(codepoint).is_some_and(fastprompter_core::unicode_compat::is_word)
}

/// Diagnostic: Python `str.lower()` over the whole string.
#[pyfunction]
fn lower_text(text: &str) -> String {
    fastprompter_core::unicode_compat::lower(text)
}

/// Diagnostic: every scalar Python's `\w` matches (for full differentials).
#[pyfunction]
fn word_codepoints() -> Vec<u32> {
    (0..=0x10FFFFu32)
        .filter(|code| {
            char::from_u32(*code).is_some_and(fastprompter_core::unicode_compat::is_word)
        })
        .collect()
}

/// Deterministic plain-text projection of a requirement block (canon
/// `silo_index.extract_plain_text`).
#[pyfunction]
fn silo_index_extract_plain_text(text: &str) -> String {
    sidx::extract_plain_text(text)
}

/// Explicit operator priority marker ("P0".."P3") or None.
#[pyfunction]
fn silo_index_extract_priority(text: &str) -> Option<String> {
    sidx::extract_priority(text)
}

/// True when the text leaks an absolute local path (remote URLs masked).
#[pyfunction]
fn silo_index_contains_absolute_local_path(text: &str) -> bool {
    sidx::contains_absolute_local_path(text)
}

/// `(sanitized_text, count)` — canon `silo_bundle.sanitize_residual_local_paths`.
#[pyfunction]
fn silo_bundle_sanitize(text: &str) -> (String, usize) {
    sbundle::sanitize_residual_local_paths(text)
}

/// Resolved local refs (pure part) as flat rows; `needs_fragment_check`
/// marks the one case the Python wrapper finishes with `os.path.exists`.
#[pyfunction]
fn silo_bundle_local_refs(text: &str, base_dir: Option<&str>) -> Vec<LocalRefRow> {
    sbundle::find_local_refs(text, base_dir)
        .into_iter()
        .map(|r| {
            (
                r.raw,
                r.path,
                r.kind.to_string(),
                r.is_image,
                r.doc_index,
                r.link_start,
                r.link_end,
                r.target_start,
                r.target_end,
                r.needs_fragment_check,
                r.fragment_candidate,
            )
        })
        .collect()
}

/// Canon `silo_bundle.extract_selection_words` (words + fallbacks +
/// first-three cutoff, all pure text).
#[pyfunction]
fn silo_bundle_selection_words(text: &str, fallback_title: &str) -> Vec<String> {
    sbundle::extract_selection_words(text, fallback_title)
}

/// Canon `rich_preview.detect_syntax` (BBCode/Markdown/Plain).
#[pyfunction]
fn rich_preview_detect_syntax(text: &str) -> String {
    rp::detect_syntax(text).to_string()
}

/// Canon `rich_preview._blocks(parse_bbcode(text))` raw HTML stage.
#[pyfunction]
fn rich_preview_bbcode_html(text: &str) -> String {
    rp::bbcode_html(text)
}

/// Canon `rich_preview._escape_and_linkify` (T-1494 escape-once linkify).
#[pyfunction]
fn rich_preview_escape_and_linkify(text: &str) -> String {
    rp::escape_and_linkify(text)
}

/// Canon `rich_preview._inline_markdown`.
#[pyfunction]
fn rich_preview_inline_markdown(text: &str) -> String {
    rp::inline_markdown(text)
}

/// Ordered palette rows `(key, value)`; non-string values are absent by
/// contract (the Python wrapper heals them before dispatch).
type PaletteRows = Vec<(String, Option<String>)>;

fn palette_rows(rows: &[(String, Option<String>)]) -> th::OrderedMap {
    rows.iter()
        .filter_map(|(key, value)| value.as_ref().map(|v| (key.clone(), v.clone())))
        .collect()
}

/// Canon `themes.clamp_byte` (round-half-even, clamped 0..=255).
#[pyfunction]
fn themes_clamp_byte(value: f64) -> i64 {
    th::clamp_byte(value)
}

/// Canon `themes.hex_to_rgb`; None is a non-string input (mid grey).
#[pyfunction]
fn themes_hex_to_rgb(value: Option<String>) -> (i64, i64, i64) {
    th::hex_to_rgb(value.as_deref())
}

/// Canon `themes.blend_hex`.
#[pyfunction]
fn themes_blend_hex(c1: Option<String>, c2: Option<String>, t: f64) -> String {
    th::blend_hex(c1.as_deref(), c2.as_deref(), t)
}

/// Canon `themes.header_tint`.
#[pyfunction]
fn themes_header_tint(raw: PaletteRows) -> String {
    th::header_tint(&palette_rows(&raw))
}

/// Canon `themes.hex_to_rgba`.
#[pyfunction]
fn themes_hex_to_rgba(value: Option<String>, alpha: f64) -> String {
    th::hex_to_rgba(value.as_deref(), alpha)
}

/// Canon `themes.scrollbar_qss`.
#[pyfunction]
fn themes_scrollbar_qss(raw: PaletteRows) -> String {
    th::scrollbar_qss(&palette_rows(&raw))
}

/// Canon `themes.header_view_qss`.
#[pyfunction]
fn themes_header_view_qss(raw: PaletteRows) -> String {
    th::header_view_qss(&palette_rows(&raw))
}

/// Canon `themes.control_surfaces_qss`.
#[pyfunction]
fn themes_control_surfaces_qss(raw: PaletteRows) -> String {
    th::control_surfaces_qss(&palette_rows(&raw))
}

/// Canon `themes.generate_custom_theme` as flat rows: the nine theme keys
/// (`preset_colors` rides as its repeated `bg_main` row) followed by
/// `raw_colors.<key>` rows in Python dict order.
#[pyfunction]
fn themes_generate_custom_theme(custom: PaletteRows) -> Vec<(String, String)> {
    th::generate_custom_theme(&palette_rows(&custom))
}

#[pyfunction]
fn timers_alarm_display(rows: Vec<(f64, bool)>) -> Vec<(String, Option<String>)> {
    rows.into_iter()
        .map(|(seconds, temperature)| {
            (
                tm::countdown(seconds),
                temperature.then(|| tm::temperature_color(seconds)),
            )
        })
        .collect()
}

/// Canon `timers.temperature_color` (blend stops via crate themes).
#[pyfunction]
fn timers_temperature_color(remaining_seconds: f64) -> String {
    tm::temperature_color(remaining_seconds)
}

/// Heal `raw` under the canon contract: `(kind, text, int, float)` where
/// kind is 0=bool 1=int 2=float 3=str 4=other.
type HealRow = (i64, Option<String>, Option<i64>, Option<f64>);

fn heal_parts(row: &HealRow) -> (tm::HealValue, Option<&str>) {
    let value = match row.0 {
        0 => tm::HealValue::Bool(row.2 == Some(1)),
        1 => tm::HealValue::Int(row.2.unwrap_or(0) as i128),
        2 => tm::HealValue::Float(row.3.unwrap_or(f64::NAN)),
        3 => tm::HealValue::Text,
        _ => tm::HealValue::Other,
    };
    (value, row.1.as_deref())
}

/// Canon `timers._heal_bool`.
#[pyfunction]
fn timers_heal_bool(row: HealRow, default: bool) -> bool {
    let (value, text) = heal_parts(&row);
    tm::heal_bool(value, text, default)
}

/// Canon `timers._heal_int`.
#[pyfunction]
fn timers_heal_int(row: HealRow, lo: i64, hi: Option<i64>, default: i64) -> i64 {
    let (value, text) = heal_parts(&row);
    tm::heal_int(value, text, lo, hi, default)
}

/// Canon `timers._heal_volume`.
#[pyfunction]
fn timers_heal_volume(row: HealRow) -> Option<f64> {
    let (value, text) = heal_parts(&row);
    tm::heal_volume(value, text, row.2, row.3)
}

/// `(sound, enabled, all_day, start, end, volume)` healed rows with the
/// canon cap applied Rust-side.
#[pyfunction]
fn timers_heal_sound_rules(
    entries: Vec<(String, bool, bool, i64, i64, Option<f64>)>,
    cap: i64,
) -> Vec<(String, bool, bool, i64, i64, Option<f64>)> {
    tm::heal_sound_rules(entries, cap.max(0) as usize)
}

/// Canon `timers._rule_matches_window` over healed fields.
#[pyfunction]
fn timers_rule_matches(all_day: bool, start: i64, end: i64, minute: i64) -> bool {
    tm::rule_matches_window(all_day, start, end, minute)
}

/// Canon `timers.occurs_on_date`; dates cross as (y, m, d) triples.
#[pyfunction]
fn timers_occurs_on_date(
    repeat: String,
    target: (i64, i64, i64),
    anchor: (i64, i64, i64),
    date: (i64, i64, i64),
) -> bool {
    tm::occurs_on_date(&repeat, target, anchor, date)
}

/// Canon `timers.occurrences_in_month` (dates as (y, m, d) triples).
#[pyfunction]
fn timers_occurrences_in_month(
    repeat: String,
    target: (i64, i64, i64),
    anchor: (i64, i64, i64),
    year: i64,
    month: i64,
) -> Vec<(i64, i64, i64)> {
    tm::occurrences_in_month(&repeat, target, anchor, year, month)
}

#[pyfunction]
fn timers_day_indices(rows: Vec<tm::CalendarRow>, date: (i64, i64, i64)) -> Vec<usize> {
    tm::day_indices(&rows, date)
}

#[pyfunction]
fn timers_month_markers(rows: Vec<tm::CalendarRow>, year: i64, month: i64) -> Vec<(i64, bool)> {
    tm::month_markers(&rows, year, month)
}

#[pyfunction]
fn interval_window_probe(first: u32, period: u32, start: u32, end: u32, limit: u32) -> Option<u32> {
    fastprompter_core::interval_schedule::window_probe(first, period, start, end, limit)
}

#[pyfunction]
fn text_word_count(text: &str) -> usize {
    fastprompter_core::text_stats::word_count(text)
}

#[pyfunction]
fn markdown_inline_mask(text: &str) -> u8 {
    fastprompter_core::markdown_hints::inline_mask(text)
}

#[pyfunction]
fn path_safety_validate_component(name: &str) -> (Option<String>, String) {
    let (clean, reason) = fastprompter_core::path_safety::validate_component(name);
    (clean, reason.to_string())
}

#[pyfunction]
fn path_safety_fs_component(name: &str, fallback: &str, digest_len: usize) -> (String, bool) {
    fastprompter_core::path_safety::fs_component(name, fallback, digest_len)
}

#[pyfunction]
fn silo_export_drag_stem(text: Option<&str>) -> String {
    fastprompter_core::silo_export::drag_stem(text)
}

#[pyfunction]
fn silo_export_title_from(text: Option<&str>) -> String {
    fastprompter_core::silo_export::title_from(text)
}

#[pyfunction]
fn silo_presets_label_for(filename: &str) -> String {
    fastprompter_core::silo_presets::label_for(filename)
}

/// Returns None when the native format mirror refuses (canon raises);
/// the Python wrapper then reproduces the canon exception by running
/// the Python branch under strict semantics via dispatch fallback.
#[pyfunction]
fn shortcut_display_tooltip(description: &str, shortcut: &str, template: &str) -> Option<String> {
    use fastprompter_core::shortcut_display::Tooltip;
    match fastprompter_core::shortcut_display::tooltip(description, shortcut, template) {
        Tooltip::Plain(s) | Tooltip::Formatted(s) | Tooltip::Appended(s) => Some(s),
        Tooltip::Refused => None,
    }
}

#[pyfunction]
fn shortcut_display_value(value: &str) -> String {
    fastprompter_core::shortcut_display::shortcut_value(value)
}

#[pyfunction]
fn duration_parse_duration_secs(text: &str) -> Option<i64> {
    fastprompter_core::duration::parse_duration_secs(text)
}

#[pyfunction]
fn duration_parse_when_parts(text: &str, now: Stamp6) -> Option<Stamp6> {
    fastprompter_core::duration::parse_when_parts(text, now)
}

#[pyfunction]
fn duration_format_remaining(seconds: f64, short: bool, minutes: bool) -> String {
    fastprompter_core::duration::format_remaining_text(seconds, short, minutes)
}

#[pyfunction]
fn voice_store_parse_thresholds(
    rows: Vec<VoiceRow>,
    scalar_text: Option<String>,
) -> Option<Vec<i64>> {
    use fastprompter_core::voice_store::{Elem, ParseOutcome};
    if let Some(text) = scalar_text {
        return match fastprompter_core::voice_store::parse_thresholds_text(&text) {
            ParseOutcome::Values(v) => Some(v),
            ParseOutcome::Overflow => None,
        };
    }
    let elems: Vec<(Elem, Option<&str>)> = rows
        .iter()
        .map(|row| {
            let kind = match row.0 {
                0 => Elem::Bool,
                1 => Elem::Int(row.2.unwrap_or(0)),
                2 => Elem::Float(row.3.unwrap_or(f64::NAN)),
                3 => Elem::Text,
                _ => Elem::Other,
            };
            (kind, row.1.as_deref())
        })
        .collect();
    match fastprompter_core::voice_store::parse_thresholds_elems(&elems) {
        ParseOutcome::Values(v) => Some(v),
        ParseOutcome::Overflow => None,
    }
}

#[pyfunction]
fn topbar_defaults() -> ((i64, i64, i64), Vec<TopbarDefaultRow>) {
    let (bp, rows) = fastprompter_core::topbar::defaults();
    (
        bp,
        rows.iter()
            .zip(fastprompter_core::topbar::ITEMS.iter())
            .map(|(r, item)| {
                (
                    item.token.to_string(),
                    r.wide.clone(),
                    r.medium.clone(),
                    r.narrow.clone(),
                    r.ultra.clone(),
                    r.priority,
                    r.detail
                        .as_ref()
                        .map(|d| (d[0].clone(), d[1].clone(), d[2].clone(), d[3].clone())),
                )
            })
            .collect(),
    )
}

#[pyfunction]
fn topbar_range_for_width(narrow: i64, medium: i64, wide: i64, width: f64) -> String {
    fastprompter_core::topbar::range_for_width((narrow, medium, wide), width).to_string()
}

/// Healed breakpoints: `(narrow, medium, wide)` or None on Overflow.
/// Post-T-1594 the wrapper pre-heals overflow to unset values, so None
/// is only the back-compat sentinel; canon and Rust both heal.
#[pyfunction]
fn topbar_heal_breakpoints(
    narrow: Option<i64>,
    medium: Option<i64>,
    wide: Option<i64>,
    overflow: bool,
) -> Option<(i64, i64, i64)> {
    match fastprompter_core::topbar::heal_breakpoints(narrow, medium, wide, overflow) {
        fastprompter_core::topbar::BpResult::Healed(bp) => Some(bp),
        fastprompter_core::topbar::BpResult::Overflow => None,
    }
}

/// Per-item heal. Rules are raw `(wide, medium, narrow, ultra)`
/// strings or None; priority_code: 0=Value(v), 1=Heal, 2=Overflow
/// (T-1594: heals, default kept — Rust core returns the default row;
/// None below is only the back-compat sentinel for an unknown token).
/// Detail is raw `(wide, medium, narrow, ultra)` strings or None.
#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn topbar_heal_row(
    token: &str,
    rule_wide: Option<String>,
    rule_medium: Option<String>,
    rule_narrow: Option<String>,
    rule_ultra: Option<String>,
    priority_code: i64,
    priority_value: i64,
    detail: Option<DetailQuad>,
) -> Option<HealedRowTuple> {
    use fastprompter_core::topbar::{IncomingRow, ItemRow, PriorityHeal};
    let item = fastprompter_core::topbar::ITEMS
        .iter()
        .find(|i| i.token == token)?;
    let priority = match priority_code {
        0 => PriorityHeal::Value(priority_value),
        2 => PriorityHeal::Overflow,
        _ => PriorityHeal::Heal,
    };
    let incoming = IncomingRow {
        rules: [rule_wide, rule_medium, rule_narrow, rule_ultra],
        priority,
        detail: detail.map(|(a, b, c, d)| [a, b, c, d]),
    };
    if matches!(incoming.priority, PriorityHeal::Overflow) {
        // Only configurable items apply priority in the canon; a
        // non-configurable item never calls int() on it.
        if item.configurable {
            return None;
        }
    }
    let row = fastprompter_core::topbar::heal_row(item, Some(&incoming));
    let _ = ItemRow {
        token: item.token,
        priority: item.priority,
        configurable: item.configurable,
        compact: item.compact,
    };
    Some((
        row.wide,
        row.medium,
        row.narrow,
        row.ultra,
        row.priority,
        row.detail
            .as_ref()
            .map(|d| (d[0].clone(), d[1].clone(), d[2].clone(), d[3].clone())),
    ))
}

/// Requested tokens for healed rows + range + semantic mask pairs.
#[pyfunction]
fn topbar_requested(
    range_id: &str,
    rows: Vec<HealedRowTuple>,
    semantic: Vec<(String, bool)>,
) -> Vec<(String, String)> {
    let healed: Vec<fastprompter_core::topbar::HealedRow> = rows
        .into_iter()
        .map(|(wide, medium, narrow, ultra, priority, detail)| {
            fastprompter_core::topbar::HealedRow {
                wide,
                medium,
                narrow,
                ultra,
                priority,
                detail: detail.map(|(a, b, c, d)| [a, b, c, d]),
            }
        })
        .collect();
    fastprompter_core::topbar::requested(&healed, range_id, &semantic)
}

#[pyfunction]
fn limits_scan(text: Option<&str>, now: Stamp6) -> Option<(bool, Option<Stamp6>, String, String)> {
    use fastprompter_core::limits::ScanResult;
    match fastprompter_core::limits::scan(text, now) {
        ScanResult::Done(out) => Some((out.reached, out.resets_at, out.matched, out.source)),
        ScanResult::Overflow => None,
    }
}

#[pyfunction]
fn path_safety_alloc_fs_names(
    names: Vec<String>,
    fallback: &str,
    digest_len: usize,
) -> Vec<(String, String)> {
    fastprompter_core::path_safety::alloc_fs_names(&names, fallback, digest_len)
}

#[pymodule]
fn fastprompter_native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add("__version__", fastprompter_core::VERSION)?;
    module.add("BACKEND_API", fastprompter_core::BACKEND_API)?;
    module.add(
        "UNICODE_DATA_VERSION",
        fastprompter_core::unicode_compat::PYTHON_UNICODE_VERSION,
    )?;
    // Admission metadata: the Python side recomputes these from the running
    // interpreter and platform and refuses the module when any of them drifts.
    module.add("NATIVE_ABI", NATIVE_ABI)?;
    module.add("TARGET_ARCH", std::env::consts::ARCH)?;
    module.add("TARGET_OS", std::env::consts::OS)?;
    module.add("BUILD_PROFILE", BUILD_PROFILE)?;
    module.add(
        "BUILD_IDENTITY",
        format!(
            "fastprompter-native/{}/api{}/u{}/{}-{}/{}",
            fastprompter_core::VERSION,
            fastprompter_core::BACKEND_API,
            fastprompter_core::unicode_compat::PYTHON_UNICODE_VERSION,
            std::env::consts::ARCH,
            std::env::consts::OS,
            BUILD_PROFILE,
        ),
    )?;
    module.add_function(wrap_pyfunction!(extract_tags, module)?)?;
    module.add_function(wrap_pyfunction!(tags_in_line, module)?)?;
    module.add_function(wrap_pyfunction!(tag_at, module)?)?;
    module.add_function(wrap_pyfunction!(find_occurrences, module)?)?;
    module.add_function(wrap_pyfunction!(collect_all, module)?)?;
    module.add_function(wrap_pyfunction!(encode_cell, module)?)?;
    module.add_function(wrap_pyfunction!(encode_grid, module)?)?;
    module.add_function(wrap_pyfunction!(scan_shape, module)?)?;
    module.add_function(wrap_pyfunction!(decode_grid, module)?)?;
    module.add_function(wrap_pyfunction!(has_multiline_cell, module)?)?;
    module.add_function(wrap_pyfunction!(find_markdown_refs, module)?)?;
    module.add_function(wrap_pyfunction!(link_tokens_tokenize_block, module)?)?;
    module.add_function(wrap_pyfunction!(silo_kanban_parse, module)?)?;
    module.add_function(wrap_pyfunction!(silo_table_parse, module)?)?;
    module.add_function(wrap_pyfunction!(silo_region_table, module)?)?;
    module.add_function(wrap_pyfunction!(silo_region_board, module)?)?;
    module.add_function(wrap_pyfunction!(typecheck_find_unknown, module)?)?;
    module.add_function(wrap_pyfunction!(code_detection_detect_all, module)?)?;
    module.add_function(wrap_pyfunction!(silo_index_extract_plain_text, module)?)?;
    module.add_function(wrap_pyfunction!(silo_index_extract_priority, module)?)?;
    module.add_function(wrap_pyfunction!(
        silo_index_contains_absolute_local_path,
        module
    )?)?;
    module.add_function(wrap_pyfunction!(silo_bundle_sanitize, module)?)?;
    module.add_function(wrap_pyfunction!(silo_bundle_local_refs, module)?)?;
    module.add_function(wrap_pyfunction!(silo_bundle_selection_words, module)?)?;
    module.add_function(wrap_pyfunction!(native_build_provenance, module)?)?;
    module.add_function(wrap_pyfunction!(qt_units, module)?)?;
    module.add_function(wrap_pyfunction!(text_word_count, module)?)?;
    module.add_function(wrap_pyfunction!(markdown_inline_mask, module)?)?;
    module.add_function(wrap_pyfunction!(path_safety_validate_component, module)?)?;
    module.add_function(wrap_pyfunction!(path_safety_fs_component, module)?)?;
    module.add_function(wrap_pyfunction!(path_safety_alloc_fs_names, module)?)?;
    module.add_function(wrap_pyfunction!(silo_export_drag_stem, module)?)?;
    module.add_function(wrap_pyfunction!(silo_export_title_from, module)?)?;
    module.add_function(wrap_pyfunction!(silo_presets_label_for, module)?)?;
    module.add_function(wrap_pyfunction!(shortcut_display_tooltip, module)?)?;
    module.add_function(wrap_pyfunction!(shortcut_display_value, module)?)?;
    module.add_function(wrap_pyfunction!(duration_parse_duration_secs, module)?)?;
    module.add_function(wrap_pyfunction!(duration_parse_when_parts, module)?)?;
    module.add_function(wrap_pyfunction!(duration_format_remaining, module)?)?;
    module.add_function(wrap_pyfunction!(limits_scan, module)?)?;
    module.add_function(wrap_pyfunction!(topbar_defaults, module)?)?;
    module.add_function(wrap_pyfunction!(voice_store_parse_thresholds, module)?)?;
    module.add_function(wrap_pyfunction!(topbar_range_for_width, module)?)?;
    module.add_function(wrap_pyfunction!(topbar_heal_breakpoints, module)?)?;
    module.add_function(wrap_pyfunction!(topbar_heal_row, module)?)?;
    module.add_function(wrap_pyfunction!(topbar_requested, module)?)?;
    module.add_function(wrap_pyfunction!(py_to_qt, module)?)?;
    module.add_function(wrap_pyfunction!(qt_to_py, module)?)?;
    module.add_function(wrap_pyfunction!(convert_spans_py_to_qt, module)?)?;
    module.add_function(wrap_pyfunction!(identity_fingerprint, module)?)?;
    module.add_function(wrap_pyfunction!(identity_changed, module)?)?;
    module.add_function(wrap_pyfunction!(identity_groups, module)?)?;
    module.add_function(wrap_pyfunction!(identity_unique_count, module)?)?;
    module.add_function(wrap_pyfunction!(identity_duplicates, module)?)?;
    module.add_function(wrap_pyfunction!(identity_scope_key, module)?)?;
    module.add_function(wrap_pyfunction!(unicode_data_version, module)?)?;
    module.add_function(wrap_pyfunction!(is_word_codepoint, module)?)?;
    module.add_function(wrap_pyfunction!(lower_text, module)?)?;
    module.add_function(wrap_pyfunction!(word_codepoints, module)?)?;
    module.add_function(wrap_pyfunction!(rich_preview_detect_syntax, module)?)?;
    module.add_function(wrap_pyfunction!(rich_preview_bbcode_html, module)?)?;
    module.add_function(wrap_pyfunction!(rich_preview_escape_and_linkify, module)?)?;
    module.add_function(wrap_pyfunction!(rich_preview_inline_markdown, module)?)?;
    module.add_function(wrap_pyfunction!(themes_clamp_byte, module)?)?;
    module.add_function(wrap_pyfunction!(themes_hex_to_rgb, module)?)?;
    module.add_function(wrap_pyfunction!(themes_blend_hex, module)?)?;
    module.add_function(wrap_pyfunction!(themes_header_tint, module)?)?;
    module.add_function(wrap_pyfunction!(themes_hex_to_rgba, module)?)?;
    module.add_function(wrap_pyfunction!(themes_scrollbar_qss, module)?)?;
    module.add_function(wrap_pyfunction!(themes_header_view_qss, module)?)?;
    module.add_function(wrap_pyfunction!(themes_control_surfaces_qss, module)?)?;
    module.add_function(wrap_pyfunction!(themes_generate_custom_theme, module)?)?;
    module.add_function(wrap_pyfunction!(timers_temperature_color, module)?)?;
    module.add_function(wrap_pyfunction!(timers_alarm_display, module)?)?;
    module.add_function(wrap_pyfunction!(timers_heal_bool, module)?)?;
    module.add_function(wrap_pyfunction!(timers_heal_int, module)?)?;
    module.add_function(wrap_pyfunction!(timers_heal_volume, module)?)?;
    module.add_function(wrap_pyfunction!(timers_heal_sound_rules, module)?)?;
    module.add_function(wrap_pyfunction!(timers_rule_matches, module)?)?;
    module.add_function(wrap_pyfunction!(timers_occurs_on_date, module)?)?;
    module.add_function(wrap_pyfunction!(timers_occurrences_in_month, module)?)?;
    module.add_function(wrap_pyfunction!(timers_month_markers, module)?)?;
    module.add_function(wrap_pyfunction!(timers_day_indices, module)?)?;
    module.add_function(wrap_pyfunction!(interval_window_probe, module)?)?;
    Ok(())
}
