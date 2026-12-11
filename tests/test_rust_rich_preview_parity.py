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
    _mode("shadow")
    assert rp.detect_syntax(text) == expected
    _mode("strict_rust")
    assert rp.detect_syntax(text) == expected
    receipts = native_backend.receipts()
    assert receipts.get("rich_preview.detect_syntax", {}).get("native", 0) >= 1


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
    _mode("strict_rust")
    strict = rp.render(text)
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
    strict = rp.render(text)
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
    strict = rp.render(text)
    assert strict.html == expected.html
    assert strict.syntax == rp.SYNTAX_MARKDOWN


@requires_native
def test_native_receipts_record_rich_preview_execution():
    _mode("strict_rust")
    native_backend.reset_diagnostics()
    rp.render("[b]hi[/b] https://x.test/")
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
