//! Pure Rust business logic for the incremental FastPrompter migration.
//!
//! This crate has no Python or Qt dependency. The PyO3 boundary lives in
//! `fastprompter-python`; everything here is unit-testable with `cargo test`.

pub mod clipboard_tsv;
pub mod code_detection;
pub mod duration;
pub mod hashtags;
pub mod identity;
pub mod interval_schedule;
pub mod limits;
pub mod link_tokens;
pub mod markdown_hints;
pub mod markdown_refs;
pub mod path_safety;
pub mod qt_text_coords;
pub mod rich_preview;
pub mod shortcut_display;
pub mod silo_bundle;
pub mod silo_export;
pub mod silo_index;
pub mod silo_kanban;
pub mod silo_presets;
pub mod silo_region;
pub mod silo_table;
pub mod text_stats;
pub mod themes;
pub mod timers;
pub mod topbar;
pub mod typecheck;
pub mod unicode_compat;
pub mod voice_store;

pub const VERSION: &str = env!("CARGO_PKG_VERSION");

/// Bumped only when the Python-facing contract changes incompatibly.
pub const BACKEND_API: i32 = 1;

// T-1555 Wave A: build-proven identity. `tools/native_build.py` freezes the
// source/dependency/toolchain fingerprint BEFORE compilation and passes it in
// these environment variables; `option_env!` embeds the values at compile
// time. An artifact built without the wrapper carries empty strings and is
// therefore ineligible for a packaging manifest. The post-build verifier
// compares these values with the current source tree, so a stale binary can
// no longer be repackaged under a freshly recomputed fingerprint.
pub const BUILD_SOURCE_SHA256: &str = match option_env!("FASTPROMPTER_BUILD_SOURCE_SHA256") {
    Some(value) => value,
    None => "",
};
pub const BUILD_CARGO_LOCK_SHA256: &str = match option_env!("FASTPROMPTER_BUILD_CARGO_LOCK_SHA256")
{
    Some(value) => value,
    None => "",
};
pub const BUILD_TOOLCHAIN_ID: &str = match option_env!("FASTPROMPTER_BUILD_TOOLCHAIN_ID") {
    Some(value) => value,
    None => "",
};
pub const BUILD_PROFILE_ID: &str = match option_env!("FASTPROMPTER_BUILD_PROFILE") {
    Some(value) => value,
    None => "",
};
