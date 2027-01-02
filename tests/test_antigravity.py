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
    monkeypatch.setitem(ag.EXTERNAL_SOURCES, "antigravity_desktop_summaries_db", tmp_path / "missing-desktop.db")

    state = tmp_path / "state.agy.json"
    state.write_text('{"channels":{"ch":{"conversation_id":"060af9fc-09ff-4b17-8683-49b055bb4e97"}}}')
    monkeypatch.setitem(ag.EXTERNAL_SOURCES, "agy_state_json", state)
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
    assert sample["gateway"] == "agy-gateway"
    assert sample["actor"] == "antigravity:session"
    assert sample["status"] == "idle"
    assert sample["ts"] == "2026-12-31T06:56:21Z"
    assert sample["input_tokens"] is None
    assert sample["cached_input_tokens"] is None
    assert sample["output_tokens"] is None
    assert sample["cost_usd"] is None
    assert "Sample Studio" in sample["summary"]

    img_gen = next(r for r in rows if r["actor"] == "antigravity:image-generator")
    assert img_gen["gateway"] == "antigravity-cli"
    assert img_gen["project"] == "antigravity-workspace"

    # Increased step count emits a new activity event.
    con = sqlite3.connect(summaries_db)
    con.execute("UPDATE conversation_summaries SET step_count = 250 WHERE conversation_id = ?", ("060af9fc-09ff-4b17-8683-49b055bb4e97",))
    con.commit()
    con.close()
    assert ag.collect_antigravity(store, bus) == 1


def _encode_varint(val: int) -> bytes:
    out = bytearray()
    while True:
        byte = val & 0x7F
        val >>= 7
        if val:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _encode_len(field_no: int, payload: bytes) -> bytes:
    return _encode_varint((field_no << 3) | 2) + _encode_varint(len(payload)) + payload


def _encode_int(field_no: int, val: int) -> bytes:
    return _encode_varint(field_no << 3) + _encode_varint(val)


def _make_conv_db(path, *, source=17, traj_blob=b"", step_meta=b"", gen_blob=b""):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE trajectory_meta (source INTEGER)")
    con.execute("INSERT INTO trajectory_meta VALUES (?)", (source,))
    con.execute("CREATE TABLE trajectory_metadata_blob (data BLOB)")
    if traj_blob:
        con.execute("INSERT INTO trajectory_metadata_blob VALUES (?)", (traj_blob,))
    con.execute("CREATE TABLE steps (step_type INTEGER, metadata BLOB)")
    if step_meta:
        con.execute("INSERT INTO steps VALUES (14, ?)", (step_meta,))
    if gen_blob:
        con.execute("CREATE TABLE gen_metadata (idx INTEGER, data BLOB)")
        con.execute("INSERT INTO gen_metadata VALUES (0, ?)", (gen_blob,))
    con.commit()
    con.close()


def test_remote_control_detection_and_gateway_classification(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "ensure_data_dirs", lambda: None)
    conv_dir = tmp_path / "conversations"
    conv_dir.mkdir()
    monkeypatch.setitem(ag.EXTERNAL_SOURCES, "antigravity_conversations_dir", conv_dir)

    # Protobuf field 23 (0xba, 0x01) length 2 with field 2 = 2 (TRANSPORT_WEB_RTC_DATA_CHANNEL)
    rc_traj = b"\xba\x01\x02\x10\x02"
    # Protobuf field 37 (0xaa, 0x02) length 2 with field 2 = 2
    rc_step = b"\xaa\x02\x02\x10\x02"
    gen_high = _encode_len(1, _encode_int(3, 1556) + _encode_len(19, b"gemini-4-helium")) + _encode_len(3, _encode_len(28, b"gemini-helium-high"))
    gen_xhigh = _encode_len(1, _encode_int(3, 1559) + _encode_len(19, b"gemini-4-helium")) + _encode_len(3, _encode_len(28, b"gemini-helium-xhigh"))

    _make_conv_db(conv_dir / "jetbox.db", source=18, gen_blob=gen_xhigh)
    _make_conv_db(conv_dir / "mobile-app.db", source=18, gen_blob=gen_xhigh)
    _make_conv_db(conv_dir / "traj-rc.db", source=1, traj_blob=rc_traj, gen_blob=gen_high)
    _make_conv_db(conv_dir / "step-rc.db", source=17, step_meta=rc_step)
    _make_conv_db(conv_dir / "local-cli.db", source=17)
    _make_conv_db(conv_dir / "corrupt.db", source=17, traj_blob=b"\xff\xff\xff")

    assert ag.remote_conversation_kinds() == {
        "jetbox": "mobile",
        "mobile-app": "mobile",
        "traj-rc": "remote",
        "step-rc": "remote",
    }
    assert ag.remote_conversation_ids() == {"jetbox", "mobile-app", "traj-rc", "step-rc"}
    assert ag.is_remote_conversation("../jetbox") is False
    assert ag._has_proto_bytes_field(b"\xba\x01\x00", 23) is False  # empty length
    assert ag.conversation_model_info(conv_dir / "mobile-app.db") == {
        "model": "gemini-4-helium",
        "model_id": 1559,
        "model_variant": "gemini-helium-xhigh",
    }

    summaries_db = tmp_path / "conversation_summaries.db"
    con = sqlite3.connect(summaries_db)
    con.execute(
        """
        CREATE TABLE conversation_summaries (
            conversation_id TEXT, title TEXT, preview TEXT, step_count INTEGER,
            last_modified_time TEXT, workspace_uris TEXT, status TEXT, agent_name TEXT, non_top_level INTEGER
        )
        """
    )
    for i, cid in enumerate(["jetbox", "mobile-app", "traj-rc", "step-rc", "local-cli"]):
        con.execute(
            "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (cid, cid, cid, 5, f"2026-12-31 0{i}:00:00+00:00", '["file:///home/dev/projects/foo"]', "CASCADE_RUN_STATUS_IDLE", "", 0),
        )
    con.commit()
    con.close()
    monkeypatch.setitem(ag.EXTERNAL_SOURCES, "antigravity_summaries_db", summaries_db)
    monkeypatch.setitem(ag.EXTERNAL_SOURCES, "antigravity_desktop_summaries_db", tmp_path / "missing-desktop.db")
    state = tmp_path / "state.agy.json"
    state.write_text('{"channels":{"ch":{"conversation_id":"jetbox"}}}')
    monkeypatch.setitem(ag.EXTERNAL_SOURCES, "agy_state_json", state)

    store = db_mod.Database(tmp_path / "muxceus.db")
    bus = EventBus(store)
    assert ag.collect_antigravity(store, bus) == 5
    with store.read() as conn:
        rows = [dict(r) for r in conn.execute("SELECT model, details_json, gateway FROM events")]
    by_title = {}
    for r in rows:
        details = __import__("json").loads(r["details_json"])
        by_title[details["title"]] = (r["gateway"], r["model"], details.get("model_variant"), details.get("model_id"))
    assert by_title == {
        "jetbox": ("agy-gateway", "gemini-4-helium", "gemini-helium-xhigh", 1559),
        "mobile-app": ("antigravity-mobile", "gemini-4-helium", "gemini-helium-xhigh", 1559),
        "traj-rc": ("antigravity-remote", "gemini-4-helium", "gemini-helium-high", 1556),
        "step-rc": ("antigravity-remote", None, None, None),
        "local-cli": ("antigravity-cli", None, None, None),
    }


def test_collect_antigravity_desktop_only_emits_owned_dbs(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "ensure_data_dirs", lambda: None)
    cli_sum = tmp_path / "cli_summaries.db"
    desk_sum = tmp_path / "desk_summaries.db"
    cli_conv = tmp_path / "cli_conv"
    desk_conv = tmp_path / "desk_conv"
    cli_conv.mkdir()
    desk_conv.mkdir()

    gen_high = _encode_len(1, _encode_int(3, 1556) + _encode_len(19, b"gemini-4-helium")) + _encode_len(3, _encode_len(28, b"gemini-helium-high"))
    _make_conv_db(cli_conv / "cli-only.db", source=17, gen_blob=gen_high)
    _make_conv_db(desk_conv / "desk-voice.db", source=1, gen_blob=gen_high)

    for db_file, schema, rows in [
        (
            cli_sum,
            "conversation_id TEXT, title TEXT, preview TEXT, step_count INTEGER, "
            "last_modified_time TEXT, workspace_uris TEXT, status TEXT, agent_name TEXT, non_top_level INTEGER",
            [("cli-only", "CLI chat", "CLI chat", 3, "2027-01-01 12:00:00+00:00", '["file:///root/projects/foo"]', "CASCADE_RUN_STATUS_IDLE", "", 0)],
        ),
        (
            desk_sum,
            "conversation_id TEXT, title TEXT, preview TEXT, step_count INTEGER, "
            "last_modified_time TEXT, workspace_uris TEXT, status TEXT, agent_name TEXT, "
            "parent_conversation_id TEXT, nesting_depth INTEGER",
            [
                ("cli-only", "CLI chat mirrored", "CLI chat mirrored", 3, "2027-01-01 12:00:00+00:00", '["file:///root/projects/foo"]', "CASCADE_RUN_STATUS_IDLE", "", "", 0),
                ("desk-voice", "Check Lot VPS Status", "Check Lot VPS Status", 5, "2027-01-01 13:14:20+00:00", "", "CASCADE_RUN_STATUS_RUNNING", "", "", 0),
            ],
        ),
    ]:
        con = sqlite3.connect(db_file)
        con.execute(f"CREATE TABLE conversation_summaries ({schema})")
        placeholders = ",".join("?" for _ in rows[0])
        con.executemany(f"INSERT INTO conversation_summaries VALUES ({placeholders})", rows)
        con.commit()
        con.close()

    monkeypatch.setitem(ag.EXTERNAL_SOURCES, "antigravity_summaries_db", cli_sum)
    monkeypatch.setitem(ag.EXTERNAL_SOURCES, "antigravity_conversations_dir", cli_conv)
    monkeypatch.setitem(ag.EXTERNAL_SOURCES, "antigravity_desktop_summaries_db", desk_sum)
    monkeypatch.setitem(ag.EXTERNAL_SOURCES, "antigravity_desktop_conversations_dir", desk_conv)
    monkeypatch.setitem(ag.EXTERNAL_SOURCES, "agy_state_json", tmp_path / "missing.json")

    store = db_mod.Database(tmp_path / "muxceus.db")
    bus = EventBus(store)
    assert ag.collect_antigravity(store, bus) == 2
    assert ag.collect_antigravity(store, bus) == 0

    with store.read() as conn:
        events = [dict(r) for r in conn.execute("SELECT gateway, model, status, details_json FROM events ORDER BY ts_ms ASC")]
    assert len(events) == 2
    assert events[0]["gateway"] == "antigravity-cli"
    desk_ev = events[1]
    desk_details = __import__("json").loads(desk_ev["details_json"])
    assert desk_ev["gateway"] == "antigravity-desktop"
    assert desk_ev["model"] == "gemini-4-helium"
    assert desk_ev["status"] == "running"
    assert desk_details["model_variant"] == "gemini-helium-high"
    assert desk_details["model_id"] == 1556

    con = sqlite3.connect(desk_sum)
    con.execute("UPDATE conversation_summaries SET step_count = 8, status = 'CASCADE_RUN_STATUS_IDLE' WHERE conversation_id = 'desk-voice'")
    con.commit()
    con.close()
    assert ag.collect_antigravity(store, bus) == 1
