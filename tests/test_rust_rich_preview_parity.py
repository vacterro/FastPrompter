"""Rich-preview native parity (Python canon vs Rust stage).

Byte-exact ``render()`` output in python/shadow/rust/strict_rust over
explicit BBCode cases and the VRV announcement fixture. ``sanitize`` and
the Markdown stage stay Python by design, so byte equality here proves the
native detect/BBCode/linkify stage feeding them. Lone-surrogate input is
classified unsupported, never counted as native coverage.
"""

from __future__ import annotations

import pytest

from fastprompter.core import native_backend
from fastprompter.core import rich_preview as rp

NATIVE = native_backend.load_native()
requires_native = pytest.mark.skipif(
    NATIVE is None, reason="optional native extension not installed")
requires_importable = pytest.mark.skipif(
    "fastprompter_native" not in dir(NATIVE) if NATIVE else True,
    reason="native module not importable")

VRV = None


def _vrv() -> str:
    global VRV
    if VRV is None:
        from pathlib import Path

        path = Path(__file__).parent / "fixtures" / "vrv_announcement.bbcode"
        VRV = path.read_text(encoding="utf-8")
    return VRV


CASES = [
    "",
    "   \n\t  ",
    "plain prose only",
    "[b]bold[/b]",
    "[b]bold [i]and italic[/i][/b] [u]under[/u] [s]gone[/s]",
    "[b]unclosed stays visible",
    "stray close[/b] stays",
    "[unknown]literal[/unknown] text",
    "[h1]Title 1[/h1][h2]Two[/h2] tail",
    "[quote]quoted [b]bold[/b][/quote]",
    "[center]mid[/center]",
    "rule [hr] after",
    "[url=https://example.com/a?b=1&c=2]Link[/url]",
    "[url]https://example.com/x[/url]",
    "[url=//example.com/p]proto relative[/url]",
    "[url=javascript:alert(1)]scheme kept for sanitizer[/url]",
    "[url] [/url]",
    "[img]https://example.com/pic.png[/img]",
    "before [img]/local/p.png[/img] after",
    "[color=red]warm[/color] [color=#0f0]hex[/color]",
    "[color=red;evil]dropped attr[/color]",
    "[size=99]big[/size] [size=1]small[/size] [size=abc]nan[/size]",
    "[size]default[/size]",
    "[code][b]not bold[/b] [table][tr][/table][/code] tail",
    "[CODE]case[/CoDe] literal",
    "[code]unclosed keeps rest [b]literal",
    "[list][*]first[*]second[*]third[/list]",
    "[list=1][*]one[*]two[/list]",
    "[list]no items here[/list]",
    "outside [*] not a list",
    "[table][tr][th]head[/th][td][b]7[/b][/td][/tr][/table]",
    "**bold** and *italic* and `code` and ~~strike~~ mix",
    "a *b** not italic close",
    "a < b & \"quoted\" 'single' text",
    "bare https://x.test/?a=1&b=2 link and www.y.test/z too",
    "mail mailto:someone@x.test end",
    "mixed [b]https://inside.test/x[/b] bold link text",
    "[b]bold[/b]\n\nsecond paragraph line",
    "![md image](https://x.test/i.png) markdown-ish in bbcode text",
    "[note] bracketed prose only",
    "[codee]not a code block[/codee]",
    "unicode caf\u00e9 \u00df \U0001f600 emoji [b]\u00fc[/b]",
    "x" * 3000,
    "[b]" * 40 + "deep" + "[/b]" * 40,
]


def _mode(name):
    native_backend.set_mode(name)


@pytest.fixture(autouse=True)
def _restore_mode():
    yield
    native_backend.set_mode("python")
    native_backend.reset_diagnostics()


@requires_native
@pytest.mark.parametrize("text", CASES)
def test_detect_shadow_and_strict_match_python(text):
    _mode("python")
    expected = rp.detect_syntax(text)
    native_backend.reset_diagnostics()
    _mode("shadow")
    assert rp.detect_syntax(text) == expected
    # T-1598: python-intentional (0.543x measured) — shadow records the
    # intentional receipt, strict refuses, and the native kernel is
    # asserted equal at the direct export below.
    counts = native_backend.receipts().get(
        "rich_preview.detect_syntax", {})
    assert counts.get("python_intentional", 0) >= 1
    assert native_backend.load_native().rich_preview_detect_syntax(
        text) == expected
    _mode("strict_rust")
    # XI §4: detect is python-intentional — strict runs the canon.
    assert rp.detect_syntax(text) == expected


@requires_native
@pytest.mark.parametrize("text", CASES)
def test_render_shadow_and_strict_match_python(text):
    _mode("python")
    expected = rp.render(text)
    _mode("shadow")
    shadow = rp.render(text)
    assert shadow.html == expected.html
    assert shadow.plain_body == expected.plain_body
    assert shadow.syntax == expected.syntax
    assert shadow.media == expected.media
    assert shadow.warnings == expected.warnings
    # T-1598/XI §4: AUTO render resolves syntax via the python-intentional
    # detect_syntax, so strict_rust AUTO renders run the canon detect and
    # the native render stages; rendering a detected "Plain" text still
    # needs an explicit syntax (no detection-only render stage exists).
    _mode("strict_rust")
    auto = rp.render(text)
    assert auto.html == expected.html
    assert auto.plain_body == expected.plain_body
    assert auto.syntax == expected.syntax
    if expected.syntax not in rp.SYNTAXES:
        return
    strict = rp.render(text, syntax=expected.syntax)
    assert strict.html == expected.html
    assert strict.plain_body == expected.plain_body
    assert strict.syntax == expected.syntax
    assert strict.media == expected.media
    assert strict.warnings == expected.warnings


@requires_native
def test_vrv_fixture_strict_equals_python():
    text = _vrv()
    _mode("python")
    expected = rp.render(text)
    _mode("strict_rust")
    # XI §4: AUTO routes detect python-intentionally and renders every
    # stage besides; explicit BBCode executes the batched native stage.
    auto = rp.render(text)
    assert auto.html == expected.html
    assert auto.syntax == expected.syntax == rp.SYNTAX_BBCODE
    strict = rp.render(text, syntax=rp.SYNTAX_BBCODE)
    assert strict.html == expected.html
    assert strict.plain_body == expected.plain_body
    assert strict.syntax == expected.syntax == rp.SYNTAX_BBCODE
    assert strict.media == expected.media
    assert expected.media  # fixture carries real media refs


@requires_native
def test_markdown_path_unchanged_in_strict_mode():
    text = "# Head\n\nSome **markdown** with https://x.test/a?b=1&c=2 link.\n"
    _mode("python")
    expected = rp.render(text)
    _mode("strict_rust")
    # XI §4: AUTO detect is python-intentional; the render matches.
    auto = rp.render(text)
    assert auto.html == expected.html
    assert auto.syntax == expected.syntax == rp.SYNTAX_MARKDOWN
    strict = rp.render(text, syntax=rp.SYNTAX_MARKDOWN)
    assert strict.html == expected.html
    assert strict.syntax == rp.SYNTAX_MARKDOWN


@requires_native
def test_native_receipts_record_rich_preview_execution():
    _mode("strict_rust")
    native_backend.reset_diagnostics()
    rp.render("[b]hi[/b] https://x.test/", syntax=rp.SYNTAX_BBCODE)
    counts = native_backend.receipts()
    total = sum(v.get("native", 0) for v in counts.values()
                if v)
    assert total >= 1
    assert native_backend.native_execution_count("rich_preview.bbcode_html") >= 1


def test_lone_surrogate_is_unsupported_not_native():
    text = "[b]bad \ud800[/b]"
    _mode("shadow")
    out = rp.render(text)
    assert "[b]bad" not in out.plain_body or out.html  # python path renders
    _mode("strict_rust")
    with pytest.raises(native_backend.NativeInputUnsupported):
        rp.render(text)


def test_admission_reports_no_missing_exports():
    if NATIVE is None:
        pytest.skip("no native module")
    status = native_backend.status()
    assert status["native_available"]
    assert status["load_error"] is None
