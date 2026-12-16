"""XIX/XX Wave I — bind one release receipt to the candidate that produced it.

Every fact this tool records is read from the artifact, the tree and gate
evidence; nothing is accepted from prose or from a bare command-line PASS.

Wave A (SAIHANDOFF XX) replaced the old "any non-empty set of PASS strings"
verdict with three independent layers:

1. ``tools/release_gates.py`` owns the versioned REQUIRED-gate registry and
   writes subject-bound evidence records from the canonical CI commands.
2. ``_verification_domain`` is a strict evaluator: unknown, duplicate,
   malformed, stale, skipped, NOT_RUN or incomplete gates never produce PASS.
3. ``build_receipt`` refuses readiness unless the evidence describes this
   subject and this production-input identity.

The receipt still distinguishes the eight domains the contract requires:
``source_review``, ``current_verification``, ``native_runtime_identity``,
``artifact_identity``, ``packaged_acceptance``, ``release_readiness``,
``publication_state`` and ``historical_completeness``.

Usage::

    python tools/release_receipt_xix.py --root . --out RECEIPT.json \\
        --profile native_included --export PATH --export-receipt PATH \\
        --full-suite-log PATH --probe PATH --build-report PATH
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import subprocess
import sys
import time
import zipfile

TOOLS = pathlib.Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import probe_release as PROBE  # noqa: E402
import release_gates as gates  # noqa: E402
import subject_identity as SI  # noqa: E402

DEFAULT_EVIDENCE_DIR = "build/evidence/release/gates"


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
    """Parse pytest's final line; a progress dot or % is never a verdict.

    An interrupted log (timeout dump, traceback, external kill) has no final
    summary. It is reported as ``completed: false`` and can never satisfy the
    suite gate.
    """
    if log is None or not log.is_file():
        return {"present": False, "completed": False}
    text = log.read_text(encoding="utf-8", errors="replace")
    parsed = gates.parse_pytest_log(text)
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    failed = [line for line in lines if line.startswith("FAILED ")]
    errors = [line for line in lines if line.startswith("ERROR ")]
    return {
        "present": True,
        "path": str(log),
        "sha256": _sha256(log),
        "bytes": log.stat().st_size,
        "summary": parsed["summary"],
        "completed": bool(parsed["final_summary"]),
        "counts": parsed["counts"],
        "collected": parsed["collected"],
        "interrupted_markers": parsed["interrupted_markers"],
        "failed": failed[:40],
        "errors": errors[:40],
    }


def _verification_domain(gates_map: dict, *, profile: str | None = None) -> dict:
    """Strict evaluator over an evidence-derived status map.

    This function keeps the XIX call shape (a mapping of gate name to a dict
    with ``status``) so a hostile control can call it directly. It is strict:
    a required gate that is absent is ``INCOMPLETE``, and a required gate with
    any status other than PASS is ``FAIL``. Unknown and malformed names are
    rejected. It is deliberately incapable of inventing a gate: readiness also
    requires the authenticity block produced by ``release_gates.evaluate``.
    """
    if profile is None:
        # A direct caller (the XIX hostile control shape) names no profile.
        # The product's release profile is native_included, so evaluate that
        # contract rather than treating every known gate as unknown.
        profile = "native_included"
    elif profile not in gates.PROFILES:
        profile = None
    required = list(gates.PROFILES[profile]["required"]) if profile else []
    optional = list(gates.PROFILES[profile]["optional"]) if profile else []
    known = set(required) | set(optional)
    ran: dict[str, dict] = {}
    unknown: list[str] = []
    malformed: list[str] = []
    for name, value in gates_map.items():
        if name not in known:
            unknown.append(str(name))
            continue
        if not isinstance(value, dict):
            malformed.append(str(name))
            continue
        status = str(value.get("status") or "").upper()
        if status not in gates.STATUSES:
            malformed.append(str(name))
            continue
        ran[name] = {
            "status": status,
            "detail": value.get("detail"),
        }
    missing_required = [name for name in required if name not in ran]
    not_pass = sorted(name for name, value in ran.items()
                      if value["status"] != "PASS")
    failed_required = [name for name in not_pass if name in required]
    verdict = "PASS"
    if profile is None:
        verdict = "INCOMPLETE"
    if missing_required:
        verdict = "INCOMPLETE"
    if not_pass or unknown or malformed:
        verdict = "FAIL"
    return {
        "profile": profile,
        "gates": ran,
        "required": required,
        "gates_run": len(ran),
        "gates_not_run": missing_required,
        "failed_or_skipped": not_pass,
        "failed_required": failed_required,
        "unknown_gates": sorted(unknown),
        "malformed_gates": sorted(malformed),
        "verdict": verdict,
    }


def _artifact_domain(
    root: pathlib.Path,
    build_report: pathlib.Path | None,
    probe: pathlib.Path | None,
    subject: dict,
    profile: str | None,
) -> dict:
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
    checks = (probe_payload or {}).get("checks") or []
    check_rows = [row for row in checks if isinstance(row, dict)]
    check_names = [str(row.get("name") or "") for row in check_rows]
    failed_checks = [str(row.get("name") or f"#{index}")
                     for index, row in enumerate(check_rows)
                     if row.get("status") != "PASS"]
    duplicate_checks = sorted({
        name for name in check_names if name and check_names.count(name) > 1
    })
    native_checks = [row for row in check_rows
                     if "native" in str(row.get("name") or "").lower()]

    current_build = (subject.get("build_inputs") or {}).get("fingerprint")
    recorded_build = (report or {}).get("build_input_fingerprint")
    recorded_head = str((report or {}).get("source_head") or "")
    current_head = ((subject.get("git") or {}).get("head") or "")
    lineage_ok = True
    if recorded_head and current_head and recorded_head != current_head:
        lineage_ok = gates._ancestor(root, recorded_head, current_head)

    native = subject.get("native") or {}
    report_native = (report or {}).get("native") or {}
    extension_sha = ((native.get("extension") or {}).get("sha256"))
    native_digest_agrees = bool(
        extension_sha and report_native.get("sha256")
        and extension_sha == report_native.get("sha256"))

    probe_problems: list[str] = []
    native_profile = bool(profile and gates.PROFILES[profile]["native"])
    required_check_names = set(PROBE.BASE_CHECKS) | (
        set(PROBE.NATIVE_CHECKS) if native_profile else set())
    known_check_names = set(PROBE.BASE_CHECKS) | set(PROBE.NATIVE_CHECKS)
    if probe_payload is None:
        probe_problems.append("packaged probe receipt is absent or unreadable")
    else:
        if probe_payload.get("ok") is not True:
            probe_problems.append("packaged probe did not report ok=true")
        if probe_payload.get("contract_version") != PROBE.CONTRACT_VERSION:
            probe_problems.append(
                "packaged probe contract_version is not the canonical "
                f"acceptance contract v{PROBE.CONTRACT_VERSION}")
        if not check_rows:
            probe_problems.append("packaged probe carries no checks")
        missing_checks = sorted(required_check_names - set(check_names))
        if missing_checks:
            probe_problems.append(
                "packaged acceptance contract misses required checks: "
                + ", ".join(missing_checks[:6]))
        unknown_checks = sorted(set(check_names) - known_check_names)
        if unknown_checks:
            probe_problems.append(
                "packaged probe carries unknown checks: "
                + ", ".join(unknown_checks[:6]))
        if probe_payload.get("sandboxed") is not True:
            probe_problems.append(
                "packaged probe did not run in an isolated profile "
                "(sandboxed=true required)")
        if failed_checks:
            probe_problems.append(
                "packaged checks not PASS: " + ", ".join(failed_checks[:6]))
        if duplicate_checks:
            probe_problems.append(
                "duplicate packaged check names: " + ", ".join(duplicate_checks[:6]))
        if not isinstance(probe_sha, str) or not observed or probe_sha != observed["sha256"]:
            probe_problems.append("packaged probe does not bind this EXE digest")
        if native_profile:
            if probe_payload.get("native") is not True:
                probe_problems.append(
                    "native release profile but the packaged probe did not run native")
            if not native_checks:
                probe_problems.append(
                    "no packaged check proves native family execution")
            elif not all(row.get("status") == "PASS" for row in native_checks):
                probe_problems.append(
                    "packaged native execution check is not PASS")
        elif probe_payload.get("native") is True:
            probe_problems.append(
                "python-only profile but the packaged probe ran the native family")

    return {
        "build_report_path": str(build_report) if build_report else None,
        "build_report_present": report is not None,
        "build_report_schema": (report or {}).get("schema_version"),
        "recorded_exe": recorded or None,
        "observed_exe": observed,
        "exe_digest_agrees": bool(
            observed and recorded.get("sha256")
            and observed["sha256"] == recorded.get("sha256")),
        "recorded_source_head": recorded_head or None,
        "recorded_build_input_fingerprint": recorded_build,
        "current_build_input_fingerprint": current_build,
        "build_input_binds_candidate": bool(
            recorded_build and current_build and recorded_build == current_build),
        "recorded_head_is_ancestor": lineage_ok,
        "native_backend": (report or {}).get("native_backend"),
        "build_native": report_native or None,
        "native_extension_digest_agrees": native_digest_agrees,
        "probe_path": str(probe) if probe else None,
        "probe_present": probe_payload is not None,
        "probe_ok": (probe_payload or {}).get("ok"),
        "probe_exe_sha256": probe_sha,
        "probe_binds_this_exe": bool(
            observed and isinstance(probe_sha, str)
            and probe_sha == observed["sha256"]),
        "probe_checks": len(check_rows),
        "probe_check_names": check_names,
        "probe_failed_checks": failed_checks,
        "probe_problems": probe_problems,
        "probe_native": (probe_payload or {}).get("native"),
        "probe_native_checks": len(native_checks),
    }


def _export_domain(
    export: pathlib.Path | None,
    receipt: pathlib.Path | None,
    root: pathlib.Path | None = None,
    subject: dict | None = None,
) -> dict:
    payload = _load(receipt)
    observed = _sha256(export) if export is not None else None
    recorded = ((payload or {}).get("archive") or {}).get("sha256")
    member_pairs: list[tuple[str, str]] = []
    member_problem = None
    if export is not None and export.is_file():
        try:
            with zipfile.ZipFile(export) as bundle:
                for info in bundle.infolist():
                    if info.is_dir():
                        continue
                    digest = hashlib.sha256()
                    with bundle.open(info) as handle:
                        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                            digest.update(chunk)
                    member_pairs.append((info.filename, digest.hexdigest()))
        except (OSError, zipfile.BadZipFile, ValueError) as exc:
            member_problem = f"export cannot be re-read: {type(exc).__name__}"
    recomputed = SI.source_fingerprint(member_pairs) if member_pairs else None
    recorded_fingerprint = (((payload or {}).get("subject") or {})
                            .get("fingerprint") or {}).get("sha256")
    export_head = (((payload or {}).get("subject") or {}).get("git") or {}).get("head")
    current_head = ((subject or {}).get("git") or {}).get("head")
    head_is_ancestor = True
    if root is not None and export_head and current_head and export_head != current_head:
        head_is_ancestor = gates._ancestor(root, export_head, current_head)

    stale_inputs: list[str] = []
    missing_inputs: list[str] = []
    ignored_inputs: list[str] = []
    if member_pairs and root is not None:
        archived = dict(member_pairs)
        for rel in SI.build_input_file_set(root):
            if rel not in archived:
                # Git-ignored generated artifacts (for example an old
                # src/fastprompter/sound.zip excluded by the privacy contract)
                # are not part of the canonical export; name them separately.
                checked = subprocess.run(
                    ["git", "-C", str(root), "check-ignore", "-q", "--", rel],
                    capture_output=True, check=False,
                )
                if checked.returncode == 0:
                    ignored_inputs.append(rel)
                else:
                    missing_inputs.append(rel)
                continue
            try:
                current_sha = SI._sha256_file(root / rel)
            except OSError:
                stale_inputs.append(rel + " (unreadable)")
                continue
            if current_sha != archived[rel]:
                stale_inputs.append(rel)

    problems: list[str] = []
    if payload is None:
        problems.append("export receipt is absent or unreadable")
    else:
        if payload.get("verdict") != "PASS":
            problems.append(f"export verdict is {payload.get('verdict')!r}")
        if payload.get("source_review_ready") is not True:
            problems.append("export source_review_ready is not true")
    if observed is None:
        problems.append("export file is absent")
    if not recorded:
        problems.append("export receipt does not record an archive digest")
    digest_agrees = bool(observed is not None and recorded is not None
                         and observed == recorded)
    if not digest_agrees:
        problems.append("export digest does not agree with its receipt")
    if member_problem:
        problems.append(member_problem)
    if recorded_fingerprint and recomputed and recorded_fingerprint != recomputed:
        problems.append("export member fingerprint does not describe the archive")
    if not recorded_fingerprint:
        problems.append("export receipt carries no subject fingerprint")
    if not head_is_ancestor:
        problems.append("export subject HEAD is not an ancestor of the candidate")
    if stale_inputs:
        problems.append(
            f"{len(stale_inputs)} production input(s) differ from the export")
    if missing_inputs:
        problems.append(
            f"{len(missing_inputs)} production input(s) are absent from the export")
    return {
        "export_present": bool(export is not None and export.is_file()),
        "export_path": str(export) if export else None,
        "export_sha256": observed,
        "receipt_path": str(receipt) if receipt else None,
        "receipt_sha256": _sha256(receipt) if receipt else None,
        "verdict": (payload or {}).get("verdict"),
        "source_review_ready": (payload or {}).get("source_review_ready"),
        "recorded_archive_sha256": recorded,
        "digest_agrees": digest_agrees,
        "subject_head": export_head,
        "subject_head_is_ancestor": head_is_ancestor,
        "subject_fingerprint": recorded_fingerprint,
        "recomputed_member_fingerprint": recomputed,
        "members": (((payload or {}).get("archive") or {}).get("members")),
        "build_inputs_present": not missing_inputs,
        "stale_build_inputs": stale_inputs[:20],
        "missing_build_inputs": missing_inputs[:20],
        "ignored_generated_inputs": ignored_inputs[:20],
        "problems": problems,
    }


def _native_domain(subject: dict, profile: str | None) -> dict:
    native = subject.get("native") or {}
    state = native.get("state")
    version = (subject.get("versions") or {}).get("declared") or []
    problems: list[str] = []
    if profile and gates.PROFILES[profile]["native"]:
        if state != "verified":
            problems.append(f"native release profile but native identity is {state!r}")
        runtime = native.get("runtime") or {}
        if runtime.get("strict_execution") is not True:
            problems.append("native runtime proof is not strict")
        calls = runtime.get("native_calls")
        if not isinstance(calls, int) or calls < 1:
            problems.append("native runtime proof executed no native call")
        admission = runtime.get("admission") or {}
        admitted = admission.get("native_version")
        if version and admitted not in version:
            problems.append(
                f"native runtime version {admitted!r} is not the tree version {version}")
        if native.get("inside_tree") is not True:
            problems.append("native extension is not inside the candidate tree")
    elif profile:
        if state != "absent":
            problems.append(
                f"python_only profile but native identity is {state!r}")
    return {
        "state": state,
        "present": native.get("present"),
        "verified": native.get("verified"),
        "extension": native.get("extension"),
        "runtime": native.get("runtime"),
        "mismatch": native.get("mismatch"),
        "problems": problems,
    }


def _historical_domain(root: pathlib.Path,
                       audapack_status: pathlib.Path | None) -> dict:
    """Carry historical debt from a machine record; never from a CLI label."""
    path = audapack_status
    if path is None:
        # T-1639 detach: new status records live under build/evidence; the
        # legacy .saipen/evidence archive stays readable as a fallback.
        candidates = sorted((root / "build" / "evidence").glob(
            "**/audapack-status.json"))
        candidates += sorted((root / ".saipen" / "evidence").glob(
            "**/audapack-status.json"))
        path = candidates[-1] if candidates else None
    payload = _load(path)
    if payload is None:
        return {
            "status": "UNRECORDED",
            "source": None,
            "policy": ("never upgraded without an authority record; absent "
                       "historical evidence is not reconstructed"),
        }
    missing = payload.get("missing_required_paths")
    status = payload.get("status") if payload.get("status") in (
        "COMPLETE", "PROTOCOL_INCOMPLETE", "ACCEPTED_DEBT") else "UNRECORDED"
    return {
        "status": status,
        "source": str(path),
        "source_sha256": _sha256(path),
        "authoritative_state": payload.get("authoritative_state"),
        "evidence_complete": payload.get("evidence_complete"),
        "missing_required_paths": missing if isinstance(missing, int) else None,
        "recorded_utc": payload.get("generated_utc"),
        "policy": ("never upgraded without an authority record; absent "
                   "historical evidence is not reconstructed"),
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=pathlib.Path, default=TOOLS.parent)
    parser.add_argument("--out", type=pathlib.Path, required=True)
    parser.add_argument("--profile", choices=sorted(gates.PROFILES))
    parser.add_argument("--evidence-dir", type=pathlib.Path)
    parser.add_argument("--gate-evidence", action="append", default=[],
                        metavar="NAME=PATH",
                        help="explicit gate evidence record (still verified)")
    parser.add_argument("--export", type=pathlib.Path)
    parser.add_argument("--export-receipt", type=pathlib.Path)
    parser.add_argument("--full-suite-log", type=pathlib.Path)
    parser.add_argument("--probe", type=pathlib.Path)
    parser.add_argument("--build-report", type=pathlib.Path)
    parser.add_argument("--audapack-status", type=pathlib.Path)
    parser.add_argument("--gate", action="append", default=[],
                        metavar="NAME=STATUS[:DETAIL]",
                        help="declaration checked against evidence; never a verdict")
    return parser


def _parse_declarations(raw_items: list[str]) -> tuple[dict, list[str]]:
    declared: dict[str, dict] = {}
    problems: list[str] = []
    for raw in raw_items:
        name, _, rest = raw.partition("=")
        status, _, detail = rest.partition(":")
        name = name.strip()
        status = status.strip().upper()
        if not name or not status:
            problems.append(f"malformed gate declaration {raw!r}")
            continue
        if name in declared:
            if declared[name]["status"] != status:
                problems.append(
                    f"duplicate conflicting gate declaration for {name!r}")
            else:
                problems.append(f"duplicate gate declaration for {name!r}")
            continue
        declared[name] = {"status": status, "detail": detail.strip() or None}
    return declared, problems


def build_receipt(argv: list[str] | None = None) -> dict:
    args = _parser().parse_args(argv)
    root = args.root.resolve()

    declared, declaration_problems = _parse_declarations(args.gate)

    explicit_paths = []
    for raw in args.gate_evidence:
        _, _, path_text = raw.partition("=")
        explicit_paths.append(pathlib.Path(path_text))

    subject = SI.subject(root)
    pointer = SI.read_pointer(root)
    subject["identity_problems"] = SI.identity_problems(subject, pointer)
    profile = args.profile

    loaded = gates.load_evidence(
        root,
        directory=(args.evidence_dir or (root / DEFAULT_EVIDENCE_DIR)),
        explicit=explicit_paths,
    )
    authenticated = gates.evaluate(profile, loaded, subject, root)
    status_map = {
        name: {"status": record.get("status"), "detail": record.get("summary")}
        for name, record in (authenticated.get("gates") or {}).items()
    }
    verification = _verification_domain(status_map, profile=profile)

    # A bare declaration never confers PASS. It must match authenticated
    # evidence, and any declaration without evidence is itself a failure.
    for name, value in declared.items():
        evidence = (authenticated.get("gates") or {}).get(name)
        if evidence is None:
            declaration_problems.append(
                f"declared gate {name!r} has no authenticated evidence")
        elif str(evidence.get("status")).upper() != value["status"]:
            declaration_problems.append(
                f"declared gate {name!r}={value['status']} conflicts with "
                f"evidence {evidence.get('status')!r}")
    if declaration_problems:
        verification["verdict"] = "FAIL"

    verification["authenticity"] = {
        key: authenticated[key]
        for key in (
            "registry_version", "registry", "evidence_files", "unknown_gates",
            "duplicate_gates", "malformed_records", "invalid_records",
            "stale_records",
        )
        if key in authenticated
    }
    verification["authenticity"]["verdict"] = authenticated.get("verdict")
    verification["authenticity"]["problems"] = list(declaration_problems)

    artifact = _artifact_domain(
        root, args.build_report, args.probe, subject, profile)
    export = _export_domain(args.export, args.export_receipt, root, subject)
    native_domain = _native_domain(subject, profile)
    suite = _full_suite_summary(args.full_suite_log)
    historical = _historical_domain(root, args.audapack_status)

    readiness: list[str] = []
    if profile is None:
        readiness.append("no release profile is selected")
    if subject["identity_problems"]:
        readiness.append("subject is not the canonical candidate")
    if verification["verdict"] != "PASS":
        readiness.append(
            f"verification verdict is {verification['verdict']}, not PASS")
    if authenticated.get("verdict") != "PASS":
        readiness.append(
            "gate evidence is not authenticated for this subject "
            f"({authenticated.get('verdict')})")
    readiness.extend(f"native: {problem}" for problem in native_domain["problems"])
    if not artifact["build_input_binds_candidate"]:
        readiness.append(
            "build report does not bind the current production inputs")
    if not artifact["recorded_head_is_ancestor"]:
        readiness.append("build report source head is not an ancestor of HEAD")
    if not artifact["exe_digest_agrees"]:
        readiness.append("built EXE is absent or does not match its receipt")
    readiness.extend(f"packaged: {problem}"
                     for problem in artifact["probe_problems"])
    if profile and gates.PROFILES[profile]["native"]:
        if artifact["native_backend"] != "included":
            readiness.append(
                f"native profile but build report says {artifact['native_backend']!r}")
        if not artifact["native_extension_digest_agrees"]:
            readiness.append(
                "built native extension digest does not match the subject")
    elif profile:
        if artifact["native_backend"] != "python-only":
            readiness.append(
                f"python_only profile but build report says {artifact['native_backend']!r}")
    readiness.extend(f"export: {problem}" for problem in export["problems"])
    if suite["present"] and not suite["completed"]:
        readiness.append("full-suite log has no final summary (incomplete run)")
    if not suite["present"]:
        readiness.append("no full-suite log is attached to the receipt")

    return {
        "schema": 2,
        "kind": "fastprompter-release-receipt",
        "ticket": "T-1622",
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "version": (root / "VERSION").read_text(encoding="utf-8").strip()
        if (root / "VERSION").is_file() else None,
        "profile": profile,
        "SOURCE_REVIEW": {
            "subject": subject,
            "canonical_pointer": pointer,
            "export": export,
        },
        "CURRENT_VERIFICATION": {
            "gates": verification,
            "authenticity": verification["authenticity"],
            "full_suite": suite,
        },
        "NATIVE_RUNTIME_IDENTITY": native_domain,
        "ARTIFACT_IDENTITY": artifact,
        "PACKAGED_ACCEPTANCE": {
            "probe_ok": artifact["probe_ok"],
            "probe_binds_this_exe": artifact["probe_binds_this_exe"],
            "checks": artifact["probe_checks"],
            "failed_checks": artifact["probe_failed_checks"],
            "native": artifact["probe_native"],
            "native_checks": artifact["probe_native_checks"],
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
        "HISTORICAL_COMPLETENESS": historical,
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
