from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from backend import db as db_mod
from backend import projects as proj_mod
from backend.collectors import t3code as t3_mod
from backend.event_bus import EventBus


def _make_t3_db(path: Path, ws_root: Path, t3_root: Path) -> None:
    con = sqlite3.connect(path)
    con.execute(
        """
        CREATE TABLE projection_projects (
            project_id TEXT,
            title TEXT,
            workspace_root TEXT,
            deleted_at TEXT,
            archived_at TEXT,
            tracked_folders_json TEXT
        )
        """
    )
    con.execute(
        """
        CREATE TABLE orchestration_v2_projection_threads (
            thread_id TEXT,
            project_id TEXT,
            title TEXT,
            default_provider TEXT,
            provider_instance_id TEXT
        )
        """
    )
    con.execute(
        """
        CREATE TABLE orchestration_v2_projection_runs (
            run_id TEXT,
            thread_id TEXT,
            ordinal INTEGER,
            provider TEXT,
            provider_instance_id TEXT,
            status TEXT,
            requested_at TEXT,
            completed_at TEXT
        )
        """
    )
    con.execute(
        """
        CREATE TABLE auth_connect_devices (
            proof_key_thumbprint TEXT,
            client_json TEXT,
            approved_at TEXT
        )
        """
    )
    nested = ws_root / "group-ws" / "sub-app"
    external = path.parent / "external-tool"
    con.executemany(
        "INSERT INTO projection_projects VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("00000000-0000-4000-8000-000000000001", "No project", str(path.parent / ".t3" / "scratch"), None, None, "[]"),
            ("00000000-0000-4000-8000-000000000002", "app-alpha", str(ws_root / "app-alpha"), None, None, "[]"),
            ("00000000-0000-4000-8000-000000000003", "docs-site", str(t3_root / "docs-site"), None, None, "[]"),
            ("00000000-0000-4000-8000-000000000004", "group-ws", str(ws_root / "group-ws"), None, None, f'[{{"path":"{nested}","name":"sub-app"}}]'),
            ("dead0000-0000-0000-0000-000000000000", "deleted-proj", str(ws_root / "deleted-proj"), "2026-12-01T00:00:00Z", None, "[]"),
            ("ext00000-0000-0000-0000-000000000001", "ext-tool", str(external), None, None, "[]"),
        ],
    )
    con.execute(
        "INSERT INTO orchestration_v2_projection_threads VALUES (?, ?, ?, ?, ?)",
        ("t1", "00000000-0000-4000-8000-000000000002", "Sample run", "codex", "codex-1"),
    )
    con.execute(
        "INSERT INTO orchestration_v2_projection_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("r1", "t1", 1, "codex", "codex-1", "completed", "2027-01-01T00:00:00Z", "2027-01-01T00:01:00Z"),
    )
    con.commit()
    con.close()


def test_projects_inventory_merges_dirs_t3_aliases_and_excludes_system_buckets(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "ensure_data_dirs", lambda: None)
    ws_root = tmp_path / "projects"
    t3_root = tmp_path / ".t3" / "projects"
    (ws_root / "app-alpha").mkdir(parents=True)
    (ws_root / "app-beta").mkdir(parents=True)
    (ws_root / "group-ws" / "sub-app").mkdir(parents=True)
    (t3_root / "docs-site").mkdir(parents=True)
    (tmp_path / "external-tool").mkdir(parents=True)

    t3_db = tmp_path / "statev2.sqlite"
    _make_t3_db(t3_db, ws_root, t3_root)
    monkeypatch.setitem(proj_mod.EXTERNAL_SOURCES, "t3_db", t3_db)
    monkeypatch.setattr(proj_mod, "WATCH_ROOT", tmp_path)
    monkeypatch.setattr(proj_mod, "PROJECT_ROOTS", [])

    store = db_mod.Database(tmp_path / "muxceus.db")
    store.insert_event({"project": "app-alpha", "category": "file", "ts_ms": 1000, "ts": "2027-01-01T00:00:00Z"})
    store.insert_event({"project": "00000000-000", "category": "agent", "ts_ms": 2000, "ts": "2027-01-01T00:01:00Z"})
    store.insert_event({"project": "hermes", "category": "agent", "ts_ms": 2000, "ts": "2027-01-01T00:01:00Z"})
    store.insert_event({"project": "dot-config", "category": "file", "ts_ms": 2000, "ts": "2027-01-01T00:01:00Z"})
    with store.write() as conn:
        conn.execute(
            "INSERT INTO file_changes (ts, ts_ms, file_path, project, op) VALUES (?, ?, ?, ?, ?)",
            ("2027-01-01T00:00:00Z", 1000, str(ws_root / "app-alpha" / "README.md"), "app-alpha", "modify"),
        )

    res = proj_mod.list_projects_inventory(store, days=0, workspace_root=ws_root, t3_projects_root=t3_root)
    by_key = {p["key"]: p for p in res["projects"]}
    assert set(by_key) == {"app-alpha", "app-beta", "group-ws", "sub-app", "docs-site", "external-tool"}
    assert "deleted-proj" not in by_key
    assert by_key["app-alpha"]["events"] == 2
    assert by_key["app-alpha"]["agent_events"] == 1
    assert by_key["app-alpha"]["file_changes"] == 1
    assert by_key["app-alpha"]["status"] == "active"
    assert by_key["app-beta"]["events"] == 0
    assert by_key["app-beta"]["status"] == "idle"
    assert by_key["docs-site"]["location"] == "t3"
    assert by_key["sub-app"]["location"] == "nested"
    assert by_key["external-tool"]["location"] == "external"
    assert res["summary"]["system_buckets"] == 2
    assert res["summary"]["system_events"] == 2


def test_t3code_collector_uses_project_id_column(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "ensure_data_dirs", lambda: None)
    ws_root = tmp_path / "projects"
    t3_root = tmp_path / ".t3" / "projects"
    t3_db = tmp_path / "statev2.sqlite"
    _make_t3_db(t3_db, ws_root, t3_root)
    monkeypatch.setitem(t3_mod.EXTERNAL_SOURCES, "t3_db", t3_db)

    store = db_mod.Database(tmp_path / "muxceus.db")
    bus = EventBus(store)
    assert t3_mod.collect_t3code(store, bus) == 1
    with store.read() as conn:
        row = conn.execute("SELECT project FROM events LIMIT 1").fetchone()
    assert row["project"] == "app-alpha"


def test_t3_selection_is_run_specific_and_does_not_create_model_usage(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "ensure_data_dirs", lambda: None)
    path = tmp_path / "t3.sqlite"
    _make_t3_db(path, tmp_path / "projects", tmp_path / "other")
    monkeypatch.setitem(t3_mod.EXTERNAL_SOURCES, "t3_db", path)
    store = db_mod.Database(tmp_path / "events.db")
    with sqlite3.connect(path) as con:
        con.execute("ALTER TABLE orchestration_v2_projection_runs ADD COLUMN payload_json TEXT")
        con.execute("UPDATE orchestration_v2_projection_runs SET payload_json = ?",
                    (json.dumps({"modelSelection": {"model": "selected-test", "options": ["hidden"]}}),))
    assert t3_mod.collect_t3code(store, EventBus(store)) == 1
    with store.read() as conn:
        row = dict(conn.execute("SELECT * FROM events").fetchone())
    assert row["model"] is None
    assert json.loads(row["details_json"])["selected_model"] == "selected-test"
    assert "hidden" not in str(row)
    old = [{**row, "details_json": value} for value in ['{"run_id":"r1"}', '{"run_id":"r2"}', 'bad']]
    t3_mod.enrich_t3_runs(old)
    assert [r.get("selected_model") for r in old] == ["selected-test", None, None]
