"""Release gate registry, executor and evidence verifier (SAIHANDOFF XX Wave A).

The XIX receipt accepted ``--gate ruff=PASS`` as a *result*. It was not:
nothing proved the command ran, on which tree, for how long, or whether it
finished. One lint declaration plus a missing full suite produced
``RELEASE_READINESS.ready = true``.

This module makes one versioned registry the only authority for which gates a
release profile requires, executes them with the canonical CI commands, and
writes an evidence record bound to the subject that actually ran. The release
receipt consumes those records and may not invent a verdict from a command
line string.

Evidence schema (version 1)::

    {
      "schema_version": 1,
      "registry_version": 1,
      "gate": "full_suite",
      "profile": "native_included",
      "status": "PASS" | "FAIL" | "INCOMPLETE" | "NOT_RUN" | "SKIPPED",
      "command": ["python", "-m", "pytest", "tests/", "tests_smoke/", "-q"],
      "started_utc": "...", "finished_utc": "...", "duration_s": 12.5,
      "exit_code": 0,
      "completed": true,
      "final_summary": true,
      "summary": "10415 passed, 12 skipped in 1234.56s",
      "counts": {"passed": 10415, "failed": 0, ...},
      "expected_collection": 10415,
      "subject": {"head": "...", "build_input_fingerprint": "build-input-v1:...",
                  "verification_input_fingerprint": "verification-input-v1:..."},
      "log": {"path": "...", "sha256": "...", "bytes": 123},
      "producer": {"tool": "tools/release_gates.py", "version": 1}
    }

A PASS is accepted only when the process exited 0, completed, wrote a final
summary, reported no failures/errors, and (for tests) the executed counts cover
the expected collection. Everything else is a non-PASS and the receipt names
it.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import time
from datetime import UTC, datetime

TOOLS = pathlib.Path(__file__).resolve().parent
PROJECT_ROOT = TOOLS.parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import subject_identity as SI  # noqa: E402

REGISTRY_VERSION = 1
EVIDENCE_SCHEMA = 1
PRODUCER = {"tool": "tools/release_gates.py", "version": 1}
DEFAULT_EVIDENCE_DIR = "build/evidence/release/gates"

STATUSES = ("PASS", "FAIL", "INCOMPLETE", "NOT_RUN", "SKIPPED")

#: Versioned required-gate registry. A profile is selected explicitly; there
#: is no default that could silently weaken the contract.
PROFILES: dict[str, dict] = {
    "native_included": {
        "required": (
            "compileall",
            "ruff",
            "bandit_medium_plus",
            "sound_allowlist",
            "full_suite",
        ),
        "optional": (
            "identity_suites",
            "wave_b_hostile",
            "wave_c_coherence",
            "native_parity",
            "undo_lifecycle",
            "silo_drag",
            "limit_open",
            "font_scale",
        ),
        "native": True,
    },
    "python_only": {
        "required": (
            "compileall",
            "ruff",
            "bandit_medium_plus",
            "sound_allowlist",
            "full_suite",
        ),
        "optional": (
            "identity_suites",
            "wave_b_hostile",
            "wave_c_coherence",
            "native_parity",
            "undo_lifecycle",
            "silo_drag",
            "limit_open",
            "font_scale",
        ),
        "native": False,
    },
}

#: What each known gate means. ``argv`` is the canonical CI command; ``None``
#: marks a focused gate whose evidence must come from its own run.
GATE_SPECS: dict[str, dict] = {
    "compileall": {
        "kind": "command",
        "argv": ("-m", "compileall", "-q", "src", "FastPrompter.pyw"),
        "description": "import-time syntax errors before the long run",
    },
    "ruff": {
        "kind": "command",
        "argv": ("-m", "ruff", "check", "src/", "tests/", "tests_smoke/"),
        "description": "lint",
    },
    "bandit_medium_plus": {
        "kind": "command",
        "argv": ("-m", "bandit", "-q", "-r", "src/fastprompter", "-ll"),
        "description": "security scan, Medium+ only",
    },
    "sound_allowlist": {
        "kind": "command",
        "argv": ("tools/verify_sound_allowlist.py",),
        "description": "source preflight for the packaged audio allowlist",
    },
    "full_suite": {
        "kind": "pytest",
        "targets": ("tests/", "tests_smoke/"),
        "argv": ("-m", "pytest", "tests/", "tests_smoke/", "-q"),
        "description": "the complete monolithic gate contract",
    },
    "identity_suites": {
        "kind": "pytest",
        "targets": (
            "tests/test_native_identity_subject_t1622.py",
            "tests/test_audit_export_coherence_t1623.py",
            "tests/test_subject_identity_t1620.py",
            "tests/test_subject_identity_hostile_xviii.py",
        ),
        "argv": (
            "-m", "pytest",
            "tests/test_native_identity_subject_t1622.py",
            "tests/test_audit_export_coherence_t1623.py",
            "tests/test_subject_identity_t1620.py",
            "tests/test_subject_identity_hostile_xviii.py",
            "-q",
        ),
        "description": "identity and export-coherence control family",
    },
    "wave_b_hostile": {
        "kind": "pytest",
        "targets": ("tests/test_native_identity_subject_t1622.py",),
        "argv": ("-m", "pytest", "tests/test_native_identity_subject_t1622.py", "-q"),
        "description": "hostile native-identity controls",
    },
    "wave_c_coherence": {
        "kind": "pytest",
        "targets": ("tests/test_audit_export_coherence_t1623.py",),
        "argv": ("-m", "pytest", "tests/test_audit_export_coherence_t1623.py", "-q"),
        "description": "export subject-coherence controls",
    },
    "native_parity": {
        "kind": "pytest",
        "targets": (),
        "argv": None,
        "description": "native parity/routing/unicode family (focused run)",
    },
    "undo_lifecycle": {
        "kind": "pytest",
        "targets": ("tests/test_undo_writer_lifecycle_t1627.py",),
        "argv": ("-m", "pytest", "tests/test_undo_writer_lifecycle_t1627.py", "-q"),
        "description": "undo writer ownership controls",
    },
    "silo_drag": {
        "kind": "pytest",
        "targets": ("tests/test_silo_drag_gesture_t1624.py",),
        "argv": ("-m", "pytest", "tests/test_silo_drag_gesture_t1624.py", "-q"),
        "description": "operator silo drag contract",
    },
    "limit_open": {
        "kind": "pytest",
        "targets": ("tests/test_limit_settings_open_cost_t1625.py",),
        "argv": ("-m", "pytest", "tests/test_limit_settings_open_cost_t1625.py", "-q"),
        "description": "AI Limit Settings open contract",
    },
    "font_scale": {
        "kind": "pytest",
        "targets": ("tests/test_font_scale_t1626.py",),
        "argv": ("-m", "pytest", "tests/test_font_scale_t1626.py", "-q"),
        "description": "app font scale + Ctrl+/- contract",
    },
}


def now_utc() -> str:
    return datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_file(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def registry_projection() -> dict:
    return {
        "schema_version": 1,
        "registry_version": REGISTRY_VERSION,
        "profiles": {
            name: {
                "required": list(spec["required"]),
                "optional": list(spec["optional"]),
                "native": spec["native"],
            }
            for name, spec in PROFILES.items()
        },
        "gates": {
            name: {"kind": spec["kind"], "description": spec["description"]}
            for name, spec in GATE_SPECS.items()
        },
    }


def subject_binding(root: pathlib.Path) -> dict:
    root = pathlib.Path(root).resolve()
    build_inputs = SI.build_input_identity(root)
    verification_inputs = SI.verification_input_identity(root)
    git = SI.git_identity(root)
    return {
        "worktree": str(root),
        "head": git.get("head") or "",
        "branch": git.get("branch") or "",
        "build_input_fingerprint": build_inputs["fingerprint"],
        "build_input_files": build_inputs["files"],
        "verification_input_fingerprint": verification_inputs["fingerprint"],
        "verification_input_files": verification_inputs["files"],
    }


_PYTEST_SUMMARY_RE = re.compile(
    r"^(?:=+\s*)?(?P<body>(?:\d+\s+[A-Za-z]+(?:,\s*)?)+)\s+in\s+"
    r"\d+(?:\.\d+)?s(?:\s*\([0-9:]+\))?(?:\s*=+)?$"
)
_COUNT_RE = re.compile(
    r"(\d+)\s+(passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?)\b"
)
_COLLECTED_RE = re.compile(r"(\d+)\s+tests?\s+collected")


def parse_pytest_log(text: str) -> dict:
    """Extract counts ONLY from a final pytest summary line.

    A progress dot or a ``%`` line is not a summary. If the last non-empty
    line is not a summary (timeout dump, traceback, interruption), the run is
    reported as unfinished -- the bug XIX had where a partial log was read as
    an empty summary and then ignored.
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    result: dict = {
        "final_summary": False,
        "summary": "",
        "counts": {},
        "collected": None,
        "interrupted_markers": [],
    }
    for line in lines:
        match = _COLLECTED_RE.search(line)
        if match:
            result["collected"] = int(match.group(1))
    if not lines:
        return result
    tail = lines[-1]
    summary = _PYTEST_SUMMARY_RE.match(tail)
    if summary is None:
        for marker in ("Timeout", "KeyboardInterrupt", "INTERNALERROR",
                       "Traceback", "Terminated", "Aborted"):
            if marker.lower() in tail.lower() or any(
                    marker.lower() in line.lower() for line in lines[-40:]):
                result["interrupted_markers"].append(marker)
        return result
    result["final_summary"] = True
    result["summary"] = tail.strip("= ")
    counts: dict[str, int] = {}
    for number, name in _COUNT_RE.findall(summary.group("body")):
        key = name.rstrip("s") if name not in ("passed", "skipped") else name
        if key == "error":
            key = "errors"
        counts[key] = counts.get(key, 0) + int(number)
    result["counts"] = counts
    return result


def _executed_total(counts: dict) -> int:
    """Collected nodes the run actually accounted for.

    Skips and expected failures are accounted nodes (they were collected and
    evaluated); ``deselected`` is not coverage at all -- a deselected test never
    ran, so it can never satisfy ``expected_collection`` (T-1611).
    """
    return sum(counts.get(name, 0) for name in (
        "passed", "failed", "errors", "skipped", "xfailed", "xpassed",
    ))


def _run_command(argv: list[str], cwd: pathlib.Path, timeout_s: float) -> dict:
    env = dict(os.environ)
    env.setdefault("PYTHONUNBUFFERED", "1")
    started = time.monotonic()
    try:
        proc = subprocess.run(
            argv, cwd=str(cwd), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout_s, env=env,
        )
        elapsed = time.monotonic() - started
        return {
            "timed_out": False,
            "exit_code": proc.returncode,
            "stdout": proc.stdout or "",
            "stderr": proc.stderr or "",
            "duration_s": round(elapsed, 3),
        }
    except subprocess.TimeoutExpired as exc:
        elapsed = time.monotonic() - started
        return {
            "timed_out": True,
            "exit_code": None,
            "stdout": (exc.stdout or "") if isinstance(exc.stdout, str) else "",
            "stderr": (exc.stderr or "") if isinstance(exc.stderr, str) else "",
            "duration_s": round(elapsed, 3),
        }


def _collect_only(python: str, targets, cwd: pathlib.Path,
                  timeout_s: float) -> dict:
    argv = [python, "-m", "pytest", *targets, "--collect-only", "-q",
            "-p", "no:cacheprovider"]
    result = _run_command(argv, cwd, timeout_s)
    parsed = parse_pytest_log(result["stdout"] + "\n" + result["stderr"])
    text = result["stdout"] + "\n" + result["stderr"]
    collected = parsed.get("collected")
    if collected is None:
        # --collect-only prints "10415 tests collected in 12s" on its own last
        # line; parse it directly before giving up.
        for line in reversed([line.strip() for line in text.splitlines() if line.strip()]):
            match = _COLLECTED_RE.search(line)
            if match:
                collected = int(match.group(1))
                break
    return {
        "collected": collected,
        "exit_code": result["exit_code"],
        "timed_out": result["timed_out"],
        "output_tail": "\n".join(text.splitlines()[-5:]),
    }


def run_gate(
    name: str,
    *,
    root: pathlib.Path = PROJECT_ROOT,
    python: str | None = None,
    timeout_s: float = 3600.0,
    collect_timeout_s: float = 900.0,
    evidence_dir: pathlib.Path | None = None,
    profile: str | None = None,
) -> dict:
    """Execute one registry gate and write its evidence record."""
    root = pathlib.Path(root).resolve()
    spec = GATE_SPECS.get(name)
    if spec is None:
        raise ValueError(f"unknown gate {name!r}")
    if profile is None:
        raise ValueError(
            "a release profile must be selected explicitly; the registry has no default")
    if profile not in PROFILES:
        raise ValueError(f"unknown release profile {profile!r}")
    python = python or sys.executable
    directory = pathlib.Path(evidence_dir or (root / DEFAULT_EVIDENCE_DIR))
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%SZ")
    log_path = directory / f"{name}-{stamp}.log"
    started_utc = now_utc()
    argv = [python, *spec["argv"]] if spec.get("argv") else None
    if argv is None:
        raise ValueError(f"gate {name!r} has no canonical command; supply its own evidence")

    # T-1613: freeze the identity the gate is about to run against, and
    # re-measure afterwards. The record may only bind the subject that actually
    # executed; a mid-run input/commit mutation is a failed gate, never a
    # silently re-sampled subject.
    subject_before = subject_binding(root)

    collection = None
    timed_out = False
    exit_code = None
    stdout = stderr = ""
    duration = 0.0
    if spec["kind"] == "pytest" and spec.get("targets"):
        collection = _collect_only(python, spec["targets"], root, collect_timeout_s)
        if collection["timed_out"] or collection["collected"] is None:
            # Collection itself did not complete: do not run a gate whose
            # coverage cannot be stated.
            timed_out = bool(collection["timed_out"])
            exit_code = collection["exit_code"]
            stderr = f"collection did not complete: {collection['output_tail']}"
        else:
            result = _run_command(argv, root, timeout_s)
            timed_out = result["timed_out"]
            exit_code = result["exit_code"]
            stdout = result["stdout"]
            stderr = result["stderr"]
            duration = result["duration_s"]
    else:
        result = _run_command(argv, root, timeout_s)
        timed_out = result["timed_out"]
        exit_code = result["exit_code"]
        stdout = result["stdout"]
        stderr = result["stderr"]
        duration = result["duration_s"]

    text = stdout + ("\n" + stderr if stderr else "")
    log_path.write_text(text, encoding="utf-8", errors="replace")
    parsed = parse_pytest_log(text)
    expected = (collection or {}).get("collected")
    counts = parsed["counts"]
    executed = _executed_total(counts)

    problems: list[str] = []
    subject_after = subject_binding(root)
    if subject_after != subject_before:
        changed = sorted(
            key for key in set(subject_before) | set(subject_after)
            if subject_before.get(key) != subject_after.get(key))
        problems.append(
            "subject identity changed during execution: " + ", ".join(changed))
    if timed_out:
        problems.append("the gate process exceeded its bounded timeout")
    if spec["kind"] == "pytest":
        if not parsed["final_summary"]:
            problems.append("no final pytest summary; the run is incomplete")
        if expected is None:
            problems.append("expected collection could not be measured")
        elif executed != expected:
            problems.append(
                f"executed {executed} of {expected} collected tests")
        if counts.get("failed", 0) or counts.get("errors", 0):
            problems.append(
                f"{counts.get('failed', 0)} failed, {counts.get('errors', 0)} errors")
        if counts.get("deselected", 0):
            problems.append(
                f"{counts.get('deselected', 0)} deselected tests are not "
                "executed coverage")
    else:
        if exit_code != 0:
            problems.append(f"command exited {exit_code}")

    if timed_out:
        status = "INCOMPLETE"
    elif spec["kind"] == "pytest" and not parsed["final_summary"]:
        status = "INCOMPLETE"
    elif problems:
        status = "FAIL"
    elif exit_code != 0:
        status = "FAIL"
    else:
        status = "PASS"

    record = {
        "schema_version": EVIDENCE_SCHEMA,
        "registry_version": REGISTRY_VERSION,
        "gate": name,
        "profile": profile,
        "status": status,
        "command": argv,
        "started_utc": started_utc,
        "finished_utc": now_utc(),
        "duration_s": duration,
        "exit_code": exit_code,
        "completed": bool(not timed_out and parsed["final_summary"]
                          if spec["kind"] == "pytest" else not timed_out),
        "final_summary": bool(parsed["final_summary"]) if spec["kind"] == "pytest" else True,
        "summary": parsed["summary"] if spec["kind"] == "pytest" else f"exit {exit_code}",
        "counts": counts if spec["kind"] == "pytest" else {},
        "expected_collection": expected,
        "problems": problems,
        "subject": subject_before,
        "log": {
            "path": log_path.relative_to(root).as_posix()
            if log_path.is_relative_to(root) else str(log_path),
            "sha256": _sha256_file(log_path),
            "bytes": log_path.stat().st_size,
        },
        "producer": dict(PRODUCER),
    }
    target = directory / f"{name}.json"
    tmp = target.with_name(target.name + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    os.replace(tmp, target)
    return record


# ---------------------------------------------------------------------------
# Consumer
# ---------------------------------------------------------------------------

def _load_json(path: pathlib.Path) -> tuple[dict | None, str | None]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"{path.name}: unreadable ({exc})"
    if not isinstance(payload, dict):
        return None, f"{path.name}: not an object"
    return payload, None


def record_problems(
    record: dict,
    root: pathlib.Path | None = None,
    *,
    profile: str | None = None,
) -> list[str]:
    """Structural and semantic defects that make a record unauthenticated."""
    problems: list[str] = []
    if record.get("schema_version") != EVIDENCE_SCHEMA:
        problems.append(f"schema_version {record.get('schema_version')!r}")
    if record.get("registry_version") != REGISTRY_VERSION:
        problems.append(f"registry_version {record.get('registry_version')!r}")
    gate = record.get("gate")
    if gate not in GATE_SPECS:
        problems.append(f"unknown gate {gate!r}")
    spec = GATE_SPECS.get(str(gate)) or {}
    record_profile = record.get("profile")
    if record_profile not in PROFILES:
        problems.append(
            f"profile {record_profile!r} is not a registered release profile")
    elif profile is not None and record_profile != profile:
        problems.append(
            f"record profile {record_profile!r} does not match the "
            f"evaluated profile {profile!r}")
    if record.get("status") not in STATUSES:
        problems.append(f"invalid status {record.get('status')!r}")
    if not isinstance(record.get("command"), list) or not record["command"]:
        problems.append("command missing")
    elif spec.get("argv"):
        canonical = [str(part) for part in spec["argv"]]
        recorded = [str(part) for part in record["command"]]
        if len(recorded) < 2 or recorded[1:] != canonical:
            problems.append(
                "command does not match the canonical gate command: "
                f"{recorded[1:]!r} != {canonical!r}")
    if not isinstance(record.get("exit_code"), int) and record.get("exit_code") is not None:
        problems.append("exit_code is not an integer")
    if not isinstance(record.get("completed"), bool):
        problems.append("completed is not boolean")
    if not isinstance(record.get("final_summary"), bool):
        problems.append("final_summary is not boolean")
    subject = record.get("subject")
    if not isinstance(subject, dict):
        problems.append("subject binding missing")
    else:
        head = subject.get("head")
        if not isinstance(head, str) or len(head) < 40:
            problems.append("subject head missing or malformed")
        build = subject.get("build_input_fingerprint")
        if not isinstance(build, str) or not build.startswith(
                SI.BUILD_INPUT_SCHEME + ":"):
            problems.append("subject build_input_fingerprint missing")
        verify = subject.get("verification_input_fingerprint")
        if not isinstance(verify, str) or not verify.startswith(
                SI.VERIFICATION_INPUT_SCHEME + ":"):
            problems.append("subject verification_input_fingerprint missing")
    log = record.get("log")
    if not isinstance(log, dict) or not log.get("path") or not log.get("sha256"):
        problems.append("evidence log binding missing")
    elif root is not None:
        log_path = pathlib.Path(str(log["path"]))
        if not log_path.is_absolute():
            log_path = pathlib.Path(root) / log_path
        if not log_path.is_file():
            problems.append(f"evidence log is absent: {log['path']}")
        else:
            observed = _sha256_file(log_path)
            if log.get("bytes") != log_path.stat().st_size:
                problems.append("evidence log size does not match the record")
            if observed != log.get("sha256"):
                problems.append("evidence log digest does not match the record")
            else:
                text = log_path.read_text(encoding="utf-8", errors="replace")
                parsed = parse_pytest_log(text)
                if GATE_SPECS.get(str(record.get("gate")), {}).get("kind") == "pytest":
                    if record.get("status") == "PASS":
                        if not parsed["final_summary"]:
                            problems.append(
                                "PASS whose log has no final pytest summary")
                        counts = record.get("counts") or {}
                        if parsed["counts"] != counts:
                            problems.append(
                                "record counts do not match its own log")
                        expected = record.get("expected_collection")
                        if isinstance(expected, int) and expected > 0:
                            if _executed_total(parsed["counts"]) != expected:
                                problems.append(
                                    "log counts do not cover the recorded collection")
                    elif record.get("status") == "INCOMPLETE" and parsed["final_summary"]:
                        problems.append(
                            "INCOMPLETE record whose log carries a final summary")
                elif record.get("status") == "PASS" and record.get("exit_code") == 0:
                    if "Traceback (most recent call last)" in text:
                        problems.append("PASS log carries a traceback")
    producer = record.get("producer")
    if not isinstance(producer, dict) or producer.get("tool") != PRODUCER["tool"]:
        problems.append("producer is not the canonical gate runner")
    elif producer.get("version") != PRODUCER["version"]:
        problems.append(
            f"producer version {producer.get('version')!r} is not the "
            f"canonical runner version {PRODUCER['version']!r}")
    if record.get("status") == "PASS":
        if record.get("exit_code") != 0:
            problems.append("PASS with a non-zero exit code")
        if record.get("completed") is not True:
            problems.append("PASS without completed=true")
        if record.get("final_summary") is not True:
            problems.append("PASS without a final summary")
        counts = record.get("counts") or {}
        if counts.get("failed") or counts.get("errors"):
            problems.append("PASS with failed/error counts")
        if counts.get("deselected"):
            problems.append(
                f"PASS with {counts.get('deselected')} deselected tests")
        expected = record.get("expected_collection")
        if GATE_SPECS.get(str(record.get("gate")), {}).get("kind") == "pytest":
            if not isinstance(expected, int) or expected <= 0:
                problems.append("PASS without an expected collection")
            else:
                executed = _executed_total(counts)
                if executed != expected:
                    problems.append(
                        f"PASS covering {executed} of {expected} collected tests")
        if record.get("problems"):
            problems.append("PASS carrying its own problems list")
    return problems


def _ancestor(root: pathlib.Path, ancestor: str, descendant: str) -> bool:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "merge-base", "--is-ancestor",
             ancestor, descendant],
            capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def binding_problems(record: dict, current: dict,
                     root: pathlib.Path) -> list[str]:
    """The evidence must describe THIS candidate, not a predecessor."""
    problems: list[str] = []
    subject = record.get("subject") or {}
    recorded_build = subject.get("build_input_fingerprint")
    current_build = (current.get("build_inputs") or {}).get("fingerprint")
    if recorded_build != current_build:
        problems.append(
            "production inputs changed since the gate ran "
            f"({str(recorded_build)[:24]} != {str(current_build)[:24]})")
    gate = str(record.get("gate"))
    if GATE_SPECS.get(gate, {}).get("kind") == "pytest":
        recorded_verify = subject.get("verification_input_fingerprint")
        current_verify = (current.get("verification_inputs") or {}).get("fingerprint")
        if recorded_verify != current_verify:
            problems.append(
                "verification inputs changed since the gate ran "
                f"({str(recorded_verify)[:28]} != {str(current_verify)[:28]})")
    recorded_head = subject.get("head") or ""
    current_head = ((current.get("git") or {}).get("head")
                    or ((current.get("build_inputs") or {}).get("head")) or "")
    if recorded_head and current_head and recorded_head != current_head:
        if not _ancestor(root, recorded_head, current_head):
            problems.append(
                f"gate subject {recorded_head[:12]} is not an ancestor of "
                f"current HEAD {current_head[:12]}")
    recorded_root = subject.get("worktree")
    if recorded_root and os.path.normcase(os.path.realpath(recorded_root)) != \
            os.path.normcase(os.path.realpath(current.get("worktree", ""))):
        problems.append("gate ran in a different worktree")
    return problems


def load_evidence(
    root: pathlib.Path,
    *,
    directory: pathlib.Path | None = None,
    explicit: list[pathlib.Path] | None = None,
) -> dict:
    """Load every evidence record and classify duplicates and malformed files."""
    root = pathlib.Path(root).resolve()
    directory = pathlib.Path(directory or (root / DEFAULT_EVIDENCE_DIR))
    paths: list[pathlib.Path] = []
    if directory.is_dir():
        paths.extend(sorted(directory.glob("*.json")))
    for path in explicit or []:
        if path not in paths:
            paths.append(path)
    records: dict[str, list[dict]] = {}
    malformed: list[str] = []
    for path in paths:
        payload, problem = _load_json(path)
        if problem is not None:
            malformed.append(problem)
            continue
        gate = str(payload.get("gate") or "")
        payload["_evidence_path"] = str(path)
        records.setdefault(gate, []).append(payload)
    duplicates = {gate: len(items) for gate, items in records.items()
                  if len(items) > 1}
    return {
        "records": records,
        "malformed": malformed,
        "duplicates": duplicates,
        "paths": [str(path) for path in paths],
    }


def evaluate(profile: str | None, loaded: dict, current: dict,
             root: pathlib.Path) -> dict:
    """The strict verification verdict used by the release receipt."""
    profile = profile if profile in PROFILES else None
    required = list(PROFILES[profile]["required"]) if profile else []
    optional = list(PROFILES[profile]["optional"]) if profile else []
    known = set(required) | set(optional)
    records: dict[str, dict] = {}
    unknown: list[str] = []
    malformed: list[str] = list(loaded.get("malformed") or [])
    duplicates: dict[str, int] = dict(loaded.get("duplicates") or {})
    stale: dict[str, list[str]] = {}
    invalid: dict[str, list[str]] = {}

    for gate, items in (loaded.get("records") or {}).items():
        if gate not in known:
            unknown.append(gate or "<unnamed>")
            continue
        if len(items) > 1:
            duplicates[gate] = len(items)
            continue
        record = items[0]
        problems = record_problems(record, root, profile=profile)
        if problems:
            invalid[gate] = problems
            continue
        problems = binding_problems(record, current, root)
        if problems:
            stale[gate] = problems
            continue
        records[gate] = record

    gates: dict[str, dict] = {}
    for gate in required + optional:
        record = records.get(gate)
        if record is None:
            continue
        gates[gate] = {
            "status": record.get("status"),
            "summary": record.get("summary"),
            "counts": record.get("counts"),
            "log": (record.get("log") or {}).get("path"),
            "log_sha256": (record.get("log") or {}).get("sha256"),
            "requires_verification_inputs": GATE_SPECS.get(gate, {}).get("kind") == "pytest",
        }

    missing_required = [gate for gate in required if gate not in gates]
    not_pass = sorted(
        gate for gate, value in gates.items()
        if value.get("status") != "PASS"
    )
    failed_required = [gate for gate in not_pass if gate in required]

    verdict = "PASS"
    if profile is None:
        verdict = "INCOMPLETE"
    if missing_required:
        verdict = "INCOMPLETE"
    if duplicates:
        # Two records for one gate are two conflicting claims, not evidence.
        verdict = "FAIL"
    if not_pass or unknown or invalid or stale or malformed:
        verdict = "FAIL"

    return {
        "profile": profile,
        "registry_version": REGISTRY_VERSION,
        "registry": registry_projection(),
        "gates": gates,
        "required": required,
        "gates_run": len(gates),
        "gates_not_run": missing_required,
        "failed_or_skipped": not_pass,
        "failed_required": failed_required,
        "unknown_gates": sorted(unknown),
        "duplicate_gates": duplicates,
        "malformed_records": malformed,
        "invalid_records": invalid,
        "stale_records": stale,
        "evidence_files": loaded.get("paths") or [],
        "verdict": verdict,
    }


def duplicate_gate_problems(duplicates: dict, required: list[str]) -> list[str]:
    return [gate for gate in duplicates if gate in required]


def _profile_argument(value: str) -> str:
    if value not in PROFILES:
        raise argparse.ArgumentTypeError(
            f"unknown profile {value!r}; choose {', '.join(PROFILES)}")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="execute one gate or every required gate")
    run.add_argument("--gate", action="append", default=[])
    run.add_argument("--all-required", action="store_true")
    run.add_argument("--profile", type=_profile_argument, required=True)
    run.add_argument("--root", type=pathlib.Path, default=PROJECT_ROOT)
    run.add_argument("--evidence-dir", type=pathlib.Path)
    run.add_argument("--timeout", type=float, default=3600.0)
    run.add_argument("--collect-timeout", type=float, default=900.0)

    check = sub.add_parser("check", help="read evidence and print the verdict")
    check.add_argument("--profile", type=_profile_argument, required=True)
    check.add_argument("--root", type=pathlib.Path, default=PROJECT_ROOT)
    check.add_argument("--evidence-dir", type=pathlib.Path)

    args = parser.parse_args(argv)
    root = args.root.resolve()
    if args.command == "run":
        names = list(args.gate)
        if args.all_required:
            if not args.profile:
                parser.error("--all-required needs --profile")
            names.extend(PROFILES[args.profile]["required"])
        names = list(dict.fromkeys(names))
        if not names:
            parser.error("run needs --gate NAME or --all-required --profile")
        results = []
        for name in names:
            record = run_gate(
                name, root=root, timeout_s=args.timeout,
                collect_timeout_s=args.collect_timeout,
                evidence_dir=args.evidence_dir, profile=args.profile,
            )
            results.append(record)
            print(f"{name}: {record['status']}  {record['summary']}")
        return 0 if all(item["status"] == "PASS" for item in results) else 1

    loaded = load_evidence(root, directory=args.evidence_dir)
    current = SI.subject(root)
    verdict = evaluate(args.profile, loaded, current, root)
    print(json.dumps(verdict, indent=2, sort_keys=True))
    return 0 if verdict["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
