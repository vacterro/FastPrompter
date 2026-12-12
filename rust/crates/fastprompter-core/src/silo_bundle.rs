//! 1:1 port of the `fastprompter.core.silo_bundle` pure text functions:
//! `sanitize_residual_local_paths`, `find_local_refs` (the pure part),
//! `extract_selection_words`.
//!
//! Everything is hand-written char scanning (no regex crate) so Python
//! `re` semantics stay exact: lookbehind by explicit predecessor checks,
//! leftmost-longest-per-alternation where the canon relies on it, and the
//! canon's own word classes (`[A-Za-z'’]`, `\S+` tokens via
//! `unicode_compat::is_space`).
//!
//! `find_local_refs` cannot be fully native: `_file_url_to_path`'s
//! fragment branch calls `os.path.exists` twice, which is filesystem
//! probe, not text. The core therefore returns `needs_fragment_check`
//! for that one case and the Python wrapper finishes it (see
//! `silo_bundle.find_local_refs` dispatch).

use crate::markdown_refs;
use crate::unicode_compat as uc;

// ---------------------------------------------------------------------------
// Character classes (canon-exact)
// ---------------------------------------------------------------------------

fn is_ascii_alpha(c: char) -> bool {
    c.is_ascii_alphabetic()
}

fn is_ascii_alnum(c: char) -> bool {
    c.is_ascii_alphanumeric()
}

/// `[A-Za-z0-9_]` — the lookbehind guard of the canon path-start patterns.
fn guard_char(c: char) -> bool {
    c.is_ascii_alphanumeric() || c == '_'
}

// ---------------------------------------------------------------------------
// _get_clean_name
// ---------------------------------------------------------------------------

/// Percent-decoding port of `urllib.parse.unquote` for valid UTF-8 URLs:
/// `%XX` hex byte sequences are decoded, then the byte string is decoded
/// as UTF-8 with `errors='replace'` semantics (U+FFFD), exactly like
/// `unquote(..., encoding='utf-8', errors='replace')`.
pub fn unquote(value: &str) -> String {
    let bytes = value.as_bytes();
    let mut out: Vec<u8> = Vec::with_capacity(bytes.len());
    let mut i = 0usize;
    while i < bytes.len() {
        if bytes[i] == b'%'
            && i + 2 < bytes.len()
            && (bytes[i + 1] as char).is_ascii_hexdigit()
            && (bytes[i + 2] as char).is_ascii_hexdigit()
        {
            let hi = (bytes[i + 1] as char).to_digit(16).unwrap() as u8;
            let lo = (bytes[i + 2] as char).to_digit(16).unwrap() as u8;
            out.push((hi << 4) | lo);
            i += 3;
        } else {
            out.push(bytes[i]);
            i += 1;
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// Port of `_get_clean_name`.
pub fn get_clean_name(raw_path: &str) -> String {
    let decoded = unquote(raw_path);
    let trimmed = decoded.trim().trim_end_matches('>').trim_end_matches('/');
    let swapped = trimmed.replace("\\\\", "/").replace('\\', "/");
    let mut last = "";
    for part in swapped.split('/') {
        if !part.is_empty() && !part.ends_with(':') {
            last = part;
        }
    }
    last.to_string()
}

// ---------------------------------------------------------------------------
// Residual local-path sanitization
// ---------------------------------------------------------------------------

const POSIX_ROOTS: [&str; 12] = [
    "home", "users", "mnt", "media", "private", "var", "tmp", "opt", "srv", "etc", "root", "usr",
];

/// Start positions of `_PATH_START_RE` alternatives (manual scan):
/// `file:` + `/{1,3}`|`//` then `[A-Za-z0-9_.\-]`, `\\\\[A-Za-z0-9_.\-]+`,
/// `[A-Za-z]:[\\/]` — all behind `(?<![A-Za-z0-9_])`, case-insensitive.
/// Does NOT include the POSIX-root alternative; the walk compares both.
fn path_start_at(chars: &[char], pos: usize) -> bool {
    if pos > 0 && guard_char(chars[pos - 1]) {
        return false;
    }
    let len = chars.len();
    let c = chars[pos];
    // file: (/{1,3}|//) then [A-Za-z0-9_.\-]
    if is_ascii_alpha(c) {
        let word: String = chars[pos..]
            .iter()
            .take(5)
            .collect::<String>()
            .to_lowercase();
        if word == "file:" {
            let mut j = pos + 5;
            let mut slashes = 0usize;
            while j < len && chars[j] == '/' && slashes < 3 {
                j += 1;
                slashes += 1;
            }
            if slashes >= 1 && j < len {
                let n = chars[j];
                if is_ascii_alnum(n) || n == '_' || n == '.' || n == '-' {
                    return true;
                }
            }
        }
    }
    // \\[A-Za-z0-9_.\-]+
    if c == '\\' && pos + 1 < len && chars[pos + 1] == '\\' {
        let mut j = pos + 2;
        let mut any = false;
        while j < len {
            let n = chars[j];
            if is_ascii_alnum(n) || n == '_' || n == '.' || n == '-' {
                any = true;
                j += 1;
            } else {
                break;
            }
        }
        if any {
            return true;
        }
    }
    // [A-Za-z]:[\\/]
    if is_ascii_alpha(c)
        && pos + 2 < len
        && chars[pos + 1] == ':'
        && (chars[pos + 2] == '\\' || chars[pos + 2] == '/')
    {
        return true;
    }
    false
}

/// `_POSIX_START_RE`: `(?<![A-Za-z0-9_])/(root)/` for the canon roots.
/// Slice-based (IMP-002): only the longest root (7 chars, `private`) plus
/// its trailing slash can decide, so this never materializes the suffix.
fn posix_start_at(chars: &[char], pos: usize) -> bool {
    if pos > 0 && guard_char(chars[pos - 1]) {
        return false;
    }
    if chars[pos] != '/' {
        return false;
    }
    let rest = &chars[pos + 1..];
    for root in POSIX_ROOTS {
        let rl = root.len();
        if rl < rest.len()
            && rest[..rl]
                .iter()
                .zip(root.bytes())
                .all(|(c, b)| c.eq_ignore_ascii_case(&(b as char)))
            && rest[rl] == '/'
        {
            return true;
        }
    }
    false
}

fn earliest_path_start(chars: &[char], from: usize, limit: usize) -> Option<usize> {
    let mut best: Option<usize> = None;
    let mut i = from;
    while i < limit {
        if path_start_at(chars, i) || posix_start_at(chars, i) {
            best = Some(i);
            break;
        }
        i += 1;
    }
    best
}

/// `_ends_a_filename`: token ends with `\.[A-Za-z0-9]{1,8}`.
fn ends_a_filename(token: &str) -> bool {
    let chars: Vec<char> = token.chars().collect();
    let n = chars.len();
    // Walk back over at most 8 alnum chars looking for the dot.
    let start = n.saturating_sub(9);
    for i in (start..n).rev() {
        if chars[i] == '.' {
            let tail = &chars[i + 1..];
            return !tail.is_empty() && tail.len() <= 8 && tail.iter().all(|c| is_ascii_alnum(*c));
        }
        if !is_ascii_alnum(chars[i]) {
            return false;
        }
    }
    false
}

/// `_PROSE_WORD_RE`: `^[A-Za-z][A-Za-z'’]*$`.
fn is_prose_word(token: &str) -> bool {
    let mut chars = token.chars();
    match chars.next() {
        Some(c) if is_ascii_alpha(c) => {
            chars.all(|c| is_ascii_alpha(c) || c == '\'' || c == '\u{2019}')
        }
        _ => false,
    }
}

/// Port of `_cut_trailing_prose`.
fn cut_trailing_prose(raw: &str) -> String {
    // \S+ tokens with char positions.
    let chars: Vec<char> = raw.chars().collect();
    let n = chars.len();
    let mut tokens: Vec<(usize, usize)> = Vec::new(); // (byte_start, byte_end) in char idx
    let mut i = 0usize;
    while i < n {
        if uc::is_space(chars[i]) {
            i += 1;
            continue;
        }
        let start = i;
        while i < n && !uc::is_space(chars[i]) {
            i += 1;
        }
        tokens.push((start, i));
    }
    let slice = |a: usize, b: usize| -> String { chars[a..b].iter().collect() };

    let mut cut: Option<usize> = None;
    let mut idx = tokens.len();
    while idx > 0 {
        let (s, e) = tokens[idx - 1];
        if is_prose_word(&slice(s, e)) {
            cut = Some(s);
            idx -= 1;
        } else {
            break;
        }
    }
    if let Some(cut_at) = cut {
        if idx > 0 {
            let (s, e) = tokens[idx - 1];
            let prev = slice(s, e);
            let stripped = prev.trim_end_matches(['.', ',', ';', ':', '!', '?']);
            if ends_a_filename(stripped) {
                return chars[..cut_at].iter().collect();
            }
        }
    }
    raw.to_string()
}

/// Port of `_consume_local_path`.
fn consume_local_path(text_chars: &[char], start: usize, limit: usize) -> (String, String) {
    let closer: Option<char> = if start > 0 {
        match text_chars[start - 1] {
            '<' => Some('>'),
            '"' => Some('"'),
            '\'' => Some('\''),
            _ => None,
        }
    } else {
        None
    };
    if let Some(cl) = closer {
        let mut k = start;
        while k < text_chars.len() && text_chars[k] != cl {
            k += 1;
        }
        let raw: String = text_chars[start..k].iter().collect();
        return (raw, String::new());
    }

    let stop = ['\n', '\r', '"', '\'', '<', '>', ')', ']'];
    let mut k = start;
    let n = limit.min(text_chars.len());
    while k < n && !stop.contains(&text_chars[k]) {
        k += 1;
    }
    let mut raw: String = text_chars[start..k].iter().collect();
    raw = cut_trailing_prose(&raw);
    let mut suffix = String::new();
    loop {
        let last = raw.chars().last();
        match last {
            Some(c) if matches!(c, ' ' | '\t' | '.' | ',' | ';' | ':' | '!' | '?') => {
                suffix.insert(0, c);
                raw.pop();
            }
            _ => break,
        }
    }
    (raw, suffix)
}

fn omission(raw: &str) -> String {
    let clean = get_clean_name(raw);
    if !clean.is_empty() {
        format!("[local path omitted: {clean}]")
    } else {
        "[local path omitted]".to_string()
    }
}

/// Remote URL spans (`_REMOTE_URL_RE`, case-insensitive):
/// `https?://[^\s)\]>"'`]+`.
fn remote_url_spans(chars: &[char]) -> Vec<(usize, usize)> {
    let mut spans = Vec::new();
    let len = chars.len();
    let mut i = 0usize;
    while i < len {
        if is_ascii_alpha(chars[i]) {
            let scheme_len = if chars[i].eq_ignore_ascii_case(&'h')
                && i + 1 < len
                && chars[i + 1].eq_ignore_ascii_case(&'t')
                && i + 2 < len
                && chars[i + 2].eq_ignore_ascii_case(&'t')
                && i + 3 < len
                && chars[i + 3].eq_ignore_ascii_case(&'p')
            {
                if i + 4 < len && chars[i + 4] == 's' {
                    if i + 7 < len
                        && chars[i + 5] == ':'
                        && chars[i + 6] == '/'
                        && chars[i + 7] == '/'
                    {
                        Some(8)
                    } else {
                        None
                    }
                } else if i + 6 < len
                    && chars[i + 4] == ':'
                    && chars[i + 5] == '/'
                    && chars[i + 6] == '/'
                {
                    Some(7)
                } else {
                    None
                }
            } else {
                None
            };
            if let Some(sl) = scheme_len {
                let mut j = i + sl;
                let body_start = j;
                while j < len {
                    let c = chars[j];
                    if uc::is_space(c) || matches!(c, ')' | ']' | '>' | '"' | '\'' | '`') {
                        break;
                    }
                    j += 1;
                }
                if j > body_start {
                    spans.push((i, j));
                    i = j;
                    continue;
                }
            }
        }
        i += 1;
    }
    spans
}

/// Port of `sanitize_residual_local_paths`.
pub fn sanitize_residual_local_paths(text: &str) -> (String, usize) {
    if text.is_empty() {
        return (text.to_string(), 0);
    }
    let chars: Vec<char> = text.chars().collect();
    let n = chars.len();

    // Spans in char indices, sorted by (start, end) — canon order.
    let mut spans: Vec<(usize, usize, bool)> = Vec::new(); // (start, end, is_local)
    for (s, e) in remote_url_spans(&chars) {
        spans.push((s, e, false));
    }
    for plan in markdown_refs::find_markdown_refs(text) {
        let (s, e) = (plan.target_start, plan.target_end);
        if e <= s {
            continue;
        }
        let raw: String = chars[s..e].iter().collect();
        let kind = classify_target(&raw);
        if kind == "file" || kind == "path" {
            spans.push((s, e, true));
        }
    }
    spans.sort();

    let mut out = String::with_capacity(text.len());
    let mut count = 0usize;
    let mut pos = 0usize;
    let mut idx = 0usize;

    let slice = |a: usize, b: usize, chars: &[char]| -> String { chars[a..b].iter().collect() };

    while pos < n {
        let span = spans.get(idx).copied();
        if let Some((s, e, is_local)) = span {
            if s <= pos && pos < e {
                if is_local {
                    out.push_str(&omission(&slice(pos, e, &chars)));
                    count += 1;
                } else {
                    out.push_str(&slice(pos, e, &chars));
                }
                pos = e;
                idx += 1;
                continue;
            }
            if s < pos {
                idx += 1;
                continue;
            }
        }

        let mut limit = n;
        let mut next_start: Option<usize> = None;
        for &(s_start, _, _) in &spans[idx..] {
            if s_start > pos {
                limit = s_start;
                next_start = Some(s_start);
                break;
            }
        }

        match earliest_path_start(&chars, pos, limit) {
            None => {
                if let Some(ns) = next_start {
                    out.push_str(&slice(pos, ns, &chars));
                    pos = ns;
                } else {
                    out.push_str(&slice(pos, n, &chars));
                    break;
                }
            }
            Some(mstart) => {
                out.push_str(&slice(pos, mstart, &chars));
                let (raw, trailing) = consume_local_path(&chars, mstart, limit);
                out.push_str(&omission(&raw));
                out.push_str(&trailing);
                count += 1;
                pos = mstart + raw.chars().count() + trailing.chars().count();
            }
        }
    }

    (out, count)
}

// ---------------------------------------------------------------------------
// Target classification / resolution (pure part of find_local_refs)
// ---------------------------------------------------------------------------

const REMOTE_SCHEMES: [&str; 7] = ["http", "https", "mailto", "ftp", "ftps", "data", "tel"];

/// Port of `_classify_target`.
pub fn classify_target(target: &str) -> &'static str {
    let trimmed = target.trim();
    let inner = if trimmed.starts_with('<') && trimmed.ends_with('>') && trimmed.len() >= 2 {
        trimmed[1..trimmed.len() - 1].trim()
    } else {
        trimmed
    };
    if inner.is_empty() || inner.starts_with('#') {
        return "skip";
    }
    if inner.starts_with("\\\\")
        || (inner.len() >= 3
            && inner.as_bytes()[0].is_ascii_alphabetic()
            && inner.as_bytes()[1] == b':'
            && (inner.as_bytes()[2] == b'\\' || inner.as_bytes()[2] == b'/'))
        || inner.starts_with('/')
    {
        return "path";
    }
    if inner.to_lowercase().starts_with("file:") {
        return "file";
    }
    // ^[A-Za-z][A-Za-z0-9+.\-]*:
    let bytes = inner.as_bytes();
    if !bytes.is_empty() && bytes[0].is_ascii_alphabetic() {
        let mut j = 1usize;
        while j < bytes.len() {
            let b = bytes[j];
            if b.is_ascii_alphanumeric() || b == b'+' || b == b'.' || b == b'-' {
                j += 1;
            } else {
                break;
            }
        }
        if j < bytes.len() && bytes[j] == b':' {
            let scheme = inner[..j].to_lowercase();
            return if REMOTE_SCHEMES.contains(&scheme.as_str()) {
                "remote"
            } else {
                "skip"
            };
        }
    }
    "relative"
}

/// `urlsplit` subset for file URLs: returns `(path, netloc, fragment)`.
/// Mirrors `urllib.parse.urlsplit` on the inputs `_file_url_to_path` sees.
fn urlsplit_file(s: &str) -> (String, String, String) {
    let (before_frag, fragment) = match s.find('#') {
        Some(at) => (&s[..at], s[at + 1..].to_string()),
        None => (s, String::new()),
    };
    let (pathpart, _query) = match before_frag.find('?') {
        Some(at) => (&before_frag[..at], &before_frag[at + 1..]),
        None => (before_frag, ""),
    };
    // netloc: after scheme:// up to the next '/'
    let mut netloc = String::new();
    let mut path = pathpart.to_string();
    if let Some(scheme_end) = pathpart.find(':') {
        let after = &pathpart[scheme_end + 1..];
        if let Some(rest) = after.strip_prefix("//") {
            match rest.find('/') {
                Some(slash) => {
                    netloc = rest[..slash].to_string();
                    path = rest[slash..].to_string();
                }
                None => {
                    netloc = rest.to_string();
                    path = String::new();
                }
            }
        }
    }
    (path, netloc, fragment)
}

fn has_drive_prefix(p: &str) -> bool {
    let b = p.as_bytes();
    b.len() >= 3 && b[0] == b'/' && b[1].is_ascii_alphabetic() && b[2] == b':'
}

/// Port of `_file_url_to_path` WITHOUT the filesystem fragment branch:
/// returns `(resolved, needs_fragment_check, fragment_candidate)`.
/// The wrapper resolves the fragment case with `os.path.exists`.
pub fn file_url_to_path(s_in: &str) -> (String, bool, Option<String>) {
    let mut s = s_in.trim().to_string();
    if s.starts_with('<') && s.ends_with('>') && s.len() >= 2 {
        s = s[1..s.len() - 1].trim().to_string();
    }
    let (path, netloc, fragment) = urlsplit_file(&s);
    let decoded_path = unquote(&path);
    if !netloc.is_empty() && netloc.to_lowercase() != "localhost" {
        let replaced = decoded_path.replace('/', "\\");
        return (format!("\\\\{netloc}{replaced}"), false, None);
    }
    let mut resolved = decoded_path.clone();
    if has_drive_prefix(&resolved) {
        resolved = resolved[1..].to_string();
    }
    // os.sep on Windows is '\\'; the canon replaces '/' with os.sep.
    let resolved = resolved.replace('/', "\\");
    if !fragment.is_empty() {
        let mut cand = format!("{}#{}", unquote(&path), unquote(&fragment));
        if has_drive_prefix(&cand) {
            cand = cand[1..].to_string();
        }
        let cand = cand.replace('/', "\\");
        return (resolved, true, Some(cand));
    }
    (resolved, false, None)
}

/// Port of the pure part of `_resolve_target`:
/// `(kind, resolved_or_None, needs_fragment_check, fragment_candidate)`.
pub fn resolve_target(
    target: &str,
    base_dir: Option<&str>,
) -> (&'static str, Option<String>, bool, Option<String>) {
    let t = target.trim();
    let kind = classify_target(t);
    match kind {
        "file" => {
            // _resolve_target passes t (trimmed) to _file_url_to_path, which
            // strips angle brackets itself.
            let (resolved, needs, cand) = file_url_to_path(t);
            (kind, Some(resolved), needs, cand)
        }
        "path" => (kind, Some(t.to_string()), false, None),
        "relative" => match base_dir {
            None => (kind, None, false, None),
            Some(base) => {
                // os.path.normpath(os.path.join(base, t)) on Windows:
                // join semantics + normcase-free normalization.
                let joined = join_windows(base, t);
                (kind, Some(normpath_windows(&joined)), false, None)
            }
        },
        _ => (kind, None, false, None),
    }
}

/// `os.path.join` (Windows flavour) for already-trimmed inputs.
fn join_windows(base: &str, rel: &str) -> String {
    if rel.is_empty() {
        return base.to_string();
    }
    // A drive-relative or absolute rel replaces the base entirely.
    let rb = rel.as_bytes();
    if rb.len() >= 2 && rb[1] == b':' {
        if rb.len() >= 3 && (rb[2] == b'\\' || rb[2] == b'/') {
            return rel.to_string();
        }
        // drive-relative: base drive, rel path — canon join discards base dir
        let mut out = String::new();
        out.push(rb[0] as char);
        out.push(':');
        out.push_str(&rel[2..]);
        return out;
    }
    if rel.starts_with('\\') || rel.starts_with('/') {
        // rooted: keep base's drive if any
        let bb = base.as_bytes();
        if bb.len() >= 2 && bb[1] == b':' {
            let mut out = String::new();
            out.push_str(&base[..2]);
            out.push_str(rel);
            return out;
        }
        return rel.to_string();
    }
    if base.is_empty() {
        return rel.to_string();
    }
    let sep_needed = !(base.ends_with('\\') || base.ends_with('/'));
    if sep_needed {
        format!("{base}\\{rel}")
    } else {
        format!("{base}{rel}")
    }
}

/// `os.path.normpath` (Windows flavour): collapses `.`/`..`, unifies
/// separators to `\`, preserves drive prefix and a leading `\\` UNC root,
/// collapses to `.` when everything cancels.
pub fn normpath_windows(p: &str) -> String {
    if p.is_empty() {
        return ".".to_string();
    }
    let unified: String = p.chars().map(|c| if c == '/' { '\\' } else { c }).collect();
    let bytes = unified.as_bytes();

    // Classify prefix: drive (X:\), UNC (\\host\share\), rooted (\), relative.
    let mut prefix_end = 0usize;
    let mut rooted = false;
    let mut is_unc = false;
    if bytes.len() >= 2 && bytes[1] == b':' {
        prefix_end = 2;
        if bytes.len() > 2 && bytes[2] == b'\\' {
            rooted = true;
        }
    } else if let Some(rest) = unified.strip_prefix("\\\\") {
        is_unc = true;
        rooted = true;
        // host + first component are part of the prefix normpath keeps.
        let comps: Vec<&str> = rest.split('\\').collect();
        let mut consumed = 2usize;
        for (k, comp) in comps.iter().enumerate() {
            if k < 2 {
                consumed += comp.len();
                if k == 0 {
                    consumed += 1; // separator after host
                }
            }
        }
        prefix_end = consumed.min(unified.len());
    } else if unified.starts_with('\\') {
        rooted = true;
    }
    let prefix = &unified[..prefix_end];
    let rest = &unified[prefix_end..];

    let mut stack: Vec<&str> = Vec::new();
    for comp in rest.split('\\') {
        match comp {
            "" | "." => {}
            ".." => {
                if stack.last().is_some_and(|top| *top != "..") {
                    stack.pop();
                } else if !rooted {
                    stack.push("..");
                }
            }
            other => stack.push(other),
        }
    }
    let body = stack.join("\\");
    if is_unc {
        if prefix_end >= unified.len() {
            return prefix.to_string();
        }
        if body.is_empty() {
            return format!("{prefix}\\");
        }
        return format!("{prefix}\\{body}");
    }
    if rooted {
        if body.is_empty() {
            // "X:\" keeps its trailing slash; "\" stays "\".
            return format!("{prefix}\\");
        }
        return format!("{prefix}\\{body}");
    }
    if prefix_end == 2 {
        // drive-relative: "X:" + body (normpath yields "X:comp" / "X:")
        if body.is_empty() {
            return prefix.to_string();
        }
        return format!("{prefix}{body}");
    }
    if body.is_empty() {
        ".".to_string()
    } else {
        body
    }
}

/// One resolved local ref row (pure part). Spans are char indices.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct LocalRefRow {
    pub raw: String,
    pub path: Option<String>,
    pub kind: &'static str,
    pub is_image: bool,
    pub doc_index: usize,
    pub link_start: usize,
    pub link_end: usize,
    pub target_start: usize,
    pub target_end: usize,
    pub needs_fragment_check: bool,
    pub fragment_candidate: Option<String>,
}

/// Port of `find_local_refs` minus the fragment `os.path.exists` branch.
pub fn find_local_refs(text: &str, base_dir: Option<&str>) -> Vec<LocalRefRow> {
    let chars: Vec<char> = text.chars().collect();
    let mut rows = Vec::new();
    for plan in markdown_refs::find_markdown_refs(text) {
        let raw_target: String = chars[plan.target_start..plan.target_end].iter().collect();
        let raw_trimmed = raw_target.trim().to_string();
        let to_resolve = if raw_trimmed
            .trim_start_matches('<')
            .to_lowercase()
            .starts_with("file:")
        {
            raw_trimmed.clone()
        } else {
            decode_destination(&raw_trimmed)
        };
        let (kind, path, needs, cand) = resolve_target(&to_resolve, base_dir);
        rows.push(LocalRefRow {
            raw: raw_trimmed,
            path,
            kind,
            is_image: plan.is_image,
            doc_index: plan.doc_index,
            link_start: plan.link_start,
            link_end: plan.link_end,
            target_start: plan.target_start,
            target_end: plan.target_end,
            needs_fragment_check: needs,
            fragment_candidate: cand,
        });
    }
    rows
}

/// Port of `decode_destination` (markdown_refs codec, Python-canonical
/// stays the wrapper's fallback; here it is the pure part).
fn decode_destination(raw: &str) -> String {
    let mut s = raw.trim().to_string();
    if s.starts_with('<') && s.ends_with('>') && s.len() >= 2 {
        s = s[1..s.len() - 1].trim().to_string();
    }
    if let Some(at) = s.find('?') {
        s.truncate(at);
    }
    if let Some(at) = s.find('#') {
        s.truncate(at);
    }
    unquote(s.trim())
}

// ---------------------------------------------------------------------------
// extract_selection_words
// ---------------------------------------------------------------------------

fn sel_clean_prefix_len(chars: &[char]) -> Option<usize> {
    // ^\s*(#{1,6}\s+|[•⁃‣\-\*\+]\s+|\d{1,4}[.)]\s+)
    let len = chars.len();
    let mut i = 0usize;
    while i < len && uc::is_space(chars[i]) {
        i += 1;
    }
    if i >= len {
        return None;
    }
    let c = chars[i];
    if c == '#' {
        let mut j = i;
        while j < len && chars[j] == '#' && j - i < 6 {
            j += 1;
        }
        if j > i && j < len && uc::is_space(chars[j]) {
            let mut k = j;
            while k < len && uc::is_space(chars[k]) {
                k += 1;
            }
            return Some(k);
        }
        return None;
    }
    if matches!(c, '\u{2022}' | '\u{2043}' | '\u{2023}' | '-' | '*' | '+') {
        if i + 1 < len && uc::is_space(chars[i + 1]) {
            let mut k = i + 1;
            while k < len && uc::is_space(chars[k]) {
                k += 1;
            }
            return Some(k);
        }
        return None;
    }
    if c.is_ascii_digit() {
        let mut j = i;
        while j < len && chars[j].is_ascii_digit() && j - i < 4 {
            j += 1;
        }
        if j > i && j < len && (chars[j] == '.' || chars[j] == ')') {
            let mut k = j + 1;
            if k < len && uc::is_space(chars[k]) {
                while k < len && uc::is_space(chars[k]) {
                    k += 1;
                }
                return Some(k);
            }
        }
    }
    None
}

/// Word tokens of `[^\W\d_]+[\w-]*|\w+` (Python re.UNICODE) over `chars`.
fn word_tokens(chars: &[char]) -> Vec<String> {
    let mut out = Vec::new();
    let len = chars.len();
    let mut i = 0usize;
    while i < len {
        let c = chars[i];
        if uc::is_word(c) {
            // Alternation: first branch if starts alpha; else \w+ branch.
            if uc::is_alpha(c) {
                let start = i;
                while i < len && uc::is_alpha(chars[i]) {
                    i += 1;
                }
                while i < len && (uc::is_word(chars[i]) || chars[i] == '-') {
                    i += 1;
                }
                out.push(chars[start..i].iter().collect());
            } else {
                let start = i;
                while i < len && uc::is_word(chars[i]) {
                    i += 1;
                }
                out.push(chars[start..i].iter().collect());
            }
        } else {
            i += 1;
        }
    }
    out
}

fn meaningful_words(chars: &[char]) -> Vec<String> {
    word_tokens(chars)
        .into_iter()
        .filter(|t| t.chars().any(uc::is_alpha))
        .collect()
}

/// Port of `extract_selection_words` (the whole function, fallback
/// included — it is pure text). `fallback_title` is the optional title
/// whose words are used when the selection yields none.
pub fn extract_selection_words(text: &str, fallback_title: &str) -> Vec<String> {
    let mut cleaned_lines: Vec<String> = Vec::new();
    for line in splitlines_canon(text) {
        // Canon chain per line: prefix sub, image-token sub, link-label sub,
        // priority sub. The first three are exactly silo_index's plain-text
        // chain minus bold/italic/inline-code; the priority sub is its own
        // pattern `(?i)\b(P[0-3])(?::|\b)` -> "". Implement the chain
        // directly here (the core's silo_index module is regex-based and
        // includes bold/code passes the canon does NOT run here).
        let chars: Vec<char> = line.chars().collect();
        let skip = sel_clean_prefix_len(&chars).unwrap_or(0);
        let rest: String = chars[skip..].iter().collect();
        let rest = sel_clean_line(&rest);
        cleaned_lines.push(rest);
    }
    let cleaned = cleaned_lines.join(" ");
    let chars: Vec<char> = cleaned.chars().collect();
    let mut meaningful = meaningful_words(&chars);

    if meaningful.is_empty() && !fallback_title.is_empty() {
        let fb: Vec<char> = fallback_title.chars().collect();
        meaningful = meaningful_words(&fb);
    }
    if meaningful.is_empty() {
        return vec!["selection".to_string()];
    }
    meaningful.truncate(3);
    meaningful
}

/// One canon line of `extract_selection_words`: image tokens removed,
/// link labels kept, priority markers removed. Char-level equivalents of
/// `_SEL_CLEAN_IMG` / `_SEL_CLEAN_LNK` / `_SEL_CLEAN_PRIORITY`.
fn sel_clean_line(line: &str) -> String {
    let chars: Vec<char> = line.chars().collect();
    let mut out: Vec<char> = Vec::with_capacity(chars.len());
    let len = chars.len();
    let mut i = 0usize;
    while i < len {
        // image: ![...](...) — same destination grammar as silo_index.
        if chars[i] == '!' && i + 1 < len && chars[i + 1] == '[' {
            if let Some((_, end)) = link_dest_span(&chars, i + 1) {
                i = end;
                continue;
            }
        }
        // link: [label](...) -> label
        if chars[i] == '[' {
            if let Some((label_end, end)) = link_dest_span(&chars, i) {
                out.extend_from_slice(&chars[i + 1..label_end]);
                i = end;
                continue;
            }
        }
        out.push(chars[i]);
        i += 1;
    }
    // priority sub: (?i)\b(P[0-3])(?::|\b) -> ""  (word-boundary semantics
    // over Python \w). A marker glued to more word chars is not removed.
    let text: String = out.iter().collect();
    let chars2: Vec<char> = text.chars().collect();
    let mut out2: Vec<char> = Vec::with_capacity(chars2.len());
    let n = chars2.len();
    let mut j = 0usize;
    while j < n {
        let c = chars2[j];
        let boundary_before = j == 0 || !(uc::is_word(chars2[j - 1]));
        if boundary_before
            && (c == 'P' || c == 'p')
            && j + 1 < n
            && matches!(chars2[j + 1], '0' | '1' | '2' | '3')
        {
            let after = j + 2;
            if after < n && chars2[after] == ':' {
                j = after + 1;
                continue;
            }
            if after >= n || !uc::is_word(chars2[after]) {
                j = after;
                continue;
            }
        }
        out2.push(c);
        j += 1;
    }
    out2.iter().collect()
}

/// `(label_end, token_end)` for `[label](dest)` starting at `open` ('['),
/// with the silo_index destination grammar `\(\s*(?:[^()\s]|\([^()\s]*\))*\s*\)`.
fn link_dest_span(chars: &[char], open: usize) -> Option<(usize, usize)> {
    let len = chars.len();
    let mut i = open + 1;
    while i < len && chars[i] != ']' && chars[i] != '\n' {
        i += 1;
    }
    if i >= len || chars[i] != ']' {
        return None;
    }
    let label_end = i;
    if i + 1 >= len || chars[i + 1] != '(' {
        return None;
    }
    let mut j = i + 2;
    // \s* — Python \s over chars is unicode_compat::is_space.
    while j < len && uc::is_space(chars[j]) {
        j += 1;
    }
    loop {
        if j >= len {
            return None;
        }
        let c = chars[j];
        if c == ')' {
            return Some((label_end, j + 1));
        }
        if c == '(' {
            // \([^()\s]*\)
            let mut k = j + 1;
            while k < len && chars[k] != '(' && chars[k] != ')' && !uc::is_space(chars[k]) {
                k += 1;
            }
            if k < len && chars[k] == ')' {
                j = k + 1;
                continue;
            }
            return None;
        }
        if uc::is_space(c) {
            // trailing \s* before ')'
            let mut k = j;
            while k < len && uc::is_space(chars[k]) {
                k += 1;
            }
            if k < len && chars[k] == ')' {
                return Some((label_end, k + 1));
            }
            return None;
        }
        j += 1;
    }
}

/// Python `str.splitlines()` slicing (same boundaries as silo_index).
fn splitlines_canon(text: &str) -> Vec<&str> {
    let mut out = Vec::new();
    let mut start = 0usize;
    let bytes = text.as_bytes();
    let mut i = 0usize;
    while i < bytes.len() {
        let c = text[i..].chars().next().unwrap();
        let is_break = matches!(
            c,
            '\n' | '\r'
                | '\u{b}'
                | '\u{c}'
                | '\u{1c}'
                | '\u{1d}'
                | '\u{1e}'
                | '\u{85}'
                | '\u{2028}'
                | '\u{2029}'
        );
        if is_break {
            out.push(&text[start..i]);
            let adv = if c == '\r' && text[i + 1..].starts_with('\n') {
                2
            } else {
                c.len_utf8()
            };
            i += adv;
            start = i;
        } else {
            i += c.len_utf8();
        }
    }
    if start < text.len() {
        out.push(&text[start..]);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sanitize_redacts_and_keeps_prose() {
        let text = "see C:\\Users\\Alice\\file.txt for details\nand https://ok.co/x stays";
        let (out, count) = sanitize_residual_local_paths(text);
        assert_eq!(count, 1, "{out}");
        assert!(out.contains("[local path omitted: file.txt]"), "{out}");
        assert!(out.contains("for details"), "{out}");
        assert!(out.contains("https://ok.co/x"), "{out}");
    }

    #[test]
    fn sanitize_quoted_and_markdown_targets() {
        let (out, count) = sanitize_residual_local_paths("open \"C:\\a b\\f.png\" now");
        assert_eq!(count, 1);
        assert!(out.contains("[local path omitted: f.png]"), "{out}");
        let (out2, count2) = sanitize_residual_local_paths("[x](C:/abs/p.png)");
        assert_eq!(count2, 1);
        assert_eq!(out2, "[x]([local path omitted: p.png])");
    }

    #[test]
    fn sanitize_posix_roots_slice_scan() {
        // IMP-002 regression: slice-based rescan must keep canon semantics
        // (case-insensitive root + trailing slash, guard lookbehind).
        for (text, leaks) in [
            ("see /home/bob/secret.txt end", true),
            ("see /HOME/bob/secret.txt end", true),
            ("see /private/x/y.txt end", true),
            ("see /etc/hosts end", true),
            ("see /homex/bob end", false),
            ("see /homebob end", false),
            ("see /api/v1/endpoint end", false),
            ("see a/home/bob end", false),
            ("see /home end", false),
            ("see / end", false),
        ] {
            let (out, count) = sanitize_residual_local_paths(text);
            assert_eq!(count > 0, leaks, "{text:?} -> {out:?}");
            if leaks {
                assert!(out.contains("[local path omitted"), "{out}");
                assert!(!out.contains("/home"), "{out}");
            } else {
                assert_eq!(out, text, "{text:?}");
            }
        }
    }

    #[test]
    fn classify_drive_first() {
        assert_eq!(classify_target("V:/x.png"), "path");
        assert_eq!(classify_target("file:///V:/x.png"), "file");
        assert_eq!(classify_target("https://a.b/c"), "remote");
        assert_eq!(classify_target("mailto:a@b"), "remote");
        assert_eq!(classify_target("#anchor"), "skip");
        assert_eq!(classify_target(""), "skip");
        assert_eq!(classify_target("<a b.png>"), "relative");
        assert_eq!(classify_target("weird:thing"), "skip");
        assert_eq!(classify_target("a/b"), "relative");
    }

    #[test]
    fn clean_name_variants() {
        assert_eq!(get_clean_name(r"C:\Users\Alice\file.txt"), "file.txt");
        assert_eq!(get_clean_name("file:///V:/x.png"), "x.png");
        assert_eq!(get_clean_name(""), "");
        assert_eq!(get_clean_name("https://a/b c.png"), "b c.png");
    }

    #[test]
    fn selection_words_basic() {
        let words = extract_selection_words("# Title words here\n- bullet **bold** text", "");
        // `**bold**` is NOT stripped by the canon chain (no bold pass in
        // extract_selection_words) — the word tokens still find `bold`;
        // the canon then keeps only the first three meaningful tokens.
        assert_eq!(words, vec!["Title", "words", "here"]);
    }

    #[test]
    fn selection_words_fallbacks() {
        assert_eq!(
            extract_selection_words("", ""),
            vec!["selection".to_string()]
        );
        assert_eq!(
            extract_selection_words("!!!", "My Silo Title"),
            vec!["My".to_string(), "Silo".to_string(), "Title".to_string()]
        );
        assert_eq!(
            extract_selection_words("123 456", ""),
            vec!["selection".to_string()]
        );
    }
}
