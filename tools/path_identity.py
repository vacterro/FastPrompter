"""One canonical identity policy for archive members and release paths.

Both questions the release gates answer -- "is this archive member private?"
and "is this file a declared release input?" -- depend on the same thing: what
counts as the SAME path.  Comparing raw strings made every alternative spelling
a separate identity: ``private/operator.db`` was private, while
``./private/operator.db``, ``PRIVATE/OPERATOR.DB``, ``private//operator.db`` and
``x/../private/operator.db`` were not.  A Windows extraction collapses all of
those to one file, so a rule that only matches the first spelling does not
protect the file it names.

Policy (fail closed, never silently canonicalised):

* ZIP members use ``/`` only.  A backslash is an alternate separator on
  extraction and is refused rather than translated.
* Absolute paths, drive letters, NTFS streams (``:``), UNC prefixes, empty
  segments, ``.``/``..`` segments and trailing directory markers are refused.
* Names are compared after Unicode NFC and ``str.casefold`` -- the Windows
  equivalence key.  A name that is not NFC is refused instead of normalised,
  because two spellings of one character are two names on some filesystems and
  one name on others.  Casefold collisions inside one archive or one staging
  tree are refused as ambiguous.
* Windows device names (CON, PRN, AUX, NUL, COM1-9, LPT1-9) and segments that
  end in a dot or space are refused; an extractor can otherwise alias them.
* Globs use the declaration language AUDAPACK documents: ``*``/``?``/``[...]``
  never cross ``/`` and ``**`` is a whole recursive segment matching ZERO or
  more directories.  Brace expansion, negation and directory-only trailing
  slashes are unsupported and refused rather than treated as literals.  A
  pattern that cannot be interpreted fails the gate instead of matching
  nothing.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

_WINDOWS_RESERVED = (
    {"con", "prn", "aux", "nul", "clock$"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_UNSUPPORTED_GLOB_CHARS = frozenset("{}")


class IdentityProblem(ValueError):
    """A path spelling that has no single safe identity."""


class UnsupportedGlob(ValueError):
    """A declared glob outside the documented, tested subset."""


def identity_problems(name: object) -> list[str]:
    """Every reason ``name`` is not a canonical member identity (empty = ok)."""
    if not isinstance(name, str):
        return ["not a string"]
    if not name:
        return ["empty name"]
    problems: list[str] = []
    if name != unicodedata.normalize("NFC", name):
        problems.append("not Unicode NFC")
    if "\\" in name:
        problems.append("backslash separator")
    if _CONTROL_RE.search(name):
        problems.append("control character")
    if name.startswith("/"):
        problems.append("absolute path")
    if ":" in name:
        problems.append("drive or stream separator")
    if name.endswith("/"):
        problems.append("directory marker on a file identity")
    parts = name.split("/")
    if any(part == "" for part in parts):
        problems.append("empty path segment")
    for part in parts:
        if part in (".", ".."):
            problems.append(f"relative segment {part!r}")
        elif part.endswith(".") or part.endswith(" "):
            problems.append(f"trailing dot or space in {part!r}")
        stem = part.split(".", 1)[0].casefold()
        if stem in _WINDOWS_RESERVED:
            problems.append(f"Windows reserved name {part!r}")
    return problems


def canonical_identity(name: str) -> str:
    """Return ``name`` unchanged, or raise when it has no safe identity."""
    problems = identity_problems(name)
    if problems:
        raise IdentityProblem("; ".join(problems))
    return name


def comparison_key(name: str) -> str:
    """The Windows-equivalence key used for membership and collision checks."""
    return canonical_identity(name).casefold()


def _segment_regex(segment: str) -> str:
    """One glob segment as regex; ``*`` and ``?`` never cross ``/``."""
    out: list[str] = []
    index = 0
    while index < len(segment):
        char = segment[index]
        if char == "*":
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        elif char == "[":
            end = index + 1
            if end < len(segment) and segment[end] in "!^":
                end += 1
            if end < len(segment) and segment[end] == "]":
                end += 1
            while end < len(segment) and segment[end] != "]":
                end += 1
            if end >= len(segment):
                out.append(re.escape(char))
            else:
                body = segment[index + 1:end]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append("[" + body + "]")
                index = end
        else:
            out.append(re.escape(char))
        index += 1
    return "".join(out)


def compile_glob(pattern: object) -> re.Pattern[str]:
    """Compile one declared glob; raise UnsupportedGlob outside the subset."""
    if not isinstance(pattern, str):
        raise UnsupportedGlob("pattern is not a string")
    if not pattern:
        raise UnsupportedGlob("empty pattern")
    if pattern.strip() != pattern:
        raise UnsupportedGlob("leading or trailing whitespace")
    if _CONTROL_RE.search(pattern):
        raise UnsupportedGlob("control character")
    if pattern.startswith("!"):
        raise UnsupportedGlob("negated patterns are not supported")
    if _UNSUPPORTED_GLOB_CHARS.intersection(pattern):
        raise UnsupportedGlob("brace expansion is not supported")
    normal = pattern.replace("\\", "/")
    if normal.startswith("/"):
        raise UnsupportedGlob("absolute pattern")
    if normal.endswith("/"):
        raise UnsupportedGlob("directory-only trailing slash")
    parts = [part for part in normal.split("/") if part not in ("", ".")]
    if not parts:
        raise UnsupportedGlob("pattern names no segments")
    if any(part == ".." for part in parts):
        raise UnsupportedGlob("relative segment in pattern")

    pieces: list[str] = []
    for index, part in enumerate(parts):
        recursive = part == "**"
        if index > 0:
            previous = parts[index - 1]
            if previous != "**":
                pieces.append("/")
        if recursive:
            pieces.append(".*" if index == len(parts) - 1
                          else "(?:[^/]+/)*")
        else:
            pieces.append(_segment_regex(part.casefold()))
    return re.compile("^" + "".join(pieces) + "$")


def glob_matches(pattern: re.Pattern[str], identity: str) -> bool:
    """Match a canonical identity against a compiled privacy glob."""
    return bool(pattern.match(identity.casefold()))


def windows_name_collisions(names: list[str]) -> list[tuple[str, str]]:
    """Pairs of distinct spellings that collapse to one Windows identity."""
    seen: dict[str, str] = {}
    collisions: list[tuple[str, str]] = []
    for name in names:
        key = comparison_key(name)
        earlier = seen.get(key)
        if earlier is None:
            seen[key] = name
        elif earlier != name:
            collisions.append((earlier, name))
    return collisions


def namespace_problems(entries: Iterable[tuple[str, bool]]) -> list[str]:
    """One archive's file/directory namespace, checked as a hierarchy.

    A flat set of file names cannot see two failures a Windows extraction
    still has to resolve:

    * ``folder`` as a regular file plus ``folder/child.txt`` -- an extractor
      cannot make ``folder`` both a file and a directory;
    * ``Folder/a.txt`` plus ``folder/b.txt`` -- two spellings of one parent
      directory, which are two directories on a case-sensitive filesystem and
      one on Windows/``casefold``.

    An identically spelled parent shared by several children is ordinary and
    must stay accepted.  The same applies to repeated explicit directory
    entries with one spelling: they are idempotent, not an alias.  Explicit
    and implicit directories are tracked together, because ``a/b`` makes ``a``
    a directory even when no ``a/`` entry exists.

    ``entries`` is ``(canonical_identity, is_directory)``; identities have
    already passed :func:`identity_problems` and carry no trailing slash.
    """
    files: dict[str, str] = {}
    directories: dict[str, str] = {}
    problems: list[str] = []

    def require_directory(identity: str) -> None:
        key = comparison_key(identity)
        earlier = directories.get(key)
        if earlier is None:
            directories[key] = identity
        elif earlier != identity:
            problems.append(
                "directory case/Unicode alias: "
                f"{identity!r} and {earlier!r} name one directory")

    for identity, is_directory in entries:
        parts = identity.split("/")
        # Every ancestor is a directory whether or not the writer spelled it.
        for index in range(1, len(parts)):
            require_directory("/".join(parts[:index]))
        if is_directory:
            require_directory(identity)
            continue
        key = comparison_key(identity)
        earlier = files.get(key)
        if earlier is not None:
            problems.append(
                "duplicate or Windows-equivalent archive member: "
                f"{identity!r} collides with {earlier!r}")
        else:
            files[key] = identity

    for key, identity in files.items():
        directory = directories.get(key)
        if directory is not None:
            problems.append(
                "file/directory identity collision: "
                f"{identity!r} is a file but {directory!r} is a directory")
    return problems
