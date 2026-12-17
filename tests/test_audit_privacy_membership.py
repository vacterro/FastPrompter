"""V4 Wave K / T-1539 Wave A -- audit-export privacy and member identity.

The red cases here are the ones the earlier validator accepted:

* ``./private/operator.db``, ``PRIVATE/OPERATOR.DB``, ``private//operator.db``
  and ``x/../private/operator.db`` all name the same extracted file but did
  not match the exact private rule;
* ``private/**/*.db`` did not match a file directly under ``private/``;
* a receipt path was compared raw, so ``docs/./required.md`` could pass or
  fail depending on spelling;
* a duplicate or Windows-equivalent member was never noticed.

Everything runs against disposable ZIPs and disposable contract roots.  No
private payload is opened: member names and small synthetic bodies only.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import zipfile

import pytest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../src")))
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../tools")))

import audit_privacy_membership as privacy
from path_identity import (
    glob_matches,
)

LEGACY_POLICY = privacy.REPO_ROOT / ".saipen" / "PRIVACY_CLASSIFICATION.json"

EVIDENCE_MEMBERS = [
    ".saipen/evidence/t1437-audio/snapshot_local_data.db",
    ".saipen/evidence/t1437-audio/snapshot_local_data.db-wal",
    ".saipen/evidence/t1437-audio/snapshot_local_data.db-shm",
    ".saipen/evidence/t1437-audio/snapshot_audio.db",
    ".saipen/evidence/t1437-audio/snapshot_audio.db-wal",
    ".saipen/evidence/t1437-audio/snapshot_audio.db-shm",
    ".saipen/evidence/t1462/gui_acceptance/data/audio.db",
    ".saipen/evidence/t1462/gui_acceptance/data/local_data_v15.db",
    ".saipen/evidence/t1462/gui_acceptance/data/local_data_v15.db-wal",
    ".saipen/evidence/t1462/gui_acceptance/data/local_data_v15.db-shm",
    ".saipen/evidence/t1462/gui_acceptance/data/problip.db",
    ".saipen/evidence/t1462/gui_acceptance/data/problip.db-wal",
    ".saipen/evidence/t1462/gui_acceptance/data/problip.db-shm",
]


def _fixture_root(tmp_path, *, entries=("private/operator.db",),
                  patterns=("private/**/*.db",),
                  required=("docs/required.md",),
                  receipt=("docs/required.md",),
                  classification_document=None,
                  write_exclude=True,
                  write_contract=True):
    root = tmp_path / "root"
    (root / ".saipen" / "evidence" / "t1524").mkdir(parents=True)
    (root / ".audapack").mkdir()
    payload = classification_document
    if payload is None:
        payload = {
            "schema": 1,
            "entries": [
                {"path": path, "kind": "synthetic-private",
                 "exclude_from_audit_export": True, "preserve": True}
                for path in entries
            ],
        }
    (root / ".saipen" / "PRIVACY_CLASSIFICATION.json").write_text(
        json.dumps(payload) if not isinstance(payload, str) else payload,
        encoding="utf-8")
    if write_exclude:
        (root / ".saipen" / "AUDAPACK_EXCLUDE.txt").write_text(
            "# synthetic contract\n" + "\n".join(patterns) + "\n",
            encoding="utf-8")
    if write_contract:
        (root / ".audapack" / "audit.json").write_text(json.dumps({
            "schema_version": 1,
            "evidence_contracts": [
                {"name": "synthetic", "version": 1,
                 "paths": list(required)},
            ],
        }), encoding="utf-8")
    (root / ".saipen" / "evidence" / "t1524" / "DELTA_RECEIPT.json").write_text(
        json.dumps({"required": list(receipt)}), encoding="utf-8")
    return root


def _archive(tmp_path, members):
    archive = tmp_path / "archive.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        for name, body in members:
            bundle.writestr(name, body)
    return archive


def _problems(tmp_path, members, **contract_kwargs):
    root = _fixture_root(tmp_path, **contract_kwargs)
    contract = privacy.load_rules(root)
    assert contract.problems == ()
    return privacy.archive_problems(
        _archive(tmp_path, members), contract, contract.receipt_path)


@pytest.mark.skipif(not LEGACY_POLICY.is_file(),
                    reason="retired legacy SAIPEN privacy classification is absent")
def test_the_real_tree_satisfies_the_privacy_rules():
    contract = privacy.load_rules(privacy.REPO_ROOT)
    assert contract.problems == ()
    candidates = privacy.scan_candidates(privacy.REPO_ROOT)
    assert candidates, "the scanner must see the evidence payloads"
    assert privacy.rule_problems(contract, candidates) == []


@pytest.mark.skipif(not LEGACY_POLICY.is_file(),
                    reason="retired legacy SAIPEN privacy classification is absent")
def test_all_thirteen_historical_evidence_members_are_classified():
    contract = privacy.load_rules(privacy.REPO_ROOT)
    by_path = {entry["path"]: entry for entry in contract.entries}
    for path in EVIDENCE_MEMBERS:
        assert path in by_path, path
        entry = by_path[path]
        assert entry["exclude_from_audit_export"] is True
        assert entry["preserve"] is True
    for path in EVIDENCE_MEMBERS[:6]:
        assert "operator" in by_path[path]["kind"]
    for path in EVIDENCE_MEMBERS[6:]:
        assert by_path[path].get("provenance") == \
            "synthetic-gui-acceptance-fixture"


def test_every_classified_path_is_covered_by_an_exclude_pattern():
    contract = privacy.load_rules(privacy.REPO_ROOT)
    uncovered = []
    for entry in contract.entries:
        if not any(glob_matches(pattern, entry["path"])
                   for _raw, pattern in contract.patterns):
            uncovered.append(entry["path"])
    assert uncovered == []


@pytest.mark.parametrize("name, private_hit", [
    ("private/operator.db", True),
    ("PRIVATE/OPERATOR.DB", True),
    ("./private/operator.db", False),
    ("private//operator.db", False),
    ("x/../private/operator.db", False),
    ("private/./operator.db", False),
    ("/private/operator.db", False),
    ("C:/private/operator.db", False),
    ("private/operator.db.", False),
    ("private/operator.db ", False),
])
def test_every_identity_spelling_is_either_matched_or_refused(
        tmp_path, name, private_hit):
    problems, _members, hits, _missing = _problems(
        tmp_path, [(name, b"x")], receipt=())
    if private_hit:
        assert hits == [name]
        assert any("private payload is a member" in problem
                   for problem in problems)
    else:
        assert hits == []
        assert problems, f"{name!r} was accepted as a clean member"
        assert any("canonical identity" in problem
                   or "Windows-equivalent" in problem
                   for problem in problems), problems


def test_zero_directory_globstar_matches_a_direct_child(tmp_path):
    problems, _members, hits, _missing = _problems(
        tmp_path, [("private/a.db", b"x")], receipt=())
    assert hits == ["private/a.db"]
    assert any("private payload is a member" in problem
               for problem in problems)


def test_nested_globstar_and_directory_exclusion(tmp_path):
    problems, _members, hits, _missing = _problems(
        tmp_path,
        [("private/audio/capture.wav", b"x"),
         ("private/nested/audio/deeper/capture.wav", b"x")],
        patterns=("private/**/audio/**",), receipt=())
    assert len(hits) == 2
    assert len([p for p in problems if "private payload" in p]) == 2


def test_duplicate_members_are_refused(tmp_path):
    archive = tmp_path / "duplicate.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("docs/required.md", b"one")
        bundle.writestr("docs/required.md", b"two")
    root = _fixture_root(tmp_path, receipt=())
    problems = privacy.archive_problems(
        archive, privacy.load_rules(root), root / ".saipen" / "evidence" /
        "t1524" / "DELTA_RECEIPT.json")[0]
    assert any("duplicate or Windows-equivalent" in problem
               for problem in problems)


def test_windows_equivalent_members_are_refused(tmp_path):
    problems = _problems(
        tmp_path,
        [("docs/required.md", b"one"), ("docs/REQUIRED.md", b"two")],
        required=(), receipt=())[0]
    assert any("duplicate or Windows-equivalent" in problem
               for problem in problems)


def test_malformed_archive_is_refused(tmp_path):
    archive = tmp_path / "not-a-zip.zip"
    archive.write_bytes(b"not a zip")
    root = _fixture_root(tmp_path)
    problems = privacy.archive_problems(
        archive, privacy.load_rules(root),
        root / ".saipen" / "evidence" / "t1524" / "DELTA_RECEIPT.json")[0]
    assert any("not a readable ZIP" in problem for problem in problems)


def test_ambiguous_receipt_path_is_refused(tmp_path):
    root = _fixture_root(tmp_path)
    receipt = root / "custom_receipt.json"
    receipt.write_text(json.dumps({"required": [
        "./docs/required.md", "docs/../required.md"]}), encoding="utf-8")
    archive = _archive(tmp_path, [("docs/required.md", b"x")])
    problems = privacy.archive_problems(
        archive, privacy.load_rules(root), receipt)[0]
    assert len([p for p in problems if "canonical identity" in p]) == 2


def test_receipt_membership_is_case_insensitive(tmp_path):
    root = _fixture_root(tmp_path)
    receipt = root / "custom_receipt.json"
    receipt.write_text(json.dumps({"required": ["DOCS/REQUIRED.MD"]}),
                       encoding="utf-8")
    archive = _archive(tmp_path, [("docs/required.md", b"x")])
    problems = privacy.archive_problems(
        archive, privacy.load_rules(root), receipt)[0]
    assert problems == []


def test_receipt_shape_problems_are_named(tmp_path):
    root = _fixture_root(tmp_path)
    archive = _archive(tmp_path, [("docs/required.md", b"x")])
    for payload in ({}, {"items": 5}, {"items": [{"value": "x"}]},
                    {"required": ""}):
        receipt = root / "custom_receipt.json"
        receipt.write_text(json.dumps(payload), encoding="utf-8")
        problems = privacy.archive_problems(
            archive, privacy.load_rules(root), receipt)[0]
        assert problems, payload


def test_malformed_and_missing_contracts_are_refused(tmp_path):
    root = _fixture_root(tmp_path, classification_document="{not json")
    contract = privacy.load_rules(root)
    assert any("malformed privacy classification" in problem
               for problem in contract.problems)

    root = _fixture_root(tmp_path / "missing", write_exclude=False,
                         write_contract=False)
    contract = privacy.load_rules(root)
    assert any("exclude contract is missing" in problem
               for problem in contract.problems)
    assert any("project audit contract is missing" in problem
               for problem in contract.problems)


def test_upper_case_database_suffix_is_scanned(tmp_path):
    root = _fixture_root(tmp_path)
    data = root / ".saipen" / "evidence" / "capture"
    data.mkdir()
    (data / "OPERATOR.DB").write_bytes(b"x")
    candidates = privacy.scan_candidates(root)
    assert ".saipen/evidence/capture/OPERATOR.DB" in candidates


def test_project_contract_required_documents_are_enforced(tmp_path):
    root = _fixture_root(
        tmp_path, required=("docs/testing/Test-Cost-Report.md",),
        receipt=())
    contract = privacy.load_rules(root)
    assert contract.required_paths == ("docs/testing/Test-Cost-Report.md",)
    archive = _archive(tmp_path, [("src/main.py", b"x")])
    problems = privacy.archive_problems(
        archive, contract, contract.receipt_path)[0]
    assert any("required paths missing" in problem for problem in problems)


def test_a_required_path_that_is_private_is_a_policy_conflict(tmp_path):
    root = _fixture_root(
        tmp_path, entries=("private/operator.db",),
        patterns=("private/**/*.db",),
        required=("private/operator.db",), receipt=())
    contract = privacy.load_rules(root)
    archive = _archive(tmp_path, [("private/operator.db", b"x")])
    problems = privacy.archive_problems(
        archive, contract, contract.receipt_path)[0]
    assert any("policy conflict" in problem for problem in problems)


def test_root_scoped_contracts_do_not_mix(tmp_path):
    root_a = _fixture_root(tmp_path / "a", patterns=("private/**/*.db",))
    root_b = _fixture_root(tmp_path / "b", patterns=("other/**",))
    contract_a = privacy.load_rules(root_a)
    contract_b = privacy.load_rules(root_b)
    assert [raw for raw, _regex in contract_a.patterns] == ["private/**/*.db"]
    assert [raw for raw, _regex in contract_b.patterns] == ["other/**"]

    external = root_b / ".saipen" / "evidence" / "t1524" / "DELTA_RECEIPT.json"
    mixed = privacy.load_rules(root_a, receipt=external)
    assert any("does not belong to the selected root" in problem
               for problem in mixed.problems)
    archive = _archive(tmp_path, [("docs/required.md", b"x")])
    problems = privacy.archive_problems(archive, contract_a, external)[0]
    assert any("does not belong to the contract root" in problem
               for problem in problems)


def test_a_clean_archive_and_complete_receipt_pass(tmp_path):
    root = _fixture_root(tmp_path, entries=(), patterns=())
    contract = privacy.load_rules(root)
    archive = _archive(tmp_path, [
        ("src/fastprompter/main.py", b"source"),
        ("docs/required.md", b"report"),
    ])
    problems, _members, _private, missing = privacy.archive_problems(
        archive, contract, contract.receipt_path)
    assert problems == []
    assert missing == []


def test_the_diagnostic_contains_no_private_paths(tmp_path):
    root = _fixture_root(
        tmp_path,
        entries=(".saipen/evidence/secret.db", ".saipen/evidence/sound.wav"),
        patterns=(".saipen/evidence/**",), receipt=())
    contract = privacy.load_rules(root)
    archive = _archive(tmp_path, [(
        ".saipen/evidence/secret.db", b"x")])
    problems, members, hits, missing = privacy.archive_problems(
        archive, contract, contract.receipt_path)
    out = tmp_path / "diag.json"
    privacy.write_diagnostic(out, contract=contract,
                             candidates=["x"], archive=archive,
                             members=members, private_hits=hits,
                             missing=missing)
    text = out.read_text(encoding="utf-8")
    data = json.loads(text)
    assert "secret.db" not in text and "sound.wav" not in text
    assert data["classification"]["by_category"] == {
        "synthetic-private": 2}
    assert data["archive"]["private_member_hits"] == 1
    assert problems  # the archive really is refused


# --- hierarchy, entry kind and payload controls (T-1539 wave A, V7) --------

def test_a_file_cannot_also_be_a_parent_directory(tmp_path):
    problems = _problems(
        tmp_path,
        [("folder", b"file"), ("folder/child.txt", b"child")],
        receipt=())[0]
    assert any("file/directory identity collision" in problem
               for problem in problems), problems


def test_an_explicit_directory_cannot_also_be_a_file(tmp_path):
    problems = _problems(tmp_path, [("a/", b""), ("a", b"file")],
                         receipt=())[0]
    assert any("file/directory identity collision" in problem
               for problem in problems), problems


def test_a_directory_case_alias_is_refused(tmp_path):
    problems = _problems(
        tmp_path,
        [("Folder/a.txt", b"a"), ("folder/b.txt", b"b")],
        receipt=())[0]
    assert any("directory case/Unicode alias" in problem
               for problem in problems), problems


def test_an_identically_spelled_parent_is_ordinary_sharing(tmp_path):
    problems = _problems(
        tmp_path,
        [("folder/a.txt", b"a"), ("folder/b.txt", b"b")],
        receipt=())[0]
    assert not any("alias" in problem or "collision" in problem
                   for problem in problems), problems


def test_an_explicit_directory_plus_its_child_is_valid(tmp_path):
    problems = _problems(
        tmp_path,
        [("folder/", b""), ("folder/child.txt", b"child")],
        receipt=())[0]
    assert not any("alias" in problem or "collision" in problem
                   for problem in problems), problems


def test_repeated_explicit_directory_entries_are_idempotent(tmp_path):
    archive = tmp_path / "repeated-dir.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("folder/", b"")
        bundle.writestr("folder/", b"")
        bundle.writestr("folder/child.txt", b"child")
    root = _fixture_root(tmp_path, receipt=())
    problems = privacy.archive_problems(
        archive, privacy.load_rules(root),
        root / ".saipen" / "evidence" / "t1524" / "DELTA_RECEIPT.json")[0]
    assert not any("alias" in problem or "collision" in problem
                   for problem in problems), problems


def _special_member(name, *, create_system=3, external_attr=0,
                    flag_bits=0, compress_type=zipfile.ZIP_DEFLATED):
    info = zipfile.ZipInfo(name)
    info.create_system = create_system
    info.external_attr = external_attr
    info.flag_bits = flag_bits
    info.compress_type = compress_type
    return info


def test_a_symlink_member_is_refused(tmp_path):
    archive = tmp_path / "symlink.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(_special_member(
            "link", external_attr=(stat.S_IFLNK | 0o777) << 16),
            b"../outside")
    root = _fixture_root(tmp_path, receipt=())
    problems = privacy.archive_problems(
        archive, privacy.load_rules(root),
        root / ".saipen" / "evidence" / "t1524" / "DELTA_RECEIPT.json")[0]
    assert any("symlink" in problem for problem in problems), problems


def test_a_special_file_member_is_refused(tmp_path):
    archive = tmp_path / "special.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(_special_member(
            "device", external_attr=(stat.S_IFCHR | 0o600) << 16), b"x")
    root = _fixture_root(tmp_path, receipt=())
    problems = privacy.archive_problems(
        archive, privacy.load_rules(root),
        root / ".saipen" / "evidence" / "t1524" / "DELTA_RECEIPT.json")[0]
    assert any("special file" in problem for problem in problems), problems


def test_windows_reparse_metadata_is_refused(tmp_path):
    archive = tmp_path / "reparse.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(_special_member(
            "junction", create_system=0, external_attr=0x400), b"x")
    root = _fixture_root(tmp_path, receipt=())
    problems = privacy.archive_problems(
        archive, privacy.load_rules(root),
        root / ".saipen" / "evidence" / "t1524" / "DELTA_RECEIPT.json")[0]
    assert any("reparse" in problem for problem in problems), problems


def test_an_encrypted_member_is_refused(tmp_path):
    archive = tmp_path / "encrypted.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("secret", b"x")
    # zipfile clears the encryption flag while writing a synthetic entry, so
    # set it in both headers the way an actually encrypted archive carries it.
    data = bytearray(archive.read_bytes())
    for signature, flag_offset in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        start = data.index(signature)
        data[start + flag_offset:start + flag_offset + 2] = b"\x01\x00"
    archive.write_bytes(bytes(data))
    root = _fixture_root(tmp_path, receipt=())
    problems = privacy.archive_problems(
        archive, privacy.load_rules(root),
        root / ".saipen" / "evidence" / "t1524" / "DELTA_RECEIPT.json")[0]
    assert any("encrypted" in problem for problem in problems), problems


def test_an_unsupported_compression_method_is_refused(tmp_path):
    archive = tmp_path / "bzip2.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(_special_member(
            "payload", compress_type=zipfile.ZIP_BZIP2), b"x" * 64)
    root = _fixture_root(tmp_path, receipt=())
    problems = privacy.archive_problems(
        archive, privacy.load_rules(root),
        root / ".saipen" / "evidence" / "t1524" / "DELTA_RECEIPT.json")[0]
    assert any("unsupported compression" in problem
               for problem in problems), problems


def test_a_local_header_name_mismatch_is_refused_in_deep_mode(tmp_path):
    archive = tmp_path / "mismatch.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("docs/aaaa.md", b"payload")
    data = bytearray(archive.read_bytes())
    marker = b"PK\x03\x04"
    offset = data.index(marker)
    name_offset = offset + 30
    assert data[name_offset:name_offset + 12] == b"docs/aaaa.md"
    data[name_offset:name_offset + 12] = b"docs/bbbb.md"
    archive.write_bytes(bytes(data))
    root = _fixture_root(tmp_path, receipt=())
    contract = privacy.load_rules(root)
    shallow = privacy.archive_problems(
        archive, contract, contract.receipt_path)[0]
    deep = privacy.archive_problems(
        archive, contract, contract.receipt_path, deep=True)[0]
    assert not any("local header" in problem for problem in shallow)
    assert any("local header" in problem for problem in deep), deep


def test_nested_containers_and_unlisted_audio_are_refused(tmp_path):
    root = _fixture_root(tmp_path, receipt=())
    (root / "sounds-redistributable.manifest").write_text(
        "allowed.wav\n", encoding="utf-8")
    archive = _archive(tmp_path, [
        ("src/fastprompter/sound/allowed.wav", b"public"),
        ("src/fastprompter/sound/private.mp3", b"private"),
        ("src/fastprompter/sound/info.txt", b"public note"),
        ("src/fastprompter/sound/extra.bin", b"stray"),
        ("src/fastprompter/sound.zip", b"container"),
        (".saipen/evidence/t1/sound.zip", b"container"),
    ])
    contract = privacy.load_rules(root)
    problems = privacy.archive_problems(
        archive, contract, contract.receipt_path)[0]
    assert any("nested container" in problem for problem in problems)
    assert any("outside the public allowlist" in problem
               for problem in problems)
    assert any("non-audio payload" in problem for problem in problems)


def test_a_nul_in_a_member_name_has_no_identity():
    # zipfile truncates a written name at NUL, so the identity policy is the
    # only layer that can reject a crafted central directory carrying it.
    assert privacy.identity_problems("bad\x00name.txt")


@pytest.mark.parametrize("name", [
    "bad\x01name.txt",
    "CON",
    "aux.txt",
    "file:stream.txt",
])
def test_control_character_and_windows_aliases_are_refused(tmp_path, name):
    problems = _problems(tmp_path, [(name, b"x")], receipt=())[0]
    assert any("canonical identity" in problem for problem in problems), problems
