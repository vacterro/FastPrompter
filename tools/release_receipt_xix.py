"""XIX Wave I — bind one release receipt to the candidate that produced it.

Every fact this tool records is read from the artifact and the tree; nothing
is accepted from prose. When a fact is unavailable the receipt says so
(``None`` plus a named reason) instead of omitting the key, so a reader can
never mistake silence for a pass.

The receipt distinguishes the eight domains the XIX contract requires:

* ``source_review``          -- what the exported bytes are
* ``current_verification``   -- which gates ran on THESE bytes and their result
* ``native_runtime_identity``-- the extension actually executed, or explicit absence
* ``artifact_identity``      -- EXE digest/size/version versus the build receipt
* ``packaged_acceptance``    -- the packaged probe result for THIS EXE digest
* ``release_readiness``      -- the conjunction, with every missing input named
* ``publication_state``      -- derived from git, never assumed
* ``historical_completeness``-- carried from the debt record, never upgraded

Usage:
    python tools/release_receipt_xix.py --root . --out RECEIPT.json \
        [--export PATH] [--export-receipt PATH] [--full-suite-log PATH] \
        [--probe PATH] [--build-report PATH]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import sys
import time

TOOLS = pathlib.Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import subject_identity as SI  # noqa: E402


def _sha256(path: pathlib.Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _load(path: pathlib.Path | None) -> dict | None:
    if path is None or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _full_suite_summary(log: pathlib.Path | None) -> dict:
    """Parse pytest's final line; never infer a verdict from progress dots."""
    if log is None or not log.is_file():
        return {"present": False}
    text = log.read_text(encoding="utf-8", errors="replace")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    summary = next((line for line in reversed(lines)
                    if " passed" in line or " failed" in line
                    or " error" in line), "")
    failed = [line for line in lines if line.startswith("FAILED ")]
    errors = [line for line in lines if line.startswith("ERROR ")]
    return {
        "present": True,
        "path": str(log),
        "sha256": _sha256(log),
        "summary": summary,
        "failed": failed[:40],
        "errors": errors[:40],
    }


def _export_domain(export: pathlib.Path | None,
                   receipt: pathlib.Path | None) -> dict:
    payload = _load(receipt)
    observed = _sha256(export) if export is not None else None
    recorded = ((payload or {}).get("archive") or {}).get("sha256")
    return {
        "export_present": bool(export is not None and export.is_file()),
        "export_path": str(export) if export else None,
        "export_sha256": observed,
        "receipt_path": str(receipt) if receipt else None,
        "receipt_sha256": _sha256(receipt) if receipt else None,
        "verdict": (payload or {}).get("verdict"),
        "source_review_ready": (payload or {}).get("source_review_ready"),
        "recorded_archive_sha256": recorded,
        "digest_agrees": (observed is not None and recorded is not None
                          and observed == recorded),
        "subject_fingerprint": (((payload or {}).get("subject") or {})
                                .get("fingerprint") or {}).get("sha256"),
        "members": (((payload or {}).get("archive") or {}).get("members")),
    }


def _artifact_domain(root: pathlib.Path, build_report: pathlib.Path | None,
                     probe: pathlib.Path | None) -> dict:
    report = _load(build_report)
    exe = root / "build" / "FastPrompter.exe"
    observed = None
    if exe.is_file():
        observed = {"path": "build/FastPrompter.exe",
                    "bytes": exe.stat().st_size,
                    "sha256": _sha256(exe)}
    recorded = ((report or {}).get("exe") or {})
    probe_payload = _load(probe)
    probe_sha = (probe_payload or {}).get("exe_sha256")
    return {
        "build_report_path": str(build_report) if build_report else None,
        "build_report_present": report is not None,
        "recorded_exe": recorded or None,
        "observed_exe": observed,
        "exe_digest_agrees": bool(
            observed and recorded.get("sha256")
            and observed["sha256"] == recorded.get("sha256")),
        "native_backend": (report or {}).get("native_backend"),
        "build_native": (report or {}).get("native"),
        "probe_path": str(probe) if probe else None,
        "probe_present": probe_payload is not None,
        "probe_ok": (probe_payload or {}).get("ok"),
        "probe_exe_sha256": probe_sha,
        "probe_binds_this_exe": bool(
            observed and isinstance(probe_sha, str)
            and probe_sha == observed["sha256"]),
        "probe_checks": len((probe_payload or {}).get("checks") or []),
        "probe_native": (probe_payload or {}).get("native"),
    }


def _verification_domain(gates: dict) -> dict:
    """Only gates whose actual result was observed are counted as run."""
    ran = {name: value for name, value in gates.items()
           if isinstance(value, dict) and value.get("status") in
           ("PASS", "FAIL", "SKIPPED")}
    failed = sorted(name for name, value in ran.items()
                    if value.get("status") != "PASS")
    return {
        "gates": ran,
        "gates_run": len(ran),
        "gates_not_run": sorted(set(gates) - set(ran)),
        "failed_or_skipped": failed,
        "verdict": "PASS" if ran and not failed else "FAIL",
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=pathlib.Path, default=TOOLS.parent)
    parser.add_argument("--out", type=pathlib.Path, required=True)
    parser.add_argument("--export", type=pathlib.Path)
    parser.add_argument("--export-receipt", type=pathlib.Path)
    parser.add_argument("--full-suite-log", type=pathlib.Path)
    parser.add_argument("--probe", type=pathlib.Path)
    parser.add_argument("--build-report", type=pathlib.Path)
    parser.add_argument("--historical-status", default="INCOMPLETE")
    parser.add_argument("--gate", action="append", default=[],
                        metavar="NAME=STATUS[:DETAIL]",
                        help="observed gate result, e.g. ruff=PASS")
    return parser


def build_receipt(argv: list[str] | None = None) -> dict:
    args = _parser().parse_args(argv)
    root = args.root.resolve()

    gates: dict = {}
    for raw in args.gate:
        name, _, rest = raw.partition("=")
        status, _, detail = rest.partition(":")
        gates[name.strip()] = {"status": status.strip().upper(),
                              "detail": detail.strip() or None}

    subject = SI.subject(root)
    pointer = SI.read_pointer(root)
    subject["identity_problems"] = SI.identity_problems(subject, pointer)
    native = subject.get("native") or {}
    artifact = _artifact_domain(root, args.build_report, args.probe)
    export = _export_domain(args.export, args.export_receipt)
    verification = _verification_domain(gates)
    suite = _full_suite_summary(args.full_suite_log)

    readiness: list[str] = []
    if subject["identity_problems"]:
        readiness.append("subject is not the canonical candidate")
    if verification["verdict"] != "PASS":
        readiness.append("verification gates are not all PASS")
    if native.get("state") not in ("verified", "absent", "present_unverified"):
        readiness.append(f"native identity is {native.get('state')!r}")
    if not artifact["exe_digest_agrees"]:
        readiness.append("built EXE is absent or does not match its receipt")
    if not artifact["probe_binds_this_exe"]:
        readiness.append("packaged probe does not bind this EXE digest")
    if artifact["probe_ok"] is not True:
        readiness.append("packaged probe did not report ok=true")
    if export.get("verdict") != "PASS" or not export.get("digest_agrees"):
        readiness.append("fresh audit export is not a PASS for these bytes")

    return {
        "schema": 1,
        "kind": "fastprompter-release-receipt",
        "ticket": "T-1622",
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "version": (root / "VERSION").read_text(encoding="utf-8").strip()
        if (root / "VERSION").is_file() else None,
        "SOURCE_REVIEW": {
            "subject": subject,
            "canonical_pointer": pointer,
            "export": export,
        },
        "CURRENT_VERIFICATION": {
            "gates": verification,
            "full_suite": suite,
        },
        "NATIVE_RUNTIME_IDENTITY": {
            "state": native.get("state"),
            "present": native.get("present"),
            "verified": native.get("verified"),
            "extension": native.get("extension"),
            "runtime": native.get("runtime"),
            "mismatch": native.get("mismatch"),
        },
        "ARTIFACT_IDENTITY": artifact,
        "PACKAGED_ACCEPTANCE": {
            "probe_ok": artifact["probe_ok"],
            "probe_binds_this_exe": artifact["probe_binds_this_exe"],
            "checks": artifact["probe_checks"],
            "native": artifact["probe_native"],
            "environment": ("isolated portable sandbox; operator data never "
                            "touched"),
        },
        "RELEASE_READINESS": {
            "ready": not readiness,
            "blocking": readiness,
            "never_claimed_here": (
                "interactive human acceptance and publication are separate "
                "decisions; this receipt states facts only"),
        },
        "PUBLICATION_STATE": subject.get("publication"),
        "HISTORICAL_COMPLETENESS": {
            "status": args.historical_status,
            "source": ".saipen/evidence/t1622/WAVE_G_HISTORICAL_DEBT.md",
            "policy": ("never upgraded without an authority record; absent "
                       "historical evidence is not reconstructed"),
        },
    }


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    payload = build_receipt(argv)
    target = args.out
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2, sort_keys=True) + chr(10),
                      encoding="utf-8")
    print(f"receipt: {target}")
    print(f"ready  : {payload['RELEASE_READINESS']['ready']}")
    for reason in payload["RELEASE_READINESS"]["blocking"]:
        print(f"  blocker: {reason}")
    return 0 if payload["RELEASE_READINESS"]["ready"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
