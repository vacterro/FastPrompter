"""Audit an exported AUDAPACK against the candidate it claims to be.

Read-only.  Answers the XVI section 9 questions that a member list alone does
not: does the archived source carry the repaired implementation, do the
archived tests match the candidate tree, and is the archived subject the
recorded one?

Usage: python .saipen/evidence/t1620/audit_archive.py <archive.zip> <tree>
"""

from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from pathlib import Path


def sha(member: zipfile.ZipFile, name: str) -> str | None:
    try:
        data = member.read(name)
    except KeyError:
        return None
    return hashlib.sha256(data).hexdigest()


def main(argv: list[str]) -> int:
    archive = Path(argv[1])
    tree = Path(argv[2])
    problems: list[str] = []
    with zipfile.ZipFile(archive) as bundle:
        names = set(bundle.namelist())
        version = bundle.read("VERSION").decode().strip() if "VERSION" in names else None
        if version != (tree / "VERSION").read_text(encoding="utf-8").strip():
            problems.append(f"VERSION in archive is {version!r}, tree disagrees")

        for rel in ("src/fastprompter/utils/db_backup.py",
                    "tests/test_xvi_hostile_t1612.py",
                    "tests/test_xvi_lifecycle_t1613.py",
                    "tests/test_subject_identity_t1620.py",
                    "tools/subject_identity.py",
                    "tools/build_audit_export.py"):
            local = (tree / rel).read_bytes()
            archived = bundle.read(rel) if rel in names else None
            if archived is None:
                problems.append(f"missing member: {rel}")
            elif hashlib.sha256(archived).hexdigest() != hashlib.sha256(local).hexdigest():
                problems.append(f"archived bytes differ from the tree: {rel}")

        if "tests/test_xvi_hostile_t1612.py" in names:
            hostile = bundle.read("tests/test_xvi_hostile_t1612.py").decode(
                "utf-8", "replace")
            for marker in ("test_forged_digest_twin_never_justifies_deletion",
                           "test_coherent_counter_rollback_cannot_reissue_sequence"):
                if marker not in hostile:
                    problems.append(f"hostile test lost: {marker}")

        pointer = (json.loads(bundle.read(".saipen/CANONICAL.json"))
                   if ".saipen/CANONICAL.json" in names else None)
        if pointer is None:
            problems.append("archive carries no .saipen/CANONICAL.json subject")
        elif pointer.get("worktree") != str(tree.resolve()):
            problems.append(f"archive subject is {pointer.get('worktree')!r}")

        audio = [name for name in names
                 if name.casefold().endswith((".wav", ".mp3", ".ogg", ".flac"))]
        executables = [name for name in names
                       if name.casefold().endswith((".exe", ".pyd", ".dll"))]
        binary_containers = [name for name in names
                             if name.casefold().endswith((".zip", ".7z", ".rar"))]

        print(json.dumps({
            "archive": str(archive),
            "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
            "archive_bytes": archive.stat().st_size,
            "members": len(names),
            "version": version,
            "subject": pointer,
            "audio_members": len(audio),
            "executable_members": executables,
            "nested_containers": binary_containers,
            "problems": problems,
            "verdict": "PASS" if not problems else "FAIL",
        }, indent=2, sort_keys=True))
    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
