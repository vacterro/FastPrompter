"""Hold an audit export to the project's privacy and receipt contracts.

Two questions, kept separate:

1. PRIVACY: every private payload candidate in the tree is classified and
   covered by ``.saipen/AUDAPACK_EXCLUDE.txt``; a built archive contains NO
   member that matches a private rule.
2. RECEIPT: every path a DELTA_RECEIPT names -- and every path the project's
   own ``.audapack/audit.json`` contract declares -- is actually a member of
   the archive, under ONE canonical member identity.

Canonical identity lives in ``tools/path_identity.py`` and is shared with the
release-staging gate.  A raw ZIP name is never compared as-is: ``./x``,
``x//y``, ``x/../y``, ``PRIVATE/OPERATOR.DB`` and friends have no safe
identity, and an archive that carries one is refused before any rule is
evaluated.  Matching a private rule is case-insensitive on the Windows
equivalence key, because extraction collapses the spellings.

The classification never reads private payload contents. Classification is
provenance: operator database/audio snapshots and recovery payloads are
private; GUI-acceptance fixtures under an evidence run are synthetic but are
still excluded from ordinary exports because they add no audit value and
cannot be proven clean without opening them.

Usage:
    python tools/audit_privacy_membership.py
    python tools/audit_privacy_membership.py --archive export.zip
    python tools/audit_privacy_membership.py --archive export.zip --json
    python tools/audit_privacy_membership.py --root <tree> --archive export.zip
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import stat
import time
import zipfile
from dataclasses import dataclass

try:
    from path_identity import (
        UnsupportedGlob,
        canonical_identity,
        comparison_key,
        compile_glob,
        glob_matches,
        identity_problems,
        namespace_problems,
    )
except ImportError:  # imported as a package module from a test or tool
    from tools.path_identity import (  # type: ignore[no-redef]
        UnsupportedGlob,
        canonical_identity,
        comparison_key,
        compile_glob,
        glob_matches,
        identity_problems,
        namespace_problems,
    )

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

PRIVATE_SUFFIXES = (".db", ".db-wal", ".db-shm", ".db.bak", ".sqlite",
                    ".sqlite3", ".mp3", ".wav")
PRIVATE_NAME_RE = re.compile(r"(^|/)improve_status\w*\.json$", re.IGNORECASE)
SKIP_PARTS = {"basetemp", "__pycache__", ".pytest_cache", "node_modules"}
RECEIPT_KEYS = ("items", "changed_paths", "required")
AUDIO_SUFFIXES = (".wav", ".mp3", ".ogg", ".flac")
CONTAINER_SUFFIXES = (".zip", ".7z", ".rar", ".tar", ".gz", ".xz", ".bz2")
SOUND_DIR = "src/fastprompter/sound/"
SENSITIVE_CONTAINER_PREFIXES = (".saipen/evidence/",
                               ".saipen/extensions/",
                               "src/fastprompter/")
MAX_MEMBERS = 200_000
MAX_MEMBER_BYTES = 8 * 1024 ** 3
MAX_TOTAL_UNCOMPRESSED = 64 * 1024 ** 3
MAX_COMPRESSION_RATIO = 10_000


@dataclass(frozen=True)
class Contract:
    """The rules and required paths that belong to ONE project root."""

    root: pathlib.Path
    classification_path: pathlib.Path
    exclude_path: pathlib.Path
    receipt_path: pathlib.Path
    audit_contract_path: pathlib.Path
    entries: tuple[dict, ...]
    patterns: tuple[tuple[str, re.Pattern[str]], ...]
    required_paths: tuple[str, ...]
    problems: tuple[str, ...]


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    """Compatibility alias: the tested glob language, not a per-char convert."""
    return compile_glob(pattern)


def _load_classification(path: pathlib.Path) -> tuple[list[dict], list[str]]:
    entries: list[dict] = []
    problems: list[str] = []
    if not path.is_file():
        return entries, [f"privacy classification is missing: {path}"]
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return entries, [f"malformed privacy classification (JSON): {path}"]
    if not isinstance(document, dict):
        return entries, [f"malformed privacy classification (not an object): {path}"]
    raw_entries = document.get("entries")
    if not isinstance(raw_entries, list):
        return entries, [
            f"malformed privacy classification (entries is not a list): {path}"]
    seen: dict[str, str] = {}
    for index, entry in enumerate(raw_entries):
        if not isinstance(entry, dict):
            problems.append(f"classification entry {index} is not an object")
            continue
        rel = entry.get("path")
        if not isinstance(rel, str) or not rel:
            problems.append(f"classification entry {index} has no path")
            continue
        bad = identity_problems(rel)
        if bad:
            problems.append(
                f"classification entry {index} has no canonical identity: "
                + "; ".join(bad))
            continue
        key = comparison_key(rel)
        if key in seen:
            problems.append(
                f"classification path is duplicated under one identity: {rel}")
            continue
        seen[key] = rel
        if entry.get("exclude_from_audit_export") is not True:
            problems.append(f"{rel}: not excluded from audit exports")
        if entry.get("preserve") is not True:
            problems.append(f"{rel}: not marked for local preservation")
        entries.append(entry)
    return entries, problems


def _load_patterns(path: pathlib.Path) -> tuple[list[tuple[str, re.Pattern[str]]],
                                               list[str]]:
    patterns: list[tuple[str, re.Pattern[str]]] = []
    problems: list[str] = []
    if not path.is_file():
        return patterns, [f"audit exclude contract is missing: {path}"]
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return patterns, [f"audit exclude contract is unreadable: {path}"]
    for number, line in enumerate(lines, 1):
        pattern = line.strip()
        if not pattern or pattern.startswith("#"):
            continue
        try:
            patterns.append((pattern, compile_glob(pattern)))
        except UnsupportedGlob as exc:
            problems.append(
                f"unsupported exclude pattern on line {number}: {exc}")
    return patterns, problems


def _load_required_paths(path: pathlib.Path) -> tuple[list[str], list[str]]:
    """The project's own audit contract names required public evidence."""
    paths: list[str] = []
    problems: list[str] = []
    if not path.is_file():
        return paths, [f"project audit contract is missing: {path}"]
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return paths, [f"malformed project audit contract (JSON): {path}"]
    if not isinstance(document, dict):
        return paths, [f"malformed project audit contract: {path}"]
    contracts = document.get("evidence_contracts")
    if not isinstance(contracts, list):
        return paths, [
            f"malformed project audit contract (evidence_contracts): {path}"]
    for index, contract in enumerate(contracts):
        if not isinstance(contract, dict):
            problems.append(
                f"project audit contract {index} is not an object")
            continue
        declared = contract.get("paths")
        if not isinstance(declared, list):
            problems.append(f"project audit contract {index} has no paths list")
            continue
        for item in declared:
            if not isinstance(item, str) or not item:
                problems.append(
                    f"project audit contract {index} names an invalid path")
                continue
            bad = identity_problems(item)
            if bad:
                problems.append(
                    "project audit contract path has no canonical identity: "
                    + "; ".join(bad))
                continue
            paths.append(item)
    unique: list[str] = []
    seen: set[str] = set()
    for item in paths:
        key = comparison_key(item)
        if key not in seen:
            seen.add(key)
            unique.append(item)
    return unique, problems


def load_rules(root: pathlib.Path | str = REPO_ROOT,
               receipt: pathlib.Path | str | None = None) -> Contract:
    """Load every rule that belongs to ``root``; no path leaks across roots."""
    root = pathlib.Path(root).resolve()
    classification_path = root / ".saipen" / "PRIVACY_CLASSIFICATION.json"
    exclude_path = root / ".saipen" / "AUDAPACK_EXCLUDE.txt"
    audit_contract_path = root / ".audapack" / "audit.json"
    default_receipt = root / ".saipen" / "evidence" / "t1524" / "DELTA_RECEIPT.json"
    problems: list[str] = []

    entries, entry_problems = _load_classification(classification_path)
    patterns, pattern_problems = _load_patterns(exclude_path)
    required_paths, contract_problems = _load_required_paths(audit_contract_path)
    problems.extend(entry_problems)
    problems.extend(pattern_problems)
    problems.extend(contract_problems)

    if receipt is None:
        receipt_path = default_receipt
    else:
        receipt_path = pathlib.Path(receipt)
        if not receipt_path.is_absolute():
            receipt_path = root / receipt_path
        receipt_path = receipt_path.resolve()
        try:
            receipt_path.relative_to(root)
        except ValueError:
            problems.append(
                "explicit receipt does not belong to the selected root: "
                f"{receipt_path}")
            receipt_path = default_receipt

    return Contract(
        root=root,
        classification_path=classification_path,
        exclude_path=exclude_path,
        receipt_path=receipt_path,
        audit_contract_path=audit_contract_path,
        entries=tuple(entries),
        patterns=tuple(patterns),
        required_paths=tuple(required_paths),
        problems=tuple(problems),
    )


def _is_private_name(name: str) -> bool:
    lowered = name.casefold()
    return (lowered.endswith(PRIVATE_SUFFIXES)
            or PRIVATE_NAME_RE.search(name) is not None)


def scan_candidates(root: pathlib.Path) -> list[str]:
    """Private payload candidates the exporter must know about.

    Evidence fixtures may legitimately contain copies of the SHIPPED sound
    assets; those are redistribution material, not private audio. Operator
    audio only lives under recovery. Evidence is therefore scanned for
    database/status payloads and opaque archive containers; recovery for
    databases, audio, status and containers. Suffix matching is
    case-insensitive: ``operator.DB`` is the same file as ``operator.db`` and
    must not slip past the scanner.
    """
    found: list[str] = []

    def add(rel: str) -> None:
        if rel not in found:
            found.append(rel)

    def private_member(rel: str, name: str, *, audio: bool) -> bool:
        lowered = name.casefold()
        if lowered.endswith(CONTAINER_SUFFIXES):
            return True
        if PRIVATE_NAME_RE.search(rel):
            return True
        if audio:
            return _is_private_name(name)
        return _is_private_name(name) and not lowered.endswith(
            (".mp3", ".wav"))

    evidence = root / ".saipen" / "evidence"
    for base, dirs, names in os.walk(evidence):
        dirs[:] = [name for name in dirs if name not in SKIP_PARTS]
        for name in names:
            rel = (pathlib.Path(base) / name).relative_to(root).as_posix()
            if private_member(rel, name, audio=False):
                add(rel)
    recovery = root / ".saipen" / "recovery"
    for base, dirs, names in os.walk(recovery):
        dirs[:] = [name for name in dirs if name not in SKIP_PARTS]
        for name in names:
            rel = (pathlib.Path(base) / name).relative_to(root).as_posix()
            if private_member(rel, name, audio=True):
                add(rel)
    extensions = root / ".saipen" / "extensions"
    for base, dirs, names in os.walk(extensions):
        dirs[:] = [name for name in dirs if name not in SKIP_PARTS]
        for name in names:
            rel = (pathlib.Path(base) / name).relative_to(root).as_posix()
            if private_member(rel, name, audio=True):
                add(rel)
    source_container = root / "src" / "fastprompter" / "sound.zip"
    if source_container.is_file():
        add("src/fastprompter/sound.zip")
    return sorted(found)


def _matches_private(path: str, contract: Contract) -> bool:
    key = comparison_key(path)
    for entry in contract.entries:
        if comparison_key(entry["path"]) == key:
            return True
    return any(glob_matches(pattern, path)
               for _raw, pattern in contract.patterns)


def rule_problems(contract: Contract, candidates: list[str]) -> list[str]:
    problems: list[str] = []
    classified: dict[str, str] = {}
    for entry in contract.entries:
        rel = entry["path"]
        key = comparison_key(rel)
        classified[key] = rel
        if not any(glob_matches(pattern, rel)
                   for _raw, pattern in contract.patterns):
            problems.append(f"{rel}: no AUDAPACK_EXCLUDE pattern covers it")
    for required in contract.required_paths:
        if _matches_private(required, contract):
            problems.append(
                "required path is privacy-classified; policy conflict: "
                f"{required}")
    for path in candidates:
        bad = identity_problems(path)
        if bad:
            problems.append(
                "private candidate has no canonical identity: "
                + "; ".join(bad))
            continue
        if comparison_key(path) in classified:
            continue
        if any(glob_matches(pattern, path)
               for _raw, pattern in contract.patterns):
            continue
        problems.append(
            f"{path}: private candidate is neither classified nor excluded")
    return problems


def _receipt_paths(declared: dict) -> tuple[list[str], list[str]]:
    """Every path a receipt names, whatever its section, with shape problems.

    DELTA_RECEIPT writes ``changed_paths``; other receipts use ``items`` or a
    bare ``required`` list. Reading only one key silently skipped the whole
    membership check, which is how two named documents went missing from an
    archive while the validator reported OK.
    """
    paths: list[str] = []
    problems: list[str] = []
    present = [key for key in RECEIPT_KEYS if key in declared]
    if not present:
        problems.append(
            "receipt names no path section (items/changed_paths/required)")
    for key in present:
        value = declared[key]
        if isinstance(value, str):
            if value:
                paths.append(value)
            else:
                problems.append(f"receipt section {key} names an empty path")
            continue
        if not isinstance(value, list):
            problems.append(f"receipt section {key} is not a list or string")
            continue
        for index, item in enumerate(value):
            if isinstance(item, str):
                if item:
                    paths.append(item)
                else:
                    problems.append(
                        f"receipt {key}[{index}] names an empty path")
                continue
            if isinstance(item, dict):
                path = next((item.get(name) for name in ("path", "file", "rel")
                             if isinstance(item.get(name), str)
                             and item.get(name)), None)
                if path is None:
                    problems.append(
                        f"receipt {key}[{index}] has no usable path field")
                else:
                    paths.append(path)
                continue
            problems.append(
                f"receipt {key}[{index}] is neither a path nor an object")
    return sorted(dict.fromkeys(paths)), problems


def _member_metadata_problems(info: zipfile.ZipInfo) -> list[str]:
    """Entry kinds a safe extractor must not meet, named from metadata only.

    The central directory carries the Unix mode and the Windows attribute
    word.  A symlink or a reparse point can redirect a later member outside
    the extraction root; a device/fifo entry cannot be materialised as a
    ordinary file at all.  Encrypted or compressed with an unsupported
    method, the body cannot be verified, so the archive is refused here
    rather than handed to an extractor that guesses.
    """
    problems: list[str] = []
    raw = info.filename
    if info.flag_bits & 0x1 or info.flag_bits & 0x40:
        problems.append(f"archive member is encrypted: {raw!r}")
    if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
        problems.append(
            "archive member uses unsupported compression "
            f"{info.compress_type}: {raw!r}")
    mode = (info.external_attr >> 16) & 0xFFFF
    kind = stat.S_IFMT(mode)
    if kind == stat.S_IFLNK:
        problems.append(f"archive member is a symlink: {raw!r}")
    elif kind not in (0, stat.S_IFREG, stat.S_IFDIR):
        problems.append(f"archive member is a special file: {raw!r}")
    if info.external_attr & 0x400:
        problems.append(
            f"archive member carries Windows reparse metadata: {raw!r}")
    if info.file_size > MAX_MEMBER_BYTES:
        problems.append(
            f"archive member exceeds the single-member limit: {raw!r} "
            f"({info.file_size} bytes)")
    if (info.compress_size > 0 and info.file_size > 10 * 1024 * 1024
            and info.file_size // info.compress_size > MAX_COMPRESSION_RATIO):
        problems.append(
            f"archive member has an implausible compression ratio: {raw!r}")
    return problems


def _deep_member_problems(bundle: zipfile.ZipFile,
                          infos: list[zipfile.ZipInfo]) -> list[str]:
    """Local-header identity and CRC evidence, never a central scan alone."""
    problems: list[str] = []
    for info in infos:
        if info.is_dir():
            continue
        if info.flag_bits & 0x61:
            continue
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            continue
        try:
            with bundle.open(info):
                pass
        except Exception as exc:                        # noqa: BLE001
            problems.append(
                "archive member local header is unusable: "
                f"{info.filename!r}: {type(exc).__name__}: {exc}")
    try:
        bad = bundle.testzip()
    except Exception as exc:                            # noqa: BLE001
        problems.append(
            f"archive body verification failed: {type(exc).__name__}: {exc}")
        return problems
    if bad is not None:
        problems.append(f"archive member fails its CRC check: {bad!r}")
    return problems


def _archive_members(bundle: zipfile.ZipFile, deep: bool = False
                     ) -> tuple[list[str], list[str]]:
    """Canonical file members and every identity problem the archive carries.

    A flat set of file names is not a namespace.  Files and directories are
    tracked together: an explicit ``a/`` entry, an implicit ``a`` created by
    ``a/child``, and a regular file ``a`` all describe one name, and a
    Windows extraction cannot give that name two kinds.  Directory spelling
    aliases are refused for the same reason: ``Folder/a`` and ``folder/b``
    are one directory on Windows and two elsewhere.  Several children under
    ONE identical parent spelling are ordinary sharing and stay accepted.
    """
    problems: list[str] = []
    members: list[str] = []
    entries: list[tuple[str, bool]] = []
    infos = bundle.infolist()
    if len(infos) > MAX_MEMBERS:
        problems.append(
            f"archive has too many members: {len(infos)} > {MAX_MEMBERS}")
    total_uncompressed = 0
    for info in infos:
        raw = info.filename
        if raw != info.orig_filename:
            problems.append(
                "archive member has two central-directory spellings: "
                f"{info.orig_filename!r} and {raw!r}")
        problems.extend(_member_metadata_problems(info))
        directory = raw.endswith("/")
        candidate = raw[:-1] if directory else raw
        bad = identity_problems(candidate)
        if bad:
            problems.append(
                f"archive member has no canonical identity: {raw!r}: "
                + "; ".join(bad))
            continue
        identity = canonical_identity(candidate)
        total_uncompressed += max(0, info.file_size)
        if directory:
            entries.append((identity, True))
            continue
        entries.append((identity, False))
        members.append(identity)
    if total_uncompressed > MAX_TOTAL_UNCOMPRESSED:
        problems.append(
            "archive declares too much uncompressed data: "
            f"{total_uncompressed} bytes")
    problems.extend(namespace_problems(entries))
    if deep:
        problems.extend(_deep_member_problems(bundle, infos))
    return members, problems


def _sound_allowlist(root: pathlib.Path) -> set[str] | None:
    """The 49 public sound names, or ``None`` when the project has none."""
    manifest = root / "sounds-redistributable.manifest"
    if not manifest.is_file():
        return None
    try:
        lines = manifest.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return set()
    names: set[str] = set()
    for line in lines:
        name = line.strip().replace("\\", "/")
        if name and not name.startswith("#"):
            names.add(name.casefold())
    return names


def _payload_membership_problems(
        members: list[str], root: pathlib.Path) -> tuple[list[str], dict]:
    """Nested containers and audio outside the public allowlist, counted.

    These are not path-identity problems; they are what a privacy-safe audit
    export must not carry.  Lists are bounded: the diagnostic carries counts
    and a small head, never 1,244 private names in chat.
    """
    problems: list[str] = []
    container_hits = [
        member for member in members
        if member.casefold().endswith(CONTAINER_SUFFIXES)
        and member.startswith(SENSITIVE_CONTAINER_PREFIXES)]
    if container_hits:
        problems.append(
            "nested container members are opaque and not allowed in an audit "
            f"export: {len(container_hits)} (first: "
            + ", ".join(container_hits[:3])
            + (" ..." if len(container_hits) > 3 else "") + ")")
    allowlist = _sound_allowlist(root)
    unauthorized: list[str] = []
    unexpected: list[str] = []
    for member in members:
        lowered = member.casefold()
        if not lowered.startswith(SOUND_DIR):
            continue
        relative = lowered[len(SOUND_DIR):]
        if lowered.endswith(AUDIO_SUFFIXES):
            if allowlist is not None and relative not in allowlist:
                unauthorized.append(member)
        elif not lowered.endswith((".py", ".txt", ".md")):
            unexpected.append(member)
    if unauthorized:
        problems.append(
            "shipped sound folder carries audio outside the public "
            f"allowlist: {len(unauthorized)} (first: "
            + ", ".join(unauthorized[:3])
            + (" ..." if len(unauthorized) > 3 else "") + ")")
    if unexpected:
        problems.append(
            "shipped sound folder carries non-audio payload: "
            + ", ".join(sorted(unexpected)[:5])
            + (" ..." if len(unexpected) > 5 else ""))
    counts = {
        "nested_container_members": len(container_hits),
        "unlisted_audio_members": len(unauthorized),
        "unexpected_sound_members": len(unexpected),
        "sound_allowlist_size": len(allowlist) if allowlist is not None else 0,
    }
    return problems, counts


def archive_problems(archive: pathlib.Path, contract: Contract,
                     receipt: pathlib.Path | None = None,
                     deep: bool = False) -> tuple[
                         list[str], list[str], list[str], list[str]]:
    """Validate one built archive against the contract rooted at its project."""
    problems: list[str] = []
    private_hits: list[str] = []
    missing: list[str] = []
    members: list[str] = []
    try:
        bundle = zipfile.ZipFile(archive)
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        return ([f"archive is not a readable ZIP: {type(exc).__name__}"],
                members, private_hits, missing)

    with bundle:
        members, member_problems = _archive_members(bundle, deep=deep)
        problems.extend(member_problems)
        payload_problems, _payload_counts = _payload_membership_problems(
            members, contract.root)
        problems.extend(payload_problems)

        for member in members:
            if _matches_private(member, contract):
                problems.append(f"private payload is a member: {member}")
                private_hits.append(member)

        member_keys = {comparison_key(member) for member in members}
        receipt_path = pathlib.Path(receipt) if receipt is not None \
            else contract.receipt_path
        if receipt is not None:
            if not receipt_path.is_absolute():
                receipt_path = contract.root / receipt_path
            receipt_path = receipt_path.resolve()
            try:
                receipt_path.relative_to(contract.root)
            except ValueError:
                problems.append(
                    "receipt does not belong to the contract root: "
                    f"{receipt_path}")
                receipt_path = contract.receipt_path
        receipt_paths: list[str] = []
        if not receipt_path.is_file():
            problems.append(f"DELTA_RECEIPT is missing: {receipt_path}")
        else:
            try:
                declared = json.loads(
                    receipt_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                declared = None
                problems.append(
                    f"DELTA_RECEIPT is malformed: {receipt_path}")
            if isinstance(declared, dict):
                receipt_paths, receipt_shape = _receipt_paths(declared)
                problems.extend(receipt_shape)
            elif declared is not None:
                receipt_paths = []
                problems.append("DELTA_RECEIPT is not a JSON object")
            else:
                receipt_paths = []
        required = list(receipt_paths)
        required.extend(contract.required_paths)
        for path in sorted(dict.fromkeys(required)):
            bad = identity_problems(path)
            if bad:
                problems.append(
                    "required path has no canonical identity: "
                    + "; ".join(bad))
                continue
            if _matches_private(path, contract):
                problems.append(
                    f"required path is privacy-classified; policy conflict: "
                    f"{path}")
                continue
            if comparison_key(path) not in member_keys:
                missing.append(path)
        if missing:
            problems.append(
                "required paths missing from the archive: "
                + ", ".join(sorted(missing)[:10])
                + (" ..." if len(missing) > 10 else ""))
    return problems, members, private_hits, missing


def write_diagnostic(path: pathlib.Path, *, contract: Contract,
                     candidates: list[str], archive=None, members=None,
                     private_hits=None, missing=None,
                     extra_counts: dict | None = None) -> None:
    """A privacy-safe inventory: categories and counts, never payload paths."""
    by_kind: dict[str, int] = {}
    for entry in contract.entries:
        kind = str(entry.get("kind") or "unclassified")
        by_kind[kind] = by_kind.get(kind, 0) + 1
    payload = {
        "schema": 2,
        "kind": "fastprompter-privacy-diagnostic",
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                       time.gmtime()),
        "classification": {
            "entries": len(contract.entries),
            "by_category": dict(sorted(by_kind.items())),
        },
        "exclude_patterns": len(contract.patterns),
        "contract_required_paths": len(contract.required_paths),
        "private_candidates": len(candidates),
        "archive": {
            "members": len(members) if members is not None else 0,
            "private_member_hits": len(private_hits or []),
            "required_paths_missing": len(missing or []),
        },
    }
    if extra_counts:
        payload["archive"].update(extra_counts)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=pathlib.Path, default=REPO_ROOT)
    parser.add_argument("--archive", type=pathlib.Path, default=None)
    parser.add_argument("--receipt", type=pathlib.Path, default=None)
    parser.add_argument("--write-diagnostic", type=pathlib.Path, default=None,
                        help="write a privacy-safe category/count inventory")
    parser.add_argument("--deep", action="store_true",
                        help="also verify every local header, body CRC and "
                             "the declared resource limits")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    contract = load_rules(args.root, args.receipt)
    candidates = scan_candidates(contract.root)
    problems = list(contract.problems)
    problems.extend(rule_problems(contract, candidates))
    result = {
        "root": str(contract.root),
        "classification_entries": len(contract.entries),
        "exclude_patterns": len(contract.patterns),
        "contract_required_paths": len(contract.required_paths),
        "private_candidates": len(candidates),
        "archive": None,
        "members": 0,
        "private_member_hits": 0,
        "receipt_paths_missing": 0,
        "deep_member_check": bool(args.deep),
        "extraction_safety": "NOT_CLAIMED",
        "problems": problems,
        "ok": False,
    }
    members, private_hits, missing = None, [], []
    extra_counts: dict = {}
    if args.archive is not None:
        archive_problems_list, members, private_hits, missing = \
            archive_problems(args.archive, contract, deep=args.deep)
        result["archive"] = str(args.archive)
        result["members"] = len(members)
        result["private_member_hits"] = len(private_hits)
        result["receipt_paths_missing"] = len(missing)
        result["problems"].extend(archive_problems_list)
        extra_counts["noncanonical_members"] = len([
            problem for problem in archive_problems_list
            if "canonical identity" in problem])
        extra_counts["member_collisions"] = len([
            problem for problem in archive_problems_list
            if "duplicate or Windows-equivalent" in problem])
        extra_counts["directory_aliases"] = len([
            problem for problem in archive_problems_list
            if "directory case/Unicode alias" in problem])
        extra_counts["file_directory_collisions"] = len([
            problem for problem in archive_problems_list
            if "file/directory identity collision" in problem])
        _payload_problems, payload_counts = _payload_membership_problems(
            members, contract.root)
        extra_counts.update(payload_counts)
    result["ok"] = not result["problems"]

    if args.write_diagnostic is not None:
        write_diagnostic(args.write_diagnostic, contract=contract,
                         candidates=candidates, archive=args.archive,
                         members=members, private_hits=private_hits,
                         missing=missing, extra_counts=extra_counts)

    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(f"root                    : {result['root']}")
        print(f"classification entries  : {result['classification_entries']}")
        print(f"exclude patterns        : {result['exclude_patterns']}")
        print(f"contract required paths : {result['contract_required_paths']}")
        print(f"private candidates      : {result['private_candidates']}")
        if result["archive"]:
            print(f"archive                 : {result['archive']} "
                  f"({result['members']} members)")
        if result["problems"]:
            print("PROBLEMS:")
            for problem in result["problems"]:
                print(f"  - {problem}")
        else:
            print("OK: classification, exclusions and receipt membership hold")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
