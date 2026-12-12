"""Canonical path containment for File Container operations.

One implementation validates every name that can become a path under a
container root: rename, clipboard->file, new folder, and template build all
go through here, so a single policy cannot drift between call sites.

Contract:

* ``validate_component(name)`` — one filename/folder-name. Rejects anything
  that is not a single, plain name: path separators, illegal characters,
  traversal components, drive-qualified or absolute forms, reserved device
  names, and names that are only dots/spaces. Only Windows's own trailing
  dot/space stripping is applied as normalization.
* ``safe_join(root, name)`` — validates the component, joins it under root
  and verifies the NORMALIZED result is still inside root. Canonical
  containment (``os.path.commonpath`` on resolved paths), never a string
  prefix check.

Windows-specific rules are enforced explicitly rather than left to
``os.path``: ``os.path.join(root, "C:\\evil")`` on Windows discards ``root``
entirely and returns ``C:\\evil``, so a drive-qualified name must be rejected
before any join happens.
"""

from __future__ import annotations

import os
import re

from fastprompter.core import native_backend

# Characters Windows refuses in a filename. Presence is a hard reject — the
# user's intent is preserved ("the name contains '\\'") instead of silently
# rewriting it into a different name.
_ILLEGAL_RE = re.compile(r'[<>:"/\\|?*]')
_CONTROL_RE = re.compile(r"[\x00-\x1f]")
# Device names Windows reserves; CON.txt is just as reserved as CON.
_RESERVED_RE = re.compile(r"^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", re.I)


def _py_validate_component(name):
    """Return (safe_name_or_None, reason) for one filename/folder-name.

    ``safe_name`` may differ from the input only by Windows's own trailing
    dot/space stripping. Returns ``None`` when the name cannot be made safe,
    with a human-readable reason.
    """
    if not isinstance(name, str):
        return None, "not a string"
    raw = name.strip()
    if not raw:
        return None, "the name is empty"

    # A drive letter (C:) or UNC prefix (\\server\share) would make os.path
    # discard the container root entirely. Reject before any other check.
    if os.path.splitdrive(raw)[0]:
        return None, "the name is drive-qualified"
    # Leading path separator = absolute path.
    if raw.startswith(("/", "\\")):
        return None, "the name is an absolute path"
    if _ILLEGAL_RE.search(raw):
        return None, "the name contains characters Windows forbids"
    if _CONTROL_RE.search(raw):
        return None, "the name contains control characters"

    # Windows strips trailing dots/spaces from a name; match that so a name
    # we write cannot silently land somewhere surprising.
    clean = raw.rstrip(" .")
    if not clean:
        return None, "the name is only dots or spaces"
    if clean in (".", ".."):
        return None, "the name is a path traversal component"
    if _RESERVED_RE.match(clean):
        return None, "the name is reserved by Windows"
    return clean, ""


def safe_join(root, name):
    """Return (joined_path_or_None, reason) for name placed under root.

    The component must be valid and the normalized joined result must still
    be inside root (or equal to it). Uses canonical containment, so a name
    that resolves outside root can never sneak through a prefix-lookalike.
    """
    clean, reason = validate_component(name)
    if clean is None:
        return None, reason
    joined = os.path.join(root, clean)
    if not is_within(root, joined):
        return None, "the result would leave the container root"
    return joined, ""


def is_within(root, candidate):
    """Canonical containment: is candidate inside root (or equal to it)?

    Both paths are normalized, absolutized and case-folded before the
    comparison, so ``..`` escapes, aliases and drive-letter case differences
    cannot defeat it. This is LEXICAL containment: it does not resolve
    junctions/symlinks/reparse points. For a mutation destination, use
    ``is_within_resolved``.
    """
    try:
        root_c = os.path.normcase(os.path.abspath(os.path.normpath(root)))
        cand_c = os.path.normcase(os.path.abspath(os.path.normpath(candidate)))
        common = os.path.commonpath([root_c, cand_c])
        return common == root_c
    except (OSError, ValueError):
        return False


def is_within_resolved(root, candidate):
    """Reparse/junction-aware containment: is candidate inside root after
    every junction/symlink ancestor is fully resolved?

    On Windows ``os.path.realpath`` resolves directory junctions and
    symlinks, so ``root\\inside-junction\\file`` whose junction points
    outside root is NOT reported inside. This is the correct check for a
    path that is about to be MUTATED by the app. Call it as late as
    possible (worker-side, immediately before the write) to shrink the
    swap window; a junction changed between this check and the write remains
    a small residual TOCTOU that only a handle-based sandbox could close.
    """
    try:
        root_real = os.path.normcase(os.path.realpath(root))
        cand_real = os.path.normcase(os.path.realpath(candidate))
        common = os.path.commonpath([root_real, cand_real])
        return common == root_real
    except (OSError, ValueError):
        return False


def recovery_path_owned(root, candidate, subtree=None):
    """W2-001: is ``candidate`` a path this files root owns enough to rename?

    Crash-recovery journals hold plain physical paths, so a stale, corrupt or
    hand-edited record must never make startup move a directory that belongs to
    some other storage context. Ownership is decided AFTER every junction,
    symlink and reparse point is resolved (``is_within_resolved``), never on a
    lexical prefix — ``files2`` starts with ``files`` but is not inside it.

    ``subtree`` narrows the demand to one branch of the root (the retirement
    journal's ``_trash``), so a journal claiming a live top-level folder moved
    into the workspace itself is refused as well.
    """
    if not root or not candidate or not isinstance(candidate, (str, bytes, os.PathLike)):
        return False
    base = root if subtree is None else os.path.join(root, subtree)
    if not base:
        return False
    if not is_within_resolved(base, candidate):
        return False
    # The root itself is NOT owned content: recovery pairs always name a child.
    try:
        cand_real = os.path.normcase(os.path.realpath(candidate))
        base_real = os.path.normcase(os.path.realpath(base))
    except (OSError, ValueError, TypeError):
        return False
    return cand_real != base_real


def capture_resolved_root(root):
    """Canonical root identity captured before asynchronous dispatch."""
    try:
        return os.path.normcase(os.path.abspath(os.path.realpath(root)))
    except (OSError, ValueError, TypeError):
        return ""


def is_within_captured_root(root, captured_root, candidate):
    """Validate current root identity and candidate at mutation time.

    Resolving both root and candidate only at mutation time is insufficient:
    replacing root itself with a junction makes both resolve to the same
    outside directory. ``captured_root`` pins the intended pre-dispatch root.
    """
    if not captured_root:
        return False
    intended = os.path.normcase(os.path.abspath(os.path.normpath(captured_root)))
    if capture_resolved_root(root) != intended:
        return False
    try:
        candidate_real = os.path.normcase(os.path.abspath(os.path.realpath(candidate)))
        return os.path.commonpath([intended, candidate_real]) == intended
    except (OSError, ValueError, TypeError):
        return False


# ---------------------------------------------------------------------------
# Unique atomic-write candidate (CORE-002).
#
# Every "atomic" publisher that writes into a user-addressable directory must
# create a UNIQUE candidate owned exclusively by that invocation, in the same
# directory/filesystem as the final target (so ``os.replace`` stays atomic),
# and clean up only the exact candidate it created. A predictable sibling name
# (``.tmp``, ``.export.tmp``, ``.fp-sync-tmp``) is user data waiting to be
# truncated/deleted, and shared scratch names amplify concurrent writers.
# ---------------------------------------------------------------------------

def unique_temp_path(target: str, tag: str = "fp") -> str:
    """A non-existent unique sibling of ``target`` for an atomic write.

    Same directory as ``target`` so the eventual ``os.replace`` is a same-
    filesystem rename. The name embeds an unpredictable component (UUID), so
    two concurrent invocations can never collide and a pre-existing user file
    whose name equals some fixed scratch name is never touched. Callers must
    only ever remove the exact path this function returned.
    """
    import uuid

    directory = os.path.dirname(target)
    base = os.path.basename(target)
    for _ in range(100):
        candidate = os.path.join(
            directory,
            f"{base}.{tag}-{uuid.uuid4().hex}.tmp",
        )
        if not os.path.exists(candidate):
            return candidate
    raise OSError("could not allocate a unique temporary path")


# ---------------------------------------------------------------------------
# Filesystem-name codec: DISPLAY name -> safe FILESYSTEM component.
#
# A project/category name is UI data and may be hostile on purpose (Unicode,
# punctuation, `..`, drive letters, reserved names, 100+ chars). This codec
# keeps the name readable where Windows allows it and encodes it with a
# stable short digest of the ORIGINAL name otherwise, so a lossy sanitizer can
# never alias two different logical names onto one path.
# ---------------------------------------------------------------------------

# Readable-prefix cap; the digest suffix is always added on top and never
# truncated away, so the identity part survives the cap.
_FS_MAX_PREFIX = 60


def _digest(name, length=8):
    import hashlib

    # collision-prevention digest for FILESYSTEM names, never security: the
    # truncated output could not survive a security claim anyway
    return hashlib.sha1(name.encode("utf-8", "replace"),
                        usedforsecurity=False).hexdigest()[:length]


def _ci_component_key(component):
    """Windows case-insensitive filesystem identity, host-independent.

    Windows compares path components case-insensitively, so two logical
    names that differ only by case map to the SAME component there. The
    allocator can run on any host (not only Windows), so this identity must
    be reproduced everywhere — a plain lowercase, not ``os.path.normcase``
    (a no-op on POSIX that would let a case-only collision slip through and
    have one logical name silently overwrite another).
    """
    return component.lower()


def _readable_prefix(name):
    """A readable, safe-ish prefix of a hostile name. Empty when unusable."""
    prefix = _CONTROL_RE.sub("_", _ILLEGAL_RE.sub("_", str(name))).strip()
    prefix = prefix.rstrip(" .")
    # a reserved name stays reserved after sanitizing ("CON" -> "CON"); give
    # it a marker so it can never become a device name
    if _RESERVED_RE.match(prefix):
        prefix = "_" + prefix
    if len(prefix) > _FS_MAX_PREFIX:
        prefix = prefix[:_FS_MAX_PREFIX].rstrip(" ._")
    return prefix


def _py_fs_component(name, fallback="unnamed", digest_len=8):
    clean, _ = _py_validate_component(name)
    if clean is not None:
        return clean, False
    readable = _readable_prefix(name) or fallback
    return f"{readable}_{_digest(name, digest_len)}", True


def _py_alloc_fs_names(names, fallback="unnamed", digest_len=8):
    result = {}
    claimed = {}          # _ci_component_key(component) -> logical name that holds it
    for name in names:
        base, _ = _py_fs_component(name, fallback, digest_len)
        comp = base
        key = _ci_component_key(comp)
        if key in claimed and claimed[key] != name:
            comp = f"{base}_{_digest(name, digest_len)}"
            key = _ci_component_key(comp)
        if key in claimed and claimed[key] != name:   # identical-digest guard
            comp = _digest(name, 12)
            key = _ci_component_key(comp)
        claimed[key] = name
        result[name] = comp
    return result


# --- native eligibility ---------------------------------------------------
# The Rust binding takes real ``str`` only. A lone-surrogate string cannot
# cross as UTF-8/UTF-16 losslessly, so it stays on the canon; a non-str
# name is likewise canon-only (validate_component's "not a string" arm).

def _native_text_ok(value) -> bool:
    if type(value) is not str:
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def validate_component(name):
    """Return (safe_name_or_None, reason) for one filename/folder-name.

    ``safe_name`` may differ from the input only by Windows's own trailing
    dot/space stripping. Returns ``None`` when the name cannot be made safe,
    with a human-readable reason.
    """
    return native_backend.dispatch(
        "path_safety.validate_component",
        lambda: _py_validate_component(name),
        lambda native: native.path_safety_validate_component(name),
        unsupported_reason=None
        if _native_text_ok(name) else "path_safety.name")


def fs_component(name, fallback="unnamed", digest_len=8):
    """(component, needed_transform) for one logical name.

    A name that is already a valid plain component is preserved verbatim
    (Unicode included). Anything else is encoded as ``readable_prefix_<digest>``
    where the digest is of the ORIGINAL logical name — two different logical
    names can never collapse onto the same path.
    """
    return native_backend.dispatch(
        "path_safety.fs_component",
        lambda: _py_fs_component(name, fallback, digest_len),
        lambda native: native.path_safety_fs_component(
            name, fallback, digest_len),
        unsupported_reason=None
        if _native_text_ok(name) and _native_text_ok(fallback)
        else "path_safety.name")


def alloc_fs_names(names, fallback="unnamed", digest_len=8):
    """Map logical names to collision-free filesystem components.

    Deterministic for a given input set: the same names in the same order
    produce the same components. Every distinct logical name gets a distinct
    component even where Windows compares case-insensitively — names that
    collide (case-only differences, or a lossy encode) get a stable short
    digest of the ORIGINAL name appended, so the first name keeps the clean
    form and the later one never silently overwrites it.
    """
    names = list(names)
    # Adoption Policy 2.0 (T-1598): 405-name bench measured 0.812x —
    # per-name validation stays in Python and dominates; the batch
    # crossing saves nothing at realistic sizes (<1024 names).
    # Python-intentional below the gate; dispatch above it.
    if len(names) < 1024:
        return native_backend.dispatch_to_python(
            "path_safety.alloc_fs_names",
            lambda: _py_alloc_fs_names(names, fallback, digest_len),
            "adoption.python_intentional:alloc_fs_names_small_0.812x")
    supported = _native_text_ok(fallback) and all(
        _native_text_ok(n) for n in names)
    return native_backend.dispatch(
        "path_safety.alloc_fs_names",
        lambda: _py_alloc_fs_names(names, fallback, digest_len),
        lambda native: dict(native.path_safety_alloc_fs_names(
            names, fallback, digest_len)),
        unsupported_reason=None if supported else "path_safety.name")
