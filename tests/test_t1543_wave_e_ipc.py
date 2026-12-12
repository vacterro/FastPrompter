"""T-1543 Wave E -- one storage identity for IPC, mutex and owner namespaces.

The V10 audit found the last fail-open paths: when storage resolution raised,
``ipc_server._server_name()`` returned the production server name and
``_token_path()`` returned the operator's production token file. A malformed
sandbox launch must instead land in the reserved invalid namespace, exactly
like the writer mutex and owner record fixed by T-1542.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

import pytest

from fastprompter.core import ipc_server
from fastprompter.utils import storage_context
from fastprompter.utils.storage_context import (
    ENV_ROOT,
    ENV_TEST_MODE,
    StorageContext,
    StorageViolation,
    create_sandbox,
    current_context,
    install,
    reset,
)

PRODUCTION_TOKEN = os.path.join(tempfile.gettempdir(), "fastprompter_ipc.token")
INVALID_TOKEN = os.path.join(tempfile.gettempdir(),
                             "fastprompter_ipc_sandbox_invalid.token")


@pytest.fixture()
def restore_context():
    original = current_context()
    try:
        yield original
    finally:
        install(original)


def test_valid_sandbox_ipc_identity_matches_the_writer_namespace(restore_context):
    sandbox = create_sandbox("t1543-ipc-valid")
    install(sandbox)

    name = ipc_server._server_name()
    token = ipc_server._token_path()
    assert name != ipc_server.SERVER_NAME
    assert sandbox.nonce in name
    assert name == sandbox.mutex_name
    assert sandbox.nonce in os.path.basename(token)
    assert token != PRODUCTION_TOKEN


def test_unresolved_declared_sandbox_uses_invalid_ipc_names(
        tmp_path, restore_context):
    # A declared root that does not carry a valid marker: resolution raises,
    # but the intent is real, so production names are forbidden.
    missing = tmp_path / "missing-sandbox"
    os.environ[ENV_ROOT] = str(missing)
    os.environ[ENV_TEST_MODE] = "1"
    reset()
    try:
        name = ipc_server._server_name()
        token = ipc_server._token_path()
        assert name == ipc_server._INVALID_SERVER_NAME
        assert name != ipc_server.SERVER_NAME
        assert token == INVALID_TOKEN
        assert token != PRODUCTION_TOKEN
    finally:
        install(restore_context)


def test_empty_nonce_context_uses_invalid_ipc_names(tmp_path, monkeypatch):
    empty = StorageContext(root=str(tmp_path), sandboxed=True, nonce="")
    monkeypatch.setattr(storage_context, "current_context", lambda: empty)
    assert ipc_server._server_name() == ipc_server._INVALID_SERVER_NAME
    assert ipc_server._token_path() == INVALID_TOKEN
    assert empty.mutex_name == ipc_server._INVALID_SERVER_NAME


def test_production_resolution_failure_keeps_production_names(monkeypatch):
    # Without sandbox intent the historical production names must survive a
    # context failure: an ordinary production launch still hands over.
    monkeypatch.setattr(ipc_server, "_sandbox_intent", lambda: False)

    def boom():
        raise StorageViolation("no context yet")

    monkeypatch.setattr(storage_context, "current_context", boom)
    assert ipc_server._server_name() == ipc_server.SERVER_NAME
    assert ipc_server._token_path() == PRODUCTION_TOKEN


def test_cached_context_refuses_a_late_sandbox_switch(restore_context):
    first = create_sandbox("t1543-ipc-first")
    install(first)
    second = create_sandbox("t1543-ipc-second")
    os.environ[ENV_ROOT] = second.root
    try:
        with pytest.raises(StorageViolation):
            current_context()
    finally:
        os.environ[ENV_ROOT] = first.root


def test_cached_production_context_refuses_a_late_sandbox_transition(
        tmp_path, monkeypatch):
    monkeypatch.setattr(storage_context, "test_mode_active", lambda: False)
    for name in (ENV_ROOT, ENV_TEST_MODE, "PYTEST_CURRENT_TEST"):
        monkeypatch.delenv(name, raising=False)
    reset()
    production = current_context()
    assert production.sandboxed is False
    sandbox = create_sandbox("t1543-late-sandbox")
    os.environ[ENV_ROOT] = sandbox.root
    try:
        with pytest.raises(StorageViolation):
            current_context()
    finally:
        os.environ.pop(ENV_ROOT, None)
        reset()


def _child_identity(env_root, test_mode):
    env = dict(os.environ)
    for name in (ENV_ROOT, ENV_TEST_MODE, "PYTEST_CURRENT_TEST"):
        env.pop(name, None)
    if env_root is not None:
        env[ENV_ROOT] = env_root
    if test_mode:
        env[ENV_TEST_MODE] = "1"
    env["QT_QPA_PLATFORM"] = "offscreen"
    src = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "src"))
    code = (
        "import json, sys\n"
        f"sys.path.insert(0, {src!r})\n"
        "from fastprompter.core import ipc_server\n"
        "print(json.dumps({'server': ipc_server._server_name(), "
        "'token': ipc_server._token_path()}))\n"
    )
    result = subprocess.run([sys.executable, "-c", code], env=env,
                            cwd=os.path.dirname(src), capture_output=True,
                            text=True, timeout=60)
    assert result.returncode == 0, result.stderr[-2000:]
    return json.loads(result.stdout)


def test_native_malformed_sandbox_launch_never_uses_production_ipc(tmp_path):
    child = _child_identity(str(tmp_path / "missing-sandbox"), True)
    assert child["server"] == ipc_server._INVALID_SERVER_NAME
    assert child["server"] != ipc_server.SERVER_NAME
    assert os.path.basename(child["token"]) == os.path.basename(INVALID_TOKEN)
    assert os.path.basename(child["token"]) != \
        os.path.basename(PRODUCTION_TOKEN)


def test_native_valid_sandbox_launch_uses_one_nonce_namespace():
    sandbox = create_sandbox("t1543-ipc-child-valid")
    child = _child_identity(sandbox.root, True)
    assert sandbox.nonce in child["server"]
    assert sandbox.nonce in os.path.basename(child["token"])
    assert child["server"] == sandbox.mutex_name


def test_native_production_launch_keeps_production_ipc_names():
    child = _child_identity(None, False)
    assert child["server"] == ipc_server.SERVER_NAME
    assert os.path.basename(child["token"]) == \
        os.path.basename(PRODUCTION_TOKEN)

