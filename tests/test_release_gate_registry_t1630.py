"""SAIHANDOFF XX Wave A: a release gate is evidence, not a command-line claim.

XIX defect A1: ``_verification_domain({"ruff": {"status": "PASS"},
"full_suite": {"status": "NOT_RUN"}})`` returned PASS because the evaluator
only looked at the gates it was handed. Missing gates are not optional.

XIX defect A2: ``build_receipt`` returned ``ready=true`` for a synthetic
control with one lint declaration, no full-suite log, an unverified native
state, zero packaged checks and a stale export.

These controls are red-first: the old implementation fails them for the
reasons named below. The positive fixture is fully coherent so the tests
cannot pass by rejecting everything.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import sys
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import probe_release as PROBE  # noqa: E402
import release_gates as gates  # noqa: E402
import release_receipt_xix as receipt  # noqa: E402
import subject_identity as SI  # noqa: E402

VERSION = "0.8.76"
HEAD = "a" * 40
OTHER_HEAD = "b" * 40
BUILD_FP = SI.BUILD_INPUT_SCHEME + ":" + "1" * 64
VERIFY_FP = SI.VERIFICATION_INPUT_SCHEME + ":" + "2" * 64
NATIVE_SHA = "3" * 64


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write(path: pathlib.Path, payload: dict | str | bytes) -> pathlib.Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(payload, dict):
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    elif isinstance(payload, bytes):
        path.write_bytes(payload)
    else:
        path.write_text(payload, encoding="utf-8")
    return path


def _subject(root: pathlib.Path, *, native_state: str = "verified") -> dict:
    exe = root / "build" / "FastPrompter.exe"
    exe_sha = _sha(exe.read_bytes())
    if native_state == "verified":
        native = {
            "state": "verified",
            "present": True,
            "verified": True,
            "inside_tree": True,
            "extension": {"path": "src/fastprompter/fastprompter_native.pyd",
                          "filename": "fastprompter_native.pyd",
                          "sha256": NATIVE_SHA},
            "runtime": {
                "state": "verified",
                "strict_execution": True,
                "native_calls": 1,
                "admission": {"native_version": VERSION, "app_version": VERSION,
                              "packaged": False},
            },
            "mismatch": None,
        }
    else:
        native = {
            "state": native_state,
            "present": True,
            "verified": False,
            "inside_tree": True,
            "extension": None,
            "runtime": None,
            "mismatch": None,
        }
    return {
        "schema": 1,
        "worktree": str(root),
        "git": {"head": HEAD, "branch": "main", "available": True, "failures": {}},
        "dirty": {"state": "CLEAN", "tracked_changes": 0},
        "publication": {"published": False},
        "versions": {"declared": [VERSION], "agrees": True, "surfaces": {}},
        "fingerprint": {"sha256": None, "members": None, "algorithm": ""},
        "build_inputs": {"scheme": SI.BUILD_INPUT_SCHEME,
                         "fingerprint": BUILD_FP, "files": 2, "head": HEAD},
        "verification_inputs": {"scheme": SI.VERIFICATION_INPUT_SCHEME,
                                "fingerprint": VERIFY_FP, "files": 2},
        "native": native,
        "artifact": {"present_in_tree": True},
        "probe": {"present": True, "ok": True, "exe_sha256": exe_sha},
        "saipen": {"present": True},
    }


PROBE_NAMES = tuple(PROBE.BASE_CHECKS) + tuple(PROBE.NATIVE_CHECKS)


def _build_fixture(tmp_path: pathlib.Path, monkeypatch) -> dict:
    root = tmp_path / "repo"
    (root / "build").mkdir(parents=True)
    (root / "VERSION").write_text(VERSION + "\n", encoding="utf-8")
    (root / "FastPrompter.pyw").write_text("# entry\n", encoding="utf-8")
    exe = root / "build" / "FastPrompter.exe"
    exe.write_bytes(b"MZ-fake-release-exe")
    exe_sha = _sha(exe.read_bytes())

    build_report = {
        "schema_version": 1,
        "operation": "build_report",
        "result": "BUILD_EXIT 0",
        "exe": {"path": "build/FastPrompter.exe", "size": exe.stat().st_size,
                "sha256": exe_sha},
        "native_backend": "included",
        "native": {"file": "fastprompter_native.pyd", "sha256": NATIVE_SHA},
        "source_head": HEAD,
        "build_input_fingerprint": BUILD_FP,
        "build_input_files": 2,
        "verification_input_fingerprint": VERIFY_FP,
    }
    report_path = _write(root / "build" / "build_report.json", build_report)

    probe = {
        "ok": True,
        "contract_version": PROBE.CONTRACT_VERSION,
        "sandboxed": True,
        "native": True,
        "exe_sha256": exe_sha,
        "checks": [{"name": name, "status": "PASS", "detail": ""}
                   for name in PROBE_NAMES],
    }
    probe_path = _write(root / "build" / "probe_release_result.json", probe)

    inputs = ["VERSION", "FastPrompter.pyw"]
    export_path = root / "export.zip"
    pairs = []
    with zipfile.ZipFile(export_path, "w") as bundle:
        for rel in inputs:
            data = (root / rel).read_bytes()
            bundle.writestr(rel, data)
            pairs.append((rel, _sha(data)))
    archive_sha = _sha(export_path.read_bytes())
    member_fingerprint = SI.source_fingerprint(pairs)
    export_receipt = {
        "kind": "fastprompter-audit-export-receipt",
        "verdict": "PASS",
        "source_review_ready": True,
        "archive": {"path": "export.zip", "sha256": archive_sha,
                    "members": len(pairs), "bytes": export_path.stat().st_size},
        "subject": {"fingerprint": {"sha256": member_fingerprint,
                                    "members": len(pairs)},
                    "git": {"head": HEAD}},
    }
    export_receipt_path = _write(root / "export_receipt.json", export_receipt)

    suite_log = root / ".saipen" / "evidence" / "release" / "gates" / "full_suite.log"
    _write(suite_log, "collected 100 items\n100 passed in 1.00s\n")

    monkeypatch.setattr(SI, "subject", lambda _root: _subject(root))
    monkeypatch.setattr(SI, "read_pointer", lambda _root: {})
    monkeypatch.setattr(SI, "identity_problems", lambda subject, pointer: [])
    monkeypatch.setattr(SI, "build_input_file_set", lambda _root: list(inputs))

    evidence_dir = root / ".saipen" / "evidence" / "release" / "gates"
    _write_evidence(root, evidence_dir, "compileall")
    _write_evidence(root, evidence_dir, "ruff")
    _write_evidence(root, evidence_dir, "bandit_medium_plus")
    _write_evidence(root, evidence_dir, "sound_allowlist")
    _write_evidence(root, evidence_dir, "full_suite",
                    log_text="collected 100 items\n100 passed in 1.00s\n",
                    counts={"passed": 100}, expected=100)

    return {
        "root": root,
        "report": report_path,
        "probe": probe_path,
        "export": export_path,
        "export_receipt": export_receipt_path,
        "suite_log": suite_log,
        "evidence_dir": evidence_dir,
        "exe_sha": exe_sha,
    }


def _write_evidence(root: pathlib.Path, directory: pathlib.Path, gate: str,
                    *, status: str = "PASS", log_text: str = "ok\n",
                    counts: dict | None = None, expected: int | None = None,
                    subject: dict | None = None) -> pathlib.Path:
    directory.mkdir(parents=True, exist_ok=True)
    log_path = directory / f"{gate}.log"
    log_path.write_text(log_text, encoding="utf-8")
    record = {
        "schema_version": gates.EVIDENCE_SCHEMA,
        "registry_version": gates.REGISTRY_VERSION,
        "gate": gate,
        "profile": "native_included",
        "status": status,
        "command": ["python", *gates.GATE_SPECS[gate]["argv"]],
        "started_utc": "2026-12-15T00:00:00Z",
        "finished_utc": "2026-12-15T00:01:00Z",
        "duration_s": 60.0,
        "exit_code": 0 if status == "PASS" else 1,
        "completed": status == "PASS",
        "final_summary": status == "PASS",
        "summary": log_text.strip().splitlines()[-1] if log_text.strip() else "",
        "counts": counts or {},
        "expected_collection": expected,
        "problems": [],
        "subject": subject or {
            "worktree": str(root),
            "head": HEAD,
            "branch": "main",
            "build_input_fingerprint": BUILD_FP,
            "verification_input_fingerprint": VERIFY_FP,
        },
        "log": {"path": log_path.relative_to(root).as_posix(),
                "sha256": _sha(log_path.read_bytes()),
                "bytes": log_path.stat().st_size},
        "producer": dict(gates.PRODUCER),
    }
    target = directory / f"{gate}.json"
    target.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return target


def _receipt_args(fixture: dict, *extra: str) -> list[str]:
    return [
        "--root", str(fixture["root"]),
        "--out", str(fixture["root"] / "receipt.json"),
        "--profile", "native_included",
        "--evidence-dir", str(fixture["evidence_dir"]),
        "--build-report", str(fixture["report"]),
        "--probe", str(fixture["probe"]),
        "--export", str(fixture["export"]),
        "--export-receipt", str(fixture["export_receipt"]),
        "--full-suite-log", str(fixture["suite_log"]),
        *extra,
    ]


# ---------------------------------------------------------------------------
# A1: the evaluator cannot invent a PASS from the gates it was handed
# ---------------------------------------------------------------------------

def test_a1_only_lint_passed_is_incomplete():
    verdict = receipt._verification_domain({"ruff": {"status": "PASS"}})
    assert verdict["verdict"] == "INCOMPLETE"
    assert "full_suite" in verdict["gates_not_run"]
    assert "compileall" in verdict["gates_not_run"]


def test_a1_xix_reproduction_shape_is_not_pass():
    """The exact XIX control: one PASS plus NOT_RUN must never be PASS."""
    verdict = receipt._verification_domain({
        "ruff": {"status": "PASS"},
        "full_suite": {"status": "NOT_RUN"},
    })
    assert verdict["verdict"] == "FAIL"
    assert "full_suite" in verdict["failed_required"]


def test_a1_required_full_suite_omitted_is_incomplete():
    verdict = receipt._verification_domain(
        {
            "compileall": {"status": "PASS"},
            "ruff": {"status": "PASS"},
            "bandit_medium_plus": {"status": "PASS"},
            "sound_allowlist": {"status": "PASS"},
        },
        profile="native_included",
    )
    assert verdict["verdict"] == "INCOMPLETE"
    assert verdict["gates_not_run"] == ["full_suite"]


def test_a1_full_suite_not_run_is_not_pass():
    verdict = receipt._verification_domain(
        {
            "compileall": {"status": "PASS"},
            "ruff": {"status": "PASS"},
            "bandit_medium_plus": {"status": "PASS"},
            "sound_allowlist": {"status": "PASS"},
            "full_suite": {"status": "NOT_RUN"},
        },
        profile="native_included",
    )
    assert verdict["verdict"] == "FAIL"
    assert verdict["failed_required"] == ["full_suite"]


def test_a1_skipped_required_gate_is_not_pass():
    verdict = receipt._verification_domain(
        {
            "compileall": {"status": "PASS"},
            "ruff": {"status": "PASS"},
            "bandit_medium_plus": {"status": "PASS"},
            "sound_allowlist": {"status": "PASS"},
            "full_suite": {"status": "SKIPPED"},
        },
        profile="native_included",
    )
    assert verdict["verdict"] == "FAIL"


def test_a1_unknown_gate_is_rejected():
    verdict = receipt._verification_domain(
        {"compileall": {"status": "PASS"}, "made_up": {"status": "PASS"}},
        profile="native_included",
    )
    assert verdict["verdict"] == "FAIL"
    assert verdict["unknown_gates"] == ["made_up"]


def test_a1_malformed_status_is_rejected():
    verdict = receipt._verification_domain(
        {"ruff": {"status": "PROBABLY"}}, profile="native_included")
    assert verdict["verdict"] == "FAIL"
    assert verdict["malformed_gates"] == ["ruff"]


def test_a1_complete_required_set_passes():
    verdict = receipt._verification_domain(
        {
            "compileall": {"status": "PASS"},
            "ruff": {"status": "PASS"},
            "bandit_medium_plus": {"status": "PASS"},
            "sound_allowlist": {"status": "PASS"},
            "full_suite": {"status": "PASS"},
        },
        profile="native_included",
    )
    assert verdict["verdict"] == "PASS"


def test_duplicate_conflicting_declarations_are_rejected():
    _, problems = receipt._parse_declarations(["ruff=PASS", "ruff=FAIL"])
    assert problems
    assert any("conflicting" in problem for problem in problems)


def test_partial_summary_followed_by_interruption_is_not_a_summary():
    text = ("............ [ 50%]\n"
            "100 passed in 1.00s\n"
            "+++++++++++++++++++ Timeout +++++++++++++++++++\n"
            "Traceback (most recent call last):\n")
    parsed = gates.parse_pytest_log(text)
    assert parsed["final_summary"] is False
    summary = receipt._full_suite_summary(_tmp_log(text))
    assert summary["completed"] is False


def test_aborted_log_has_no_final_summary():
    text = ".... [ 26%]\n~~~~~~~~~ Stack of fastprompter-undo-write ~~~~~~~~~\n"
    assert gates.parse_pytest_log(text)["final_summary"] is False


def _tmp_log(text: str) -> pathlib.Path:
    import tempfile
    handle = tempfile.NamedTemporaryFile("w", suffix=".log", delete=False,
                                         encoding="utf-8")
    handle.write(text)
    handle.close()
    return pathlib.Path(handle.name)


def test_pass_evidence_must_match_its_own_log(tmp_path):
    root = tmp_path / "r"
    directory = root / "gates"
    record_path = _write_evidence(root, directory, "full_suite",
                                 log_text="collected 100 items\n50 passed, 50 skipped in 1.00s\n",
                                 counts={"passed": 100}, expected=100)
    record = json.loads(record_path.read_text(encoding="utf-8"))
    problems = gates.record_problems(record, root)
    assert any("counts do not match" in problem for problem in problems)


# ---------------------------------------------------------------------------
# A2: the receipt refuses every false-readiness shape
# ---------------------------------------------------------------------------

def test_a2_fully_coherent_release_is_ready(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is True, (
        payload["RELEASE_READINESS"]["blocking"])
    assert payload["CURRENT_VERIFICATION"]["gates"]["verdict"] == "PASS"
    assert payload["CURRENT_VERIFICATION"]["authenticity"]["verdict"] == "PASS"


def test_a2_only_lint_passed_is_not_ready(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    for name in ("compileall", "bandit_medium_plus", "sound_allowlist",
                 "full_suite"):
        (fixture["evidence_dir"] / f"{name}.json").unlink()
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is False
    assert payload["CURRENT_VERIFICATION"]["gates"]["verdict"] == "INCOMPLETE"


def test_a2_omitted_full_suite_is_not_ready(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    (fixture["evidence_dir"] / "full_suite.json").unlink()
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is False
    assert "full_suite" in payload["CURRENT_VERIFICATION"]["gates"]["gates_not_run"]


def test_a2_not_run_full_suite_is_not_ready(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    _write_evidence(fixture["root"], fixture["evidence_dir"], "full_suite",
                    status="NOT_RUN", log_text="not run\n")
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is False
    assert payload["CURRENT_VERIFICATION"]["gates"]["verdict"] == "FAIL"


def test_a2_aborted_full_suite_evidence_is_not_ready(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    fixture["suite_log"].write_text(
        ".... [ 26%]\n+++++++++++++++++++ Timeout +++++++++++++++++++\n",
        encoding="utf-8")
    _write_evidence(fixture["root"], fixture["evidence_dir"], "full_suite",
                    log_text=fixture["suite_log"].read_text(encoding="utf-8"),
                    counts={}, expected=100)
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is False
    assert payload["CURRENT_VERIFICATION"]["full_suite"]["completed"] is False


def test_a2_stale_gate_subject_is_not_ready(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    _write_evidence(
        fixture["root"], fixture["evidence_dir"], "ruff",
        subject={
            "worktree": str(fixture["root"]),
            "head": OTHER_HEAD,
            "branch": "main",
            "build_input_fingerprint": SI.BUILD_INPUT_SCHEME + ":" + "9" * 64,
            "verification_input_fingerprint": VERIFY_FP,
        },
    )
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is False
    assert payload["CURRENT_VERIFICATION"]["authenticity"]["stale_records"]


def test_a2_duplicate_evidence_is_not_ready(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    _write_evidence(fixture["root"], fixture["evidence_dir"], "ruff",
                    status="FAIL")
    original = fixture["evidence_dir"] / "ruff.json"
    (fixture["evidence_dir"] / "ruff-copy.json").write_bytes(
        original.read_bytes())
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is False
    assert "ruff" in payload["CURRENT_VERIFICATION"]["authenticity"]["duplicate_gates"]


def test_a2_stale_export_is_not_ready(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    # A production-input change after the export was written.
    (fixture["root"] / "VERSION").write_text("0.8.99\n", encoding="utf-8")
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is False
    assert payload["SOURCE_REVIEW"]["export"]["stale_build_inputs"] == ["VERSION"]


def test_a2_old_build_inputs_on_current_exe_is_not_ready(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    report = json.loads(fixture["report"].read_text(encoding="utf-8"))
    report["build_input_fingerprint"] = SI.BUILD_INPUT_SCHEME + ":" + "8" * 64
    fixture["report"].write_text(json.dumps(report), encoding="utf-8")
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is False
    assert payload["ARTIFACT_IDENTITY"]["build_input_binds_candidate"] is False


def test_a2_empty_packaged_check_list_is_not_ready(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    probe = json.loads(fixture["probe"].read_text(encoding="utf-8"))
    probe["checks"] = []
    fixture["probe"].write_text(json.dumps(probe), encoding="utf-8")
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is False
    assert any("no checks" in problem
               for problem in payload["ARTIFACT_IDENTITY"]["probe_problems"])


def test_a2_native_profile_without_native_execution_is_not_ready(
        tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    probe = json.loads(fixture["probe"].read_text(encoding="utf-8"))
    probe["native"] = False
    probe["checks"] = [
        check for check in probe["checks"] if "native" not in check["name"].lower()
    ]
    fixture["probe"].write_text(json.dumps(probe), encoding="utf-8")
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is False
    assert any("native" in problem
               for problem in payload["ARTIFACT_IDENTITY"]["probe_problems"])


def test_a2_unverified_native_extension_is_not_ready(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(SI, "subject",
                        lambda _root: _subject(fixture["root"],
                                               native_state="present_unverified"))
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is False
    assert payload["NATIVE_RUNTIME_IDENTITY"]["problems"]


def test_a2_python_only_profile_requires_explicit_profile(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(SI, "subject",
                        lambda _root: _subject(fixture["root"],
                                               native_state="absent"))
    args = _receipt_args(fixture)
    args[args.index("native_included")] = "python_only"
    # The evidence records were produced for native_included; the registry
    # still accepts them (the same commands), but the build report says
    # native_backend=included, which the python_only profile refuses.
    payload = receipt.build_receipt(args)
    assert payload["RELEASE_READINESS"]["ready"] is False
    assert any("python_only profile" in problem
               for problem in payload["RELEASE_READINESS"]["blocking"])


def test_a2_declaration_without_evidence_is_not_ready(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    payload = receipt.build_receipt(
        _receipt_args(fixture, "--gate", "native_parity=PASS"))
    assert payload["RELEASE_READINESS"]["ready"] is False
    assert any("no authenticated evidence" in problem
               for problem in payload["CURRENT_VERIFICATION"]["authenticity"]["problems"])


def test_contract_arbitrary_probe_check_names_are_not_ready(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    probe = json.loads(fixture["probe"].read_text(encoding="utf-8"))
    probe["checks"] = [
        {"name": f"made-up check {i}", "status": "PASS", "detail": ""}
        for i in range(14)]
    probe["checks"].append(
        {"name": "random native-ish row", "status": "PASS", "detail": ""})
    fixture["probe"].write_text(json.dumps(probe), encoding="utf-8")
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is False
    problems = payload["ARTIFACT_IDENTITY"]["probe_problems"]
    assert any("unknown checks" in problem for problem in problems)
    assert any("misses required checks" in problem for problem in problems)


def test_contract_missing_one_required_check_is_not_ready(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    probe = json.loads(fixture["probe"].read_text(encoding="utf-8"))
    probe["checks"] = [
        check for check in probe["checks"]
        if check["name"] != "marker persisted through graceful close"]
    fixture["probe"].write_text(json.dumps(probe), encoding="utf-8")
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is False
    assert any("misses required checks" in problem
               and "marker persisted through graceful close" in problem
               for problem in payload["ARTIFACT_IDENTITY"]["probe_problems"])


def test_contract_non_isolated_probe_is_not_ready(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    probe = json.loads(fixture["probe"].read_text(encoding="utf-8"))
    probe["sandboxed"] = False
    fixture["probe"].write_text(json.dumps(probe), encoding="utf-8")
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is False
    assert any("isolated profile" in problem
               for problem in payload["ARTIFACT_IDENTITY"]["probe_problems"])


def test_contract_wrong_version_is_not_ready(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    probe = json.loads(fixture["probe"].read_text(encoding="utf-8"))
    probe["contract_version"] = 999
    fixture["probe"].write_text(json.dumps(probe), encoding="utf-8")
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is False
    assert any("contract_version" in problem
               for problem in payload["ARTIFACT_IDENTITY"]["probe_problems"])


def _mutate_evidence_record(fixture, gate, mutate):
    path = fixture["evidence_dir"] / f"{gate}.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    mutate(record)
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def test_foreign_gate_command_is_not_authenticated(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    _mutate_evidence_record(
        fixture, "ruff",
        lambda record: record.__setitem__(
            "command", ["echo", "totally unrelated command"]))
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is False
    invalid = payload["CURRENT_VERIFICATION"]["authenticity"]["invalid_records"]
    assert any("command does not match the canonical gate command" in problem
               for problem in invalid.get("ruff", []))


def test_foreign_profile_record_is_not_authenticated(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    _mutate_evidence_record(
        fixture, "ruff", lambda record: record.__setitem__("profile", "python_only"))
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is False
    invalid = payload["CURRENT_VERIFICATION"]["authenticity"]["invalid_records"]
    assert any("does not match the evaluated profile" in problem
               for problem in invalid.get("ruff", []))


def test_foreign_runner_version_is_not_authenticated(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    _mutate_evidence_record(
        fixture, "ruff",
        lambda record: record["producer"].__setitem__("version", 999))
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is False
    invalid = payload["CURRENT_VERIFICATION"]["authenticity"]["invalid_records"]
    assert any("canonical runner version" in problem
               for problem in invalid.get("ruff", []))


def test_deselected_tests_are_not_executed_coverage():
    assert gates._executed_total({"deselected": 100}) == 0
    assert gates._executed_total({"passed": 100, "skipped": 5}) == 105


def test_deselected_tests_cannot_satisfy_the_full_suite_gate(tmp_path, monkeypatch):
    fixture = _build_fixture(tmp_path, monkeypatch)
    _write_evidence(fixture["root"], fixture["evidence_dir"], "full_suite",
                    log_text="100 deselected in 0.10s\n",
                    counts={"deselected": 100}, expected=100)
    payload = receipt.build_receipt(_receipt_args(fixture))
    assert payload["RELEASE_READINESS"]["ready"] is False
    invalid = payload["CURRENT_VERIFICATION"]["authenticity"]["invalid_records"]
    assert any("deselected" in problem
               for problem in invalid.get("full_suite", []))


def test_run_gate_requires_an_explicit_profile(tmp_path):
    import pytest

    with pytest.raises(ValueError, match="profile"):
        gates.run_gate("compileall", root=tmp_path)


def test_the_run_cli_requires_an_explicit_profile():
    import pytest

    with pytest.raises(SystemExit):
        gates.main(["run", "--gate", "compileall"])
