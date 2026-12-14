"""Build one privacy-safe audit export from the live FastPrompter tree.

Release staging and audit export are different boundaries.  A release may
copy only the positive allowlist; an audit export must additionally prove
that no private evidence payload, opaque nested container or unlisted audio
file reaches the ZIP.  AUDAPACK's generic packer is being repaired separately
(T-490 / SRC-229); this tool is the project's own fail-closed exporter, so a
clean archive does not depend on a foreign project's release schedule.

The exporter never reads a private payload: a path is refused by its canonical
identity and by the project's own classification/exclude contract before it is
opened.  Required public documents named by the project audit contract and the
DELTA_RECEIPT are force-included, because an ordinary ignore rule (for example
AUDAPACK's ``Testing/**``) must not silently drop contract-required public
evidence.  Private rules still win over a required path: a policy conflict
fails the export instead of leaking the payload.

Usage:
    python tools/build_audit_export.py
    python tools/build_audit_export.py --out <path.zip>
    python tools/build_audit_export.py --root <tree> --json

Exit codes: 0 the built archive passes the verifier; 1 a named finding; the
rejected archive is removed and only the receipt remains.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import stat
import subprocess
import sys
import time
import zipfile

try:
    from audit_privacy_membership import (
        Contract,
        _is_private_name,
        _matches_private,
        archive_problems,
        load_rules,
        scan_candidates,
    )
except ImportError:  # imported as a package module from a test or tool
    from tools.audit_privacy_membership import (  # type: ignore[no-redef]
        Contract,
        _is_private_name,
        _matches_private,
        archive_problems,
        load_rules,
        scan_candidates,
    )

try:
    from path_identity import canonical_identity, identity_problems
except ImportError:  # imported as a package module from a test or tool
    from tools.path_identity import (  # type: ignore[no-redef]
        canonical_identity,
        identity_problems,
    )

try:
    import subject_identity as subject_identity_module
    from subject_identity import (
        identity_problems as subject_problems,
    )
    from subject_identity import (
        read_pointer,
        source_fingerprint,
    )
    from subject_identity import (
        subject as subject_identity,
    )
except ImportError:  # imported as a package module from a test or tool
    from tools import subject_identity as subject_identity_module  # type: ignore[no-redef]
    from tools.subject_identity import (  # type: ignore[no-redef]
        identity_problems as subject_problems,
    )
    from tools.subject_identity import (
        read_pointer,
        source_fingerprint,
    )
    from tools.subject_identity import (
        subject as subject_identity,
    )

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
AUDIT_DIR = pathlib.Path(r"V:/___VAC/__K/__CODE/_AI_STUFF_AGENTIC/__TO_AUDIT")
EVIDENCE_DIR = REPO_ROOT / ".saipen" / "evidence" / "t1539"
POLICY_INPUTS = (".saipen/AUDAPACK_EXCLUDE.txt",
                 ".saipen/PRIVACY_CLASSIFICATION.json")
AUDIO_SUFFIXES = (".wav", ".mp3", ".ogg", ".flac")
CONTAINER_SUFFIXES = (".zip", ".7z", ".rar", ".tar", ".gz", ".xz", ".bz2")
SOUND_DIR = "src/fastprompter/sound/"
SKIP_DIRS = {
    ".git", ".venv", "venv", "__pycache__", ".pytest_cache", ".ruff_cache",
    ".mypy_cache", "build", "dist", "node_modules", ".sourcery_cache",
}
MAX_FILE_BYTES = 512 * 1024 * 1024


def _sha256_file(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sound_allowlist(root: pathlib.Path) -> set[str]:
    manifest = root / "sounds-redistributable.manifest"
    names: set[str] = set()
    if not manifest.is_file():
        return names
    for line in manifest.read_text(encoding="utf-8").splitlines():
        name = line.strip().replace("\\", "/")
        if name and not name.startswith("#"):
            names.add(name.casefold())
    return names


def _git_files(root: pathlib.Path) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others",
         "--exclude-standard"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(f"git enumeration failed: {proc.stderr.strip()}")
    files = {item for item in proc.stdout.split("\0") if item}
    return sorted(files)


def _nested_memory(rel: str) -> bool:
    parts = rel.split("/")
    return any(part == ".saipen" for part in parts[1:])


def _is_regular_file(path: pathlib.Path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return False
    attributes = getattr(info, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return stat.S_ISREG(info.st_mode) and not (attributes & reparse)


def _required_paths(contract: Contract) -> list[str]:
    paths = list(contract.required_paths)
    receipt = contract.receipt_path
    if receipt.is_file():
        try:
            declared = json.loads(receipt.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            declared = None
        if isinstance(declared, dict):
            for key in ("required", "items", "changed_paths"):
                value = declared.get(key)
                if isinstance(value, str):
                    paths.append(value)
                elif isinstance(value, list):
                    for item in value:
                        if isinstance(item, str):
                            paths.append(item)
                        elif isinstance(item, dict):
                            for name in ("path", "file", "rel"):
                                if isinstance(item.get(name), str):
                                    paths.append(item[name])
                                    break
    unique: list[str] = []
    seen: set[str] = set()
    for item in paths:
        if item and item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


def _selection(root: pathlib.Path, contract: Contract) -> tuple[
        list[tuple[str, pathlib.Path]], dict]:
    """Files to copy, with privacy-safe exclusion counts by category."""
    allowlist = _sound_allowlist(root)
    excluded: dict[str, int] = {}

    def refuse(reason: str) -> None:
        excluded[reason] = excluded.get(reason, 0) + 1

    selected: list[tuple[str, pathlib.Path]] = []
    total = 0
    for rel in _git_files(root):
        bad = identity_problems(rel)
        if bad:
            refuse("noncanonical-identity")
            continue
        identity = canonical_identity(rel)
        path = root / pathlib.Path(rel)
        parts = identity.split("/")
        if any(part in SKIP_DIRS for part in parts[:-1]):
            refuse("ordinary-ignore")
            continue
        if _nested_memory(identity):
            refuse("nested-project-memory")
            continue
        if identity in ("", "."):
            continue
        if not path.is_file():
            refuse("not-a-regular-file")
            continue
        if not _is_regular_file(path):
            refuse("symlink-or-reparse")
            continue
        if identity in POLICY_INPUTS:
            refuse("policy-input-omitted")
            continue
        if _matches_private(identity, contract):
            refuse("privacy-policy")
            continue
        lowered = identity.casefold()
        if lowered.endswith(CONTAINER_SUFFIXES):
            refuse("nested-container")
            continue
        name = parts[-1]
        if _is_private_name(name) and not (
                lowered.startswith(SOUND_DIR)
                and lowered.endswith(AUDIO_SUFFIXES)):
            refuse("private-payload-name")
            continue
        if lowered.startswith(SOUND_DIR):
            relative = lowered[len(SOUND_DIR):]
            if lowered.endswith(AUDIO_SUFFIXES):
                if relative not in allowlist:
                    refuse("unlisted-audio")
                    continue
            elif not lowered.endswith((".py", ".txt", ".md")):
                refuse("unexpected-sound-member")
                continue
        elif lowered.endswith(AUDIO_SUFFIXES):
            refuse("audio-outside-sound-dir")
            continue
        size = path.stat().st_size
        if size > MAX_FILE_BYTES:
            refuse("oversize-file")
            continue
        selected.append((identity, path))
        total += size

    included = {rel for rel, _path in selected}
    for rel in _required_paths(contract):
        if rel in included:
            continue
        bad = identity_problems(rel)
        if bad:
            raise RuntimeError(
                "required path has no canonical identity: " + "; ".join(bad))
        path = root / pathlib.Path(rel)
        if _matches_private(rel, contract):
            raise RuntimeError(
                f"required path is privacy-classified; policy conflict: {rel}")
        if not path.is_file() or not _is_regular_file(path):
            raise RuntimeError(f"required public evidence is missing: {rel}")
        lowered = rel.casefold()
        if lowered.endswith(CONTAINER_SUFFIXES):
            raise RuntimeError(
                f"required path is an opaque nested container: {rel}")
        selected.append((rel, path))
        included.add(rel)
        total += path.stat().st_size

    selected.sort(key=lambda item: item[0])
    counts = {
        "included_files": len(selected),
        "included_bytes": total,
        "excluded": dict(sorted(excluded.items())),
        "excluded_total": sum(excluded.values()),
    }
    return selected, counts


def _manifest_payload(root: pathlib.Path, contract: Contract,
                      selected: list[tuple[str, pathlib.Path]],
                      counts: dict, archive_path: pathlib.Path,
                      archive_sha256: str, subject: dict | None = None) -> dict:
    policy = {}
    for rel in POLICY_INPUTS:
        path = root / rel
        policy[rel] = {
            "present": path.is_file(),
            "sha256": _sha256_file(path) if path.is_file() else None,
            "bytes": path.stat().st_size if path.is_file() else 0,
            "exported": False,
            "reason": ("policy input contains the private path inventory; "
                       "identity is bound by hash, contents stay local"),
        }
    # XIX P1-C1: the git facts below are READ FROM THE SUBJECT, not sampled
    # again.  A second `git rev-parse` here could name a commit that is not
    # the one the subject (and therefore the receipt) describes.
    if subject is not None:
        git_head = (subject.get("git") or {}).get("head") or None
        git_dirty = (subject.get("dirty") or {}).get("state") != "CLEAN"
        git_source = "subject"
    else:                                               # diagnostic callers only
        git_head = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=30).stdout.strip()
        git_dirty = bool(subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain"],
            capture_output=True, text=True, timeout=120).stdout.strip())
        git_source = "direct"
    required = _required_paths(contract)
    included = {rel for rel, _path in selected}
    return {
        "schema": 1,
        "kind": "fastprompter-audit-export-receipt",
        "generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": {
            "root": str(root),
            "git_head": git_head,
            "git_dirty": git_dirty,
            "git_facts_from": git_source,
        },
        "policy": {
            "inputs": policy,
            "classification_entries": len(contract.entries),
            "exclude_patterns": len(contract.patterns),
            "required_paths": required,
            "required_paths_present": [
                rel for rel in required if rel in included],
        },
        "archive": {
            "path": str(archive_path),
            "sha256": archive_sha256,
            "bytes": archive_path.stat().st_size,
            "members": len(selected),
        },
        "selection": counts,
        "verdict": None,
        "source_review_ready": False,
    }


def _write_archive(selected: list[tuple[str, pathlib.Path]],
                   destination: pathlib.Path,
                   barrier=None) -> list[tuple[str, str]]:
    """Write the archive and hash each member in the same read pass.

    Returns ``(member identity, sha256)`` pairs so the subject fingerprint
    describes the bytes actually archived, not a second scan of the tree that
    may have changed between passes.

    XIX P1-C1: the pairs describe the SOURCE BYTES at the instant they were
    read, but the archive's own subject fields (HEAD, dirty class, version
    surfaces, native identity) are sampled in another pass.  A source mutation
    during the write would otherwise let a receipt claim a coherent snapshot
    that never existed.  ``barrier`` is the deterministic test seam: it runs
    between the member write and the post-write re-read, so a control can
    mutate the tree at exactly that point without sleeping.
    """
    members: list[tuple[str, str, int]] = []
    with zipfile.ZipFile(destination, "w", allowZip64=True) as bundle:
        for rel, path in selected:
            info = zipfile.ZipInfo(rel, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            digest = hashlib.sha256()
            size = 0
            with path.open("rb") as source, bundle.open(info, "w") as target:
                for chunk in iter(lambda: source.read(1024 * 1024), b""):
                    digest.update(chunk)
                    target.write(chunk)
                    size += len(chunk)
            members.append((rel, digest.hexdigest(), size))
    if barrier is not None:
        barrier("after_write")
    # Re-read every member: identical bytes mean the archive and the tree
    # still describe one state.  A changed byte, size, or vanished file is a
    # mutation during the write and the caller must refuse, not "retry".
    changed: list[str] = []
    for rel, sha, size in members:
        path = next(item for identity, item in selected if identity == rel)
        try:
            current_size = path.stat().st_size
            current_sha = _sha256_file(path)
        except OSError:
            changed.append(f"{rel} (unreadable after archive write)")
            continue
        if current_size != size or current_sha != sha:
            changed.append(f"{rel} (changed during archive write)")
    if changed:
        destination.unlink(missing_ok=True)
        raise RuntimeError(
            "the source tree changed while the archive was being written; "
            "the exported bytes do not describe one coherent snapshot: "
            + "; ".join(changed[:8])
            + (" ..." if len(changed) > 8 else ""))
    if barrier is not None:
        barrier("after_verify")
    return [(rel, sha) for rel, sha, _size in members]


def _coherent_subject(root: pathlib.Path, fingerprint: str, members: int,
                      archive: pathlib.Path) -> dict:
    """The subject of the archived bytes, proven coherent with the tree now.

    XIX P1-C1: the historical order was archive-then-sample, which is fine
    only if the tree is immutable in between.  It is not.  Two properties are
    enforced here:

    1. the SUBJECT is sampled first so HEAD, dirty class and version surfaces
       describe the state the archive was written from;
    2. the archive's own member digests are recomputed from the finished ZIP
       and must equal the recorded fingerprint, and the tree's selected files
       must still carry those same bytes.

    If either check disagrees, ``build`` refuses with a named reason.  A
    coherent immutable retry is the operator's call, not a silent re-export,
    because a silent retry can hide a writer that keeps mutating the tree.
    """
    current = subject_identity(root, fingerprint=fingerprint,
                               members=members)
    recorded = (current.get("fingerprint") or {}).get("sha256")
    if recorded != fingerprint:
        raise RuntimeError(
            "subject fingerprint does not describe the archived members")
    try:
        with zipfile.ZipFile(archive) as bundle:
            archived: list[tuple[str, str]] = []
            for info in bundle.infolist():
                if info.is_dir():
                    continue
                digest = hashlib.sha256()
                with bundle.open(info) as handle:
                    for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                        digest.update(chunk)
                archived.append((info.filename, digest.hexdigest()))
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise RuntimeError(
            "the written archive cannot be re-read for subject binding: "
            f"{type(exc).__name__}") from None
    if source_fingerprint(archived) != fingerprint:
        raise RuntimeError(
            "the archive bytes are not the members the subject fingerprint "
            "names; the export is not one coherent snapshot")
    return current


def _snapshot_drift(before: dict, after: dict) -> list[str]:
    """Facts that must not differ between the two subject samples.

    The fingerprint is intentionally absent: ``before`` cannot know it.  Git
    identity, version surfaces, publication state, project memory and native
    identity must be identical, because the archive was written between the
    two samples.  Untracked churn is the sanctioned case -- the exporter
    writes evidence beside its own run and the policy inputs are untracked by
    design -- so only TRACKED changes make the dirty class drift.
    """
    drift: list[str] = []
    for field in ("git", "versions", "publication", "saipen", "native"):
        if before.get(field) != after.get(field):
            drift.append(field)
    before_dirty = before.get("dirty") or {}
    after_dirty = after.get("dirty") or {}
    if (bool(before_dirty.get("has_uncommitted_changes"))
            != bool(after_dirty.get("has_uncommitted_changes"))):
        drift.append("dirty.tracked")
    elif (before_dirty.get("tracked_changes")
          != after_dirty.get("tracked_changes")):
        drift.append("dirty.tracked")
    return drift


def build(root: pathlib.Path, out: pathlib.Path,
          allow_noncanonical: bool = False,
          barrier=None) -> dict:
    contract = load_rules(root)
    if contract.problems:
        raise RuntimeError(
            "privacy contract is not loadable: " + "; ".join(contract.problems))
    candidates = scan_candidates(root)
    selection_problems = []
    try:
        from audit_privacy_membership import rule_problems
    except ImportError:
        from tools.audit_privacy_membership import rule_problems
    selection_problems.extend(rule_problems(contract, candidates))
    if selection_problems:
        raise RuntimeError(
            "privacy rule coverage is incomplete: "
            + "; ".join(selection_problems[:5]))

    selected, counts = _selection(root, contract)
    out.parent.mkdir(parents=True, exist_ok=True)
    temporary = out.with_name(out.name + ".partial")
    temporary.unlink(missing_ok=True)

    # XIX P1-C1: the subject is sampled BEFORE the archive is written and
    # re-sampled after it, and the two snapshots must agree on every fact the
    # receipt will claim.  A writer touching the tree between the passes makes
    # the export incoherent; it is refused with a named reason instead of
    # being published as one candidate.
    before = subject_identity(root)
    member_digests = _write_archive(selected, temporary, barrier=barrier)

    # Fail closed: an archive may only claim the recorded candidate.  A green
    # log from another worktree, or a 0.8.73 tree behind a 0.8.76 label, must
    # never become a PASS receipt for this one.
    fingerprint = source_fingerprint(member_digests)
    current_subject = _coherent_subject(
        root, fingerprint, len(member_digests), temporary)
    drift = _snapshot_drift(before, current_subject)
    if drift:
        temporary.unlink(missing_ok=True)
        raise RuntimeError(
            "the subject changed while the export was running, so the "
            "receipt cannot describe one snapshot: " + "; ".join(drift))
    pointer = read_pointer(root)
    mismatches = subject_problems(current_subject, pointer)
    # Untracked-only means the private policy inputs this repository keeps out of
    # git; uncommitted TRACKED changes mean the archive describes a state that
    # no commit names.  The second is how a stale-source archive was produced.
    if current_subject["dirty"]["has_uncommitted_changes"]:
        mismatches.append(
            "tree has uncommitted tracked changes: "
            f"{current_subject['dirty']['tracked_changes']} file(s); commit "
            "them so the archive names a candidate")
    # XIX P1-B1: a proven native mismatch is not a release-candidate subject.
    # Absence and unverified presence stay admitted (RUST-001 keeps Python
    # canonical); a stale or foreign extension does not.
    mismatches.extend(subject_identity_module.native_problems(current_subject))
    if mismatches and not allow_noncanonical:
        temporary.unlink(missing_ok=True)
        raise RuntimeError(
            "verification subject does not match the recorded canonical "
            "candidate: " + "; ".join(mismatches)
            + " (record it with: python tools/subject_identity.py --root . "
              "--record, or pass --allow-noncanonical for a diagnostic export)")

    problems, members, private_hits, missing = archive_problems(
        temporary, contract, deep=True)
    if problems:
        temporary.unlink(missing_ok=True)
        raise RuntimeError(
            f"built archive is rejected ({len(problems)} problems): "
            + "; ".join(problems[:8]))

    os.replace(temporary, out)
    final_problems, members, private_hits, missing = archive_problems(
        out, contract, deep=True)
    payload = _manifest_payload(
        root, contract, selected, counts, out, _sha256_file(out),
        subject=current_subject)
    payload["subject"] = current_subject
    payload["subject_problems"] = mismatches
    payload["canonical"] = {
        "pointer": read_pointer(root),
        "matched": not mismatches,
        "override_used": bool(mismatches and allow_noncanonical),
    }
    # XVIII P1-B4: separate status domains.  A diagnostic export proves the
    # archive is sound; it never proves the subject is canonical or that a
    # release is ready.  The old single verdict conflated all three.
    payload["status_domains"] = {
        "archive_integrity": "FAIL" if problems or final_problems else "PASS",
        "privacy_membership": "FAIL" if private_hits or missing
        or final_problems else "PASS",
        "canonical_identity": "PASS" if not mismatches else "FAIL",
        "verification_subject": "PASS" if not mismatches else "FAIL",
        "artifact_identity": "PASS"
        if not subject_identity_module.artifact_probe_problems(
            current_subject) else "FAIL",
        "release_readiness": "FAIL",
    }
    payload["archive"]["members"] = len(members)
    try:
        from audit_privacy_membership import _payload_membership_problems
    except ImportError:
        from tools.audit_privacy_membership import _payload_membership_problems
    _payload_problems, payload_counts = _payload_membership_problems(
        members, root)
    payload["verification"] = {
        "verifier": "tools/audit_privacy_membership.py",
        "deep_member_check": True,
        "private_member_hits": len(private_hits),
        "required_paths_missing": len(missing),
        "problems": final_problems,
        "namespace_conflicts": len([
            problem for problem in final_problems
            if "alias" in problem or "collision" in problem]),
        "nested_container_members_in_archive":
            payload_counts["nested_container_members"],
        "nested_containers_excluded": counts["excluded"].get(
            "nested-container", 0),
        "unlisted_audio_members_in_archive":
            payload_counts["unlisted_audio_members"],
        "unlisted_audio_excluded": counts["excluded"].get(
            "unlisted-audio", 0),
    }
    if final_problems:
        payload["verdict"] = "REJECTED"
        payload["source_review_ready"] = False
        out.unlink(missing_ok=True)
    elif mismatches:
        # Diagnostic export (P1-B4): the archive itself is sound and valid
        # for examination, but it is NOT canonical verification and NOT
        # release readiness.  Say so in the verdict, not only in a flag.
        payload["verdict"] = "DIAGNOSTIC_NONCANONICAL"
        payload["source_review_ready"] = False
    else:
        payload["verdict"] = "PASS"
        payload["source_review_ready"] = True
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=pathlib.Path, default=REPO_ROOT)
    parser.add_argument("--out", type=pathlib.Path, default=None)
    parser.add_argument("--receipt", type=pathlib.Path, default=None)
    parser.add_argument("--allow-noncanonical", action="store_true",
                        help="diagnostic export even when the subject is not "
                             "the recorded canonical candidate")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    stamp = time.strftime("%d.%m.%y-T%H-%M-%S", time.gmtime())
    out = args.out or (AUDIT_DIR / f"FastPrompter_{stamp}_V7-PRIVACY.zip")
    receipt = args.receipt or (EVIDENCE_DIR / "AUDIT_EXPORT_RECEIPT.json")
    try:
        payload = build(root, out,
                        allow_noncanonical=args.allow_noncanonical)
    except Exception as exc:                            # noqa: BLE001
        payload = {
            "schema": 1,
            "kind": "fastprompter-audit-export-receipt",
            "generated_utc": time.strftime(
                "%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "verdict": "REJECTED",
            "source_review_ready": False,
            "error": f"{type(exc).__name__}: {exc}",
        }
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n",
                           encoding="utf-8")
        print(payload["error"], file=sys.stderr)
        return 1
    receipt.parent.mkdir(parents=True, exist_ok=True)
    receipt.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n",
                       encoding="utf-8")
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(f"archive : {payload['archive']['path']}")
        print(f"sha256  : {payload['archive']['sha256']}")
        print(f"bytes   : {payload['archive']['bytes']}")
        print(f"members : {payload['archive']['members']}")
        print(f"verdict : {payload['verdict']}")
        print(f"receipt : {receipt}")
    return 0 if payload["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
