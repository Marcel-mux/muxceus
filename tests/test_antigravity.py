import sqlite3

from backend import db as db_mod
from backend.collectors import antigravity as ag
from backend.event_bus import EventBus


def _make_summaries_db(path):
    from pathlib import Path
    home = Path.home().as_uri()
    con = sqlite3.connect(path)
    con.execute(
        """
        CREATE TABLE conversation_summaries (
            conversation_id TEXT,
            title TEXT,
            preview TEXT,
            step_count INTEGER,
            last_modified_time TEXT,
            workspace_uris TEXT,
            status TEXT,
            agent_name TEXT,
            non_top_level INTEGER
        )
        """
    )
    con.execute(
        "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "060af9fc-09ff-4b17-8683-49b055bb4e97",
            "Sample Studio",
            "Sample Studio",
            243,
            "2026-12-31 06:56:21.647051957+00:00",
            f'["{home}/projects/example-app"]',
            "CASCADE_RUN_STATUS_IDLE",
            "",
            0,
        ),
    )
    con.execute(
        "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "d580ed52-0000-0000-0000-000000000001",
            "",
            "",
            6,
            "2026-12-30 08:42:58.095532713+00:00",
            f'["{home}/projects/antigravity-workspace"]',
            "CASCADE_RUN_STATUS_IDLE",
            "image-generator",
            1,
        ),
    )
    con.commit()
    con.close()


def test_collect_antigravity_tracks_sessions_without_token_fields(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "ensure_data_dirs", lambda: None)
    summaries_db = tmp_path / "conversation_summaries.db"
    _make_summaries_db(summaries_db)
    monkeypatch.setitem(ag.EXTERNAL_SOURCES, "antigravity_summaries_db", summaries_db)

    store = db_mod.Database(tmp_path / "muxceus.db")
    bus = EventBus(store)

    assert ag.collect_antigravity(store, bus) == 2
    assert ag.collect_antigravity(store, bus) == 0  # Deduplicated when step_count is unchanged

    with store.read() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM events ORDER BY ts_ms ASC")]
    assert len(rows) == 2
    sample = next(r for r in rows if r["project"] == "example-app")
    assert sample["source"] == "antigravity"
    assert sample["category"] == "agent"
    assert sample["agent"] == "antigravity"
    assert sample["provider"] == "google"
    assert sample["gateway"] == "antigravity"
    assert sample["actor"] == "antigravity:session"
    assert sample["status"] == "idle"
    assert sample["ts"] == "2026-12-31T06:56:21Z"
    assert sample["input_tokens"] is None
    assert sample["cached_input_tokens"] is None
    assert sample["output_tokens"] is None
    assert sample["cost_usd"] is None
    assert "Sample Studio" in sample["summary"]

    img_gen = next(r for r in rows if r["actor"] == "antigravity:image-generator")
    assert img_gen["project"] == "antigravity-workspace"

    # Increased step count emits a new activity event.
    con = sqlite3.connect(summaries_db)
    con.execute("UPDATE conversation_summaries SET step_count = 250 WHERE conversation_id = ?", ("060af9fc-09ff-4b17-8683-49b055bb4e97",))
    con.commit()
    con.close()
    assert ag.collect_antigravity(store, bus) == 1
