# T-1624 — silo drag-reorder does not work (operator report)

Date: 2026-12-14
Report: "Не работает перетасовка silos перетягиванием."

## Root cause

`FastPrompter._update_visible_silo_count()` computed sidebar capacity from the
widget's **height only**:

```python
self._visible_silos = max(
    1, (self.silos_widget.height() + spacing) // (estimate + spacing))
```

The same `SiloDropWidget` renders two different surfaces:

* sidebar mode — a vertical column (height is the extent), and
* tab-strip mode — a horizontal ROW that is 21 px tall by design
  (`apply_silo_tabs_mode` sets `section.setMaximumHeight(64)`).

In tab mode the formula therefore answered **1**: measured on a 1200x800
window, `silos_widget` was `893 x 21` and `_visible_silos == 1`. The strip
rendered a single tab, so there was nothing to drag onto and the gesture
appeared completely dead. In sidebar mode the same window showed all rows.

This is a regression of the *tab* surface, not of the drag machinery: the
drag source (`DraggableSiloButton.mouseMoveEvent`), the internal MIME payload,
the drop classifier (`SiloDropWidget._drop_target_at`) and the reorder commit
(`move_temp_to_index` -> `_relocate_silo_slot`) are all intact and were
verified live before the change.

## Repair

`_update_visible_silo_count` now measures the extent along the layout's own
axis: width in tab mode, height in sidebar mode, and takes the button's width
or height respectively.

Measured after the fix, same window: tab strip `893 x 21`, `_visible_silos`
9, all 6 test silos visible.

## Controls (red-first where possible)

`tests/test_silo_drag_gesture_t1624.py` — 10 controls:

1. a real press+move on a silo row starts a `QDrag` carrying the internal
   `silo` payload for that slot (the existing T-1506/T-1313 controls drive
   `dropEvent` directly, so they never covered this);
2. the payload round-trips through the drop decoder;
3. a locked window does not start a drag;
4. a press without motion stays a click and opens that silo (no drag);
5. a drop on a row boundary reorders the raw list;
6. the rendered row order follows a reorder (stale-cache guard);
7. the full gesture+drop+render path yields the expected on-screen order;
8. the tab strip accepts a drop on its own axis;
9. the tab strip shows more than one silo (the actual bug);
10. sidebar capacity is unchanged by the fix.

Adjacent suites: `test_silo_reorder_page_drop_t1506.py`,
`test_silo_chest_reorder_t1313.py`, `test_project_reorder_t1336.py` — green.

## What is still not proven

No interactive Windows session was available, so the fix is verified by real
Qt event delivery in an offscreen instance (press, move past
`startDragDistance`, `QDrag` captured, drop replayed), not by a human hand.
That interactive check remains part of packaged acceptance.
