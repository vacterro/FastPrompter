<!-- SAIPEN KNOWLEDGE CARD v1 -->
kind: convention
scope: ui,qt,themes,font
trigger: adding or changing a global font-size in the generated theme stylesheet, or a widget that sets its own QFont stops honouring it
status: active
evidence: .saipen/evidence/t1622/T1627_T1628_SUITE_ABORT.md, tests/test_font_scale_t1626.py, tests/test_font_size_persistence_regression_t1472.py
supersedes: none

# A QSS font-size on the base QWidget rule beats every widget's own QFont

The theme builder emits one global rule:

```css
QWidget { background-color: ...; color: ...; font-size: 11px; }
```

A size there is not "a default". Qt applies stylesheet values AFTER the widget's
own font is resolved, so a QTextEdit that was given `QFont(family, 17)` reports
`font().pointSize() == -1` — the point size is gone and the widget is painted at
the QSS pixel size. Measured while making the font setting scale the whole
program: five T-1472 controls failed with exactly that assertion.

The rule of use:

* put the app-wide size on NAMED chrome selectors (`QLabel, QPushButton,
  QCheckBox, QGroupBox, QTabBar::tab, QMenu, QComboBox, QSpinBox, QLineEdit,
  QTreeView, QHeaderView, ...`), never on the base `QWidget` rule;
* never let a text surface be addressed by a font-size rule — QTextEdit /
  QPlainTextEdit own their font through `setFont` and
  `document().setDefaultFont`;
* `font-size: inherit` is not valid QSS; there is no "unset" spelling, so the
  only fix is to not apply the size to that selector at all;
* the same trap applies to any other inherited-in-QSS property on the base
  rule (`font-family`, `font-weight`): it silently re-styles widgets that
  deliberately chose their own.

Second trap found in the same change: `fancy_zones._snapshot_ui_state` stores
`font_size` as TEXT and `apply_ui_state` only normalised it when it decided to
re-sync the spin box. A geometry-only preset apply then left `"17"` in
`data["font_size"]`, so every later comparison read the font as changed.
Normalise the value FIRST, then decide whether the control needs touching.
