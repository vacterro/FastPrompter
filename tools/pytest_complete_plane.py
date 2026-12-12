"""Canonical, inventory-producing complete-plane pytest execution.

A complete-plane baseline is not a claim about nominal argv. The runner loads
this module in the pytest process, freezes the final selected node identities,
and writes a hash-bound inventory before any test can execute. The parent then
reconciles that inventory with the JUnit produced by the same invocation.

T-1519: identity is EXACT. The inventory keeps the whole node id, including the
parametrization suffix, and an executed-node log written from the runtest
protocol records which of those frozen identities actually executed. The JUnit
`classname`/`name` pair is then reconstructed for every inventory node with the
same splitting rule pytest itself uses (`mangle_test_address`: partition at the
first `[` before splitting `::`), so the XML is compared case by case instead
of by base-function counts. A substituted parameter case can no longer hide
behind an equal number of same-named tests.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path

import pytest
from verified_baseline import EFFECTIVE_SELECTION_KEYS

INVENTORY_ENV = "FASTPROMPTER_COMPLETE_PLANE_INVENTORY"
INVENTORY_SCHEMA = 2
OUTCOME_SCHEMA = 2
EXECUTED_SCHEMA = 2
#: Names the rendering rule the parent applies to the JUnit attributes. A
#: future pytest generation that changes its mangling must fail loudly instead
#: of being compared with the old rule.
JUNIT_IDENTITY_SCHEME = "pytest-junit-xunit2-pairs-v1"

_EXECUTED: list[dict] = []


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_nodeid_parts(nodeid: str, location) -> str:
    """The frozen identity of one pytest node, with its parameter suffix intact.

    Only the FILE half is normalised (through `item.location`, so a node whose
    id was built from a different base still names the same file). The suffix
    -- including every parameter case -- is preserved byte for byte: identity
    is what proves that the case which executed is the case that was collected.

    Separator normalisation touches the file component only. pytest's own
    parametrization ids escape non-ASCII and control characters as PYTHON
    escapes (`h\xe9llo`, `nl\nhere`), so rewriting backslashes across the whole
    id would silently corrupt the very identity being frozen (T-1519).
    """
    file_part, separator, suffix = nodeid.partition("::")
    file_part = file_part.replace("\\", "/")
    if not file_part.startswith("tests/") and not file_part.startswith("tests_smoke/"):
        return nodeid
    if not location or not isinstance(location[0], str) or not location[0].endswith(".py"):
        return nodeid
    relative = location[0].replace("\\", "/")
    return f"{relative}::{suffix}" if suffix else relative


def _identity(item) -> dict:
    nodeid = _canonical_nodeid_parts(item.nodeid, getattr(item, "location", None))
    location = getattr(item, "location", None)
    return {
        "nodeid": nodeid,
        "file": item.nodeid.split("::", 1)[0].replace("\\", "/"),
        "line": location[1] if location and isinstance(location[1], int) else None,
    }


def _atomic_write(path: Path, payload: bytes) -> None:
    """Publish exactly the bytes a companion digest describes.

    `write_text` translates newlines on Windows, so the published file would
    not be the byte string whose SHA-256 was just written next to it -- the
    artifact then never authenticates (T-1517 SCOUT).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_bytes(payload)
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _atomic_json(path: Path, payload: dict) -> None:
    _atomic_write(
        path, (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8"))


def _write_with_companion(path: Path, payload: dict) -> str:
    """Publish an artifact and the digest of the exact bytes published."""
    encoded = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode("utf-8")
    digest = _digest(encoded)
    _atomic_write(
        path.with_name(path.name + ".sha256"), (digest + "\n").encode("ascii"))
    _atomic_write(path, encoded)
    return digest


def effective_selection(config) -> dict:
    """The selection semantics the run ACTUALLY has, whatever its argv says.

    A complete-plane claim cannot be built from nominal arguments: `-k` may
    arrive through PYTEST_ADDOPTS and a plugin may deselect items during
    collection. This is the observed state, and the parent refuses publication
    when any field is set instead of sanitizing the environment first (which
    would hide the bypass rather than detect it). The key set is imported
    from the validator so the recorder and the refuser cannot drift.
    """
    option = config.option
    dist = str(getattr(option, "dist", "no") or "no").strip().lower()
    observed = {
        "keyword": option.keyword or "",
        "markexpr": option.markexpr or "",
        "collect_only": bool(getattr(option, "collectonly", False)),
        "maxfail": int(getattr(option, "maxfail", 0) or 0),
        "last_failed": bool(getattr(option, "lf", False)),
        "failed_first": bool(getattr(option, "ff", False)),
        "stepwise": bool(getattr(option, "stepwise", False)),
        # A distributed run writes one inventory per worker, so no single
        # inventory can prove the whole plane; `no` is the only neutral value.
        "dist": "" if dist in ("", "no", "none") else dist,
    }
    return {key: observed[key] for key in EFFECTIVE_SELECTION_KEYS}


def pytest_collection_finish(session) -> None:
    """Freeze the selected node identities and the effective selection."""
    target = os.environ.get(INVENTORY_ENV)
    if not target:
        return
    config = session.config
    # One process may host more than one pytest session; the executed log
    # belongs to THIS session only.
    _EXECUTED.clear()

    selected = sorted((_identity(item) for item in session.items), key=lambda row: row["nodeid"])
    files = sorted({row["file"] for row in selected})
    payload = {
        "schema": INVENTORY_SCHEMA,
        "kind": "complete-plane-execution-inventory",
        "identity_scheme": JUNIT_IDENTITY_SCHEME,
        "root": str(config.rootpath),
        "selected_node_count": len(selected),
        "selected_test_files": files,
        "selected_nodes": selected,
        "effective": {
            **effective_selection(config),
            "root": str(config.rootpath),
            "config_file": str(config.inipath) if config.inipath else None,
            "python_files": config.getini("python_files"),
            "python_classes": config.getini("python_classes"),
            "python_functions": config.getini("python_functions"),
            "norecursedirs": config.getini("norecursedirs"),
            "testpaths": config.getini("testpaths"),
            "addopts": config.getini("addopts"),
            "plugins": sorted(
                str(name) for name, plugin in config.pluginmanager.list_name_plugin()
                if plugin is not None),
        },
    }
    _write_with_companion(Path(target), payload)


def pytest_runtest_logfinish(nodeid, location) -> None:
    """Record one REAL execution after the runtest protocol for that item.

    Collection cannot reach this hook: a `--collect-only` session (or a run
    that dies before running) leaves the log empty, so the parent can refuse a
    claim of execution completeness instead of inferring it from a collection
    count (T-1519).
    """
    if not os.environ.get(INVENTORY_ENV):
        return
    _EXECUTED.append(_identity_for(nodeid, location))


def _identity_for(nodeid: str, location) -> dict:
    return {
        "nodeid": _canonical_nodeid_parts(nodeid, location),
        "file": nodeid.split("::", 1)[0].replace("\\", "/"),
    }


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus) -> None:
    """Certify completion only after the normal session hooks have all run."""
    target = os.environ.get(INVENTORY_ENV)
    if not target:
        return
    path = Path(target)
    try:
        json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise pytest.UsageError(f"complete-plane inventory is unreadable: {exc}") from exc
    executed_path = path.with_name(path.name + ".executed.json")
    executed = sorted(_EXECUTED, key=lambda row: row["nodeid"])
    executed_sha = _write_with_companion(executed_path, {
        "schema": EXECUTED_SCHEMA,
        "kind": "complete-plane-executed-nodes",
        "identity_scheme": JUNIT_IDENTITY_SCHEME,
        "executed_node_count": len(executed),
        "executed_nodes": executed,
    })
    completed = {
        "schema": OUTCOME_SCHEMA,
        "kind": "complete-plane-execution-outcome",
        "exit_code": int(exitstatus),
        "session_testsfailed": int(session.testsfailed),
        "session_shouldfail": str(getattr(session.shouldfail, "message", "") or ""),
        "inventory_sha256": path.with_name(path.name + ".sha256").read_text(
            encoding="ascii").strip(),
        "executed_sha256": executed_sha,
        "executed_node_count": len(executed),
    }
    _atomic_json(path.with_name(path.name + ".outcome.json"), completed)
