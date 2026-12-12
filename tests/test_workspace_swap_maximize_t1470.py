"""T-1470 — FPB6 post-closure: one swap semantic, correct maximize branch.

T-1469 swapped both the assignment documents AND the physical widgets, so
the visible content returned to its original screen location. Maximize used
focus_idx=0 when a pane was not an immediate child, which in Quadro enlarged
the wrong branch. These tests assert the on-screen arrangement, not just the
logical assignment objects.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtWidgets import QApplication

_APP = QApplication.instance() or QApplication([])

import fastprompter.core.state as state_mod
import fastprompter.utils.portable_backup as backup_mod
from fastprompter.main import FastPrompter


@pytest.fixture(scope="function")
def win(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("t1470_swap")
    orig_db = state_mod.get_db_path
    orig_backup = backup_mod.run_portable_backup
    state_mod.get_db_path = lambda profile_id=1: str(
        tmp / f"t1470_swap_{profile_id}.db")
    backup_mod.run_portable_backup = lambda data, profile_id=1, **_kw: None
    originals = {
        name: getattr(FastPrompter, name)
        for name in ("setup_single_instance_server", "register_all_hotkeys",
                     "unregister_all_hotkeys")
    }
    FastPrompter.setup_single_instance_server = lambda self: None
    FastPrompter.register_all_hotkeys = lambda self: None
    FastPrompter.unregister_all_hotkeys = lambda self: None
    w = FastPrompter()
    for _ in range(5):
        _APP.processEvents()
    w._initializing_ui = False
    w._suspend_temp_sync = False
    w._workspace_restore_from_settings()
    _APP.processEvents()
    try:
        yield w
    finally:
        for timer_name in ("auto_save_timer", "topmost_timer", "_cache_timer"):
            timer = getattr(w, timer_name, None)
            if timer is not None:
                timer.stop()
        w.silo_workspace.shutdown()
        service = getattr(w, "limit_service", None)
        if service is not None:
            service.shutdown()
        w._in_physical_teardown = True
        w._push_shutdown()
        if getattr(w, "state", None) is not None:
            w.state.conn = None
        w.close()
        from _qt_retire import retire
        retire(w)
        for name, value in originals.items():
            setattr(FastPrompter, name, value)
        state_mod.get_db_path = orig_db
        backup_mod.run_portable_backup = orig_backup


def _cat(win):
    return [n for n in (win.data.get("categories") or {})
            if n in (win.data.get("temp_presets_all") or {})][0]


def _open(win, pane, slot, text):
    cat = _cat(win)
    win.data["temp_presets_all"].setdefault(cat, [])
    while len(win.data["temp_presets_all"][cat]) <= slot:
        win.data["temp_presets_all"][cat].append("")
    win.data["temp_presets_all"][cat][slot] = text
    sid = win.state.silo_id_for(cat, False, slot)
    if not sid or str(sid).startswith("pending::"):
        import uuid
        win.state.silo_identities[(cat, False, slot)] = uuid.uuid4().hex
    if pane == 1:
        win.commit_current_text()
        win._switch_to_slot(slot, initial=True)
        assert win.active_temp_slot == slot
    else:
        assert win._workspace_open_slot(
            pane, slot, is_archive=False, category=cat)


def test_swap_changes_visible_content_in_place(win):
    ws = win.silo_workspace
    win._workspace_set_mode("quadro")
    try:
        _open(win, 2, 5, "PANE_TWO_TEXT")
        _open(win, 3, 6, "PANE_THREE_TEXT")
        p2, p3 = ws.pane(2), ws.pane(3)
        # Record each widget's screen position: its immediate splitter parent
        # and index there. Both panes may live in different nested splitters.
        def pos(widget):
            parent = widget.parentWidget()
            return (parent, parent.indexOf(widget) if parent else -1)

        before_p2_pos, before_p3_pos = pos(p2), pos(p3)
        assert before_p2_pos[1] >= 0 and before_p3_pos[1] >= 0
        assert "PANE_TWO_TEXT" in p2.editor.toPlainText()
        assert "PANE_THREE_TEXT" in p3.editor.toPlainText()

        assert win._workspace_swap_panes(2, 3)
        # Widgets must stay in their fixed screen slots; only content moves.
        assert pos(p2) == before_p2_pos
        assert pos(p3) == before_p3_pos
        assert "PANE_THREE_TEXT" in p2.editor.toPlainText(), (
            "swap did not put pane 3's content into pane 2's screen slot")
        assert "PANE_TWO_TEXT" in p3.editor.toPlainText()
        # assignments follow the content, with the pane field naming the slot
        assigns = win._workspace_assignments
        assert assigns[2]["slot"] == 6 and assigns[3]["slot"] == 5
        assert assigns[2]["pane"] == 2 and assigns[3]["pane"] == 3
    finally:
        win._workspace_set_mode("single")


@pytest.mark.parametrize("pane", [1, 2, 3, 4])
def test_maximize_enlarges_correct_quadro_branch(win, pane):
    ws = win.silo_workspace
    win._workspace_set_mode("quadro")
    try:
        for no, slot, text in ((1, 0, "ONE"), (2, 5, "TWO"),
                               (3, 6, "THREE"), (4, 7, "FOUR")):
            _open(win, no, slot, text)
        target = (ws.pane1_host if pane == 1 else ws.pane(pane))

        def chain_sizes(widget):
            from PyQt6.QtWidgets import QSplitter
            out = []
            node = widget
            while node is not None:
                parent = node.parentWidget()
                if not isinstance(parent, QSplitter):
                    break
                idx = parent.indexOf(node)
                out.append((parent, idx, parent.sizes(), idx))
                node = parent
            return out

        before = chain_sizes(target)
        assert win._workspace_maximize_pane(pane)
        after = chain_sizes(target)
        assert len(after) >= 2, "Quadro target was not nested as expected"
        for (parent_b, idx_b, sizes_b, _), (_, idx_a, sizes_a, _) in zip(before, after):
            assert parent_b is not None
            frac_before = sizes_b[idx_b] / max(1, sum(sizes_b))
            frac_after = sizes_a[idx_a] / max(1, sum(sizes_a))
            assert frac_after > frac_before, (
                f"pane {pane}: branch {idx_a} did not grow: "
                f"{frac_before:.2f} -> {frac_after:.2f}")
            others = [s for i, s in enumerate(sizes_a) if i != idx_a]
            assert all(sizes_a[idx_a] >= s for s in others), (
                f"pane {pane}: branch {idx_a} is not the largest: {sizes_a}")
        assert win._workspace_restore_panes()
        assert ws.maximized_pane is None
    finally:
        win._workspace_set_mode("single")
