//! Python-parity port of `fastprompter.core.usage_limits.identity` (T-1552).
//!
//! The policy is security-relevant and lives here ONCE: only a present,
//! non-empty, explicitly VERIFIED provider fingerprint may merge accounts.
//! An unresolved reading never merges and always keeps its own private scope.
//!
//! Python `str.strip()` semantics are reproduced exactly: Unicode whitespace
//! plus the C0 separators Python's `isspace()` accepts and `char::is_whitespace`
//! does not. Lowercasing uses the shared `unicode_compat::lower`, the same
//! Python-parity table the diagnostics use.

use crate::unicode_compat;

pub const UNRESOLVED: &str = "";

/// Python `str.strip()`: trim every character Python's `isspace()` accepts.
fn py_strip(text: &str) -> &str {
    text.trim_matches(|c: char| c.is_whitespace() || ('\u{1C}'..='\u{1F}').contains(&c))
}

/// The verified, normalized provider fingerprint, or "".
///
/// `value` is the raw `provider_identity_fingerprint` field when it is a
/// string (the Python wrapper maps every other type to `None`, which is no
/// answer at all); `verified` is `meta["identity_verified"] is True`.
pub fn fingerprint(value: Option<&str>, verified: bool) -> String {
    if !verified {
        return String::new();
    }
    let Some(raw) = value else {
        return String::new();
    };
    let stripped = py_strip(raw);
    if stripped.is_empty() {
        String::new()
    } else {
        unicode_compat::lower(stripped)
    }
}

/// True when an account's provider identity provably moved.
pub fn identity_changed(
    old_value: Option<&str>,
    old_verified: bool,
    new_value: Option<&str>,
    new_verified: bool,
) -> bool {
    let old = fingerprint(old_value, old_verified);
    let new = fingerprint(new_value, new_verified);
    !old.is_empty() && !new.is_empty() && old != new
}

/// `fingerprint -> [cache_key, ...]` in first-occurrence order.
///
/// Entries without a proven identity are omitted entirely: they appear in no
/// group, so they can never be mistaken for members of one.
pub fn group_by_identity(entries: &[(String, Option<String>, bool)]) -> Vec<(String, Vec<String>)> {
    let mut groups: Vec<(String, Vec<String>)> = Vec::new();
    for (cache_key, value, verified) in entries {
        let fp = fingerprint(value.as_deref(), *verified);
        if fp.is_empty() {
            continue;
        }
        if let Some((_, members)) = groups.iter_mut().find(|(key, _)| *key == fp) {
            members.push(cache_key.clone());
        } else {
            groups.push((fp, vec![cache_key.clone()]));
        }
    }
    groups
}

/// Distinct proven identities plus one per unresolved entry.
pub fn unique_identity_count(entries: &[(String, Option<String>, bool)]) -> usize {
    let mut proven: Vec<String> = Vec::new();
    let mut unresolved = 0usize;
    for (_cache_key, value, verified) in entries {
        let fp = fingerprint(value.as_deref(), *verified);
        if fp.is_empty() {
            unresolved += 1;
        } else if !proven.contains(&fp) {
            proven.push(fp);
        }
    }
    proven.len() + unresolved
}

/// `cache_key -> canonical cache key` for every proven shared identity.
///
/// The first entry in roster order is canonical; the rest point at it. Output
/// order is group first-occurrence order, then member order, matching the
/// Python dict the wrapper rebuilds.
pub fn duplicate_report(entries: &[(String, Option<String>, bool)]) -> Vec<(String, String)> {
    let mut report = Vec::new();
    for (_fp, members) in group_by_identity(entries) {
        if members.len() < 2 {
            continue;
        }
        let canonical = members[0].clone();
        for member in &members[1..] {
            report.push((member.clone(), canonical.clone()));
        }
    }
    report
}

/// The logical identity of one cached reading: provider|account|fingerprint.
pub fn cache_scope_key(
    provider_id: &str,
    account_key: &str,
    value: Option<&str>,
    verified: bool,
) -> String {
    format!(
        "{provider_id}|{account_key}|{}",
        fingerprint(value, verified)
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn entries() -> Vec<(String, Option<String>, bool)> {
        vec![
            ("slot-a".into(), Some("AAA".into()), true),
            ("slot-b".into(), Some("bbb ".into()), true),
            ("slot-c".into(), Some("AAA".into()), true),
            ("slot-d".into(), Some("ccc".into()), false),
            ("slot-e".into(), None, true),
            ("slot-f".into(), Some("  ".into()), true),
        ]
    }

    #[test]
    fn only_a_verified_nonempty_string_is_a_fingerprint() {
        assert_eq!(fingerprint(Some("ABC"), true), "abc");
        assert_eq!(fingerprint(Some(" abc "), true), "abc");
        assert_eq!(fingerprint(Some("ABC"), false), "");
        assert_eq!(fingerprint(None, true), "");
        assert_eq!(fingerprint(Some("   "), true), "");
        assert_eq!(fingerprint(Some("ŒUVRE"), true), "œuvre");
    }

    #[test]
    fn identity_changed_needs_both_sides_proven() {
        assert!(identity_changed(Some("a"), true, Some("b"), true));
        assert!(!identity_changed(Some("a"), true, Some("a"), true));
        assert!(!identity_changed(None, false, Some("b"), true));
        assert!(!identity_changed(Some("a"), true, Some("b"), false));
    }

    #[test]
    fn grouping_omits_unresolved_and_keeps_first_seen_order() {
        let groups = group_by_identity(&entries());
        assert_eq!(groups.len(), 2);
        assert_eq!(groups[0].0, "aaa");
        assert_eq!(groups[0].1, vec!["slot-a", "slot-c"]);
        assert_eq!(groups[1].0, "bbb");
        assert_eq!(groups[1].1, vec!["slot-b"]);
    }

    #[test]
    fn unresolved_entries_each_count_once() {
        // Two proven identities (aaa, bbb) plus three unproven entries.
        assert_eq!(unique_identity_count(&entries()), 2 + 3);
    }

    #[test]
    fn duplicates_point_at_the_first_member() {
        assert_eq!(
            duplicate_report(&entries()),
            vec![("slot-c".to_string(), "slot-a".to_string())]
        );
    }

    #[test]
    fn scope_key_always_carries_the_account() {
        assert_eq!(
            cache_scope_key("p", "acct", Some("AAA"), true),
            "p|acct|aaa"
        );
        assert_eq!(cache_scope_key("p", "acct", Some("AAA"), false), "p|acct|");
        assert_eq!(cache_scope_key("p", "acct", None, true), "p|acct|");
    }

    #[test]
    fn python_strip_covers_the_c0_separators() {
        assert_eq!(fingerprint(Some("\u{1c}AB\u{1f}"), true), "ab");
        assert_eq!(fingerprint(Some("\u{00a0}ab\u{0085}"), true), "ab");
    }
}
