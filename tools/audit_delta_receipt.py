"""Fresh-artifact delta receipt for an AUDAPACK export.

A new archive timestamp is not evidence of progress. This tool records the
actual tree identity and every reviewed path's digest, so an export can be
compared with the previous one without trusting its name.

Usage (repository root):
    python tools/audit_delta_receipt.py --out .saipen/evidence/t1524/DELTA_RECEIPT.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import subprocess
import time

SCOPES = ("src", "tests", "tests_smoke", "tools", "docs", ".github",
          "pyproject.toml", "AGENTS.md")


def _git(root: pathlib.Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=root, capture_output=True,
                          text=True)
    return done.stdout.strip()


def _digest(path: pathlib.Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


def _saipen_state(root: pathlib.Path) -> dict:
    path = root / ".saipen" / "STATE.md"
    out: dict[str, str] = {}
    try:
        body = path.read_text(encoding="utf-8")
    except OSError:
        return out
    parts = body.split("---")
    if len(parts) >= 2:
        for line in parts[1].splitlines():
            if ":" in line:
                key, _, value = line.partition(":")
                out[key.strip()] = value.strip().strip('"')
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=pathlib.Path,
                    default=pathlib.Path(
                        ".saipen/evidence/t1524/DELTA_RECEIPT.json"))
    ap.add_argument("--predecessor", default="")
    ap.add_argument("--verification", type=pathlib.Path, default=None,
                    help="JSON file with verification receipts to embed")
    args = ap.parse_args()

    root = pathlib.Path(".").resolve()
    if not (root / "src" / "fastprompter").is_dir():
        print("run me from the repository root")
        return 2
    status = _git(root, "status", "--porcelain=v1", "-uall", "--", *SCOPES)
    # Only text/code artifacts belong in the delta receipt. Untracked media
    # assets (sound packs, fonts) are part of the worktree but not of the
    # implementation delta this receipt describes.
    allowed = {".py", ".toml", ".json", ".md", ".yml", ".yaml", ".txt",
               ".cfg", ".ini", ".ps1", ".cmd", ".bat"}
    changed = []
    for line in status.splitlines():
        rel = line[3:].strip()
        if " -> " in rel:
            rel = rel.split(" -> ", 1)[1]
        path = root / rel
        if path.is_file() and path.suffix.lower() in allowed:
            changed.append({"path": rel, "sha256": _digest(path)})
    verification = {}
    if args.verification and args.verification.is_file():
        verification = json.loads(args.verification.read_text(encoding="utf-8"))
    state = _saipen_state(root)
    receipt = {
        "schema": 1,
        "kind": "fastprompter-audit-delta-receipt",
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "head": _git(root, "rev-parse", "HEAD"),
        "dirty": bool(status),
        "worktree_identity": {
            "status_sha256": hashlib.sha256(status.encode()).hexdigest(),
            "changed_path_count": len(changed),
        },
        "predecessor": args.predecessor,
        "changed_paths": sorted(changed, key=lambda e: e["path"]),
        "saipen": {
            "ticket": state.get("task", ""),
            "phase": state.get("phase", ""),
            "last_event": state.get("last_event", ""),
            "next_action": state.get("next_action", ""),
            "blocker": state.get("blocker", ""),
        },
        "verification": verification,
        "unresolved_findings": verification.get("unresolved_findings", []),
        "policy": {
            "publication": "no-publish (no commit, tag, push or public release)",
            "production_install": "never overwritten by acceptance runs",
        },
        "truth_note": (
            "If changed_paths is empty, no project source or test code changed; "
            "a repackaged archive is not new implementation."),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(args.out),
                      "head": receipt["head"],
                      "changed": len(changed)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
