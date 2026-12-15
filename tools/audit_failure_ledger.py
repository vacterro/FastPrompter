"""Machine-generated failure ledger for a full-suite log (Wave E).

The XIX triage mapped progress-line ``F`` characters to collected node IDs by
hand and then reported classification totals that did not reconcile with the
failed-node list. This tool derives the ledger from pytest's OWN ``-rf`` short
summary, dedupes node IDs, optionally reproduces each node in isolation, and
prints totals that are sums of the list -- never a separately maintained count.

Usage::

    python tools/audit_failure_ledger.py --log run.log --out ledger.json
    python tools/audit_failure_ledger.py --log run.log --repro --out ledger.json

A node that passes alone is ``LOAD_SENSITIVE_OR_ORDER``; a node that fails
alone is ``REPRODUCIBLE``; a node whose isolated run exceeds its bound is
``ENVIRONMENT_TIMEOUT``. The classification is a causality hint, never a
waiver: the release contract still requires the full-suite gate to pass.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import re
import subprocess
import sys
import time

TOOLS = pathlib.Path(__file__).resolve().parent
PROJECT_ROOT = TOOLS.parent

_NODE_RE = re.compile(r"^(?P<kind>FAILED|ERROR)\s+(?P<node>[^\s]+)(?:\s+-\s+(?P<reason>.*))?$")


def sha256(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_log(path: pathlib.Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = [line.rstrip() for line in text.splitlines()]
    nodes: dict[str, dict] = {}
    duplicates: list[str] = []
    summary_line = ""
    for line in reversed(lines):
        if line.strip().startswith("FAILED ") or line.strip().startswith("ERROR "):
            match = _NODE_RE.match(line.strip())
            if match:
                node = match.group("node")
                if node in nodes:
                    duplicates.append(node)
                    continue
                nodes[node] = {
                    "node": node,
                    "kind": match.group("kind"),
                    "reason": (match.group("reason") or "").strip(),
                }
        if not summary_line and re.search(r"\bin \d+(?:\.\d+)?s\b", line) \
                and ("passed" in line or "failed" in line or "error" in line):
            summary_line = line.strip("= ")
    return {
        "log": str(path),
        "log_sha256": sha256(path),
        "log_bytes": path.stat().st_size,
        "summary": summary_line,
        "nodes": [nodes[key] for key in sorted(nodes)],
        "duplicate_failure_lines": sorted(set(duplicates)),
    }


def reproduce(node: str, *, root: pathlib.Path, timeout_s: float) -> dict:
    argv = [sys.executable, "-m", "pytest", node, "-q",
            "--timeout=180", "-p", "no:cacheprovider"]
    started = time.monotonic()
    try:
        proc = subprocess.run(
            argv, cwd=str(root), capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout_s)
        elapsed = time.monotonic() - started
        return {
            "command": argv,
            "outcome": "PASS" if proc.returncode == 0 else "FAIL",
            "exit_code": proc.returncode,
            "duration_s": round(elapsed, 3),
            "output_tail": "\n".join(
                (proc.stdout + proc.stderr).splitlines()[-12:]),
        }
    except subprocess.TimeoutExpired:
        return {
            "command": argv,
            "outcome": "TIMEOUT",
            "exit_code": None,
            "duration_s": round(time.monotonic() - started, 3),
            "output_tail": "",
        }


def classify(repro: dict | None) -> str:
    if repro is None:
        return "UNREPRODUCED"
    outcome = repro.get("outcome")
    if outcome == "PASS":
        return "LOAD_SENSITIVE_OR_ORDER"
    if outcome == "TIMEOUT":
        return "ENVIRONMENT_TIMEOUT"
    return "REPRODUCIBLE"


def build_ledger(path: pathlib.Path, *, root: pathlib.Path = PROJECT_ROOT,
                 repro: bool = False, timeout_s: float = 300.0) -> dict:
    parsed = parse_log(path)
    entries = []
    for row in parsed["nodes"]:
        entry = dict(row)
        entry["repro"] = reproduce(row["node"], root=root,
                                   timeout_s=timeout_s) if repro else None
        entry["classification"] = classify(entry["repro"])
        entry["disposition"] = ""
        entries.append(entry)
    counts: dict[str, int] = {}
    for entry in entries:
        counts[entry["classification"]] = counts.get(
            entry["classification"], 0) + 1
    return {
        "schema_version": 1,
        "kind": "fastprompter-failure-ledger",
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "log": parsed["log"],
        "log_sha256": parsed["log_sha256"],
        "log_bytes": parsed["log_bytes"],
        "summary": parsed["summary"],
        "unique_failed_nodes": len(entries),
        "classifications": dict(sorted(counts.items())),
        "duplicate_failure_lines": parsed["duplicate_failure_lines"],
        "entries": entries,
        "reconciliation": {
            "sum_of_classifications": sum(counts.values()),
            "unique_nodes": len(entries),
            "consistent": sum(counts.values()) == len(entries),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=pathlib.Path, required=True)
    parser.add_argument("--root", type=pathlib.Path, default=PROJECT_ROOT)
    parser.add_argument("--out", type=pathlib.Path)
    parser.add_argument("--repro", action="store_true",
                        help="rerun each failed node in isolation")
    parser.add_argument("--timeout", type=float, default=300.0)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    ledger = build_ledger(args.log, root=args.root, repro=args.repro,
                          timeout_s=args.timeout)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(ledger, indent=2, sort_keys=True) + "\n",
                            encoding="utf-8")
    if args.json or not args.out:
        print(json.dumps(ledger, indent=2, sort_keys=True))
    else:
        print(f"failed nodes: {ledger['unique_failed_nodes']}")
        print(f"classes     : {ledger['classifications']}")
        print(f"ledger      : {args.out}")
    return 0 if ledger["reconciliation"]["consistent"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
