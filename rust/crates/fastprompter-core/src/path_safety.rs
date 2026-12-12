//! 1:1 port of the pure name-codec slice of
//! `fastprompter.utils.path_safety` (T-1585): `validate_component`,
//! `_readable_prefix`, `fs_component` and `alloc_fs_names`.
//!
//! What stays Python by design: every `os.path` containment helper
//! (`safe_join`, `is_within`, `is_within_resolved`,
//! `is_within_captured_root`, `recovery_path_owned`,
//! `capture_resolved_root`, `unique_temp_path`) — those are host
//! filesystem semantics, not text.
//!
//! Parity notes — Python/host semantics reproduced exactly:
//! - The drive check mirrors Windows `os.path.splitdrive`: a leading
//!   `X:` (any single char, because ntpath accepts any one-char drive)
//!   or a leading `\\` UNC prefix (`\\server\share`, `\\?\C:`) is
//!   drive-qualified. The canon reaches it through `os.path`, so on a
//!   POSIX host the same input would NOT be drive-qualified; the port
//!   encodes the Windows contract the module documents, which is the
//!   behavior the canon exhibits on the supported platform.
//! - `str.strip()` is Python whitespace stripping
//!   (`unicode_compat::is_space` plus the C0 separators U+001C..U+001F
//!   and ASCII whitespace, matching `str.strip()`/`split()`).
//! - Illegal/control replacement and the reserved-name match are
//!   hand-written char scans over the canon regexes
//!   `[<>:"/\\|?*]`, `[\x00-\x1f]` and
//!   `^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)` (case-insensitive
//!   ASCII; Python `re.I` also folds a few non-ASCII codepoints, but
//!   those folds cannot change whether the ASCII literal stems match
//!   at position 0 — the port compares ASCII-case-insensitively).
//! - `_digest` is SHA-1 (`hashlib.sha1(name.encode('utf-8', 'replace'))`
//!   truncated to hex). The hex must match the canon byte-for-byte:
//!   persisted folder names across machines depend on it.

use std::collections::HashMap;

use crate::unicode_compat as uc;

const FS_MAX_PREFIX: usize = 60;

/// Python `str.strip()` whitespace: `unicode_compat::is_space` plus the
/// ASCII whitespace and the C0 separator block the canon splits on.
fn is_py_space(c: char) -> bool {
    matches!(c, '\t'..='\r' | '\u{1c}'..=' ') || (c > '\u{7f}' && uc::is_space(c))
}

/// `str.strip()` equivalent (both ends).
fn py_strip(s: &str) -> &str {
    s.trim_matches(is_py_space)
}

/// Windows-forbidden filename characters `[<>:"/\\|?*]`.
fn is_illegal(c: char) -> bool {
    matches!(c, '<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*')
}

/// Control characters `[\x00-\x1f]` (the canon regex range; DEL is legal).
fn is_control(c: char) -> bool {
    (c as u32) <= 0x1f
}

/// `^(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)` with `re.I`:
/// the name starts with a reserved stem followed by `.` or end.
fn is_reserved(name: &str) -> bool {
    let bytes = name.as_bytes();
    if bytes.len() < 3 {
        return false;
    }
    let stem = &bytes[..3];
    let eq = |word: &[u8; 3]| stem.eq_ignore_ascii_case(word);
    let plain = eq(b"con") || eq(b"prn") || eq(b"aux") || eq(b"nul");
    let numbered = (eq(b"com") || eq(b"lpt"))
        && bytes
            .get(3)
            .is_some_and(|b| b.is_ascii_digit() && *b != b'0');
    if !plain && !numbered {
        return false;
    }
    let rest_at = if plain { 3 } else { 4 };
    matches!(bytes.get(rest_at), None | Some(b'.'))
}

/// Windows `os.path.splitdrive` non-empty-drive test, mirrored
/// explicitly so the port carries the Windows contract on any host:
/// `X:` prefix (any single character) or a two-separator UNC prefix
/// (`\\`, `//`, `/\`, `\/` — ntpath treats both separators alike).
fn has_drive_prefix(raw: &str) -> bool {
    let mut chars = raw.chars();
    let Some(first) = chars.next() else {
        return false;
    };
    let Some(second) = chars.next() else {
        return false;
    };
    let sep = |c: char| c == '\\' || c == '/';
    if sep(first) {
        return sep(second);
    }
    second == ':'
}

/// `validate_component(name)` over an already-UTF-8 string.
///
/// Returns `(clean, reason)`; `clean` is `None` exactly when the canon
/// rejects. The "not a string" case never reaches Rust (the Python
/// wrapper keeps non-`str` input on the canon).
pub fn validate_component(name: &str) -> (Option<String>, &'static str) {
    let raw = py_strip(name);
    if raw.is_empty() {
        return (None, "the name is empty");
    }
    if has_drive_prefix(raw) {
        return (None, "the name is drive-qualified");
    }
    if raw.starts_with('/') || raw.starts_with('\\') {
        return (None, "the name is an absolute path");
    }
    if raw.chars().any(is_illegal) {
        return (None, "the name contains characters Windows forbids");
    }
    if raw.chars().any(is_control) {
        return (None, "the name contains control characters");
    }
    let clean = raw.trim_end_matches([' ', '.']);
    if clean.is_empty() {
        return (None, "the name is only dots or spaces");
    }
    if clean == "." || clean == ".." {
        return (None, "the name is a path traversal component");
    }
    if is_reserved(clean) {
        return (None, "the name is reserved by Windows");
    }
    (Some(clean.to_string()), "")
}

fn cap_prefix(prefix: &str) -> String {
    if prefix.chars().count() > FS_MAX_PREFIX {
        let cut: String = prefix.chars().take(FS_MAX_PREFIX).collect();
        cut.trim_end_matches([' ', '.', '_']).to_string()
    } else {
        prefix.to_string()
    }
}

/// `_readable_prefix(name)`: illegal/control chars become `_`, strip,
/// rstrip ` .`, reserved names get a `_` marker, cap at 60 chars
/// (Python slicing is by codepoint; `char` count here matches).
pub fn readable_prefix(name: &str) -> String {
    let replaced: String = name
        .chars()
        .map(|c| {
            if is_illegal(c) || is_control(c) {
                '_'
            } else {
                c
            }
        })
        .collect();
    let stripped = py_strip(&replaced).trim_end_matches([' ', '.']);
    let marked;
    let prefix = if is_reserved(stripped) {
        marked = format!("_{stripped}");
        &marked
    } else {
        stripped
    };
    cap_prefix(prefix)
}

/// `_digest(name, length)`: SHA-1 of the UTF-8 (lossy-replace) bytes,
/// hex-truncated. Byte-identical to the canon's `hashlib.sha1` output.
pub fn digest(name: &str, length: usize) -> String {
    let bytes: Vec<u8> = name
        .chars()
        .flat_map(|c| {
            let mut buf = [0u8; 4];
            c.encode_utf8(&mut buf).as_bytes().to_vec()
        })
        .collect();
    let hex = sha1_hex(&bytes);
    hex.chars().take(length).collect()
}

/// `_ci_component_key(component)`: `component.lower()` (Python
/// full-Unicode lowercasing via `unicode_compat::lower`).
pub fn ci_key(component: &str) -> String {
    uc::lower(component)
}

/// `fs_component(name, fallback, digest_len)` ->
/// `(component, needed_transform)`.
pub fn fs_component(name: &str, fallback: &str, digest_len: usize) -> (String, bool) {
    match validate_component(name) {
        (Some(clean), _) => (clean, false),
        (None, _) => {
            let readable = readable_prefix(name);
            let base = if readable.is_empty() {
                fallback.to_string()
            } else {
                readable
            };
            (format!("{}_{}", base, digest(name, digest_len)), true)
        }
    }
}

/// `alloc_fs_names(names, fallback, digest_len)`:
/// deterministic collision-free component per logical name, in input
/// order. Duplicate logical names collapse to one entry with the last
/// placement (canon `result[name] = comp` dict semantics).
pub fn alloc_fs_names(
    names: &[String],
    fallback: &str,
    digest_len: usize,
) -> Vec<(String, String)> {
    let mut claimed: HashMap<String, String> = HashMap::new();
    let mut placed: Vec<(String, String)> = Vec::with_capacity(names.len());
    for name in names {
        let (base, _) = fs_component(name, fallback, digest_len);
        let mut comp = base.clone();
        let mut key = ci_key(&comp);
        if let Some(holder) = claimed.get(&key) {
            if holder != name {
                comp = format!("{}_{}", base, digest(name, digest_len));
                key = ci_key(&comp);
            }
        }
        if let Some(holder) = claimed.get(&key) {
            if holder != name {
                comp = digest(name, 12);
                key = ci_key(&comp);
            }
        }
        claimed.insert(key, name.clone());
        match placed.iter().position(|(n, _)| n == name) {
            Some(idx) => placed[idx].1 = comp,
            None => placed.push((name.clone(), comp)),
        }
    }
    placed
}

// ---------------------------------------------------------------------------
// SHA-1 (FIPS 180-1), self-contained so the workspace gains no dependency
// and the digest stays byte-identical to `hashlib.sha1`.
// ---------------------------------------------------------------------------

fn sha1_hex(data: &[u8]) -> String {
    let digest = sha1(data);
    let mut out = String::with_capacity(40);
    for byte in digest {
        out.push_str(&format!("{byte:02x}"));
    }
    out
}

fn sha1(data: &[u8]) -> [u8; 20] {
    let mut h: [u32; 5] = [0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0];
    let bit_len = (data.len() as u64).wrapping_mul(8);
    let mut msg = data.to_vec();
    msg.push(0x80);
    while msg.len() % 64 != 56 {
        msg.push(0);
    }
    msg.extend_from_slice(&bit_len.to_be_bytes());

    for chunk in msg.chunks_exact(64) {
        let mut w = [0u32; 80];
        for i in 0..16 {
            w[i] = u32::from_be_bytes([
                chunk[i * 4],
                chunk[i * 4 + 1],
                chunk[i * 4 + 2],
                chunk[i * 4 + 3],
            ]);
        }
        for i in 16..80 {
            w[i] = (w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16]).rotate_left(1);
        }
        let (mut a, mut b, mut c, mut d, mut e) = (h[0], h[1], h[2], h[3], h[4]);
        for (i, &wi) in w.iter().enumerate() {
            let (f, k) = match i {
                0..=19 => ((b & c) | ((!b) & d), 0x5A827999u32),
                20..=39 => (b ^ c ^ d, 0x6ED9EBA1),
                40..=59 => ((b & c) | (b & d) | (c & d), 0x8F1BBCDC),
                _ => (b ^ c ^ d, 0xCA62C1D6),
            };
            let tmp = a
                .rotate_left(5)
                .wrapping_add(f)
                .wrapping_add(e)
                .wrapping_add(k)
                .wrapping_add(wi);
            e = d;
            d = c;
            c = b.rotate_left(30);
            b = a;
            a = tmp;
        }
        h[0] = h[0].wrapping_add(a);
        h[1] = h[1].wrapping_add(b);
        h[2] = h[2].wrapping_add(c);
        h[3] = h[3].wrapping_add(d);
        h[4] = h[4].wrapping_add(e);
    }
    let mut out = [0u8; 20];
    for (i, v) in h.iter().enumerate() {
        out[i * 4..i * 4 + 4].copy_from_slice(&v.to_be_bytes());
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sha1_matches_known_vectors() {
        assert_eq!(sha1_hex(b""), "da39a3ee5e6b4b0d3255bfef95601890afd80709");
        assert_eq!(sha1_hex(b"abc"), "a9993e364706816aba3e25717850c26c9cd0d89d");
        assert_eq!(
            sha1_hex(b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmi"),
            "ddccb0df17bb554942cd272c4dfce1a07699b6e8"
        );
    }
}
