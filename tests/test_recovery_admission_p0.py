"""P0: recovery admission contract.

The historical candidate was declined by the operator, so nothing here runs
against production. These controls prove the utility would REFUSE rather than
discard newer legitimate content — the exact failure the incident began with.

Each control builds its own isolated fixture: a live store, the baseline
snapshot the candidate was derived from, a candidate, and a decision manifest.
"""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import sqlite3
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "src"))


def load_tool():
    path = os.path.join(ROOT, "tools", "incident_apply_recovery.py")
    spec = importlib.util.spec_from_file_location("admission_tool", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_db(path: str, notes: list[str], settings: dict | None = None) -> None:
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE temp_presets_v2 (category TEXT, slot INTEGER,"
                    " content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE archive_temp_presets_v2 (category TEXT,"
                    " slot INTEGER, content TEXT, PRIMARY KEY (category, slot))")
        con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
        for slot, text in enumerate(notes):
            con.execute("INSERT INTO temp_presets_v2 VALUES ('Code',?,?)",
                        (slot, text))
        for key, value in (settings or {"sync_mode": "Off"}).items():
            con.execute("INSERT INTO settings VALUES (?,?)", (key, value))
        con.commit()
    finally:
        con.close()


def add_note(path: str, slot: int, text: str, category: str = "Code") -> None:
    con = sqlite3.connect(path)
    try:
        con.execute("INSERT OR REPLACE INTO temp_presets_v2 VALUES (?,?,?)",
                    (category, slot, text))
        con.commit()
    finally:
        con.close()


def set_setting(path: str, key: str, value: str) -> None:
    con = sqlite3.connect(path)
    try:
        con.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (key, value))
        con.commit()
    finally:
        con.close()


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    """live / baseline / candidate + a decision manifest binding them."""
    tool = load_tool()
    live = str(tmp_path / "local_data_v15.db")
    baseline = str(tmp_path / "baseline-snapshot.db")
    candidate = str(tmp_path / "recovery_candidate.db")
    manifest = str(tmp_path / "recovery-report.json")

    make_db(live, ["note one", "note two"])
    make_db(baseline, ["note one", "note two"])
    make_db(candidate, ["note one", "note two", "recovered note"])

    payload = {
        "live_snapshot": baseline,
        "live_snapshot_sha256": tool.sha256_file(baseline),
        "candidate_sha256": tool.sha256_file(candidate),
    }
    with open(manifest, "w", encoding="utf-8") as f:
        json.dump(payload, f)

    # no live application during these controls
    monkeypatch.setattr(tool, "app_is_running", lambda: [])

    return {"tool": tool, "live": live, "baseline": baseline,
            "candidate": candidate, "manifest": manifest, "dir": tmp_path}


def run(tool, argv: list[str]) -> int:
    old = sys.argv
    sys.argv = ["incident_apply_recovery.py"] + argv
    try:
        return tool.main()
    finally:
        sys.argv = old


BASE_ARGS = ("--live", "--candidate", "--manifest", "--expect-candidate-sha")


def args_for(ws, *extra) -> list[str]:
    return ["--candidate", ws["candidate"], "--live", ws["live"],
            "--manifest", ws["manifest"], *extra]


# --- freshness controls (1-4, 6) ------------------------------------------


def test_a_note_created_after_the_candidate_refuses(workspace, capsys):
    add_note(workspace["live"], 5, "a note written after the candidate")
    rc = run(workspace["tool"], args_for(workspace, "--confirm"))
    out = capsys.readouterr().out
    assert rc == 3, out
    assert "legitimately changed" in out
    # the live store is untouched
    con = sqlite3.connect(workspace["live"])
    try:
        assert con.execute("SELECT COUNT(*) FROM temp_presets_v2"
                           " WHERE TRIM(content)<>''").fetchone()[0] == 3
    finally:
        con.close()


def test_a_note_edited_after_the_candidate_refuses(workspace, capsys):
    con = sqlite3.connect(workspace["live"])
    try:
        con.execute("UPDATE temp_presets_v2 SET content='edited later' "
                    "WHERE category='Code' AND slot=0")
        con.commit()
    finally:
        con.close()
    rc = run(workspace["tool"], args_for(workspace, "--confirm"))
    out = capsys.readouterr().out
    assert rc == 3, out
    assert "note bodies changed" in out or "notes changed" in out


def test_a_new_project_after_the_candidate_refuses(workspace, capsys):
    add_note(workspace["live"], 0, "a note in a brand new project",
             category="NewProject")
    rc = run(workspace["tool"], args_for(workspace, "--confirm"))
    out = capsys.readouterr().out
    assert rc == 3, out
    assert "NewProject" in out


def test_a_settings_change_after_the_candidate_refuses(workspace, capsys):
    set_setting(workspace["live"], "sync_path", "X:/new-mirror")
    rc = run(workspace["tool"], args_for(workspace, "--confirm"))
    out = capsys.readouterr().out
    assert rc == 3, out
    assert "settings changed" in out


def test_committed_wal_content_counts_as_newer(workspace, tmp_path, capsys):
    """A writer that only reached the WAL must still block admission."""
    con = sqlite3.connect(workspace["live"])
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("INSERT INTO temp_presets_v2 VALUES ('Code', 9, 'wal only')")
        con.commit()
        # the snapshot the tool takes must include this committed row
        snap = str(tmp_path / "wal-snapshot.db")
        workspace["tool"].snapshot_consistent(workspace["live"], snap)
        fresh = workspace["tool"].semantic_fingerprint(snap)
        assert fresh["total"] == 3, "the WAL row was not captured"
    finally:
        con.close()
    rc = run(workspace["tool"], args_for(workspace, "--confirm"))
    assert rc == 3, capsys.readouterr().out


# --- candidate identity (7) -----------------------------------------------


def test_a_candidate_changed_after_approval_refuses(workspace, capsys):
    add_note(workspace["candidate"], 7, "tampered in after review")
    rc = run(workspace["tool"], args_for(workspace, "--confirm"))
    out = capsys.readouterr().out
    assert rc == 2, out
    assert "changed after review" in out


def test_a_missing_manifest_refuses(workspace, capsys):
    os.remove(workspace["manifest"])
    rc = run(workspace["tool"], ["--candidate", workspace["candidate"],
                                 "--live", workspace["live"], "--confirm"])
    out = capsys.readouterr().out
    assert rc == 2, out
    assert "no readable recovery decision manifest" in out


# --- writer exclusion (5) -------------------------------------------------


def test_a_running_application_refuses_the_swap(workspace, monkeypatch, capsys):
    monkeypatch.setattr(workspace["tool"], "app_is_running", lambda: ["4242"])
    rc = run(workspace["tool"], args_for(workspace, "--confirm"))
    out = capsys.readouterr().out
    assert rc == 4, out
    assert "is running" in out


def test_a_held_maintenance_lock_refuses(workspace, capsys):
    lock = workspace["live"] + workspace["tool"].LOCK_NAME
    pathlib.Path(lock).write_text("9999", encoding="utf-8")
    rc = run(workspace["tool"], args_for(workspace, "--confirm"))
    out = capsys.readouterr().out
    assert rc == 4, out
    assert "maintenance lock already exists" in out
    os.remove(lock)


# --- publication safety (8, 9) --------------------------------------------


def test_a_failed_stage_leaves_the_live_store_intact(workspace, monkeypatch,
                                                    capsys):
    import shutil
    real_copy = shutil.copy2

    def failing_copy(src, dst, *a, **k):
        if ".restore-staging" in str(dst):
            raise OSError(28, "No space left on device")
        return real_copy(src, dst, *a, **k)

    monkeypatch.setattr(shutil, "copy2", failing_copy)
    rc = run(workspace["tool"], args_for(workspace, "--confirm"))
    out = capsys.readouterr().out
    assert rc == 6, out
    con = sqlite3.connect(workspace["live"])
    try:
        assert con.execute("SELECT COUNT(*) FROM temp_presets_v2"
                           " WHERE TRIM(content)<>''").fetchone()[0] == 2
    finally:
        con.close()


def test_the_safety_generation_is_published_before_the_swap(workspace, capsys):
    rc = run(workspace["tool"], args_for(workspace, "--confirm"))
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "protected pre-restore generation" in out
    # the live store now holds the recovered note
    con = sqlite3.connect(workspace["live"])
    try:
        assert con.execute("SELECT COUNT(*) FROM temp_presets_v2"
                           " WHERE TRIM(content)<>''").fetchone()[0] == 3
    finally:
        con.close()


# --- idempotency (10) -----------------------------------------------------


def test_running_twice_is_a_no_op_the_second_time(workspace, capsys):
    first = run(workspace["tool"], args_for(workspace, "--confirm"))
    assert first == 0, capsys.readouterr().out
    second = run(workspace["tool"], args_for(workspace, "--confirm"))
    out = capsys.readouterr().out
    assert second == 0, out
    assert "ALREADY APPLIED" in out


# --- dry run -------------------------------------------------------------


def test_admission_without_confirm_writes_nothing(workspace, capsys):
    before = os.path.getsize(workspace["live"])
    rc = run(workspace["tool"], args_for(workspace))
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "ADMISSION PASSED" in out
    assert os.path.getsize(workspace["live"]) == before
    assert not os.path.exists(workspace["live"] + workspace["tool"].LOCK_NAME)
