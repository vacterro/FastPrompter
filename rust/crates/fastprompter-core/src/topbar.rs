//! 1:1 port of the pure policy slice of
//! `fastprompter.core.topbar_visibility` (T-1591): default rule
//! resolution, breakpoint healing, config normalization scalars,
//! width->range selection and requested-token selection.
//!
//! Boundary design (scalar rows, no nested dicts cross):
//! - The 46-item table (token, label, group, priority, configurable,
//!   action, compact) is GENERATED here from the same literal rows as
//!   the Python `TOPBAR_ITEMS` — the wrapper asserts the token order
//!   matches at parity-test time.
//! - `normalize_rows` takes the raw config decomposed by the Python
//!   wrapper into typed rows: breakpoints as `(narrow, medium, wide)`
//!   optional ints with per-field conversion already classified
//!   (`Heal` value rows like timers: bool/int/float/text/other),
//!   per-item `(rule_wide, rule_medium, rule_narrow, rule_ultra,
//!   priority_heal, detail_or_none)` rows, and returns the healed
//!   rows. The wrapper rebuilds the nested dicts the canon returns.
//! - `range_for_width` takes the healed `(narrow, medium, wide)`
//!   breakpoints and a width classified the same way (`float(width)`
//!   conversion — including numeric strings, inf/nan handling).
//! - `requested` takes healed rows + range id + the semantic mask as
//!   `(token, truthy)` pairs the wrapper extracted with `.get`
//!   semantics (missing token = True), returns `(token, rule)` pairs
//!   in table order excluding `btn_overflow`.
//!
//! Parity notes (probed against the canon):
//! - `version` equality is Python `==`: `True` and `1.0` both pass
//!   `!= VERSION` checks (they equal 1). The wrapper keeps the gate:
//!   a config whose version is not equal-to-1 never reaches Rust.
//! - Breakpoint `int()` conversion: bool -> 1/0, float truncates,
//!   numeric strings parse («wrong» heals). Overflow (inf) heals to
//!   the default breakpoints (T-1594 defect repair): the wrapper
//!   pre-classifies it and arrives with unset values (see
//!   `heal_breakpoints`); the `overflow` flag is retained for the
//!   binding sentinel only.
//! - Priority `int()` heals on `(TypeError, ValueError, OverflowError)`:
//!   bool -> 1/0, float inf/-inf -> Heal (default kept), NaN ->
//!   ValueError (heals). Clamped to [0, 1000] on the Value arm.
//! - Width `float()`: numeric strings parse («700», «7e2», «inf»);
//!   failures and NaN -> 0.0 via the canon's except/width math
//!   (`nan >= min` is False everywhere -> falls through to ultra).
//!   `max(0.0, inf)` keeps inf -> wide.

/// One static table row: token, priority, configurable, compact.
pub struct ItemRow {
    pub token: &'static str,
    pub priority: i64,
    pub configurable: bool,
    pub compact: bool,
}

pub const RANGE_IDS: [&str; 4] = ["wide", "medium", "narrow", "ultra"];

// label/group/action are presentation/routing data owned by the
// Python table; the policy slice needs only token/priority/
// configurable/compact. Keep those four in canon order.
pub const ITEMS: &[ItemRow] = &[
    ItemRow {
        token: "btn_sidebar_toggle",
        priority: 1000,
        configurable: false,
        compact: false,
    },
    ItemRow {
        token: "btn_settings_toggle",
        priority: 1000,
        configurable: false,
        compact: false,
    },
    ItemRow {
        token: "btn_pin_top",
        priority: 55,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_line_nums",
        priority: 45,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "cat_combo",
        priority: 100,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "cat_numbox",
        priority: 100,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_new",
        priority: 120,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_save",
        priority: 115,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_home",
        priority: 35,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_end",
        priority: 35,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_trash",
        priority: 42,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_toggle_search",
        priority: 48,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_toggle_snippets",
        priority: 46,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_arc_snip",
        priority: 38,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_toggle_archive",
        priority: 38,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_project_folder",
        priority: 52,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_code_run",
        priority: 54,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_project_run",
        priority: 52,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_files",
        priority: 50,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_vision",
        priority: 40,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_bold",
        priority: 30,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_italic",
        priority: 30,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_under",
        priority: 24,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_strike",
        priority: 22,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_header",
        priority: 34,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_quote",
        priority: 28,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_align_left",
        priority: 18,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_align_center",
        priority: 18,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_align_right",
        priority: 18,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_clear_fmt",
        priority: 16,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_add_line",
        priority: 26,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_bullet_toggle",
        priority: 28,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_copy",
        priority: 32,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_clear",
        priority: 25,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "analog_clock",
        priority: 96,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "lbl_date",
        priority: 98,
        configurable: true,
        compact: true,
    },
    ItemRow {
        token: "lbl_timer",
        priority: 90,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "limit_gauges",
        priority: 94,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "lbl_limit_timer",
        priority: 95,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "_counter_sep",
        priority: 10,
        configurable: false,
        compact: false,
    },
    ItemRow {
        token: "lbl_line_count",
        priority: 97,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "lbl_token_count",
        priority: 72,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_settings_toggle_right",
        priority: 60,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_help",
        priority: 44,
        configurable: true,
        compact: false,
    },
    ItemRow {
        token: "btn_toolbar_reset",
        priority: 1000,
        configurable: false,
        compact: false,
    },
    ItemRow {
        token: "btn_overflow",
        priority: 999,
        configurable: false,
        compact: false,
    },
];

pub fn default_rule(item: &ItemRow, range_id: &str) -> &'static str {
    if !item.configurable {
        return "show";
    }
    match range_id {
        "wide" => "show",
        "medium" => {
            if item.priority >= 90 {
                "show"
            } else {
                "auto"
            }
        }
        _ => {
            if item.token == "btn_new" || item.token == "btn_save" {
                "show"
            } else {
                "auto"
            }
        }
    }
}

/// One healed item row: rules per range (wide, medium, narrow,
/// ultra), priority, and optional detail per range (compact only).
#[derive(Clone, Debug, PartialEq)]
pub struct HealedRow {
    pub wide: String,
    pub medium: String,
    pub narrow: String,
    pub ultra: String,
    pub priority: i64,
    pub detail: Option<[String; 4]>,
}

impl HealedRow {
    pub fn rule(&self, range_id: &str) -> &str {
        match range_id {
            "wide" => &self.wide,
            "medium" => &self.medium,
            "narrow" => &self.narrow,
            _ => &self.ultra,
        }
    }
}

pub fn default_row(item: &ItemRow) -> HealedRow {
    HealedRow {
        wide: default_rule(item, "wide").to_string(),
        medium: default_rule(item, "medium").to_string(),
        narrow: default_rule(item, "narrow").to_string(),
        ultra: default_rule(item, "ultra").to_string(),
        priority: item.priority,
        detail: if item.compact {
            Some([
                "full".to_string(),
                "full".to_string(),
                "full".to_string(),
                "compact".to_string(),
            ])
        } else {
            None
        },
    }
}

/// The default shapes: `(narrow_min, medium_min, wide_min)` and the
/// 46 healed rows in table order.
pub fn defaults() -> ((i64, i64, i64), Vec<HealedRow>) {
    ((600, 900, 1280), ITEMS.iter().map(default_row).collect())
}

/// `_valid_breakpoints` scalar core: given classified conversions of
/// the three mins (`Ok(v)` / `Heal` / `Overflow`), return healed
/// `(narrow, medium, wide)` or the defaults. `Overflow` (inf entry)
/// heals to the defaults (T-1594): the wrapper arrives with unset
/// values and `overflow=false`, so `BpResult::Overflow` is retained
/// only as the binding's back-compat sentinel.
pub enum BpResult {
    Healed((i64, i64, i64)),
    Overflow,
}

pub fn heal_breakpoints(
    narrow: Option<i64>,
    medium: Option<i64>,
    wide: Option<i64>,
    overflow: bool,
) -> BpResult {
    if overflow {
        return BpResult::Overflow;
    }
    let (Some(n), Some(m), Some(w)) = (narrow, medium, wide) else {
        return BpResult::Healed((600, 900, 1280));
    };
    if !(200 <= n && n < m && m < w && w <= 10000) {
        return BpResult::Healed((600, 900, 1280));
    }
    BpResult::Healed((n, m, w))
}

/// One incoming item override row, pre-classified by the wrapper:
/// rules are raw strings (validated here against RULES), priority is
/// the `int()` outcome (`Ok(v)` clamped here, `Heal` keeps default,
/// `Overflow` propagates), detail is raw `(wide, medium, narrow,
/// ultra)` strings or None when absent/not-a-dict.
pub struct IncomingRow {
    pub rules: [Option<String>; 4],
    pub priority: PriorityHeal,
    pub detail: Option<[Option<String>; 4]>,
}

pub enum PriorityHeal {
    Value(i64),
    Heal,
    Overflow,
}

pub fn heal_row(item: &ItemRow, incoming: Option<&IncomingRow>) -> HealedRow {
    let mut row = default_row(item);
    let Some(inc) = incoming else {
        return row;
    };
    if item.configurable {
        for (slot, raw) in row
            .wide_medium_narrow_ultra_mut()
            .iter_mut()
            .zip(inc.rules.iter())
        {
            if let Some(r) = raw {
                if matches!(r.as_str(), "show" | "auto" | "hide") {
                    **slot = r.clone();
                }
            }
        }
        match inc.priority {
            PriorityHeal::Value(v) => {
                row.priority = v.clamp(0, 1000);
            }
            PriorityHeal::Heal | PriorityHeal::Overflow => {}
        }
    }
    if item.compact {
        if let (Some(detail), Some(def)) = (&inc.detail, row.detail.as_mut()) {
            for (slot, raw) in def.iter_mut().zip(detail.iter()) {
                if let Some(d) = raw {
                    if matches!(d.as_str(), "full" | "compact") {
                        *slot = d.clone();
                    }
                }
            }
        }
    }
    row
}

impl HealedRow {
    fn wide_medium_narrow_ultra_mut(&mut self) -> [&mut String; 4] {
        // SAFETY of ordering: explicit fields, no unsafe transmute —
        // written as a small helper closure alternative below.
        [
            &mut self.wide,
            &mut self.medium,
            &mut self.narrow,
            &mut self.ultra,
        ]
    }
}

/// `range_for_width` on healed breakpoints + classified width.
/// `width` is the canon `max(0.0, float(effective_width))` outcome
/// (0.0 on conversion failure; NaN keeps its comparisons False).
pub fn range_for_width(bp: (i64, i64, i64), width: f64) -> &'static str {
    let (narrow, medium, wide) = bp;
    let entries: [(&str, i64, Option<i64>); 4] = [
        ("ultra", 0, Some(narrow - 1)),
        ("narrow", narrow, Some(medium - 1)),
        ("medium", medium, Some(wide - 1)),
        ("wide", wide, None),
    ];
    for (id, min, max) in entries {
        let in_range = width >= min as f64 && max.is_none_or(|mx| width <= mx as f64);
        if in_range {
            return match id {
                "ultra" => "ultra",
                "narrow" => "narrow",
                "medium" => "medium",
                _ => "wide",
            };
        }
    }
    "ultra"
}

/// `requested_tokens` core: healed rows + range + semantic mask
/// (`(token, truthy)` pairs; missing tokens were defaulted True by
/// the wrapper). `btn_overflow` is always skipped.
pub fn requested(
    rows: &[HealedRow],
    range_id: &str,
    semantic: &[(String, bool)],
) -> Vec<(String, String)> {
    let truthy = |token: &str| -> bool {
        semantic
            .iter()
            .find(|(t, _)| t == token)
            .map(|(_, v)| *v)
            .unwrap_or(true)
    };
    let mut out = Vec::new();
    for (item, row) in ITEMS.iter().zip(rows.iter()) {
        if item.token == "btn_overflow" {
            continue;
        }
        if truthy(item.token) {
            let rule = row.rule(range_id);
            if rule != "hide" {
                out.push((item.token.to_string(), rule.to_string()));
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn defaults_match_shipped_shape() {
        let (bp, rows) = defaults();
        assert_eq!(bp, (600, 900, 1280));
        assert_eq!(rows.len(), 46);
        let idx = ITEMS.iter().position(|i| i.token == "btn_copy").unwrap();
        assert_eq!(rows[idx].wide, "show");
        assert_eq!(rows[idx].medium, "auto");
        assert_eq!(rows[idx].priority, 32);
        let lbl = ITEMS.iter().position(|i| i.token == "lbl_date").unwrap();
        assert_eq!(rows[lbl].detail.as_ref().unwrap()[3], "compact");
    }

    #[test]
    fn range_boundaries() {
        let bp = (600, 900, 1280);
        assert_eq!(range_for_width(bp, 599.5), "ultra");
        assert_eq!(range_for_width(bp, 600.0), "narrow");
        assert_eq!(range_for_width(bp, 1280.0), "wide");
        assert_eq!(range_for_width(bp, f64::NAN), "ultra");
        assert_eq!(range_for_width(bp, f64::INFINITY), "wide");
    }

    #[test]
    fn overflow_breakpoints_heal_to_defaults_t1594() {
        // Wrapper pre-heals: overflow arrives unset + flag false.
        let BpResult::Healed(bp) = heal_breakpoints(None, None, None, false) else {
            panic!("unset breakpoints must heal to defaults");
        };
        assert_eq!(bp, (600, 900, 1280));
        // Back-compat sentinel retained.
        assert!(matches!(
            heal_breakpoints(Some(600), Some(900), Some(1280), true),
            BpResult::Overflow
        ));
        // Out-of-shape values heal too.
        let BpResult::Healed(bp) = heal_breakpoints(Some(100), Some(900), Some(1280), false) else {
            panic!("out-of-shape breakpoints must heal to defaults");
        };
        assert_eq!(bp, (600, 900, 1280));
    }

    #[test]
    fn overflow_priority_heals_to_default_t1594() {
        let item = ITEMS.iter().find(|i| i.token == "btn_copy").unwrap();
        let inc = IncomingRow {
            rules: [Some("hide".to_string()), None, None, None],
            priority: PriorityHeal::Overflow,
            detail: None,
        };
        let row = heal_row(item, Some(&inc));
        assert_eq!(row.priority, 32); // default kept
        assert_eq!(row.wide, "hide"); // valid sibling survives
                                      // Value arm still clamps.
        let inc = IncomingRow {
            rules: [None, None, None, None],
            priority: PriorityHeal::Value(5000),
            detail: None,
        };
        assert_eq!(heal_row(item, Some(&inc)).priority, 1000);
    }
}
