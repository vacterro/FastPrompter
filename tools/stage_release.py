"""Build an isolated RELEASE staging tree from a working source tree.

The contract this tool exists for (T-1505 / SRC-184, tightened by T-1539):

* a public release may carry only the files a build actually reads.  The
  release input is a POSITIVE allowlist: source modules, the preset templates,
  the exact WAVs named in ``sounds-redistributable.manifest``, the icons, and
  the canonical build-route tools.  Anything else -- the operator's managed
  audio mirror, ``_vault/`` packs, a stray database, a container archive, a
  scratch file -- is not copied at all, not even temporarily;
* staging never touches the source tree.  It copies the allowlisted inputs and
  fingerprints EVERY release-input file before and after, so a changed byte --
  from this tool or a concurrent process -- refuses the result;
* the staged tree is re-verified against the same allowlist after copying, so
  a copy bug cannot turn into a release payload;
* ``tools/verify_sound_allowlist.py`` must pass against the staged tree, so the
  same gate that protects the build answers a truthful question there;
* links, junctions and reparse points are refused at both the source and
  destination boundary; a destination that aliases the source is refused.

Usage:
    python tools/stage_release.py --dest V:/_TEMP_/fastprompter-release
    python tools/stage_release.py --dest ... --report stage_report.json

Nothing here publishes, commits, tags or moves files.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "tools"))

from path_identity import (  # noqa: E402
    IdentityProblem,
    comparison_key,
)
from verify_sound_allowlist import (  # noqa: E402
    _is_reparse_or_link,
    read_manifest,
)

SOUNDS_REL = Path("src/fastprompter/sound")
MANIFEST_REL = Path("sounds-redistributable.manifest")
PRESETS_REL = "src/fastprompter/presets"
AUDIO_SUFFIXES = {".wav", ".mp3", ".ogg", ".flac"}
ARCHIVE_SUFFIXES = {".zip", ".7z", ".rar", ".tar", ".gz", ".xz"}
DB_SUFFIXES = {".db", ".db-wal", ".db-shm", ".db.bak", ".sqlite", ".sqlite3"}
STAGING_MARKER = ".fastprompter-release-staging.json"

#: Release payload outside the three trees.  All are required: a staging tree
#: that silently omits its version or manifest is not a reproducible input.
RELEASE_FILES = (
    "FastPrompter.pyw",
    "VERSION",
    "pyproject.toml",
    "uv.lock",
    "sounds-redistributable.manifest",
    "README.md",
    "CHANGELOG.md",
)
RELEASE_DIRS = ("src", "_res", "tools", "rust")
#: The canonical build route.  build.py imports the two gates; the gates import
#: path_identity.  A native-enabled build also runs the build-proven wrapper.
RELEASE_TOOLS = (
    "build.py",
    "native_build.py",
    "gen_native_build_identity.py",
    "verify_sound_allowlist.py",
    "audit_release_artifact.py",
    "path_identity.py",
)
RESOURCE_SUFFIXES = {".png", ".ico"}
COPY_SKIP_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache",
                  ".ruff_cache", "target"}
COPY_SKIP_SUFFIXES = {".pyc", ".pyo"}

CATEGORY_LABELS = {
    "release-file": "declared release file",
    "source": "Python source",
    "preset": "shipped preset template",
    "sound": "manifested WAV",
    "resource": "shipped icon",
    "tool": "canonical build tool",
    "rust": "Rust source/build input",
}


def _bucket(rel: str) -> str:
    first = rel.split("/", 1)[0]
    if first == "_vault":
        return "_vault"
    if "/" in rel:
        return f"{first}/"
    return "sound-root"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _walk_files(base: Path, root: Path) -> list[Path]:
    """Regular files under ``base``; links and reparse points are refused."""
    found: list[Path] = []
    if not base.is_dir():
        return found
    for dirpath, dirnames, filenames in os.walk(base):
        kept: list[str] = []
        for name in sorted(dirnames):
            path = Path(dirpath) / name
            if name in COPY_SKIP_DIRS:
                continue
            if _is_reparse_or_link(path):
                raise SystemExit(
                    "release input directory is a link or reparse point: "
                    f"{path.relative_to(root).as_posix()}")
            kept.append(name)
        dirnames[:] = kept
        for name in sorted(filenames):
            path = Path(dirpath) / name
            if path.suffix.lower() in COPY_SKIP_SUFFIXES:
                continue
            if _is_reparse_or_link(path):
                raise SystemExit(
                    "release input file is a link or reparse point: "
                    f"{path.relative_to(root).as_posix()}")
            if path.is_file():
                found.append(path)
    return found


def input_inventory(root: Path) -> dict[str, tuple[int, str]]:
    """rel path -> (size, sha256) for EVERY release-input file.

    This is deliberately wider than the copy plan: the source-unchanged proof
    must cover the private audio and containers too.  The build merely not
    reading them does not make a concurrent rewrite harmless.
    """
    inventory: dict[str, tuple[int, str]] = {}
    for rel in RELEASE_FILES:
        path = root / rel
        if not path.is_file():
            raise SystemExit(f"declared release file is missing: {rel}")
        inventory[rel] = (path.stat().st_size, _sha256(path))
    for base in RELEASE_DIRS:
        for path in _walk_files(root / base, root):
            rel = path.relative_to(root).as_posix()
            inventory[rel] = (path.stat().st_size, _sha256(path))
    collisions = _identity_collisions(inventory)
    if collisions:
        raise SystemExit(
            "release input carries Windows-equivalent path aliases: "
            + "; ".join(f"{a} / {b}" for a, b in collisions[:5]))
    return inventory


def inventory_digest(inventory: dict[str, tuple[int, str]]) -> str:
    digest = hashlib.sha256()
    for rel in sorted(inventory):
        size, sha = inventory[rel]
        digest.update(f"{rel}\0{size}\0{sha}\n".encode("utf-8",
                                                       "surrogateescape"))
    return digest.hexdigest()


def _identity_collisions(paths) -> list[tuple[str, str]]:
    seen: dict[str, str] = {}
    collisions: list[tuple[str, str]] = []
    for rel in paths:
        try:
            key = comparison_key(rel)
        except IdentityProblem as exc:
            raise SystemExit(
                f"release input has no canonical identity: {rel}: {exc}"
            ) from exc
        earlier = seen.get(key)
        if earlier is None:
            seen[key] = rel
        elif earlier != rel:
            collisions.append((earlier, rel))
    return collisions


def _allowed_category(rel: str, manifest_keys: set[str]) -> str | None:
    if rel in RELEASE_FILES:
        return "release-file"
    suffix = Path(rel).suffix.lower()
    if rel.startswith("src/"):
        if suffix == ".py":
            return "source"
        if rel.startswith(PRESETS_REL + "/") and suffix == ".md":
            return "preset"
        sound_prefix = SOUNDS_REL.as_posix() + "/"
        if rel.startswith(sound_prefix) and suffix in AUDIO_SUFFIXES:
            sound_rel = rel[len(sound_prefix):]
            if comparison_key(sound_rel) in manifest_keys:
                return "sound"
            return None
        return None
    if rel.startswith("_res/") and suffix in RESOURCE_SUFFIXES:
        return "resource"
    if rel.startswith("rust/"):
        # The native build must be reproducible from the staged source tree;
        # target/ and generated migration reports are build artifacts, not
        # release inputs (T-1555 Wave B).
        if rel.startswith("rust/target/") or rel.startswith("rust/migration/"):
            return None
        if suffix in {".rs", ".toml", ".lock"}:
            return "rust"
        return None
    if rel.startswith("tools/"):
        if rel[len("tools/"):] in RELEASE_TOOLS:
            return "tool"
        return None
    return None


def _rejection_reason(rel: str) -> str:
    suffix = Path(rel).suffix.lower()
    if rel.startswith(SOUNDS_REL.as_posix() + "/"):
        if suffix in AUDIO_SUFFIXES:
            return "unlisted-audio"
        if suffix in ARCHIVE_SUFFIXES:
            return "unexpected-sound-container"
        return "unexpected-sound-payload"
    if suffix in DB_SUFFIXES:
        return "database-or-sidecar"
    if suffix in ARCHIVE_SUFFIXES:
        return "archive-container"
    return "unexpected-release-input"


def _plan_staging(inventory: dict[str, tuple[int, str]],
                  manifest: list[str]) -> tuple[
                      dict[str, str], dict[str, int], dict[str, int]]:
    """Allowed rel -> category, excluded counts by reason, audio bucket counts."""
    manifest_keys = {comparison_key(name) for name in manifest}
    sound_prefix = SOUNDS_REL.as_posix() + "/"
    source_sounds = {
        comparison_key(rel[len(sound_prefix):])
        for rel in inventory if rel.startswith(sound_prefix)
    }
    missing = [name for name in manifest
               if comparison_key(name) not in source_sounds]
    if missing:
        raise SystemExit(
            "manifested sound is missing from the source tree: "
            + ", ".join(missing[:10]))

    plan: dict[str, str] = {}
    excluded: dict[str, int] = {}
    buckets: dict[str, int] = {}
    for rel in sorted(inventory):
        category = _allowed_category(rel, manifest_keys)
        if category is not None:
            plan[rel] = category
            continue
        reason = _rejection_reason(rel)
        excluded[reason] = excluded.get(reason, 0) + 1
        if reason == "unlisted-audio":
            sound_rel = rel[len(sound_prefix):]
            buckets[_bucket(sound_rel)] = buckets.get(_bucket(sound_rel), 0) + 1
    if sum(1 for category in plan.values() if category == "sound") != len(manifest):
        raise SystemExit(
            "the staged sound plan does not contain exactly the manifest set")
    return plan, excluded, buckets


def _assert_safe_destination(root: Path, dest: Path) -> None:
    """Refuse aliasing, containment and link/reparse destination chains."""
    if dest == root:
        raise SystemExit("staging destination must differ from the source tree")
    try:
        dest.relative_to(root)
    except ValueError:
        pass
    else:
        raise SystemExit("staging destination must live OUTSIDE the source tree")
    try:
        root.relative_to(dest)
    except ValueError:
        pass
    else:
        raise SystemExit("staging destination must not contain the source tree")
    if dest.exists() and _is_reparse_or_link(dest):
        raise SystemExit("staging destination is a link or reparse point")

    probe = dest
    while True:
        if probe.exists() and _is_reparse_or_link(probe):
            raise SystemExit(
                f"staging destination ancestor is a link or reparse point: {probe}")
        parent = probe.parent
        if parent == probe:
            break
        probe = parent
    resolved = dest.resolve()
    absolute = Path(os.path.abspath(dest))
    if os.path.normcase(str(resolved)) != os.path.normcase(str(absolute)):
        raise SystemExit(
            "staging destination resolves through a link or alias: "
            f"{dest} -> {resolved}")


def _copy_plan(root: Path, dest: Path, plan: dict[str, str],
               inventory: dict[str, tuple[int, str]]) -> None:
    for rel in sorted(plan):
        source = root / rel
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        expected = inventory[rel][1]
        actual = _sha256(target)
        if actual != expected:
            raise SystemExit(
                "source changed while staging; refusing the copy: "
                f"{rel} (expected {expected[:12]}, copied {actual[:12]})")


def _verify_staged(dest: Path, plan: dict[str, str],
                   inventory: dict[str, tuple[int, str]]) -> dict[str, int]:
    staged: dict[str, Path] = {}
    for path in _walk_files(dest, dest):
        rel = path.relative_to(dest).as_posix()
        if rel == STAGING_MARKER:
            continue
        if rel not in plan:
            raise SystemExit(
                "staged payload contains an undeclared file; refusing it: "
                f"{rel} ({_rejection_reason(rel)})")
        staged[rel] = path
    collisions = _identity_collisions(staged)
    if collisions:
        raise SystemExit(
            "staged payload carries Windows-equivalent path aliases: "
            + "; ".join(f"{a} / {b}" for a, b in collisions[:5]))
    missing = sorted(set(plan) - set(staged))
    if missing:
        raise SystemExit(
            "staged payload is missing declared inputs: "
            + ", ".join(missing[:10]))
    by_category: dict[str, int] = {}
    for rel, category in plan.items():
        expected = inventory[rel][1]
        actual = _sha256(staged[rel])
        if actual != expected:
            raise SystemExit(
                f"staged file does not match its source identity: {rel}")
        by_category[category] = by_category.get(category, 0) + 1
    return by_category


def stage_release_tree(root: Path | str, dest: Path | str) -> dict:
    """Copy the allowlisted release input to ``dest`` and prove it stayed one."""
    root = Path(root).resolve()
    dest = Path(dest).resolve()
    if not (root / SOUNDS_REL).is_dir():
        raise SystemExit(f"source sound folder missing: {root / SOUNDS_REL}")
    _assert_safe_destination(root, dest)
    if dest.exists() and any(dest.iterdir()):
        raise SystemExit(f"staging destination is not empty: {dest}")

    manifest = read_manifest(root)
    source_before = input_inventory(root)
    source_digest = inventory_digest(source_before)
    plan, excluded, buckets = _plan_staging(source_before, manifest)

    dest.mkdir(parents=True, exist_ok=True)
    _assert_safe_destination(root, dest)
    _copy_plan(root, dest, plan, source_before)
    by_category = _verify_staged(dest, plan, source_before)

    # The release gate answers the question the build actually asks.
    tools_dir = str(dest / "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    from verify_sound_allowlist import verify_sound_allowlist

    verify_sound_allowlist(dest)

    source_after = input_inventory(root)
    after_digest = inventory_digest(source_after)
    if after_digest != source_digest or source_after != source_before:
        raise SystemExit(
            "source release input changed while staging; the private library "
            "and build inputs must stay byte-identical")

    kept_sound = sum(1 for category in plan.values() if category == "sound")
    source_audio = sum(1 for rel in source_before
                       if rel.startswith(SOUNDS_REL.as_posix() + "/")
                       and Path(rel).suffix.lower() in AUDIO_SUFFIXES)
    report = {
        "schema_version": 2,
        "operation": "release_staging",
        "recorded_at": datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source_root": str(root),
        "staging_root": str(dest),
        "manifest_wavs": len(manifest),
        "source_input_files": len(source_before),
        "staged_files": len(plan),
        "staged_by_category": dict(sorted(by_category.items())),
        "source_audio_files": source_audio,
        "kept_audio_files": kept_sound,
        "removed_unlisted": excluded.get("unlisted-audio", 0),
        "removed_by_bucket": dict(sorted(buckets.items())),
        "removed_stray": sum(
            count for reason, count in excluded.items()
            if reason in ("archive-container", "database-or-sidecar")),
        "excluded_by_reason": dict(sorted(excluded.items())),
        "excluded_files": sum(excluded.values()),
        "source_inventory_sha256": source_digest,
        "source_inventory_after_sha256": after_digest,
        "source_unchanged": True,
        "payload_allowlist_verified": True,
        "verify": "PASS",
    }
    (dest / STAGING_MARKER).write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", default=".", help="source tree (default: .)")
    parser.add_argument("--dest", required=True,
                        help="staging directory (outside the source)")
    parser.add_argument("--report", default="",
                        help="also write the JSON report here")
    args = parser.parse_args(argv)
    report = stage_release_tree(args.root, args.dest)
    print(
        "release staging OK: "
        f"{report['staged_files']} allowlisted files copied, "
        f"{report['excluded_files']} non-release files excluded from the COPY; "
        f"source input unchanged ({report['source_inventory_sha256'][:16]}...)"
    )
    print(f"staged: {report['staged_by_category']}")
    if report["excluded_by_reason"]:
        print(f"excluded: {report['excluded_by_reason']}")
    print(f"staging tree: {report['staging_root']}")
    if args.report:
        Path(args.report).write_text(json.dumps(report, indent=2) + "\n",
                                     encoding="utf-8")
        print(f"report: {args.report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
