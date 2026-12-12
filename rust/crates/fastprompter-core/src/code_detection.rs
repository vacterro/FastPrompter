//! Smart Code Runner detection: a 1:1 port of
//! `fastprompter.core.code_detection` (the `detect_all` pipeline).
//!
//! The whole pipeline runs in one batch crossing: the fenced-block scan
//! (`_FENCE_RE` with `re.MULTILINE | re.DOTALL`, lazy body up to the next
//! line-start fence), the shebang parse (`_SHEBANG_RE` plus the `env`
//! rewrite), the selection/caret/document precedence, and the nine
//! language-pattern scores (`findall` counts per line). Character classes
//! (`\w`, `\s`, `str.strip()`/`split()`) use the generated Python-parity
//! tables in `unicode_compat` (Unicode 15.0), and every offset is a
//! Unicode scalar (Python `str`) index.
//!
//! The language scoring patterns compile once (`OnceLock`) and use the
//! `regex` crate's leftmost-first semantics with the canon's alternative
//! order, so match counts agree with Python's `findall` counts.

use std::sync::OnceLock;

use regex::Regex;

use crate::hashtags;
use crate::unicode_compat as uc;

/// One detected runnable code region (canon `CodeCandidate` minus the
/// Python-side `document_id`/`revision`, which the wrapper stamps).
#[derive(Clone, Debug, PartialEq)]
pub struct Candidate {
    pub language: String,
    pub source: String,
    pub start: usize,
    pub end: usize,
    pub confidence: f64,
    pub reason: String,
    pub ambiguous: bool,
}

fn is_space(ch: char) -> bool {
    uc::is_space(ch)
}

/// Python `str.strip()` over a char slice: the trimmed sub-slice.
fn trimmed(chars: &[char]) -> &[char] {
    let mut start = 0;
    let mut end = chars.len();
    while start < end && is_space(chars[start]) {
        start += 1;
    }
    while end > start && is_space(chars[end - 1]) {
        end -= 1;
    }
    &chars[start..end]
}

fn slice_string(chars: &[char]) -> String {
    chars.iter().collect()
}

/// Canon `LANGUAGE_INFO` keys.
fn language_known(lang: &str) -> bool {
    matches!(
        lang,
        "powershell"
            | "pwsh"
            | "cmd"
            | "python"
            | "javascript"
            | "js"
            | "ahk"
            | "ahk2"
            | "vbs"
            | "bash"
            | "ruby"
            | "php"
            | "perl"
            | "lua"
    )
}

/// Canon `_FENCE_ALIASES`: alias -> canonical key (identity when absent).
fn fence_alias(lang_raw: &str) -> &str {
    match lang_raw {
        "ps" | "ps1" | "powershell" => "powershell",
        "pwsh" => "pwsh",
        "bat" | "cmd" | "batch" | "shell" => "cmd",
        "py" | "python" | "python3" => "python",
        "js" | "javascript" | "node" | "nodejs" => "javascript",
        "ahk" | "ahk2" | "autohotkey" => "ahk",
        "vbs" | "vbscript" => "vbs",
        "sh" | "bash" | "zsh" => "bash",
        "rb" | "ruby" => "ruby",
        "php" => "php",
        "pl" | "perl" => "perl",
        "lua" => "lua",
        other => other,
    }
}

/// Canon `_SHEBANG_MAP`: interpreter -> canonical key.
fn shebang_language(interp: &str) -> Option<&'static str> {
    Some(match interp {
        "python" | "python3" | "python2" => "python",
        "node" | "nodejs" => "javascript",
        "bash" | "sh" | "zsh" => "bash",
        "ruby" => "ruby",
        "perl" => "perl",
        "php" => "php",
        "lua" => "lua",
        "pwsh" => "pwsh",
        "powershell" => "powershell",
        _ => return None,
    })
}

/// One `_FENCE_RE` match over `chars`: (lang range, body range), char
/// offsets. Mirrors `^```(\w+)\s*\n(.*?)^``` ` (MULTILINE | DOTALL):
/// the opening fence must sit at a line start; `\s*\n` is greedy, so the
/// newline consumed is the LAST one in the whitespace run after the
/// language word; the body ends at the earliest later line-start fence.
fn fence_matches(chars: &[char]) -> Vec<((usize, usize), (usize, usize))> {
    let n = chars.len();
    let mut out = Vec::new();
    let mut i = 0usize;
    while i < n {
        let at_line_start = i == 0 || chars[i - 1] == '\n';
        if !at_line_start
            || i + 2 >= n
            || chars[i] != '`'
            || chars[i + 1] != '`'
            || chars[i + 2] != '`'
        {
            i += 1;
            continue;
        }
        // (\w+)
        let lang_start = i + 3;
        let mut lang_end = lang_start;
        while lang_end < n && uc::is_word(chars[lang_end]) {
            lang_end += 1;
        }
        if lang_end == lang_start {
            i += 1;
            continue;
        }
        // \s*\n : last newline inside the maximal whitespace run.
        let mut run_end = lang_end;
        while run_end < n && is_space(chars[run_end]) {
            run_end += 1;
        }
        let newline = (lang_end..run_end).rev().find(|&p| chars[p] == '\n');
        let Some(newline) = newline else {
            i += 1;
            continue;
        };
        let body_start = newline + 1;
        // (.*?) up to the earliest ^``` at or after body_start.
        let mut close: Option<usize> = None;
        let mut k = body_start;
        while k + 2 < n {
            if (k == 0 || chars[k - 1] == '\n')
                && chars[k] == '`'
                && chars[k + 1] == '`'
                && chars[k + 2] == '`'
            {
                close = Some(k);
                break;
            }
            k += 1;
        }
        let Some(close) = close else {
            i += 1;
            continue;
        };
        out.push(((lang_start, lang_end), (body_start, close)));
        i = close + 3;
    }
    out
}

/// Canon `detect_from_fence` over a char slice.
fn fence_candidates(chars: &[char]) -> Vec<Candidate> {
    let mut out = Vec::new();
    for ((ls, le), (bs, be)) in fence_matches(chars) {
        let lang_raw = uc::lower(&slice_string(&chars[ls..le]));
        let lang = fence_alias(&lang_raw);
        if !language_known(lang) {
            continue;
        }
        if trimmed(&chars[bs..be]).is_empty() {
            continue; // empty fence is not executable code
        }
        out.push(Candidate {
            language: lang.to_string(),
            source: slice_string(&chars[bs..be]),
            start: bs,
            end: be,
            confidence: 0.95,
            reason: format!("fenced block ({lang_raw})"),
            ambiguous: false,
        });
    }
    out
}

/// Canon `detect_from_shebang` over a char slice. `full_len` is the char
/// length of the ORIGINAL text the canon read (its `len(text)` end),
/// which differs from the stripped slice the parse runs on.
fn shebang_candidate(chars: &[char], full_len: usize) -> Option<Candidate> {
    let stripped = trimmed(chars);
    // ^#!\s*(?:/usr/bin/env\s+)?(\S+) matched at the start.
    if stripped.len() < 2 || stripped[0] != '#' || stripped[1] != '!' {
        return None;
    }
    let mut pos = 2;
    while pos < stripped.len() && is_space(stripped[pos]) {
        pos += 1;
    }
    // Optional env group, with regex backtracking: take it only when the
    // literal and at least one space both match AND a \S+ follows;
    // otherwise the capture re-reads from `pos` (the literal itself).
    let env_literal = ['/', 'u', 's', 'r', '/', 'b', 'i', 'n', '/', 'e', 'n', 'v'];
    let mut capture_start = pos;
    if stripped.len() >= pos + env_literal.len()
        && stripped[pos..pos + env_literal.len()] == env_literal
    {
        let mut after = pos + env_literal.len();
        let env_run_start = after;
        while after < stripped.len() && is_space(stripped[after]) {
            after += 1;
        }
        if after > env_run_start && after < stripped.len() {
            capture_start = after;
        }
    }
    let mut capture_end = capture_start;
    while capture_end < stripped.len() && !is_space(stripped[capture_end]) {
        capture_end += 1;
    }
    if capture_end == capture_start {
        return None;
    }
    let capture = slice_string(&stripped[capture_start..capture_end]);
    let mut interp = uc::lower(capture.rsplit('/').next().unwrap_or(""));
    if interp == "env" {
        // text.strip()[m.end():].strip().split() -> first token.
        let rest = trimmed(&stripped[capture_end..]);
        let mut end = 0;
        while end < rest.len() && !is_space(rest[end]) {
            end += 1;
        }
        if end > 0 {
            interp = uc::lower(&slice_string(&rest[..end]));
        }
    }
    let lang = shebang_language(&interp)?;
    Some(Candidate {
        language: lang.to_string(),
        source: slice_string(stripped),
        start: 0,
        end: full_len,
        confidence: 0.9,
        reason: format!("shebang ({interp})"),
        ambiguous: false,
    })
}

fn ps_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)(Set-Location|Get-|New-Item|Join-Path|Split-Path|Test-Path|Copy-Item|Move-Item|Remove-Item|Rename-Item|Get-Content|Set-Content|Add-Content|Clear-Content|Select-String|Where-Object|ForEach-Object|Sort-Object|Measure-Object|Group-Object|Start-Process|Stop-Process|Wait-Process|Invoke-Expression|Invoke-Command|ConvertTo-Json|ConvertFrom-Json|Write-Host|Write-Output|Out-Null|Out-File|Out-String|try\s*\{|catch\s*\{|finally\s*\{|throw\s+|param\s*\(|function\s+\w+|filter\s+\w+|\$[A-Za-z_][A-Za-z0-9_]*\s*=|\$env:)",
        )
        .expect("static pattern")
    })
}

fn cmd_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)\b(echo|set|if\s+exist|if\s+not\s+exist|for\s+/[a-z]|goto|call|rem|@echo\s+off|pause|exit\s+/[a-z]|del\s+/[a-z]|copy\s+/[a-z]|move\s+/[a-z]|ren\s+/[a-z]|type\s+|dir\s+/[a-z]|cd\s+/[a-z])\b",
        )
        .expect("static pattern")
    })
}

fn py_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"\b(def\s+\w+\s*\(|import\s+\w+|from\s+\w+\s+import|class\s+\w+|if\s+__name__|print\s*\(|with\s+open\s*\(|raise\s+\w+|async\s+def|yield\s+from|lambda\s+|@\w+\.)",
        )
        .expect("static pattern")
    })
}

fn js_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"\b(function\s+\w+|const\s+\w+\s*=|let\s+\w+\s*=|var\s+\w+\s*=|=>|console\.log\s*\(|require\s*\(|import\s+.*\s+from\s+|export\s+(default|const|function|class)|module\.exports)",
        )
        .expect("static pattern")
    })
}

fn ahk_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?i)\b(MsgBox|Run\s+|RunWait|Sleep\s+|Send\s+|SendInput|FileAppend|FileRead|FileDelete|WinActivate|WinWait|#Persistent|#SingleInstance|#Include|Hotkey\s+)",
        )
        .expect("static pattern")
    })
}

fn ruby_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?m)\b(def\s+\w+|require\s+|puts\s+|attr_accessor|attr_reader|class\s+\w+\s*<|module\s+\w+|end\s*$|do\s*\|)")
            .expect("static pattern")
    })
}

fn php_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(<\?php|\bfunction\s+\w+\s*\(|\$\w+\s*=|echo\s+|require_once\s*\()")
            .expect("static pattern")
    })
}

fn perl_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"\b(use\s+\w+|my\s+\$\w+|print\s+|sub\s+\w+|foreach\s+my\b)")
            .expect("static pattern")
    })
}

fn lua_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"\b(local\s+\w+|function\s+\w+|require\s*\(|print\s*\(|io\.(open|write|read))")
            .expect("static pattern")
    })
}

/// Canon `_score`: {lang: findall count / lines} in canon dict order.
fn scores(text: &str) -> [(&'static str, f64); 9] {
    let lines = hashtags::splitlines(text).len().max(1) as f64;
    let count = |re: &Regex| re.find_iter(text).count() as f64 / lines;
    [
        ("powershell", count(ps_re())),
        ("cmd", count(cmd_re())),
        ("python", count(py_re())),
        ("javascript", count(js_re())),
        ("ahk", count(ahk_re())),
        ("ruby", count(ruby_re())),
        ("php", count(php_re())),
        ("perl", count(perl_re())),
        ("lua", count(lua_re())),
    ]
}

/// Canon `_best`: first maximal score in dict order wins ties; below the
/// 0.05 threshold (or no scores) -> ("", 0.0); winner capped at 0.8.
fn best(scores: &[(&'static str, f64)]) -> (&'static str, f64) {
    let mut winner: Option<(&'static str, f64)> = None;
    for &(lang, value) in scores {
        if winner.is_none_or(|(_, best_value)| value > best_value) {
            winner = Some((lang, value));
        }
    }
    match winner {
        None => ("", 0.0),
        Some((_lang, value)) if value < 0.05 => ("", 0.0),
        Some((lang, value)) => (lang, value.min(0.8)),
    }
}

/// Canon `_is_prose` over an already-trimmed slice (callers trim first,
/// exactly like the canon's call sites do).
fn is_prose(chars: &[char]) -> bool {
    if chars.is_empty() {
        return true;
    }
    // Words: [a-zA-Z]+ runs. No words -> not prose.
    let mut words = 0usize;
    let mut in_word = false;
    for &ch in chars {
        if ch.is_ascii_alphabetic() {
            if !in_word {
                words += 1;
                in_word = true;
            }
        } else {
            in_word = false;
        }
    }
    if words == 0 {
        return false;
    }
    let code_chars = chars
        .iter()
        .filter(|&&ch| {
            matches!(
                ch,
                '{' | '}' | '(' | ')' | ';' | '=' | '<' | '>' | '|' | '&' | '[' | ']'
            )
        })
        .count();
    (code_chars as f64) / (chars.len().max(1) as f64) < 0.02 && words > 20
}

/// Canon `detect_document` over a char slice.
fn detect_document(chars: &[char]) -> Option<Candidate> {
    let stripped = trimmed(chars);
    if stripped.is_empty() || is_prose(stripped) {
        return None;
    }
    let text = slice_string(stripped);
    let (lang, conf) = best(&scores(&text));
    if lang.is_empty() {
        return None;
    }
    Some(Candidate {
        language: lang.to_string(),
        source: text,
        start: 0,
        end: chars.len(),
        confidence: conf,
        reason: "standalone document".to_string(),
        ambiguous: false,
    })
}

/// Canon `detect_at_caret` over a char slice.
fn detect_at_caret(chars: &[char], caret_pos: i64) -> Option<Candidate> {
    for ((ls, le), (bs, be)) in fence_matches(chars) {
        if (bs as i64) <= caret_pos && caret_pos <= (be as i64) {
            let lang_raw = uc::lower(&slice_string(&chars[ls..le]));
            let lang = fence_alias(&lang_raw);
            if !language_known(lang) {
                return None;
            }
            return Some(Candidate {
                language: lang.to_string(),
                source: slice_string(&chars[bs..be]),
                start: bs,
                end: be,
                confidence: 0.95,
                reason: format!("fenced block at caret ({lang_raw})"),
                ambiguous: false,
            });
        }
    }
    None
}

/// Canon `detect_selection` over a char slice. The Python wrapper's probe
/// keeps out-of-range indices on the Python route, so here
/// `0 <= sel_start < sel_end <= len` is the operating envelope; anything
/// outside simply yields no selection candidate.
fn detect_selection(chars: &[char], sel_start: i64, sel_end: i64) -> Option<Candidate> {
    if sel_start >= sel_end {
        return None;
    }
    if sel_start < 0 || sel_end > chars.len() as i64 {
        return None;
    }
    let (sel_start, sel_end) = (sel_start as usize, sel_end as usize);
    let selected = trimmed(&chars[sel_start..sel_end]);
    if selected.is_empty() {
        return None;
    }
    if selected.len() >= 3 && selected[..3] == ['`', '`', '`'] {
        return fence_candidates(selected).into_iter().next();
    }
    let selected_text = slice_string(selected);
    if let Some(sb) = shebang_candidate(selected, selected.len()) {
        return Some(Candidate {
            language: sb.language,
            source: selected_text,
            start: sel_start,
            end: sel_end,
            confidence: sb.confidence,
            reason: "shebang (selection)".to_string(),
            ambiguous: false,
        });
    }
    if is_prose(selected) {
        return None;
    }
    let (lang, conf) = best(&scores(&selected_text));
    if lang.is_empty() {
        return None;
    }
    Some(Candidate {
        language: lang.to_string(),
        source: selected_text,
        start: sel_start,
        end: sel_end,
        confidence: conf,
        reason: "selection heuristic".to_string(),
        ambiguous: false,
    })
}

/// The canon `detect_all` precedence pipeline (selection, caret, fenced
/// blocks, standalone document). `document_id`/`revision` stamping is the
/// Python wrapper's `dataclasses.replace`, applied uniformly afterwards.
pub fn detect_all(
    text: &str,
    caret_pos: Option<i64>,
    sel_start: Option<i64>,
    sel_end: Option<i64>,
) -> Vec<Candidate> {
    let chars: Vec<char> = text.chars().collect();
    // 1. Explicit selection.
    if let (Some(start), Some(end)) = (sel_start, sel_end) {
        if start < end {
            if let Some(sel) = detect_selection(&chars, start, end) {
                return vec![sel];
            }
        }
    }
    // 2. Caret in fence.
    if let Some(caret) = caret_pos {
        if let Some(at_caret) = detect_at_caret(&chars, caret) {
            return vec![at_caret];
        }
    }
    // 3. Fenced blocks.
    let mut fenced = fence_candidates(&chars);
    if fenced.len() == 1 {
        return fenced;
    }
    if fenced.len() > 1 {
        for c in &mut fenced {
            c.ambiguous = true;
        }
        return fenced;
    }
    // 4. Standalone document.
    match detect_document(&chars) {
        Some(doc) => vec![doc],
        None => Vec::new(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn langs(cands: &[Candidate]) -> Vec<&str> {
        cands.iter().map(|c| c.language.as_str()).collect()
    }

    #[test]
    fn fenced_python_and_alias() {
        let cands = detect_all("intro\n```python\nprint(1)\n```\noutro", None, None, None);
        assert_eq!(langs(&cands), ["python"]);
        assert_eq!(cands[0].start, 16);
        assert_eq!(cands[0].source, "print(1)\n");
        let cands = detect_all("```ps1\nWrite-Host 1\n```", None, None, None);
        assert_eq!(langs(&cands), ["powershell"]);
    }

    #[test]
    fn bare_fence_and_empty_fence_skipped() {
        // No language word: the fence scan itself skips it, so the
        // document heuristic sees the whole text and `print(` scores as
        // python (the canon's exact fall-through).
        assert!(fence_candidates(&"```\nprint(1)\n```".chars().collect::<Vec<_>>()).is_empty());
        let bare = detect_all("```\nprint(1)\n```", None, None, None);
        assert_eq!(langs(&bare), ["python"]);
        assert_eq!(bare[0].reason, "standalone document");
        assert!(detect_all("```python\n```", None, None, None).is_empty());
    }

    #[test]
    fn two_blocks_ambiguous_and_caret() {
        let text = "intro\n```python\nprint(1)\n```\nmiddle\n```powershell\nWrite-Host 2\n```\nend";
        let cands = detect_all(text, None, None, None);
        assert_eq!(cands.len(), 2);
        assert!(cands.iter().all(|c| c.ambiguous));
        let at = detect_all(
            text,
            Some(text.find("print(1)").unwrap() as i64),
            None,
            None,
        );
        assert_eq!(langs(&at), ["python"]);
        let prose = detect_all(text, Some(3), None, None);
        assert_eq!(prose.len(), 2);
    }

    #[test]
    fn bare_documents_by_language() {
        assert_eq!(
            langs(&detect_all(
                "def foo():\n    import os\n    print(os.getcwd())\n",
                None,
                None,
                None
            )),
            ["python"]
        );
        assert_eq!(
            langs(&detect_all(
                "@echo off\nset X=1\nif exist X (echo yes)\nrem done\n",
                None,
                None,
                None
            )),
            ["cmd"]
        );
        assert_eq!(
            langs(&detect_all(
                "const x = 1;\nfunction f() { console.log(x); }\n",
                None,
                None,
                None
            )),
            ["javascript"]
        );
        assert_eq!(
            langs(&detect_all(
                "#Persistent\nRun notepad.exe\nMsgBox Hello\n",
                None,
                None,
                None
            )),
            ["ahk"]
        );
    }

    #[test]
    fn shebang_variants() {
        let c = shebang_candidate(
            "#!/usr/bin/env python\nprint(1)\n"
                .chars()
                .collect::<Vec<_>>()
                .as_slice(),
            28,
        );
        let c = c.expect("env shebang");
        assert_eq!(c.language, "python");
        let c = detect_all("#!/usr/bin/python3\nprint(1)\n", None, None, None);
        assert_eq!(langs(&c), ["python"]);
    }

    #[test]
    fn prose_document_rejected() {
        let text = (0..30)
            .map(|i| format!("word{i} another ordinary word in a sentence here"))
            .collect::<Vec<_>>()
            .join("\n");
        assert!(detect_all(&text, None, None, None).is_empty());
    }

    #[test]
    fn selection_fence_and_caret_block_unknown_language() {
        let text = "```python\nprint(1)\n```";
        let pos = text.find("print(1)").unwrap() as i64;
        let cands = detect_all(text, Some(2), Some(pos), Some(pos + 9));
        assert_eq!(langs(&cands), ["python"]);
        assert_eq!(cands[0].start, pos as usize);
        // Caret inside an unknown-language fence: the canon's
        // detect_at_caret returns None for that match, the fence scan
        // skips it too, and the document heuristic still scores the
        // whole text (`print(` -> python).
        let odd = "```zed\nprint(1)\n```";
        let at = odd.find("print(1)").unwrap() as i64;
        let cands = detect_all(odd, Some(at), None, None);
        assert_eq!(langs(&cands), ["python"]);
        assert_eq!(cands[0].reason, "standalone document");
    }
}
