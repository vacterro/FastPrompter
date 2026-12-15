# FastPrompter — project instructions

FastPrompter is a Windows-first PyQt6 snippet / silo manager with optional
native Rust acceleration (`rust/`, PyO3 extension). Product functionality and
quality are owned by this repository alone; no external agent protocol is
required to develop, test, build or release it.

## Layout

- `src/fastprompter/` — application code (Python 3.11+).
- `tests/`, `tests_smoke/` — pytest suites (real Qt, sandboxed storage).
- `tools/` — build, release, verification and audit tooling.
- `rust/` — optional Rust native module (`fastprompter_native`).
- `docs/` — architecture, data-safety and testing notes.
- `data/` — the operator's **live** profile data (gitignored). Never point
  tests, benchmarks or probes at it; use an isolated sandbox/temp root.
- `.saipen/` — retired legacy SAIPEN 8.x records kept read-only for
  historical provenance. It is NOT required by the product, the tests, the
  build or the release pipeline. Do not write into it and do not call
  `saipen` commands for ordinary work. See `docs/SAIPEN_DETACHMENT.md`.

## Development commands (from the repo root)

```powershell
uv sync --group dev --extra build           # environment (ruff, pytest, nuitka...)
uv run python FastPrompter.pyw              # run from source
uv run python -m compileall -q src FastPrompter.pyw
uv run ruff check src/ tests/ tests_smoke/
uv run bandit -q -r src/fastprompter -ll
uv run python tools/verify_sound_allowlist.py
uv run pytest tests/ tests_smoke/ -q        # full suite (slow; real Qt)
uv run pytest tests -q                      # unit plane only
uv run pytest tests_smoke -q                # smoke plane only
```

Focused runs are ordinary pytest node selections (`pytest tests/test_x.py::test_y -q`).
A single `tests_smoke/` module needs the root conftest sandbox: run it together
with any `tests/` file or set `FASTPROMPTER_SANDBOX_ROOT` (see
`fastprompter.utils.storage_context.create_sandbox`).

## Build & release

```powershell
uv run python tools/build.py                # Nuitka onefile -> build/FastPrompter.exe
uv run python tools/probe_release.py        # packaged probe + acceptance checks
uv run python tools/release_provenance.py receipt
uv run python tools/release.py [notes.md]   # draft-first GitHub release
# or: release.cmd  (preflight -> build -> probe -> receipt -> publish)
```

Version owners: `VERSION`, `pyproject.toml`, `FastPrompter.pyw`,
`uv.lock` (all kept in parity by `tools/sync_release_version.py`). A
published version is immutable; a changed binary needs the next version.

## Engineering contract

- Quality over speed: unit, regression, native-parity, build-input identity,
  artifact integrity, data integrity and release-acceptance checks are
  mandatory; never fake a PASS and never report a skipped/partial run as green.
- Data safety: tests use an isolated storage sandbox (fail-closed if absent).
  Never write tests or scratch probes into `data/` (live profile) or the
  `.saipen/` archive.
- Settings/UI performance budgets (see the UI review in
  `docs/SAIPEN_DETACHMENT.md`): cold dialog open <= 500 ms, warm <= 200 ms,
  Main Settings open <= 150 ms, tab switch <= 100 ms, dialog close <= 100 ms,
  GUI-thread work slices < 50 ms; keep Golden Default / Wintage appearance.
- Rust migration: prefer Rust for new standalone components where a verified
  parity/perf win exists; never do a wholesale rewrite for a Qt layout issue.
- No new feature scope without an operator request; preserve existing
  behaviour and prior work while repairing.
- Legacy SAIPEN 8.x authorization/broker/queue/conformance findings must not
  block product work; see `docs/SAIPEN_DETACHMENT.md` for the dependency
  inventory and retirement status.
