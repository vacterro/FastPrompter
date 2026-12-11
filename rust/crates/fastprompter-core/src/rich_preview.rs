//! Python-parity port of the pure parts of `fastprompter.core.rich_preview`:
//! syntax detection, the BBCode parse/emit/raw-HTML stage, the escape-once
//! linkifier (T-1494) and the inline-Markdown pass over BBCode text runs.
//!
//! Deliberately NOT ported (they stay Python, see registry `reconsider_if`):
//! `sanitize` (stdlib `HTMLParser` + `get_starttag_text` semantics),
//! `_markdown_html` (the external `python-markdown` package) and
//! `split_blocks` (its `html.unescape` would need the full HTML5 named
//! character-reference table for a `str.find`-cheap scan).
//!
//! Spans are Python `str` (Unicode scalar) indices, never UTF-8 bytes, so the
//! scanners work on `Vec<char>` exactly like `link_tokens`.

use crate::link_tokens;

// ---------------------------------------------------------------------------
// helpers
// ---------------------------------------------------------------------------

/// Python `str.isspace()` whitespace, including U+001C..U+001F.
fn is_py_space(ch: char) -> bool {
    ch.is_whitespace() || matches!(ch, '\u{1c}'..='\u{1f}')
}

fn py_trim(value: &str) -> &str {
    value.trim_matches(is_py_space)
}

fn collect(chars: &[char], start: usize, end: usize) -> String {
    chars[start..end].iter().collect()
}

fn starts_with_ci(chars: &[char], at: usize, needle: &[char]) -> bool {
    if at + needle.len() > chars.len() {
        return false;
    }
    needle
        .iter()
        .enumerate()
        .all(|(index, wanted)| chars[at + index].eq_ignore_ascii_case(wanted))
}

fn html_escape(text: &str, quote: bool) -> String {
    let mut out = String::with_capacity(text.len());
    for ch in text.chars() {
        match ch {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' if quote => out.push_str("&quot;"),
            '\'' if quote => out.push_str("&#x27;"),
            _ => out.push(ch),
        }
    }
    out
}

fn is_word_char(ch: char) -> bool {
    ch.is_alphanumeric() || ch == '_'
}

// ---------------------------------------------------------------------------
// 1. syntax detection
// ---------------------------------------------------------------------------

const BBCODE_KNOWN: &[&str] = &[
    "b", "i", "u", "s", "url", "img", "table", "tr", "td", "th", "list", "quote",
    "code", "color", "size", "center", "hr", "h1", "h2", "h3", "h4", "*",
];

const BBCODE_BLOCK_NAMES: &[&str] = &["table", "list", "quote", "code", "center"];

fn name_matches_ci(chars: &[char], at: usize, name: &str) -> bool {
    let needle: Vec<char> = name.chars().collect();
    starts_with_ci(chars, at, &needle)
}

/// One `_BBCODE_TAG_RE` match at `start` (which must point at `[`): the end
/// index just past `]`, or None. The regex is
/// `\[(/?)(?:known)(?:=[^\]\n]*)?\]` IGNORECASE; alternation backtracking is
/// reproduced by trying every known name.
fn tag_re_match_at(chars: &[char], start: usize) -> Option<usize> {
    let mut pos = start + 1;
    if pos < chars.len() && chars[pos] == '/' {
        pos += 1;
    }
    for name in BBCODE_KNOWN {
        if !name_matches_ci(chars, pos, name) {
            continue;
        }
        let after = pos + name.chars().count();
        if after < chars.len() && chars[after] == ']' {
            return Some(after + 1);
        }
        if after < chars.len() && chars[after] == '=' {
            let mut scan = after + 1;
            while scan < chars.len() && chars[scan] != ']' && chars[scan] != '\n' {
                scan += 1;
            }
            if scan < chars.len() && chars[scan] == ']' {
                return Some(scan + 1);
            }
        }
    }
    None
}

/// `_BBCODE_BLOCK_RE` anywhere: `\[/]?(?:table|list|quote|code|center|h[1-4])\b[^\]]*\]`.
fn has_block_tag(chars: &[char]) -> bool {
    let mut index = 0usize;
    while index < chars.len() {
        if chars[index] != '[' {
            index += 1;
            continue;
        }
        let mut pos = index + 1;
        if pos < chars.len() && chars[pos] == '/' {
            pos += 1;
        }
        // candidate name ends: block names, or h1..h4
        let mut name_ends: Vec<usize> = Vec::new();
        for name in BBCODE_BLOCK_NAMES {
            if name_matches_ci(chars, pos, name) {
                name_ends.push(pos + name.chars().count());
            }
        }
        if pos + 1 < chars.len()
            && chars[pos].eq_ignore_ascii_case(&'h')
            && matches!(chars[pos + 1], '1'..='4')
        {
            name_ends.push(pos + 2);
        }
        for after in name_ends {
            // \b: boundary between the name's last char and the next one
            let boundary = match chars.get(after) {
                None => true,
                Some(&next) => !is_word_char(next),
            };
            if !boundary {
                continue;
            }
            let mut scan = after;
            while scan < chars.len() && chars[scan] != ']' {
                scan += 1;
            }
            if scan < chars.len() {
                return true;
            }
        }
        index += 1;
    }
    false
}

/// `detect_syntax`: `BBCode`, `Markdown` or `Plain`.
pub fn detect_syntax(text: &str) -> &'static str {
    if text.is_empty() || py_trim(text).is_empty() {
        return "Plain";
    }
    let chars: Vec<char> = text.chars().collect();
    let mut tag_count = 0usize;
    let mut index = 0usize;
    while index < chars.len() {
        if chars[index] == '[' {
            if let Some(end) = tag_re_match_at(&chars, index) {
                tag_count += 1;
                index = end;
                continue;
            }
        }
        index += 1;
    }
    if tag_count >= 2 {
        return "BBCode";
    }
    if tag_count >= 1 && has_block_tag(&chars) {
        return "BBCode";
    }
    "Markdown"
}

// ---------------------------------------------------------------------------
// 2. BBCode parse
// ---------------------------------------------------------------------------

const BLOCK_TAGS: &[&str] = &[
    "h1", "h2", "h3", "h4", "table", "tr", "td", "th", "list", "quote", "code",
    "center", "hr",
];
const INLINE_TAGS: &[&str] = &["b", "i", "u", "s", "url", "img", "color", "size"];

#[derive(Clone)]
struct Node {
    tag: Option<String>,
    attr: String,
    /// Text payload for text nodes (`tag == None`), mirroring Python's
    /// one-string `children[0]`.
    text: String,
    children: Vec<Node>,
}

impl Node {
    fn element(tag: &str, attr: &str) -> Self {
        Node {
            tag: Some(tag.to_string()),
            attr: attr.to_string(),
            text: String::new(),
            children: Vec::new(),
        }
    }

    fn text_node(text: String) -> Self {
        Node {
            tag: None,
            attr: String::new(),
            text,
            children: Vec::new(),
        }
    }

    fn text_content(&self) -> String {
        if self.tag.is_none() {
            return self.text.clone();
        }
        let mut out = String::new();
        for child in &self.children {
            out.push_str(&child.text_content());
        }
        out
    }
}

struct TokenMatch {
    start: usize,
    end: usize,
    closing: bool,
    name: String,
    attr: String,
}

/// `_TOKEN_RE = \[(/?)([a-zA-Z*][a-zA-Z0-9]*)(?:=([^\]\n]*))?\]` at `start`
/// (index of `[`), or None.
fn token_at(chars: &[char], start: usize) -> Option<TokenMatch> {
    let mut pos = start + 1;
    let mut closing = false;
    if pos < chars.len() && chars[pos] == '/' {
        closing = true;
        pos += 1;
    }
    if pos >= chars.len() {
        return None;
    }
    let first = chars[pos];
    if !(first.is_ascii_alphabetic() || first == '*') {
        return None;
    }
    let name_start = pos;
    while pos < chars.len() && (chars[pos].is_ascii_alphanumeric() || chars[pos] == '*') {
        // `*` is only valid as the whole name start in Python's class
        // `[a-zA-Z*][a-zA-Z0-9]*`; a `*` later ends the name run there.
        if pos > name_start && chars[pos] == '*' {
            break;
        }
        pos += 1;
    }
    let name: String = collect(chars, name_start, pos)
        .chars()
        .map(|ch| ch.to_ascii_lowercase())
        .collect();
    let attr = if pos < chars.len() && chars[pos] == '=' {
        let attr_start = pos + 1;
        let mut scan = attr_start;
        while scan < chars.len() && chars[scan] != ']' && chars[scan] != '\n' {
            scan += 1;
        }
        if scan >= chars.len() || chars[scan] != ']' {
            return None;
        }
        let value = collect(chars, attr_start, scan);
        pos = scan;
        value
    } else {
        String::new()
    };
    if pos >= chars.len() || chars[pos] != ']' {
        return None;
    }
    Some(TokenMatch {
        start,
        end: pos + 1,
        closing,
        name,
        attr,
    })
}

fn find_token(chars: &[char], from: usize) -> Option<TokenMatch> {
    let mut index = from;
    while index < chars.len() {
        if chars[index] == '[' {
            if let Some(token) = token_at(chars, index) {
                return Some(token);
            }
        }
        index += 1;
    }
    None
}

fn find_code_close(chars: &[char], from: usize) -> Option<usize> {
    let needle: &[char] = &['[', '/', 'c', 'o', 'd', 'e', ']'];
    let mut index = from;
    while index + needle.len() <= chars.len() {
        if starts_with_ci(chars, index, needle) {
            return Some(index);
        }
        index += 1;
    }
    None
}

fn append_text(stack: &mut Vec<Node>, text: String) {
    if let Some(top) = stack.last_mut() {
        top.children.push(Node::text_node(text));
    }
}

fn parse_bbcode(source: &str) -> Node {
    let chars: Vec<char> = source.chars().collect();
    let len = chars.len();
    let mut stack: Vec<Node> = vec![Node::element("root", "")];
    let mut pos = 0usize;
    let mut scan_from = 0usize;

    while let Some(token) = find_token(&chars, scan_from) {
        if token.start < pos {
            scan_from = token.start + 1;
            continue;
        }
        if token.start > pos {
            let text = collect(&chars, pos, token.start);
            append_text(&mut stack, text);
        }
        pos = token.end;
        scan_from = token.end;
        let raw = collect(&chars, token.start, token.end);
        let name = token.name.as_str();

        if name == "*" {
            while stack.len() > 1
                && stack.last().and_then(|node| node.tag.as_deref()) == Some("*")
            {
                let node = stack.pop().unwrap();
                stack.last_mut().unwrap().children.push(node);
            }
            if stack.last().and_then(|node| node.tag.as_deref()) == Some("list") {
                stack.push(Node::element("*", ""));
            } else {
                append_text(&mut stack, raw);
            }
            continue;
        }

        let known = BLOCK_TAGS.contains(&name) || INLINE_TAGS.contains(&name);
        if token.closing {
            while stack.len() > 1 {
                let top_tag = stack.last().and_then(|node| node.tag.as_deref());
                if top_tag == Some("*") && top_tag != Some(name) {
                    let node = stack.pop().unwrap();
                    stack.last_mut().unwrap().children.push(node);
                } else {
                    break;
                }
            }
            let top_tag = stack.last().and_then(|node| node.tag.as_deref());
            if stack.len() > 1 && top_tag == Some(name) {
                let node = stack.pop().unwrap();
                stack.last_mut().unwrap().children.push(node);
            } else {
                append_text(&mut stack, raw);
            }
            continue;
        }
        if !known {
            append_text(&mut stack, raw);
            continue;
        }
        if name == "code" {
            match find_code_close(&chars, pos) {
                Some(end) => {
                    let mut node = Node::element("code", "");
                    node.children
                        .push(Node::text_node(collect(&chars, pos, end)));
                    stack.last_mut().unwrap().children.push(node);
                    pos = end + 7; // [/code]
                    scan_from = pos;
                    continue;
                }
                None => {
                    let rest = collect(&chars, token.start, len);
                    append_text(&mut stack, rest);
                    pos = len;
                    break;
                }
            }
        }
        stack.push(Node::element(name, &token.attr));
    }
    if pos < len {
        let rest = collect(&chars, pos, len);
        append_text(&mut stack, rest);
    }
    while stack.len() > 1 {
        let node = stack.pop().unwrap();
        stack.last_mut().unwrap().children.push(node);
    }
    stack.pop().unwrap_or_else(|| Node::element("root", ""))
}

// ---------------------------------------------------------------------------
// inline markdown + escape-once linkify (T-1494)
// ---------------------------------------------------------------------------

/// Escape a text run and linkify bare URLs, tokenising the RAW text (the
/// destination is escaped exactly once).
pub fn escape_and_linkify(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::new();
    let mut cursor = 0usize;
    for token in link_tokens::tokenize_block(text, false) {
        if token.kind != "autolink" || token.action == "unsupported" {
            continue;
        }
        let (start, end) = token.span;
        out.push_str(&html_escape(&collect(&chars, cursor, start), false));
        out.push_str(&format!(
            "<a href=\"{}\">{}</a>",
            html_escape(&token.normalized, true),
            html_escape(&token.destination, false)
        ));
        cursor = end;
    }
    out.push_str(&html_escape(&collect(&chars, cursor, chars.len()), false));
    out
}

fn md_code_span(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::new();
    let mut index = 0usize;
    while index < chars.len() {
        if chars[index] == '`' {
            let mut close = index + 1;
            while close < chars.len() && chars[close] != '`' && chars[close] != '\n' {
                close += 1;
            }
            if close < chars.len() && chars[close] == '`' && close > index + 1 {
                out.push_str("<code>");
                out.push_str(&collect(&chars, index + 1, close));
                out.push_str("</code>");
                index = close + 1;
                continue;
            }
        }
        out.push(chars[index]);
        index += 1;
    }
    out
}

/// `**content**` / `~~content~~` with DOTALL lazy content, copied by hand.
fn md_pair(text: &str, delim: char, tag: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let mut out = String::new();
    let mut index = 0usize;
    while index < chars.len() {
        if chars[index] == delim
            && index + 1 < chars.len()
            && chars[index + 1] == delim
        {
            // earliest close with at least one content char: close >= index+3
            let mut close = index + 3;
            let mut found = None;
            while close + 1 < chars.len() {
                if chars[close] == delim && chars[close + 1] == delim {
                    found = Some(close);
                    break;
                }
                close += 1;
            }
            // a close starting at the last possible index when close+1 == len-? :
            // the loop above already covers close+1 < len; the pair needs both
            // chars, so nothing is missed.
            if let Some(close) = found {
                out.push_str(&format!("<{tag}>"));
                out.push_str(&collect(&chars, index + 2, close));
                out.push_str(&format!("</{tag}>"));
                index = close + 2;
                continue;
            }
        }
        out.push(chars[index]);
        index += 1;
    }
    out
}

/// `(?<!\*)\*([^\*\n]+?)\*(?!\*)` by hand.
fn md_italic(text: &str) -> String {
    let chars: Vec<char> = text.chars().collect();
    let len = chars.len();
    let mut out = String::new();
    let mut index = 0usize;
    while index < len {
        if chars[index] == '*'
            && (index == 0 || chars[index - 1] != '*')
        {
            let mut close = index + 1;
            while close < len && chars[close] != '*' && chars[close] != '\n' {
                close += 1;
            }
            let valid = close < len
                && chars[close] == '*'
                && close > index + 1
                && (close + 1 >= len || chars[close + 1] != '*');
            if valid {
                out.push_str("<i>");
                out.push_str(&collect(&chars, index + 1, close));
                out.push_str("</i>");
                index = close + 1;
                continue;
            }
        }
        out.push(chars[index]);
        index += 1;
    }
    out
}

/// Inline emphasis/code pass over a BBCode text run, in Python's exact
/// order: code, bold, strike, italic.
pub fn inline_markdown(text: &str) -> String {
    let escaped = escape_and_linkify(text);
    let escaped = md_code_span(&escaped);
    let escaped = md_pair(&escaped, '*', "b");
    let escaped = md_pair(&escaped, '~', "s");
    md_italic(&escaped)
}

// ---------------------------------------------------------------------------
// emit
// ---------------------------------------------------------------------------

fn safe_color(color: &str) -> bool {
    if let Some(hex) = color.strip_prefix('#') {
        (3..=8).contains(&hex.chars().count())
            && hex.chars().all(|ch| ch.is_ascii_hexdigit())
    } else {
        (3..=20).contains(&color.chars().count())
            && color.chars().all(|ch| ch.is_ascii_alphabetic())
    }
}

/// Python `float()` for the `[size]` attribute, with PEP 515 underscores.
/// `inf`/`nan` parse (Rust side) but Python's `int()` would raise on them;
/// the caller maps those to the default 11 (documented divergence).
fn py_float(raw: &str) -> Option<f64> {
    let text = py_trim(raw);
    if text.is_empty() {
        return None;
    }
    let lowered = text.to_ascii_lowercase();
    let unsigned = lowered
        .strip_prefix('+')
        .or_else(|| lowered.strip_prefix('-'))
        .unwrap_or(&lowered);
    if unsigned == "inf" || unsigned == "infinity" {
        return Some(f64::INFINITY * if lowered.starts_with('-') { -1.0 } else { 1.0 });
    }
    if unsigned == "nan" {
        return Some(f64::NAN);
    }
    // underscores only singly between digits
    let chars: Vec<char> = text.chars().collect();
    for (index, ch) in chars.iter().enumerate() {
        if *ch == '_' {
            let prev_ok = index > 0 && chars[index - 1].is_ascii_digit();
            let next_ok = index + 1 < chars.len() && chars[index + 1].is_ascii_digit();
            if !(prev_ok && next_ok) {
                return None;
            }
        }
    }
    let cleaned: String = text.chars().filter(|ch| *ch != '_').collect();
    cleaned.parse::<f64>().ok()
}

fn size_px(attr: &str) -> i64 {
    let raw = py_trim(attr);
    let value = if raw.is_empty() { "11" } else { raw };
    match py_float(value) {
        Some(parsed) if parsed.is_finite() => {
            let truncated = parsed.trunc() as i64;
            truncated.clamp(8, 48)
        }
        _ => 11,
    }
}

fn img_marker(url: &str, alt: &str) -> String {
    format!(
        "<img class=\"fp-media\" src=\"{}\" alt=\"{}\"/>",
        html_escape(py_trim(url), true),
        html_escape(py_trim(alt), true)
    )
}

fn has_scheme(target: &str) -> bool {
    let mut chars = target.chars();
    match chars.next() {
        Some(first) if first.is_ascii_alphabetic() => {}
        _ => return false,
    }
    for ch in chars {
        if ch.is_ascii_alphanumeric() || matches!(ch, '+' | '.' | '-') {
            continue;
        }
        return ch == ':';
    }
    false
}

fn bbcode_url(attr: &str, body: &str) -> String {
    let attr_trimmed = py_trim(attr);
    let mut target = if !attr_trimmed.is_empty() {
        attr_trimmed.to_string()
    } else {
        py_trim(body).to_string()
    };
    if target.is_empty() {
        return inline_markdown(body);
    }
    if !has_scheme(&target) {
        if let Some(rest) = target.strip_prefix("//") {
            target = format!("https://{rest}");
        } else {
            target = format!("https://{target}");
        }
    }
    format!(
        "<a href=\"{}\">{}</a>",
        html_escape(&target, true),
        inline_markdown(body)
    )
}

fn emit_children(node: &Node) -> String {
    let mut out = String::new();
    for child in &node.children {
        out.push_str(&emit(child));
    }
    out
}

fn emit(node: &Node) -> String {
    let tag = match node.tag.as_deref() {
        None => return inline_markdown(&node.text_content()),
        Some(tag) => tag,
    };
    match tag {
        "root" => blocks(node),
        "b" | "i" | "u" | "s" => {
            format!("<{tag}>{}</{tag}>", emit_children(node))
        }
        "url" => bbcode_url(&node.attr, &node.text_content()),
        "img" => {
            let url = if !node.attr.is_empty() {
                node.attr.clone()
            } else {
                node.text_content()
            };
            img_marker(py_trim(&url), "")
        }
        "color" => {
            let color = py_trim(&node.attr);
            if safe_color(color) {
                format!("<span style=\"color:{color}\">{}</span>", emit_children(node))
            } else {
                emit_children(node)
            }
        }
        "size" => {
            format!(
                "<span style=\"font-size:{}px\">{}</span>",
                size_px(&node.attr),
                emit_children(node)
            )
        }
        "code" => {
            format!(
                "<pre><code>{}</code></pre>",
                html_escape(&node.text_content(), false)
            )
        }
        "quote" => format!("<blockquote>{}</blockquote>", emit_children(node)),
        "center" => format!("<div align=\"center\">{}</div>", emit_children(node)),
        "hr" => "<hr/>".to_string(),
        "h1" | "h2" | "h3" | "h4" => {
            format!("<{tag}>{}</{tag}>", emit_children(node))
        }
        "table" => format!("<table>{}</table>", emit_children(node)),
        "tr" => format!("<tr>{}</tr>", emit_children(node)),
        "td" => format!("<td class=\"c\">{}</td>", emit_children(node)),
        "th" => format!("<th class=\"h\">{}</th>", emit_children(node)),
        "list" => {
            let ordered = matches!(py_trim(&node.attr).to_lowercase().as_str(), "1" | "a" | "i");
            let kind = if ordered { "ol" } else { "ul" };
            let items: Vec<&Node> = node
                .children
                .iter()
                .filter(|child| child.tag.as_deref() == Some("*"))
                .collect();
            if items.is_empty() {
                format!("<{kind}><li>{}</li></{kind}>", emit_children(node))
            } else {
                let mut out = format!("<{kind}>");
                for item in items {
                    out.push_str(&format!("<li>{}</li>", emit_children(item)));
                }
                out.push_str(&format!("</{kind}>"));
                out
            }
        }
        "*" => format!("<li>{}</li>", emit_children(node)),
        _ => emit_children(node),
    }
}

fn blocks(root: &Node) -> String {
    let mut out: Vec<String> = Vec::new();
    let mut run: Vec<String> = Vec::new();
    for child in &root.children {
        match child.tag.as_deref() {
            None => run.push(inline_markdown(&child.text_content())),
            Some(tag)
                if BLOCK_TAGS.contains(&tag) || tag == "*" || tag == "img" =>
            {
                if !run.is_empty() {
                    let text = run.concat();
                    if !py_trim(&text).is_empty() {
                        out.push(format!("<p>{text}</p>"));
                    }
                    run.clear();
                }
                out.push(emit(child));
            }
            Some(_) => run.push(emit(child)),
        }
    }
    if !run.is_empty() {
        let text = run.concat();
        if !py_trim(&text).is_empty() {
            out.push(format!("<p>{text}</p>"));
        }
    }
    out.join("\n")
}

/// The BBCode raw-HTML stage: `_blocks(parse_bbcode(source))`, before the
/// Python sanitizer.
pub fn bbcode_html(source: &str) -> String {
    let root = parse_bbcode(source);
    blocks(&root)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn detect_matches_documented_rules() {
        assert_eq!(detect_syntax(""), "Plain");
        assert_eq!(detect_syntax("  \n\t "), "Plain");
        assert_eq!(detect_syntax("plain prose [note] here"), "Markdown");
        assert_eq!(detect_syntax("hello **world**"), "Markdown");
        assert_eq!(detect_syntax("[b]bold[/b]"), "BBCode");
        assert_eq!(detect_syntax("[b]bold"), "Markdown");
        assert_eq!(detect_syntax("[quote]one block tag[/quote]"), "BBCode");
        assert_eq!(detect_syntax("[h2]heading only"), "BBCode");
        assert_eq!(detect_syntax("[url=https://x.test]y[/url]"), "BBCode");
        // a block-looking name with a word tail is not a block tag
        assert_eq!(detect_syntax("[codee]not code"), "Markdown");
    }

    #[test]
    fn emits_nested_inline_and_paragraph_wrap() {
        assert_eq!(
            bbcode_html("[b]bold [i]and italic[/i][/b] [u]under[/u] [s]gone[/s]"),
            "<p><b>bold <i>and italic</i></b> <b>under</b> <s>gone</s></p>"
                .replace("<b>under</b>", "<u>under</u>")
        );
    }

    #[test]
    fn url_escapes_query_once() {
        assert_eq!(
            bbcode_html("[url=https://example.com/a?b=1&c=2]Link[/url]"),
            "<p><a href=\"https://example.com/a?b=1&amp;c=2\">Link</a></p>"
        );
        assert_eq!(
            bbcode_html("[url]https://example.com/x[/url]"),
            // canonical raw output (Python linkifies the body inside the anchor); the sanitizer preserves the nested anchor verbatim
            "<p><a href=\"https://example.com/x\"><a href=\"https://example.com/x\">https://example.com/x</a></a></p>"
        );
    }

    #[test]
    fn linkify_escapes_ampersand_exactly_once() {
        assert_eq!(
            bbcode_html("see https://x.test/?a=1&b=2 end"),
            "<p>see <a href=\"https://x.test/?a=1&amp;b=2\">https://x.test/?a=1&amp;b=2</a> end</p>"
        );
    }

    #[test]
    fn code_block_content_stays_literal() {
        assert_eq!(
            bbcode_html("[code][b]not bold[/b] [table][/table][/code]"),
            "<pre><code>[b]not bold[/b] [table][/table]</code></pre>"
        );
        // unclosed [code] keeps the rest literal, including the opener
        assert_eq!(
            bbcode_html("[code]abc"),
            "<p>[code]abc</p>"
        );
    }

    #[test]
    fn unknown_and_unbalanced_tags_stay_visible() {
        assert_eq!(bbcode_html("[foo]bar[/foo]"), "<p>[foo]bar[/foo]</p>");
        assert_eq!(bbcode_html("[b]open"), "<p><b>open</b></p>");
        assert_eq!(bbcode_html("close[/b]"), "<p>close[/b]</p>");
    }

    #[test]
    fn lists_flatten_items() {
        assert_eq!(
            bbcode_html("[list][*]first[*]second[*]third[/list]"),
            "<ul><li>first</li><li>second</li><li>third</li></ul>"
        );
        assert_eq!(
            bbcode_html("[list=1][*]one[*]two[/list]"),
            "<ol><li>one</li><li>two</li></ol>"
        );
        assert_eq!(
            bbcode_html("[list]no items[/list]"),
            "<ul><li>no items</li></ul>"
        );
    }

    #[test]
    fn color_and_size_are_clamped_and_validated() {
        assert_eq!(
            bbcode_html("[color=red]x[/color]"),
            "<p><span style=\"color:red\">x</span></p>"
        );
        assert_eq!(
            bbcode_html("[color=red;evil]x[/color]"),
            "<p>x</p>"
        );
        assert_eq!(
            bbcode_html("[size=99]x[/size]"),
            "<p><span style=\"font-size:48px\">x</span></p>"
        );
        assert_eq!(
            bbcode_html("[size=abc]x[/size]"),
            "<p><span style=\"font-size:11px\">x</span></p>"
        );
        assert_eq!(
            bbcode_html("[size]x[/size]"),
            "<p><span style=\"font-size:11px\">x</span></p>"
        );
    }

    #[test]
    fn table_and_headings_emit() {
        assert_eq!(
            bbcode_html("[h1]Title[/h1]"),
            "<h1>Title</h1>"
        );
        assert_eq!(
            bbcode_html("[table][tr][td][b]7[/b][/td][/tr][/table]"),
            "<table><tr><td class=\"c\"><b>7</b></td></tr></table>"
        );
    }

    #[test]
    fn inline_markdown_runs_in_order() {
        assert_eq!(
            bbcode_html("**b** and *i* and `c` and ~~s~~"),
            "<p><b>b</b> and <i>i</i> and <code>c</code> and <s>s</s></p>"
        );
        // italic lookahead: a doubled star does not close an italic span
        assert_eq!(inline_markdown("a *b** c"), "a *b** c");
        // escaped text: markup-looking input stays text
        assert_eq!(
            bbcode_html("a < b & \"q\""),
            "<p>a &lt; b &amp; \"q\"</p>"
        );
    }

    #[test]
    fn img_emits_media_marker_and_blocks_split_paragraphs() {
        assert_eq!(
            bbcode_html("before [img]https://example.com/p.png[/img] after"),
            "<p>before </p>\n<img class=\"fp-media\" src=\"https://example.com/p.png\" alt=\"\"/>\n<p> after</p>"
        );
    }
}
