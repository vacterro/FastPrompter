# T-1617 native activation revalidation (XVI STREAM D)

Date: 2026-12-13. Source: main 263713f worktree (fix 4adeed2 on integrate carries identical routing).

## Inventory (T-1598 adoption_inventory.json, threshold 1.20x)

counts: ACTIVATED 49, PARITY_VERIFIED_BELOW_THRESHOLD 10, PYTHON_INTENTIONAL 9,
SIZE_GATED 6, NOT_ADOPTED 1, REFERENCE_ONLY 5 (26 modules, 80 functions).

Non-activated rows (31), all below 1.20x public speedup:
- PARITY below: duration.parse_when 0.996, duration.resolve_target 0.972,
  hashtags.tag_at 0.931, hashtags.tags_in_line 1.026, limits.scan_text 1.114,
  inline_mask_lines 1.035, timers.heal_sound_rules 1.012,
  topbar.normalize 1.150, typecheck text_100k_typos 1.045,
  voice_store.parse_list 1.178.
- PYTHON_INTENTIONAL (dispatch_to_python, strict refuses): duration.format_remaining 0.668,
  rich_preview.detect_syntax 0.543, topbar.default 0.658, themes x4 (0.70-0.84),
  shortcut_display tooltip 0.729 / value 0.929.
- SIZE_GATED: inline_mask_rich 0.991, silo_index extract_priority_nowhere 0.507,
  typecheck text_5k_clean 0.976 / text_500_clean 0.997, clipboard has_multiline 0.428,
  path_safety alloc_fs_names 0.812.
- NOT_ADOPTED: silo_kanban public_parse 0.733.
- REFERENCE_ONLY (usage_limits identity x5, 0.386-0.857): kernels exist, no public dispatch.

Bench scan: 58 speedup fields >=1.2x, 8 fields <1.0x across 28 reports — every
<1.0x field maps to a PYTHON_INTENTIONAL / SIZE_GATED / NOT_ADOPTED row above
(no slower route is ACTIVATED).

## Admission + execution (this machine, installed fastprompter_native 0.8.73)

Build identity: fastprompter-native/0.8.73/api1/u15.0.0/x86_64-windows/release;
artifact sha256 e55e6fa8... (build/_native_build_identity.json).

Probe (extract_tags / parse_duration / format_remaining):
- python:      load=unloaded avail=False native_count=0 fallbacks=0
- rust:        load=loaded   avail=True  native_count=3 fallbacks=0 mismatches=0
- strict_rust: load=loaded   avail=True  native_count=3 fallbacks=0 mismatches=0

Tests: strict_rust foundation+routing+admission 78 passed;
python-mode routing 24 passed. Rollback: FASTPROMPTER_RUST_BACKEND=python
restores pure-Python dispatch (env-reversible, DEFAULT_MODE="python").

## Decision

NO default flip. DEFAULT_MODE stays "python" because:
1. The 49 ACTIVATED kernels only dispatch under rust/shadow/strict env modes;
   the public default is an operator choice, and flipping it would activate
   the 10 PARITY-below-threshold kernels on the same switch (several <1.0x),
   violating "no slower route activated".
2. The installed native artifact is 0.8.73 while the canonical candidate is
   0.8.76 (4adeed2). Activating rust-by-default on a mismatched artifact
   identity would claim performance the candidate has not measured.
3. Per-function routing already encodes the correct policy: slow kernels are
   dispatch_to_python / size-gated / not adopted. A single global default
   cannot express that; the env mode selects the lane, routing selects the path.

Next step for activation (separate ticket when native 0.8.76 exists):
rebuild native for 4adeed2, re-run benches, then consider a per-module
default (e.g. rust for ACTIVATED-only modules) with the same threshold rule.
