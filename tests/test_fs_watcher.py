from __future__ import annotations

from backend import db as db_mod
from backend.collectors import fs_watcher


def _empty_proc(monkeypatch):
    monkeypatch.setattr(fs_watcher.os, "scandir", lambda _: [])


def test_attribute_change_never_borrows_cross_project_or_completed_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "ensure_data_dirs", lambda: None)
    _empty_proc(monkeypatch)
    now = 1_800_000_000_000
    monkeypatch.setattr(fs_watcher, "now_ms", lambda: now)

    store = db_mod.Database(tmp_path / "test.db")
    # Run #54 on app-alpha started 4 minutes ago and completed 3.5 minutes ago.
    store.insert_event({
        "source": "t3code", "category": "agent", "action": "run_running",
        "actor": "t3:antigravity", "agent": "antigravity", "project": "app-alpha",
        "status": "running", "ts_ms": now - 240_000,
        "details": {"run_id": "run-54"}, "dedup_key": "t3:run:run-54:running",
    })
    store.insert_event({
        "source": "t3code", "category": "agent", "action": "run_completed",
        "actor": "t3:antigravity", "agent": "antigravity", "project": "app-alpha",
        "status": "completed", "ts_ms": now - 210_000,
        "details": {"run_id": "run-54"}, "dedup_key": "t3:run:run-54:completed",
    })

    # Different project (e.g. app-beta cleaned externally) must stay unknown.
    assert fs_watcher._attribute_change(store, "/home/dev/projects/app-beta/frame.png", "app-beta") == (
        "unknown", None, "unknown",
    )
    # Same project after completion outside the 3-minute window must also stay unknown.
    assert fs_watcher._attribute_change(store, "/home/dev/projects/app-alpha/README.md", "app-alpha") == (
        "unknown", None, "unknown",
    )

    # A genuinely uncompleted run (no terminal row) in the same project within 10 minutes is inferred.
    store.insert_event({
        "source": "t3code", "category": "agent", "action": "run_running",
        "actor": "t3:antigravity", "agent": "antigravity", "project": "app-alpha",
        "status": "running", "ts_ms": now - 300_000,
        "details": {"run_id": "run-active"}, "dedup_key": "t3:run:run-active:running",
    })
    assert fs_watcher._attribute_change(store, "/home/dev/projects/app-alpha/app.py", "app-alpha") == (
        "t3:antigravity", "antigravity", "inferred",
    )
    # Still must NOT spill over onto app-beta.
    assert fs_watcher._attribute_change(store, "/home/dev/projects/app-beta/frame.png", "app-beta") == (
        "unknown", None, "unknown",
    )


def test_recent_interrupted_turn_is_not_a_file_author(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "ensure_data_dirs", lambda: None)
    _empty_proc(monkeypatch)
    store = db_mod.Database(tmp_path / "events.db")
    for status in ("running", "interrupted"):
        store.insert_event({"source": "t3code", "category": "agent", "actor": "t3:codex", "agent": "codex",
                            "project": "demo", "status": status, "details": {"run_id": "r1"}})
    assert fs_watcher._attribute_change(store, "/demo/app.py", "demo") == ("unknown", None, "unknown")
