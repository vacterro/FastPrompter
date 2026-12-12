"""Reconstruct the PRE-T-1512 subject copies for the regression pair.

Run once: builds .saipen/evidence/pre/t1512/{_codex_probe.py,codex.py} by
reversing the T-1512 edits. The result must be byte-comparable with the
pre-fix behaviour (missing CLI -> raw FileNotFoundError summary).
"""

import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / ".saipen" / "evidence" / "pre" / "t1512"

PROBE = ROOT / "src" / "fastprompter" / "core" / "usage_limits" / "providers" / "_codex_probe.py"
PROVIDER = ROOT / "src" / "fastprompter" / "core" / "usage_limits" / "providers" / "codex.py"


def reverse(text: str, pairs) -> str:
    for old, new in pairs:
        assert old in text, f"anchor missing: {old[:60]!r}"
        text = text.replace(old, new, 1)
    return text


probe = PROBE.read_text(encoding="utf-8")
probe = reverse(probe, [
    (
        "import json\nimport os\nimport subprocess\nimport threading\nimport time\n\n"
        "from fastprompter.core.usage_limits.cli_tools import (\n"
        "    resolve_binary,\n    silent_creationflags,\n    silent_startupinfo,\n)\n"
        "from fastprompter.core.usage_limits.model import UNAVAILABLE, qualified_key",
        "import functools\nimport json\nimport os\nimport subprocess\nimport threading\n"
        "import time\n\nfrom fastprompter.core.usage_limits.cli_tools import (\n"
        "    silent_creationflags,\n    silent_startupinfo,\n)\n"
        "from fastprompter.core.usage_limits.model import qualified_key",
    ),
    (
        '\n\nclass CliNotInstalledError(RuntimeError):\n'
        '    """The Codex CLI is absent, so no app-server can be spawned.\n\n'
        "    A distinct type because it is a STATE of this machine, not a probe fault:\n"
        "    it maps to ``UNAVAILABLE`` with an actionable summary, never to the raw\n"
        "    ``FileNotFoundError`` that ``Popen`` used to raise into the header.\n"
        '    """\n',
        "",
    ),
    (
        "\n\n# Shown in place of a reading when the CLI itself is absent. The Codex CLI is\n"
        "# the ONLY source of Codex quota, so this is a machine state with one remedy,\n"
        "# not a probe failure: it names the missing piece and where to fix it.\n"
        "CLI_NOT_INSTALLED_SUMMARY = (\n"
        '    "Codex CLI is not installed \u2014 install it in AI Limit Settings, then "\n'
        '    "refresh")',
        "",
    ),
    (
        'def _resolve_codex_cmd() -> str:\n'
        '    """Absolute path to the Codex CLI, or ``""`` when it is not installed.\n\n'
        "    ``resolve_binary`` covers PATH *and* the installer's own directories, so a\n"
        "    CLI installed while FastPrompter is running is still found. No placeholder\n"
        "    command is ever returned: handing a nonexistent ``codex.cmd`` to ``Popen``\n"
        "    is what produced ``FileNotFoundError: [WinError 2]`` in the header. The\n"
        "    result is deliberately NOT cached, or a CLI installed after startup would\n"
        "    stay invisible until restart.\n"
        '    """\n'
        '    return resolve_binary("codex")',
        "@functools.lru_cache(maxsize=1)\n"
        "def _resolve_codex_cmd() -> str:\n"
        '    if os.name != "nt":\n'
        '        return "codex"\n'
        '    for name in ("codex.cmd", "codex.exe", "codex.bat"):\n'
        '        for base in os.environ.get("PATH", "").split(os.pathsep):\n'
        "            if not base:\n                continue\n"
        "            cand = os.path.join(base, name)\n"
        "            if os.path.isfile(cand):\n                return cand\n"
        '    return "codex.cmd"',
    ),
    (
        '    cmd = codex_cmd or _resolve_codex_cmd()\n    if not cmd:\n'
        '        raise CliNotInstalledError("codex")\n',
        "    cmd = codex_cmd or _resolve_codex_cmd()\n",
    ),
    (
        "    except (CliNotInstalledError, FileNotFoundError):\n"
        "        # A resolved binary can still vanish between the lookup and the spawn;\n"
        "        # that race must read as the same machine state, never as a probe fault.\n"
        '        return {"ok": False, "status": UNAVAILABLE,\n'
        '                "error_code": "cli_not_installed",\n'
        '                "error": CLI_NOT_INSTALLED_SUMMARY,\n'
        '                "five_hour": {"available": False}, "weekly": {"available": False}}\n',
        "",
    ),
    (
        "    except (CliNotInstalledError, FileNotFoundError):\n"
        '        return {"ok": False, "error_code": "cli_not_installed",\n'
        '                "error": CLI_NOT_INSTALLED_SUMMARY}\n',
        "",
    ),
])

provider = PROVIDER.read_text(encoding="utf-8")
provider = reverse(provider, [
    (
        '            # The probe may already know WHY (``cli_not_installed``); that code\n'
        "            # is what the header and the troubleshooter key on, so it wins over\n"
        "            # the generic fallback below.\n"
        '            code = str(result.get("error_code") or "") or (\n'
        '                "identity_mismatch" if st == "IDENTITY_MISMATCH" else (\n'
        '                    "auth_required" if st == "AUTH_REQUIRED" else "probe_failed"\n'
        "                )\n            )",
        '            code = "identity_mismatch" if st == "IDENTITY_MISMATCH" else (\n'
        '                "auth_required" if st == "AUTH_REQUIRED" else "probe_failed"\n'
        "            )",
    ),
])

(OUT / "_codex_probe.py").write_text(probe, encoding="utf-8")
(OUT / "codex.py").write_text(provider, encoding="utf-8")
print("wrote", OUT / "_codex_probe.py", OUT / "codex.py")
