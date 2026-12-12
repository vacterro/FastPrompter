"""Generate one truthful ledger-merge receipt from the actual JUnit XMLs.

The prior T-1539 receipt reported ``product_plane.skipped_nodes = 0`` while
the XML carried 26 ``<skipped>`` nodes (25 ordinary skips and one pytest
XFAIL).  A count that is asserted rather than parsed is not evidence.  This
tool parses every testcase element, separates SKIP from XFAIL by the actual
``type`` attribute, and refuses to publish unless the counts conserve across
the parent planes, the replaced freshness controls and the product plane.

It also binds the receipt to the subject and runner that produced it:
source identity, test inventory digest, subject digest, parent file hashes,
and the ledger's own record hash.  Nothing here reruns a test; it certifies
one existing run.

Usage:
    python tools/audit_ledger_receipt.py \
        --full .saipen/evidence/t1538/full_plane.xml \
        --smoke .saipen/evidence/t1538/smoke_plane.xml \
        --controls .saipen/evidence/t1538/ledger_controls.xml \
        --aggregate .saipen/evidence/t1538/aggregate_final.xml \
        --product .saipen/evidence/t1539/product_plane.xml \
        --out .saipen/evidence/t1539/LEDGER_MERGE_RECEIPT.json

Exit codes: 0 conservation and freshness hold; 1 a named problem (the
receipt is still written so the failure is inspectable).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import platform
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
TEST_ROOTS = ("tests", "tests_smoke")


def _sha256_file(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _plane(path: pathlib.Path) -> dict:
    root = ET.parse(path).getroot()
    cases = root.findall(".//testcase")
    failure = [case for case in cases if case.find("failure") is not None]
    errors = [case for case in cases if case.find("error") is not None]
    skipped = [case for case in cases if case.find("skipped") is not None]
    xfail = [
        case for case in skipped
        if (case.find("skipped").get("type") or "").casefold()
        == "pytest.xfail"
        or (case.find("skipped").get("type") or "").casefold() == "xfail"]
    ordinary_skip = [case for case in skipped if case not in xfail]

    def names(items):
        return sorted(f"{case.get('classname')}::{case.get('name')}"
                      for case in items)

    return {
        "path": str(path),
        "sha256": _sha256_file(path),
        "bytes": path.stat().st_size,
        "mtime_utc": time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime(path.stat().st_mtime)),
        "cases": len(cases),
        "by_outcome": {
            "passed": len(cases) - len(failure) - len(errors) - len(skipped),
            "failed": len(failure),
            "errors": len(errors),
            "skipped": len(skipped),
            "skip_only": len(ordinary_skip),
            "xfail": len(xfail),
        },
        "failed_ids": names(failure),
        "skipped_ids": names(skipped),
        "xfail_ids": names(xfail),
        "skip_ids": names(ordinary_skip),
    }


def _inventory_digest(root: pathlib.Path) -> dict:
    files: list[pathlib.Path] = []
    for name in TEST_ROOTS:
        base = root / name
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            if path.is_file():
                files.append(path)
    digest = hashlib.sha256()
    total = 0
    for path in files:
        rel = path.relative_to(root).as_posix()
        data = path.read_bytes()
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(data).digest())
        total += len(data)
    return {"files": len(files), "bytes": total, "sha256": digest.hexdigest()}


def _subject_digest(root: pathlib.Path) -> dict:
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "src", "tools"],
        capture_output=True, timeout=120)
    digest = hashlib.sha256()
    files = 0
    total = 0
    for raw in proc.stdout.split(b"\0"):
        if not raw:
            continue
        rel = raw.decode("utf-8", "replace")
        path = root / rel
        if not path.is_file():
            continue
        data = path.read_bytes()
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(data).digest())
        files += 1
        total += len(data)
    return {"files": files, "bytes": total, "sha256": digest.hexdigest()}


def _runner_identity() -> dict:
    try:
        import pytest
        pytest_version = pytest.__version__
    except Exception:                                    # noqa: BLE001
        pytest_version = "unavailable"
    return {
        "python": sys.version.split()[0],
        "executable": sys.executable,
        "platform": platform.platform(),
        "pytest": pytest_version,
    }


def _ledger_state(root: pathlib.Path) -> dict:
    ledger_path = root / "docs" / "audit" / "MECHANISM_COVERAGE.json"
    tool_path = root / "tools" / "audit_mechanism_ledger.py"
    state = {
        "path": str(ledger_path.relative_to(root).as_posix()),
        "sha256": _sha256_file(ledger_path) if ledger_path.is_file() else None,
        "source_tool_sha256": _sha256_file(tool_path)
        if tool_path.is_file() else None,
        "record": None,
        "verify_exit": None,
        "verify_output": "",
    }
    if ledger_path.is_file():
        try:
            document = json.loads(ledger_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            document = None
        if isinstance(document, dict):
            state["record"] = document.get("record")
            state["source_identity"] = document.get("source_identity")
            state["summary"] = document.get("summary")
    if tool_path.is_file():
        proc = subprocess.run(
            [sys.executable, str(tool_path), "--verify", "--root", str(root)],
            cwd=str(root), capture_output=True, text=True, timeout=600)
        state["verify_exit"] = proc.returncode
        state["verify_output"] = (proc.stdout or proc.stderr).strip()[-4000:]
    return state


def build_receipt(root: pathlib.Path, full: pathlib.Path, smoke: pathlib.Path,
                  controls: pathlib.Path, aggregate: pathlib.Path,
                  product: pathlib.Path) -> dict:
    planes = {
        "full_plane.xml": _plane(full),
        "smoke_plane.xml": _plane(smoke),
        "ledger_controls.xml": _plane(controls),
        "aggregate_final.xml": _plane(aggregate),
        "product_plane.xml": _plane(product),
    }
    removed = planes["full_plane.xml"]["failed_ids"]
    controls_pass = sorted(
        f"{case.get('classname')}::{case.get('name')}"
        for case in ET.parse(controls).getroot().findall(".//testcase")
        if case.find("failure") is None and case.find("error") is None
        and case.find("skipped") is None)
    problems: list[str] = []
    if planes["full_plane.xml"]["cases"] + planes["smoke_plane.xml"]["cases"] \
            != planes["aggregate_final.xml"]["cases"]:
        problems.append("parent case counts do not sum to the aggregate")
    if planes["aggregate_final.xml"]["by_outcome"]["failed"] != 0:
        problems.append("aggregate still carries failures")
    if len(removed) != planes["ledger_controls.xml"]["cases"]:
        problems.append("removed failure count does not match the controls run")
    if removed != controls_pass:
        problems.append("removed failure ids do not match the green controls")
    if planes["aggregate_final.xml"]["cases"] - \
            planes["ledger_controls.xml"]["cases"] != \
            planes["product_plane.xml"]["cases"]:
        problems.append("product plane is not aggregate minus the controls")
    if planes["product_plane.xml"]["by_outcome"]["failed"]:
        problems.append("product plane still carries failures")
    if planes["product_plane.xml"]["by_outcome"]["skipped"] != \
            planes["aggregate_final.xml"]["by_outcome"]["skipped"]:
        problems.append("removed tests changed the skip count")
    if planes["product_plane.xml"]["by_outcome"]["skip_only"] + \
            planes["product_plane.xml"]["by_outcome"]["xfail"] != \
            planes["product_plane.xml"]["by_outcome"]["skipped"]:
        problems.append("SKIP and XFAIL do not conserve to the skipped total")

    git_head = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        capture_output=True, text=True, timeout=30).stdout.strip()
    git_dirty = bool(subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain"],
        capture_output=True, text=True, timeout=120).stdout.strip())
    ledger = _ledger_state(root)
    if ledger["verify_exit"] not in (0, None):
        problems.append(f"mechanism ledger verify exited {ledger['verify_exit']}")
    record = ledger.get("record") or {}
    if record.get("sha256") != planes["product_plane.xml"]["sha256"]:
        problems.append("ledger record does not name this product plane")
    if ledger.get("source_identity") not in (None, git_head):
        problems.append("ledger source identity differs from Git HEAD")

    return {
        "schema": 1,
        "kind": "t1539-ledger-merge-receipt",
        "generated_utc": time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "ticket": "T-1539",
        "planes": planes,
        "conservation": {
            "parent_cases": planes["full_plane.xml"]["cases"]
            + planes["smoke_plane.xml"]["cases"],
            "aggregate_cases": planes["aggregate_final.xml"]["cases"],
            "removed_failures": len(removed),
            "replacement_cases": planes["ledger_controls.xml"]["cases"],
            "product_cases": planes["product_plane.xml"]["cases"],
            "product_skipped": planes["product_plane.xml"]["by_outcome"]["skipped"],
            "product_skip_only":
                planes["product_plane.xml"]["by_outcome"]["skip_only"],
            "product_xfail": planes["product_plane.xml"]["by_outcome"]["xfail"],
        },
        "removed_failed_ids": removed,
        "ledger": ledger,
        "freshness": {
            "source_identity": {
                "git_head": git_head,
                "git_dirty": git_dirty,
                "version": (root / "VERSION").read_text(
                    encoding="utf-8").strip()
                if (root / "VERSION").is_file() else None,
                "pyproject_sha256": _sha256_file(root / "pyproject.toml")
                if (root / "pyproject.toml").is_file() else None,
            },
            "test_inventory": _inventory_digest(root),
            "test_subject": _subject_digest(root),
            "runner": _runner_identity(),
            "parent_hashes": {
                name: plane["sha256"] for name, plane in planes.items()},
        },
        "verdict": "FAIL" if problems else "PASS",
        "problems": problems,
    }


def build_single_receipt(root: pathlib.Path, xml: pathlib.Path) -> dict:
    """One complete release-tier XML, with internal outcome conservation."""
    plane = _plane(xml)
    problems: list[str] = []
    by = plane["by_outcome"]
    if by["passed"] + by["failed"] + by["errors"] + by["skipped"] != \
            plane["cases"]:
        problems.append("outcome counts do not sum to the testcase total")
    if by["skip_only"] + by["xfail"] != by["skipped"]:
        problems.append("SKIP and XFAIL do not conserve to the skipped total")
    if by["failed"] or by["errors"]:
        problems.append("the complete plane carries failures or errors")
    git_head = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        capture_output=True, text=True, timeout=30).stdout.strip()
    git_dirty = bool(subprocess.run(
        ["git", "-C", str(root), "status", "--porcelain"],
        capture_output=True, text=True, timeout=120).stdout.strip())
    ledger = _ledger_state(root)
    if ledger["verify_exit"] not in (0, None):
        problems.append(f"mechanism ledger verify exited {ledger['verify_exit']}")
    record = ledger.get("record") or {}
    if record.get("sha256") != plane["sha256"]:
        problems.append("ledger record does not name this complete plane")
    if ledger.get("source_identity") not in (None, git_head):
        problems.append("ledger source identity differs from Git HEAD")
    return {
        "schema": 1,
        "kind": "t1539-release-tier-receipt",
        "generated_utc": time.strftime(
            "%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "ticket": "T-1539",
        "plane": plane,
        "conservation": {
            "cases": plane["cases"],
            "passed": by["passed"],
            "failed": by["failed"],
            "errors": by["errors"],
            "skipped": by["skipped"],
            "skip_only": by["skip_only"],
            "xfail": by["xfail"],
        },
        "ledger": ledger,
        "freshness": {
            "source_identity": {
                "git_head": git_head,
                "git_dirty": git_dirty,
                "version": (root / "VERSION").read_text(
                    encoding="utf-8").strip()
                if (root / "VERSION").is_file() else None,
                "pyproject_sha256": _sha256_file(root / "pyproject.toml")
                if (root / "pyproject.toml").is_file() else None,
            },
            "test_inventory": _inventory_digest(root),
            "test_subject": _subject_digest(root),
            "runner": _runner_identity(),
        },
        "verdict": "FAIL" if problems else "PASS",
        "problems": problems,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=pathlib.Path, default=REPO_ROOT)
    parser.add_argument("--full", type=pathlib.Path, default=None)
    parser.add_argument("--smoke", type=pathlib.Path, default=None)
    parser.add_argument("--controls", type=pathlib.Path, default=None)
    parser.add_argument("--aggregate", type=pathlib.Path, default=None)
    parser.add_argument("--product", type=pathlib.Path, default=None)
    parser.add_argument("--single", type=pathlib.Path, default=None,
                        help="one complete release-tier XML (no merge)")
    parser.add_argument("--out", type=pathlib.Path, required=True)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    if args.single is not None:
        payload = build_single_receipt(root, args.single.resolve())
    else:
        missing = [name for name in ("full", "smoke", "controls", "aggregate",
                                     "product")
                   if getattr(args, name) is None]
        if missing:
            parser.error("missing --" + ", --".join(missing)
                         + " (or use --single)")
        payload = build_receipt(
            root, args.full.resolve(), args.smoke.resolve(),
            args.controls.resolve(), args.aggregate.resolve(),
            args.product.resolve())
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n",
                        encoding="utf-8")
    plane = payload.get("plane") or payload["planes"]["product_plane.xml"]
    print(json.dumps({
        "out": str(args.out),
        "verdict": payload["verdict"],
        "cases": plane["cases"],
        "skipped": plane["by_outcome"]["skipped"],
        "problems": payload["problems"],
    }, indent=2))
    return 0 if payload["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
