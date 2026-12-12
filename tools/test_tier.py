"""T-1509/T-1510 — the canonical verification tiers.

WHY THIS EXISTS
`pytest tests/ tests_smoke/` costs ~44 minutes. Running it after every patch is
what the T-1505 campaign spent 3h44m doing. The tiers change WHEN a check
runs; they never change what passing means:

  tier 0  static preflight     syntax + scoped ruff + module resolution
  tier 1  changed code         the impact planner's conservative selection,
                               stress-marked cases excluded
  tier 2  integration          tier 1 PLUS the broad lane (app-constructing
                               tests and smoke), stress excluded
  tier 3  release              the complete plane, nothing excluded
  tier 4  stress               only the stress-marked high-iteration cases

Tier 3 remains the authority for a release decision. Tiers 1/2 exist so a
small patch does not need it, and they fail closed: any uncertainty in the
planner escalates instead of shrinking the selection.

T-1510 ENFORCEMENT
* the effective execution tier is never lower than the planner's required
  tier (`max(requested, required)` for 1/2; a FULL requirement runs the full
  plane even when tier 1 was requested);
* an empty selection is a DECISION, never a command: the runner refuses to
  emit a bare `pytest` (which would execute the whole plane) and reports
  NO_TESTS_JUSTIFIED or UNVERIFIED_CHANGE;
* an unavailable ruff is a Tier 0 FAILURE, not a silent skip, and the report
  names every check that actually ran.

USAGE
    uv run python tools/test_tier.py 0
    uv run python tools/test_tier.py 1 --dry-run
    uv run python tools/test_tier.py 2
    uv run python tools/test_tier.py 3
    uv run python tools/test_tier.py 4
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_impact import (  # noqa: E402
    DECISION_NO_TESTS,
    DECISION_UNVERIFIED,
    broad_integration_tests,
    build_plan,
    module_name,
    resolve_change_scope,
    scan_tree,
)


def python_executable() -> str:
    return sys.executable or "python"


def changed_python_files(root: Path) -> list[str]:
    """Python files the static preflight must inspect (T-1511 P1-A).

    Tier 0 sees the same change scope as the planner: an explicit or verified
    baseline adds committed changes to the working-tree set. Without one the
    scope is the dirty tree, which is honest as a diagnostic.
    """
    entries, _baseline, _error, _complete = resolve_change_scope(root)
    return sorted(
        entry.path for entry in entries
        if entry.path.endswith(".py") and not entry.deleted
        and not entry.path.startswith((".saipen/", "docs/", "build/"))
    )


def stress_files(root: Path) -> list[str]:
    """Files carrying a stress-marked case, found without a pytest collection."""
    found: list[str] = []
    for directory in ("tests", "tests_smoke"):
        base = root / directory
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("test_*.py")):
            text = path.read_text(encoding="utf-8", errors="replace")
            if "pytest.mark.stress" in text:
                found.append(path.relative_to(root).as_posix())
    return found


# ==========================================================================
# escalation policy (T-1510 P1-B)
# ==========================================================================

def effective_tier(requested: int, required: int | None) -> tuple[int, bool]:
    """The tier actually executed; never below the planner's requirement.

    Tier 4 is a targeted stress lane outside the release hierarchy, so it is
    not silently promoted. A lower release tier cannot be used to satisfy a
    higher requirement: it is promoted here and reported explicitly.
    """
    if requested in (0, 4) or required is None:
        return requested, False
    if required > requested:
        return required, True
    return requested, False


def verification_complete(
    requested: int, required: int | None, effective: int | None = None,
) -> bool:
    """Does the RUN satisfy the requirement? Tier 4 never satisfies tier 3."""
    if requested == 4:
        return required is None or required < 3
    executed = requested if effective is None else effective
    return required is None or required <= executed


# ==========================================================================
# tier 0 — static preflight
# ==========================================================================

def ruff_executable() -> str | None:
    """The project's declared ruff binary, not a module that may be a no-op.

    `python -m ruff check` in this environment exits non-zero with NO stdout
    when it finds a problem, so the old probe both hid findings and reported
    an empty problem list. The console script next to the running interpreter
    is the declared environment (T-1510 P1-G).
    """
    name = "ruff.exe" if os.name == "nt" else "ruff"
    candidate = Path(sys.executable).with_name(name)
    if candidate.is_file():
        return str(candidate)
    return shutil.which("ruff")


def tier0_checked(
    root: Path, files: list[str] | None = None,
) -> tuple[int, list[str], list[str]]:
    """Compile, resolve and lint; return (exit, problems, checks that ran)."""
    files = files if files is not None else changed_python_files(root)
    problems: list[str] = []
    checks: list[str] = []
    for rel in files:
        path = root / rel
        if not path.is_file():
            problems.append(f"{rel}: missing")
            continue
        try:
            compile(path.read_text(encoding="utf-8"), rel, "exec")
        except SyntaxError as exc:
            problems.append(f"{rel}:{exc.lineno}: {exc.msg}")
        except (UnicodeDecodeError, OSError) as exc:
            problems.append(f"{rel}: unreadable ({exc})")
    checks.append(f"syntax:{len(files)}")

    modules = [m for m in (module_name(rel) for rel in files) if m]
    if modules:
        # Windows caps a command line near 32k; a big wave of changed locale
        # modules exceeds it, so the list travels through a file.
        import json as _json
        import tempfile
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        try:
            _json.dump(modules, handle)
            handle.close()
            script = (
                "import importlib.util, json, sys\n"
                "sys.path.insert(0, 'src')\n"
                "modules = json.load(open(sys.argv[1], encoding='utf-8'))\n"
                "missing = []\n"
                "for name in modules:\n"
                "    try:\n"
                "        if importlib.util.find_spec(name) is None:\n"
                "            missing.append(name)\n"
                "    except Exception as exc:\n"
                "        missing.append(f'{name}: {exc}')\n"
                "print('\\n'.join(missing))\n"
                "raise SystemExit(1 if missing else 0)\n"
            )
            proc = subprocess.run(
                [python_executable(), "-c", script, handle.name], cwd=root,
                capture_output=True, text=True,
            )
        finally:
            Path(handle.name).unlink(missing_ok=True)
        if proc.returncode != 0:
            problems.extend(
                f"{name}: module does not resolve" for name in proc.stdout.split())
        checks.append(f"module-resolution:{len(modules)}")

    ruff = ruff_executable()
    ruff_files = [rel for rel in files if (root / rel).is_file()]
    if not ruff_files:
        ruff_files = [
            name for name in ("src", "tests", "tests_smoke", "tools")
            if (root / name).is_dir()
        ]
    if not ruff_files:
        checks.append("ruff:no-targets")
    elif ruff is None:
        problems.append(
            "ruff: mandatory Tier 0 checker is unavailable (no executable next "
            "to the interpreter and none on PATH)")
        checks.append("ruff:unavailable")
    else:
        for start in range(0, len(ruff_files), 100):
            chunk = ruff_files[start:start + 100]
            proc = subprocess.run(
                [ruff, "check", *chunk], cwd=root,
                capture_output=True, text=True,
            )
            if proc.returncode != 0:
                problems.append("ruff:\n" + (proc.stdout + proc.stderr).strip())
        checks.append(f"ruff:{len(ruff_files)}")
    return (1 if problems else 0), problems, checks


def tier0(root: Path, files: list[str] | None = None) -> tuple[int, list[str]]:
    code, problems, _checks = tier0_checked(root, files)
    return code, problems


# ==========================================================================
# tiers 1..4 — pytest lanes
# ==========================================================================

def pytest_command(
    root: Path,
    tier: int,
    plan=None,
    extra: list[str] | None = None,
    effective: int | None = None,
) -> list[str]:
    """Build the pytest command for `effective` (T-1510: `max(requested, required)`).

    An empty selection returns `[]`: pytest with no path argument discovers the
    whole configured testplane, so a supposedly cheap tier would silently buy
    a 40-minute run (P1-F).
    """
    extra = list(extra or [])
    tier = tier if effective is None else effective
    base = [python_executable(), "-m", "pytest"]
    if tier == 3:
        return base + ["tests/", "tests_smoke/", "-q", "-p", "no:randomly", *extra]
    if tier == 4:
        files = stress_files(root)
        if not files:
            return base + ["tests/", "tests_smoke/", "-q", "-p", "no:randomly",
                           "-m", "stress", *extra]
        return base + [*files, "-q", "-p", "no:randomly", "-m", "stress", *extra]
    assert plan is not None, "tiers 1 and 2 need a plan"
    files = list(plan.selected)
    if tier == 2:
        _graph, tests = scan_tree(root)
        files = sorted(set(files) | broad_integration_tests(tests))
    if not files:
        return []
    if len(files) > 400:
        # Windows caps a command line near 32k, and a full-plane selection is
        # already the broadest answer: run the two roots instead of 500 paths.
        # This selects MORE, never fewer.
        return base + ["tests/", "tests_smoke/", "-q", "-p", "no:randomly",
                       "-m", "not stress", *extra]
    return base + [*files, "-q", "-p", "no:randomly", "-m", "not stress", *extra]


def run(argv: list[str], root: Path) -> int:
    print("RUN:", " ".join(argv), file=sys.stderr)
    return subprocess.run(argv, cwd=root).returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tier", type=int, choices=(0, 1, 2, 3, 4))
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--failures", type=Path, default=None)
    parser.add_argument("--timings", type=Path, default=None)
    parser.add_argument("--base", default=None,
                        help="verified revision; committed changes since it stay in scope")
    args, extra = parser.parse_known_args(argv)
    if extra and extra[0] == "--":
        extra = extra[1:]
    elif extra:
        parser.error(f"unexpected arguments: {extra}")
    root = args.root.resolve()

    if args.tier == 0:
        code, problems, checks = tier0_checked(root)
        if args.json:
            print(json.dumps({
                "tier": 0, "exit": code, "problems": problems, "checks": checks,
            }, indent=2))
        elif problems:
            print("TIER 0 FAILED", file=sys.stderr)
            for problem in problems:
                print(" ", problem, file=sys.stderr)
            print("checks run: " + ", ".join(checks), file=sys.stderr)
        else:
            print("TIER 0 PASSED (checks run: " + ", ".join(checks) + ")")
        return code

    plan = build_plan(
        root, failures_xml=args.failures, timings_xml=args.timings, base=args.base)
    required = plan.tier
    effective, escalated = effective_tier(args.tier, required)
    # T-1511 P1-A: "complete" is not only "executed at least the required
    # tier". A lower tier whose change set is dirty-tree only cannot claim a
    # complete verification; tier 3 is exhaustive by construction.
    complete = verification_complete(args.tier, required, effective) and (
        plan.tier >= 3 or plan.change_set_complete)

    report = {
        "requested_tier": args.tier,
        "required_tier": required,
        "effective_tier": effective,
        "escalated": escalated,
        "verification_complete": complete,
        "change_set_complete": plan.change_set_complete,
        "baseline_state": plan.baseline_state,
        "decision": plan.decision,
        "plan": {
            "tier": plan.tier,
            "decision": plan.decision,
            "selected": len(plan.selected),
            "escalation": plan.escalation,
            "baseline": plan.baseline,
            "baseline_error": plan.baseline_error,
            "baseline_state": plan.baseline_state,
            "change_set_complete": plan.change_set_complete,
        },
    }

    if args.tier in (1, 2) and plan.decision in (DECISION_NO_TESTS, DECISION_UNVERIFIED):
        report["command"] = []
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(f"TIER {args.tier}: DECISION {plan.decision}")
            for note in plan.notes:
                print("  " + note)
        if plan.decision == DECISION_NO_TESTS:
            print(
                f"DECISION {DECISION_NO_TESTS}: no test plane is required; "
                "this is a decision, not a test PASS", file=sys.stderr)
            return 0
        print(
            f"DECISION {DECISION_UNVERIFIED}: selection cannot be justified; "
            "refusing to run (use tier 3 for an explicit full plane)",
            file=sys.stderr)
        return 2

    command = pytest_command(root, args.tier, plan, extra, effective=effective)
    report["command"] = command
    if not command:
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(f"TIER {args.tier}: no selectable test path")
        print(
            "DECISION UNVERIFIED_CHANGE: empty selection never becomes a test "
            "PASS and never runs a bare pytest", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"TIER {args.tier}")
        if escalated:
            print(
                f"requested tier {args.tier} is below the required tier "
                f"{required}; executing tier {effective} (a lower tier alone "
                "would be INCOMPLETE)")
        if not complete and args.tier == 4:
            print(
                f"verification incomplete: tier 4 is a targeted stress lane and "
                f"does not satisfy the required tier {required}")
        print(f"plan tier {plan.tier}, {len(plan.selected)} test file(s)")
        if not plan.change_set_complete:
            print(
                f"change set INCOMPLETE (baseline {plan.baseline_state}): the "
                "selection covers the dirty tree only; this run is a diagnostic "
                "and does not prove the committed source was verified")
        for reason in plan.escalation:
            print("  " + reason)
        print(" ".join(command))
    if args.dry_run:
        return 0
    return run(command, root)


if __name__ == "__main__":
    raise SystemExit(main())
