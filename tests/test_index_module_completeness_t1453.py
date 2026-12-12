"""T-1453 (SRC-147) — the git index must be a tree that can import itself.

T-1453: `src/fastprompter/main.py`, `ui/editor.py`, `ui/markdown_highlighter.py`
and `core/rich_preview.py` were staged while importing
`fastprompter.core.interval_schedule` and `fastprompter.core.link_tokens`, and
neither module was in the index or in HEAD. `git checkout-index -a` produced a
tree whose own `main.py` raised ModuleNotFoundError, so any commit from that
index would have shipped a broken build.

The control reads the STAGED text (`git cat-file` on the index blob), never the
working tree, because the working tree is what made the defect invisible: the
two modules were present on disk the whole time.

T-1509 (SRC-184) — cost: the original implementation spawned one `git show`
per staged source file (~500 processes on Windows, 111 s measured). The staged
blob contents now arrive in ONE `git cat-file --batch` stream. Blob identity,
not path, is what is read, so the staged-vs-worktree distinction is preserved
exactly; the negative controls below prove it.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = "src/"


def _git(root: Path, *args: str, input_bytes: bytes | None = None) -> bytes:
    return subprocess.run(
        ["git", *args], cwd=root, check=True,
        capture_output=True, input=input_bytes,
    ).stdout


def _index_blobs(root: Path = ROOT) -> dict[str, bytes]:
    """Every staged blob whose path is Python source under src/, in one stream.

    `git cat-file --batch` answers `"<sha> missing"` for an object it cannot
    read; a missing staged blob is a broken index, so that is an assertion,
    never a silent skip.
    """
    staged = _git(root, "ls-files", "--stage", "-z").split(b"\0")
    wanted: dict[str, str] = {}
    for record in staged:
        if not record:
            continue
        meta, _, raw_path = record.partition(b"\t")
        parts = meta.split()
        if len(parts) != 3 or parts[2] != b"0":
            continue  # unmerged entries belong to a conflict, not this control
        path = raw_path.decode("utf-8", "surrogateescape").replace("\\", "/")
        if not path.startswith(SRC) or not path.endswith(".py"):
            continue
        wanted[path] = parts[1].decode("ascii")
    if not wanted:
        return {}
    request = "".join(f"{sha}\n" for sha in sorted(set(wanted.values()))).encode("ascii")
    data = _git(root, "cat-file", "--batch", input_bytes=request)
    blobs: dict[str, bytes] = {}
    pos = 0
    while pos < len(data):
        newline = data.index(b"\n", pos)
        header = data[pos:newline].decode("utf-8", "replace")
        pos = newline + 1
        parts = header.split()
        if len(parts) < 3:
            raise AssertionError(f"git cat-file could not read a staged blob: {header!r}")
        sha, kind, size_text = parts[0], parts[1], parts[2]
        size = int(size_text)
        body = data[pos:pos + size]
        if len(body) != size:
            raise AssertionError(f"truncated git cat-file stream for {sha}")
        pos += size + 1  # the payload is followed by a single LF
        if kind != "blob":
            raise AssertionError(f"staged object {sha} is a {kind}, not a blob")
        blobs[sha] = body
    return {path: blobs[sha] for path, sha in wanted.items()}


def _indexed_files(root: Path = ROOT) -> set[str]:
    return {
        record.replace("\\", "/")
        for record in _git(root, "ls-files", "-z").decode("utf-8", "surrogateescape").split("\0")
        if record
    }


def _imported_modules(text: str) -> set[str]:
    """Every dotted `fastprompter.*` module the staged source names."""
    mods: set[str] = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.ImportFrom) and node.module:
            if node.module.startswith("fastprompter"):
                mods.add(node.module)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("fastprompter"):
                    mods.add(alias.name)
    return mods


def _module_path(module: str) -> list[str]:
    base = SRC + module.replace(".", "/")
    return [f"{base}.py", f"{base}/__init__.py"]


def _is_indexed(module: str, indexed: set[str]) -> bool:
    """A module is present as a file, a package ``__init__``, or -- for the
    implicit namespace packages this tree uses (``fastprompter.core`` and
    ``fastprompter.ui`` carry no ``__init__.py``) -- as a directory that
    already holds at least one indexed file."""
    if any(candidate in indexed for candidate in _module_path(module)):
        return True
    prefix = SRC + module.replace(".", "/") + "/"
    return any(p.startswith(prefix) for p in indexed)


def _offenders(root: Path = ROOT) -> list[str]:
    """The finding itself, factored out so temp-repo controls run the same code."""
    indexed = _indexed_files(root)
    offenders: list[str] = []
    for path, body in sorted(_index_blobs(root).items()):
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:  # a non-UTF-8 data file staged under src/
            continue
        try:
            mods = _imported_modules(text)
        except SyntaxError:  # a data file staged under src/, not a module
            continue
        for module in mods:
            if not _is_indexed(module, indexed):
                offenders.append(f"{path} imports {module}, which the index lacks")
    return offenders


def test_index_contains_every_module_its_own_sources_import():
    offenders = _offenders()
    assert not offenders, "\n".join(offenders)


def test_the_two_modules_that_were_missing_are_indexed():
    """The named defect, asserted directly so a future index rewrite cannot
    re-drop them behind the general control's back."""
    indexed = _indexed_files()
    for module in ("fastprompter.core.interval_schedule",
                   "fastprompter.core.link_tokens"):
        assert _is_indexed(module, indexed), (
            f"{module} is imported by staged sources but absent from the index"
        )


def test_indexed_tree_imports_its_own_package(tmp_path):
    """End to end: materialize the index and import the package out of it."""
    prefix = tmp_path / "index_tree"
    prefix.mkdir()
    _git(ROOT, "checkout-index", "-a", f"--prefix={prefix}{'/'}")

    script = (
        "import fastprompter.core.interval_schedule, "
        "fastprompter.core.link_tokens, fastprompter.core.rich_preview, "
        "fastprompter.main\nprint('ok')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script],
        cwd=tmp_path, capture_output=True, text=True, encoding="utf-8",
        env={**os.environ, "PYTHONPATH": str(prefix / "src")},
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip().endswith("ok")


# ==========================================================================
# T-1509 negative controls — the staged index, not the working tree
# ==========================================================================

def _temp_repo(root: Path) -> Path:
    (root / "src" / "fastprompter" / "pkg").mkdir(parents=True)
    (root / "src" / "fastprompter" / "__init__.py").write_text("", encoding="utf-8")
    (root / "src" / "fastprompter" / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (root / "src" / "fastprompter" / "pkg" / "dep.py").write_text("VALUE = 1\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t1509@example.invalid")
    _git(root, "config", "user.name", "T-1509")
    _git(root, "config", "core.autocrlf", "false")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    return root


def _stage(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    _git(root, "add", "--", rel)


def test_control_reads_the_staged_blob_not_the_working_tree(tmp_path):
    repo = _temp_repo(tmp_path)
    _stage(repo, "src/fastprompter/pkg/uses.py",
           "import fastprompter.pkg.dep\n")
    # The worktree now imports a module the index lacks. The control must not
    # see this edit, because it is not what a commit would ship.
    (repo / "src" / "fastprompter" / "pkg" / "uses.py").write_text(
        "import fastprompter.pkg.absent_worktree_only\n", encoding="utf-8")
    assert _offenders(repo) == []


def test_control_missing_staged_dependency_is_detected(tmp_path):
    repo = _temp_repo(tmp_path)
    _stage(repo, "src/fastprompter/pkg/uses.py",
           "import fastprompter.pkg.dep\nimport fastprompter.pkg.absent\n")
    offenders = _offenders(repo)
    assert any("fastprompter.pkg.absent" in entry for entry in offenders), offenders


def test_control_working_tree_only_module_does_not_satisfy(tmp_path):
    repo = _temp_repo(tmp_path)
    _stage(repo, "src/fastprompter/pkg/uses.py",
           "import fastprompter.pkg.ghost\n")
    (repo / "src" / "fastprompter" / "pkg" / "ghost.py").write_text(
        "VALUE = 1\n", encoding="utf-8")  # untracked: not in the index
    offenders = _offenders(repo)
    assert any("fastprompter.pkg.ghost" in entry for entry in offenders), offenders


def test_control_head_only_module_does_not_satisfy(tmp_path):
    repo = _temp_repo(tmp_path)
    _git(repo, "rm", "-q", "--cached", "src/fastprompter/pkg/dep.py")
    _stage(repo, "src/fastprompter/pkg/uses.py",
           "import fastprompter.pkg.dep\n")
    offenders = _offenders(repo)
    assert any("fastprompter.pkg.dep" in entry for entry in offenders), offenders


def test_control_newly_staged_dependency_satisfies(tmp_path):
    repo = _temp_repo(tmp_path)
    _stage(repo, "src/fastprompter/pkg/uses.py",
           "import fastprompter.pkg.dep\nimport fastprompter.pkg.fresh\n")
    _stage(repo, "src/fastprompter/pkg/fresh.py", "VALUE = 2\n")
    assert _offenders(repo) == []


def test_control_namespace_package_directory_satisfies(tmp_path):
    repo = _temp_repo(tmp_path)
    _stage(repo, "src/fastprompter/nspace/holder.py", "VALUE = 3\n")
    # fastprompter.nspace has no __init__.py; an indexed file inside it makes
    # the namespace package real, which is exactly how core/ and ui/ work.
    (repo / "src" / "fastprompter" / "pkg" / "uses.py").write_text(
        "import fastprompter.nspace.holder\n", encoding="utf-8")
    _git(repo, "add", "--", "src/fastprompter/pkg/uses.py")
    assert _offenders(repo) == []


def test_control_invalid_staged_syntax_is_skipped(tmp_path):
    repo = _temp_repo(tmp_path)
    _stage(repo, "src/fastprompter/pkg/data.py", "this is not python (\n")
    assert _offenders(repo) == []


def test_control_unicode_path_is_read(tmp_path):
    repo = _temp_repo(tmp_path)
    _stage(repo, "src/fastprompter/pkg/café.py", "VALUE = 4\n")
    _stage(repo, "src/fastprompter/pkg/uses.py",
           "import fastprompter.pkg.café\n")
    assert _offenders(repo) == []


def test_control_rename_is_seen_from_the_index(tmp_path):
    repo = _temp_repo(tmp_path)
    _stage(repo, "src/fastprompter/pkg/uses.py",
           "import fastprompter.pkg.renamed\n")
    _git(repo, "mv", "src/fastprompter/pkg/dep.py", "src/fastprompter/pkg/renamed.py")
    _stage(repo, "src/fastprompter/pkg/renamed.py", "VALUE = 5\n")
    assert _offenders(repo) == []
    _git(repo, "rm", "-q", "--cached", "src/fastprompter/pkg/renamed.py")
    assert any("fastprompter.pkg.renamed" in entry for entry in _offenders(repo))
