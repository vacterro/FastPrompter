"""T-1554 disposable native-enabled canary.

Runs the real public link tokenizer in a fresh child process with
`FASTPROMPTER_RUST_BACKEND=rust`, inside a freshly created storage sandbox, and
requires a native execution receipt. This proves the native-enabled route is
usable from a clean process without touching the operator's storage.

It is a module-level canary, NOT a full interactive GUI acceptance: no
disposable interactive Windows session is available here, and the operator's
live instance owns the production writer mutex. That boundary is named rather
than hidden.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from _sandbox import child_env, run_bounded, sandbox_guard_source

ROOT = Path(__file__).resolve().parents[1]

CHILD = sandbox_guard_source() + r'''
from fastprompter.core import link_tokens, native_backend

text = (
    "# Canary\n"
    "See [doc](docs/a.md) and ![pic](<media/x y.png>) plus "
    "https://example.test/a_(b)?q=1, www.example.test and "
    "[url=mailto:a@b.test]mail[/url] with `[code](no)` and "
    "[url]ftp://files.test/x[/url].\n"
    + ("filler [x](https://example.test/p) text " * 50)
)
tokens = link_tokens.tokenize_block(text)
assert tokens, "tokenizer returned nothing"
assert any(token.kind == "markdown" for token in tokens)
assert any(token.kind == "autolink" for token in tokens)
assert any(token.kind == "bbcode" for token in tokens)
report = native_backend.status()
assert report["native_available"] is True, report["load_error"]
assert not report["fallbacks"], report["fallbacks"]
assert not report["mismatches"], report["mismatches"]
receipts = report["receipts"]["link_tokens.tokenize_block"]
assert receipts.get("native", 0) >= 1, receipts
assert native_backend.native_execution_count() >= 1
print("CANARY_OK", len(tokens))
'''


def test_native_enabled_canary_runs_in_a_disposable_sandbox(tmp_path):
    env, sandbox = child_env("t1554-canary", parent_root=str(tmp_path))
    env["FASTPROMPTER_RUST_BACKEND"] = "rust"
    env["PYTHONPATH"] = str(ROOT / "src") + os.pathsep + env.get("PYTHONPATH", "")
    result = run_bounded(
        [sys.executable, "-c", CHILD],
        timeout=180,
        cwd=str(ROOT),
        env=env,
        text=True,
    )
    assert result.returncode == 0, (result.stdout, result.stderr)
    assert "CANARY_OK" in result.stdout
    assert (Path(sandbox.root) / "sandbox.json").is_file()
