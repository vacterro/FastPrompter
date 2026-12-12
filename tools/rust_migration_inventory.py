"""Read-only inventory and ranked registry for the incremental Rust migration.

This tool never imports the application, never opens a database and never runs
the product. It parses Python sources with ``ast`` and produces:

  rust/migration/registry/inventory.json   every module and its static facts
  rust/migration/registry/registry.json    ranked migration candidates
  rust/migration/registry/REPORT.md        human-readable summary

The ranking is feasibility-first. Performance value is NOT inferred from file
size or language preference: every candidate starts as "not measured" and only
a pilot benchmark may fill it in.
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "fastprompter"
TESTS = ROOT / "tests"
OUT = ROOT / "rust" / "migration" / "registry"

QT_PREFIX = "PyQt6"
MARKERS = {
    "sqlite": {"sqlite3"},
    "filesystem": {"os", "shutil", "tempfile", "pathlib", "io"},
    "windows": {"ctypes", "winreg", "msvcrt", "win32", "win32api",
                "win32con", "subprocess"},
    "threading": {"threading", "subprocess", "multiprocessing", "concurrent"},
}

# Modules whose migration is forbidden by the RUST-001 protected-subsystem
# contract until a reviewed technical contract exists.
PROTECTED = {
    "fastprompter.core.state": "database writes / schema migration",
    "fastprompter.utils.db_backup": "backup publication / restore / retention",
    "fastprompter.utils.storage_context": "storage ownership / sandbox",
    "fastprompter.core.instance_lock": "writer mutex / production ownership",
    "fastprompter.core.ipc_server": "IPC endpoint / token",
    "fastprompter.main": "main GUI lifecycle",
    "fastprompter.ui.editor": "editor Qt lifecycle",
    "fastprompter.ui.clipboard": "clipboard system integration",
    "fastprompter.core.audio_hub": "global hotkeys / audio device ownership",
}

PILOTS = {
    "fastprompter.core.hashtags": ("pilot-1", "Wave D first pilot"),
    "fastprompter.ui.clipboard_tsv": ("pilot-2", "Wave E second pilot"),
    "fastprompter.core.markdown_refs": ("pilot-3", "T-1547 Wave E third pilot"),
    "fastprompter.ui.qt_text_coords": ("pilot-4", "T-1551 fourth pilot"),
    "fastprompter.core.link_tokens": ("pilot-6", "T-1554 sixth pilot"),
    "fastprompter.ui.silo_table": ("pilot-8", "T-1557 eighth pilot"),
}

#: Canonical decisions that are NOT ordinary candidates. A rejected unit stays
#: visible with its exact benchmark identity so autonomous agents cannot
#: silently repeat work the campaign already measured and refused (T-1555 F).
REJECTED_DECISIONS = {
    "fastprompter.core.usage_limits.identity": {
        "status": "verified_not_adopted",
        "implementation_state": "reference_only",
        "adoption_decision": "NOT_ADOPTED",
        "benchmark_report": "rust/migration/reports/identity_bench.json",
        "rejection_reason": (
            "every measured public dispatch path was slower than canonical "
            "Python (0.386x-0.857x)"),
        "workload": (
            "verified-fingerprint policy, grouping and duplicate report over "
            "14 metadata shapes, 196 metadata pairs and 87 rosters"),
        "public_path_speedups": {
            "fingerprint_of": 0.857,
            "cache_scope_key": 0.500,
            "group_by_identity": 0.386,
            "unique_identity_count": 0.493,
            "duplicate_report": 0.547,
        },
        "parity_result": "outputs identical; shadow mismatches 0",
        "source_identity": (
            "T-1552 verify receipt E-6724; reference port kept in "
            "rust/crates/fastprompter-core/src/identity.rs"),
        "reconsider_if": (
            "a compact scalar batch replaces object marshalling, or the "
            "workload moves into a native kernel with a measured public win"),
    },
    "fastprompter.ui.silo_kanban": {
        "status": "verified_not_adopted",
        "implementation_state": "reference_only",
        "adoption_decision": "NOT_ADOPTED",
        "benchmark_report": "rust/migration/reports/silo_kanban_bench.json",
        "rejection_reason": (
            "the one-match Python parser reduced the native public path to "
            "0.733x and the small-board path to 0.873x; dispatching would "
            "slow the default call"),
        "workload": (
            "9,006-line / 4,500-card board and a 20,000-call small-board loop"),
        "public_path_speedups": {"public_parse": 0.733, "small_board": 0.873},
        "parity_result": "exact records/spans; shadow mismatches 0",
        "source_identity": (
            "T-1559 audit after T-1556; reference port kept in "
            "rust/crates/fastprompter-core/src/silo_kanban.rs"),
        "reconsider_if": (
            "a batched API or a Python regression makes the native path faster "
            "on the same workload"),
    },
}

DECISION_STATES = (
    "candidate",
    "implementation_in_progress",
    "reference_only",
    "verified_not_adopted",
    "pilot_verified",
    "activation_pending",
    "activated",
    "retired_reference",
)

# Ordered candidates the handoff names for later evaluation.
NAMED_CANDIDATES = (
    "fastprompter.core.usage_limits.freebuff_format",
    "fastprompter.core.usage_limits.identity",
    "fastprompter.core.link_tokens",
    "fastprompter.core.markdown_refs",
    "fastprompter.ui.qt_text_coords",
    "fastprompter.ui.table_model",
    "fastprompter.core.interval_schedule",
    "fastprompter.ui.silo_kanban",
    "fastprompter.ui.silo_table",
    "fastprompter.core.hashtags",
    "fastprompter.ui.clipboard_tsv",
)

#: report filename -> migrated module. A present report replaces the
#: "not measured" claim with the measured public-API speedups.
BENCH_REPORTS = {
    "hashtags_bench.json": "fastprompter.core.hashtags",
    "clipboard_tsv_bench.json": "fastprompter.ui.clipboard_tsv",
    "markdown_refs_bench.json": "fastprompter.core.markdown_refs",
    "qt_text_coords_bench.json": "fastprompter.ui.qt_text_coords",
    "link_tokens_bench.json": "fastprompter.core.link_tokens",
    "identity_bench.json": "fastprompter.core.usage_limits.identity",
    "silo_kanban_bench.json": "fastprompter.ui.silo_kanban",
    "silo_table_bench.json": "fastprompter.ui.silo_table",
    "timers_bench.json": "fastprompter.core.timers",
}


def module_name(path: Path) -> str:
    rel = path.relative_to(ROOT / "src").with_suffix("")
    parts = list(rel.parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def parse(path: Path):
    try:
        return ast.parse(path.read_text(encoding="utf-8"))
    except (OSError, SyntaxError):
        return None


def imported_modules(tree) -> set[str]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name.split(".")[0])
                if alias.name.startswith("fastprompter"):
                    found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                found.add(node.module.split(".")[0])
                if node.module.startswith("fastprompter"):
                    found.add(node.module)
                    for alias in node.names:
                        found.add(f"{node.module}.{alias.name}")
    return found


def test_imports(tree) -> set[str]:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.startswith("fastprompter"):
                found.add(node.module)
                # `from fastprompter.ui import clipboard_tsv` names the module
                # in the alias, not the (package) `module` field.
                for alias in node.names:
                    if alias.name != "*":
                        found.add(f"{node.module}.{alias.name}")
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("fastprompter"):
                    found.add(alias.name)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value
            if value.startswith("fastprompter.") and " " not in value:
                found.add(value)
    return found


def public_api(tree) -> list[str]:
    names = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if not node.name.startswith("_"):
                names.append(node.name)
    return names


def classify(module: str, tree, imports: set[str], lines: int,
             tests: list[str], package_init: bool = False) -> dict:
    qt = any(name == QT_PREFIX or name.startswith(QT_PREFIX + ".") for name in imports)
    flags = {flag: bool(imports & names) for flag, names in MARKERS.items()}
    protected = PROTECTED.get(module)
    pure = not qt and not flags["sqlite"] and not flags["filesystem"] \
        and not flags["windows"] and not flags["threading"] \
        and not any(name in imports for name in
                    ("fastprompter.core.state", "fastprompter.main"))
    if protected:
        risk = "protected"
    elif pure and tests:
        risk = "low"
    elif pure:
        risk = "medium"
    else:
        risk = "high"
    status = "candidate"
    note = ""
    if module in PILOTS:
        status, note = PILOTS[module]
    elif protected:
        status = "protected"
        note = protected
    return {
        "module": module,
        "source": f"src/{module.replace('.', '/')}.py",
        "public_api": public_api(tree),
        "internal_dependencies": sorted(
            name for name in imports if name.startswith("fastprompter.")),
        "lines": lines,
        "qt_dependent": qt,
        "side_effects": flags,
        "state_ownership": module in PROTECTED or "fastprompter.core.state" in imports,
        "existing_tests": tests,
        "test_file_count": len(tests),
        "migration_risk": risk,
        "expected_performance": "not measured",
        "parity_requirements": ("exact return values, ordering, offsets, "
                                "lowercasing and error behavior under both "
                                "backends"),
        "rollback": "FASTPROMPTER_RUST_BACKEND=python (native module optional)",
        "status": status,
        "note": note,
        "package_init": bool(package_init),
        "rank_score": (0 if protected else
                       3 if risk == "low" else
                       2 if risk == "medium" else 1)
                       + (2 if tests else 0)
                       + (1 if lines <= 300 else 0),
    }


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    test_index: dict[str, list[str]] = {}
    test_functions: dict[str, int] = {}
    for path in sorted(TESTS.rglob("test_*.py")):
        tree = parse(path)
        if tree is None:
            continue
        count = sum(1 for node in ast.walk(tree)
                    if isinstance(node, (ast.FunctionDef,
                                         ast.AsyncFunctionDef))
                    and node.name.startswith("test_"))
        rel = path.relative_to(ROOT).as_posix()
        test_functions[rel] = count
        for imported in test_imports(tree):
            test_index.setdefault(imported, []).append(rel)

    inventory = []
    for path in sorted(SRC.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        tree = parse(path)
        if tree is None:
            continue
        module = module_name(path)
        imports = imported_modules(tree)
        try:
            lines = len(path.read_text(encoding="utf-8").splitlines())
        except OSError:
            lines = 0
        tests = sorted(set(test_index.get(module, [])))
        inventory.append(classify(module, tree, imports, lines, tests,
                                  package_init=path.name == "__init__.py"))

    reports_dir = OUT.parent / "reports"
    measured = {}
    for filename, module in BENCH_REPORTS.items():
        report_path = reports_dir / filename
        if report_path.is_file():
            measured[module] = (filename, json.loads(
                report_path.read_text(encoding="utf-8")))
    for entry in inventory:
        report = measured.get(entry["module"])
        if report is None:
            continue
        filename, payload = report
        entry["expected_performance"] = {
            "status": "measured",
            "public_speedup_rust_vs_python": payload.get(
                "public_speedup_rust_vs_python"),
            "output_signatures_match": payload.get("output_signatures_match"),
            "report": f"rust/migration/reports/{filename}",
        }
        if entry["status"].startswith("pilot"):
            entry["status"] = "pilot-verified"

    # A measured rejection is a decision, not a fresh candidate.
    for entry in inventory:
        decision = REJECTED_DECISIONS.get(entry["module"])
        if decision is not None:
            entry["status"] = decision["status"]
            entry["decision"] = dict(decision)

    ranked = sorted(
        [entry for entry in inventory
         if entry["status"] != "protected" and not entry["package_init"]
         and entry["status"] not in {"verified_not_adopted", "reference_only",
                                     "retired_reference"}],
        key=lambda entry: (-entry["rank_score"], entry["lines"],
                           entry["module"]))
    protected = sorted(
        [entry for entry in inventory if entry["status"] == "protected"],
        key=lambda entry: entry["module"])
    named = {module: entry for module in NAMED_CANDIDATES
             for entry in inventory if entry["module"] == module}
    registry = {
        "schema_version": 1,
        "program": "RUST-001",
        "baseline": "0.8.73 / V10",
        "reference": {
            "repository": "https://github.com/erkamyaman/rust-anything",
            "pinned_commit": "cd835764c9c8959eeb98b708ad5c398a57b69317",
            "version": "5.1.1",
            "license": "MIT",
            "role": ("auxiliary recording/diff/gate methodology; SAIPEN "
                     "remains the orchestrator"),
        },
        "generated_from": "static AST inventory; no product import or run",
        "candidates": ranked[:30],
        "named_candidates": named,
        "protected": protected,
        "pilot_order": ["fastprompter.core.hashtags",
                        "fastprompter.ui.clipboard_tsv",
                        "fastprompter.core.markdown_refs",
                        "fastprompter.ui.qt_text_coords",
                        "fastprompter.core.link_tokens",
                        "fastprompter.ui.silo_table"],
        "decision_states": list(DECISION_STATES),
        "decisions": {module: dict(decision)
                      for module, decision in REJECTED_DECISIONS.items()},
        "counts": {
            "modules": len(inventory),
            "qt_dependent": sum(1 for e in inventory if e["qt_dependent"]),
            "pure": sum(1 for e in inventory
                        if not e["qt_dependent"]
                        and not any(e["side_effects"].values())),
            "with_tests": sum(1 for e in inventory if e["existing_tests"]),
            "protected": len(protected),
            "test_files": len(test_functions),
        },
    }
    (OUT / "inventory.json").write_text(
        json.dumps({"schema_version": 1, "modules": inventory},
                   indent=2, sort_keys=True), encoding="utf-8")
    (OUT / "registry.json").write_text(
        json.dumps(registry, indent=2, sort_keys=True), encoding="utf-8")

    lines = [
        "# RUST-001 migration registry",
        "",
        "Baseline 0.8.73 / V10. Reference: Rust Anything "
        f"`{registry['reference']['pinned_commit'][:12]}` "
        f"(v{registry['reference']['version']}, MIT), reviewed read-only.",
        "Generated by `tools/rust_migration_inventory.py`; static AST facts, "
        "no product run.",
        "",
        f"Modules: {registry['counts']['modules']} · "
        f"Qt-dependent: {registry['counts']['qt_dependent']} · "
        f"with tests: {registry['counts']['with_tests']} · "
        f"protected: {registry['counts']['protected']}",
        "",
        "## Ranked candidates",
        "",
        "| rank | module | lines | risk | tests | status |",
        "|---:|---|---:|---|---:|---|",
    ]
    for index, entry in enumerate(ranked[:20], start=1):
        lines.append(
            f"| {index} | `{entry['module']}` | {entry['lines']} | "
            f"{entry['migration_risk']} | {entry['test_file_count']} | "
            f"{entry['status']} |")
    lines += [
        "",
        "## Named candidates",
        "",
    ]
    for module in NAMED_CANDIDATES:
        entry = named.get(module)
        if entry is None:
            lines.append(f"- `{module}`: not present")
        elif entry["status"] == "protected":
            lines.append(f"- `{module}`: PROTECTED ({entry['note']})")
        else:
            lines.append(
                f"- `{module}`: {entry['lines']} lines, "
                f"risk {entry['migration_risk']}, "
                f"{entry['test_file_count']} test file(s), "
                f"status {entry['status']}")
    lines += [
        "",
        "## Measured pilots",
        "",
    ]
    for entry in inventory:
        if entry["status"] != "pilot-verified":
            continue
        performance = entry["expected_performance"]
        speedups = performance.get("public_speedup_rust_vs_python") or {}
        if isinstance(speedups, dict):
            rendered = ", ".join(f"{key} {value:.2f}x"
                                 for key, value in sorted(speedups.items()))
        elif isinstance(speedups, (int, float)):
            rendered = f"one public call {float(speedups):.2f}x"
        else:
            rendered = "not reported"
        lines.append(
            f"- `{entry['module']}`: measured public-API speedups "
            + rendered
            + f"; outputs identical: "
            f"{performance.get('output_signatures_match')}; "
            f"report `{performance.get('report')}`")
    lines += [
        "",
        "## Measured decisions that are NOT candidates",
        "",
    ]
    for entry in inventory:
        if entry.get("status") not in {"verified_not_adopted",
                                       "reference_only"}:
            continue
        decision = entry.get("decision") or {}
        speedups = decision.get("public_path_speedups") or {}
        rendered = ", ".join(
            f"{key} {value:.3f}x" for key, value in sorted(speedups.items()))
        lines.append(
            f"- `{entry['module']}`: {decision.get('adoption_decision')} "
            f"({decision.get('status')}, "
            f"{decision.get('implementation_state')}); {rendered}; "
            f"{decision.get('rejection_reason')}; report "
            f"`{decision.get('benchmark_report')}`")
    lines += [
        "",
        "## Protected subsystems (no migration without a reviewed contract)",
        "",
    ]
    for entry in protected:
        lines.append(f"- `{entry['module']}` — {entry['note']}")
    lines += [
        "",
        "Performance is not inferred. A candidate's `expected_performance` "
        "stays `not measured` until its own differential benchmark runs.",
    ]
    (OUT / "REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"inventory: {len(inventory)} modules")
    print(f"registry:  {len(ranked)} ranked, {len(protected)} protected")
    print(f"report:    {OUT / 'REPORT.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
