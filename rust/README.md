# RUST-001 — in-repository Rust foundation

Incremental migration program for the existing FastPrompter 0.8.73 product.
The Python application remains canonical; Rust is an optional accelerated
backend, never a replacement product.

## Reviewed reference

- Repository: https://github.com/erkamyaman/rust-anything
- Pinned commit: `cd835764c9c8959eeb98b708ad5c398a57b69317` (v5.1.1)
- License: MIT (reviewed `LICENSE-MIT`)
- Toolchain declared by the crate: Rust 1.97+, PyO3/napi bindings, Python and
  the other named languages supported.
- Role here: auxiliary `analyze`/`record`/`diff`/`bench`/`gate` methodology.
  SAIPEN remains the project orchestrator and the canonical evidence authority.

Review notes (actual source, not README-only):

- `setup` registers the CLI with coding agents and edits agent configuration
  files. It was **not** run; agent configuration was not mutated.
- `record --sandbox` relies on macOS `sandbox-exec` / Linux `bubblewrap`; no
  Windows sandbox is provided by the tool. We therefore record only pure
  functions with synthetic fixtures, never production data.
- The CLI/MCP/skill send no code or recordings anywhere (README claims; no
  telemetry code found in the reviewed tree). Network use is limited to what
  the user's own build commands run.
- The tool is not a dependency of the shipped application. End users do not
  need Rust, Cargo, maturin or Visual Studio Build Tools.

## Layout

```
rust/
  Cargo.toml                 workspace
  rust-toolchain.toml        pinned 1.97.1 + rustfmt/clippy
  crates/
    fastprompter-core/       pure Rust business logic (no PyO3)
    fastprompter-python/     PyO3 bindings -> fastprompter_native
  migration/
    registry/                generated inventory + ranked candidates
    fixtures/                synthetic parity fixtures
    reports/                 parity/benchmark/gate reports
```

Python binding code stays in `fastprompter-python`; business logic stays in
`fastprompter-core`. The Python package loads the native module lazily and only
when `FASTPROMPTER_RUST_BACKEND` (or the explicit test setter) asks for it.

## Backend modes

| Mode | Behavior |
|---|---|
| `python` (default) | Python implementation only; native module is never required. |
| `shadow` | Call both; return Python; record a bounded mismatch summary. |
| `rust` | Return the native result; native failure falls back to Python and records why. |
| `strict_rust` | Return the native result; missing module or native error is an error (no fallback). |

Mode selection is environment-based and reversible; no persistent user setting
is changed in the first campaign. Pure functions only: no state-changing
operation is shadow-executed.

## Build and test

```
cargo fmt --manifest-path rust/Cargo.toml --check
cargo clippy --manifest-path rust/Cargo.toml --all-targets -- -D warnings
cargo test --manifest-path rust/Cargo.toml

# native extension for local differential tests
.venv/Scripts/maturin.exe develop --release \
  --manifest-path rust/crates/fastprompter-python/Cargo.toml
```

`maturin` is a development tool (1.16.0 at the time of the first campaign),
not a runtime dependency. The Python-only product build is unchanged.

## Migration policy

- Protected subsystems (database writes, schema migration, backup, restore,
  retention, sync, ownership, mutex, IPC, clipboard integration, hotkeys, main
  GUI lifecycle) are listed in `migration/registry/registry.json`.
- A migrated unit advances only after Python parity, randomized/fuzz controls,
  existing tests under both backends, rollback, and packaging verification.
- Every difference is classified: Rust regression, existing Python defect,
  authorized change, or unsupported/unverified case. Python behavior is never
  silently "fixed" during a migration.
- Performance is measured, not assumed. `expected_performance` stays
  `not measured` until the pilot benchmark runs.
