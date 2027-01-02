from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from backend import db as db_mod
from backend.collectors import antigravity as ag
from backend.collectors import fs_watcher
from backend.collectors import hermes
from backend.collectors import usage_cache
from backend.event_bus import EventBus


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


def test_database_bounded_reader_pool_and_nesting(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "ensure_data_dirs", lambda: None)
    store = db_mod.Database(tmp_path / "pool.db")
    try:
        store.insert_event({"summary": "seed", "dedup_key": "k0"})

        barrier = threading.Barrier(12)
        seen_cache_sizes: list[int] = []
        closed_count = 0
        count_lock = threading.Lock()
        real_open = store._open_conn

        class TrackingConn:
            def __init__(self, inner):
                self._inner = inner

            def __getattr__(self, name):
                return getattr(self._inner, name)

            def close(self):
                nonlocal closed_count
                with count_lock:
                    closed_count += 1
                return self._inner.close()

        def tracked_open(*, set_wal: bool = False):
            return TrackingConn(real_open(set_wal=set_wal))

        store._open_conn = tracked_open  # type: ignore[method-assign]

        def worker(_):
            with store.read() as conn:
                sz = conn.execute("PRAGMA cache_size").fetchone()[0]
                with count_lock:
                    seen_cache_sizes.append(sz)
                conn.execute("BEGIN")
                # Force concurrent checkout so pool overflows beyond _READ_POOL_SIZE.
                barrier.wait(timeout=10.0)
                return conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]

        with ThreadPoolExecutor(max_workers=12) as ex:
            results = list(ex.map(worker, range(12)))

        assert results == [1] * 12
        assert all(sz == -db_mod._SQLITE_CACHE_SIZE_KIB for sz in seen_cache_sizes)
        # Pool retains at most _READ_POOL_SIZE idle readers and closes overflow connections.
        assert store._read_pool.qsize() <= db_mod._READ_POOL_SIZE
        assert closed_count >= 12 - db_mod._READ_POOL_SIZE

        # Nested read() inside read() reuses the same connection.
        with store.read() as outer:
            with store.read() as inner:
                assert inner is outer

        # Nested read() inside write() sees uncommitted changes on writer connection.
        with store.write() as wconn:
            wconn.execute(
                "INSERT INTO events (ts, ts_ms, source, category, action, summary, dedup_key) VALUES ('t', 1, 's', 'c', 'a', 'u', 'k1')"
            )
            with store.read() as rconn:
                assert rconn is wconn
                assert rconn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 2
            # Nested write() does not prematurely release writer state.
            with store.write() as wconn2:
                assert wconn2 is wconn
                assert wconn2.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 2
    finally:
        store.close()


def test_usage_cache_single_flight_and_gateway_relabel_without_reparse(tmp_path, monkeypatch):
    cache = tmp_path / "usage-ag.json"
    rows = [
        [1_800_000_000_000, 1, 0, 10, 20, 0, 3, 0, "id-1", 42, 0, 2, ["alias-1"]],
        [1_800_000_000_100, 0, 0, 5, 10, 0, 2, 0, "id-2", 99, 0, 2, []],
        [1_800_000_000_200, 0, 0, 7, 14, 0, 1, 0, "id-3", "custom-id", 0, 2, []],
    ]
    payload = {
        "strings": ["", "gemini-4-pro", "inferred-model"],
        "databases": {
            "/root/.gemini/antigravity-cli/conversations/cid-a.db": {"m": [[42, 2]], "c": [rows[0]]},
            "/providers/antigravity/cid-b.db": {"m": [], "c": [
                [1_800_000_000_999, 0, 0, 999, 0, 0, 0, 0, "dup-1", 42, 0, 2, ["alias-1"]],
                rows[1],
            ]},
            "/root/.gemini/antigravity/conversations/cid-desk.db": {"m": [], "c": [rows[2]]},
        },
    }
    cache.write_text(json.dumps(payload), encoding="utf-8")

    # Reset module cache state cleanly.
    monkeypatch.setattr(usage_cache, "_ag_sig", None)
    monkeypatch.setattr(usage_cache, "_ag_payload", None)

    parse_calls = 0
    parse_lock = threading.Lock()
    real_load = json.load

    def slow_load(fh):
        nonlocal parse_calls
        time.sleep(0.03)
        with parse_lock:
            parse_calls += 1
        return real_load(fh)

    monkeypatch.setattr(usage_cache.json, "load", slow_load)

    def load_once(_):
        return usage_cache.load_t3_antigravity(cache, discord_ids=set(), remote_kinds={})

    with ThreadPoolExecutor(max_workers=8) as ex:
        views = list(ex.map(load_once, range(8)))

    assert parse_calls == 1
    assert all(v is not None and len(v) == 3 for v in views)

    # Relabeling discord/remote gateways must NOT trigger a JSON re-parse.
    rebound = usage_cache.load_t3_antigravity(
        cache,
        discord_ids={"cid-a"},
        remote_kinds={"cid-desk": "mobile"},
    )
    assert parse_calls == 1

    summary = {
        "timeZone": "UTC",
        "buckets": [{
            "day": "2027-01-01",
            "provider": "antigravity",
            "model": "gemini-4-pro",
            "totals": {"uncachedInputTokens": 100, "cachedInputTokens": 0, "outputTokens": 0},
            "categoryCostUsd": {"input": 1.0, "cacheRead": 0.0, "output": 0.0},
        }],
    }
    out = usage_cache.summarize_t3_usage(summary, days=1, now_ms_val=1_800_000_001_000, antigravity=rebound)
    assert set(out["by_gateway"]) == {"agy-gateway", "antigravity-t3", "antigravity-mobile"}
    models = {m["model"]: m for m in out["by_model"]}
    assert models["gemini-4-pro"]["gateway"] == "agy-gateway"
    assert models["gemini-4-pro"]["input_tokens"] == 10
    assert models["gemini-4-pro"]["cost_usd"] == 0.1
    assert models["antigravity-model-99"]["gateway"] == "antigravity-t3"
    assert models["antigravity-model-custom-id"]["gateway"] == "antigravity-mobile"


def test_usage_summary_and_codex_scan_single_flight(tmp_path, monkeypatch):
    summary_p = tmp_path / "summary.json"
    scan_p = tmp_path / "scan.json"
    summary_p.write_text(json.dumps({"entries": [{"summary": {"readAt": "t1", "buckets": []}}]}))
    scan_p.write_text(json.dumps({"models": ["gpt-5"], "files": {"/usage/codex-samples/a": {"p": "codex", "r": []}}}))
    monkeypatch.setattr(usage_cache, "_cache_sig", None)
    monkeypatch.setattr(usage_cache, "_cache_payload", None)
    monkeypatch.setattr(usage_cache, "_scan_sig", None)
    monkeypatch.setattr(usage_cache, "_scan_payload", None)

    counts = {"n": 0}
    lock = threading.Lock()
    real_load = json.load

    def slow_load(fh):
        time.sleep(0.02)
        with lock:
            counts["n"] += 1
        return real_load(fh)

    monkeypatch.setattr(usage_cache.json, "load", slow_load)
    with ThreadPoolExecutor(max_workers=6) as ex:
        list(ex.map(lambda _: usage_cache.load_t3_usage_summary(summary_p), range(6)))
        list(ex.map(lambda _: usage_cache.load_t3_codex_scan(scan_p), range(6)))
    assert counts["n"] == 2


def test_usage_antigravity_overflow_uses_malformed_cache_fallback(tmp_path, monkeypatch):
    cache = tmp_path / "usage-ag-overflow.json"
    monkeypatch.setattr(usage_cache, "_ag_sig", None)
    monkeypatch.setattr(usage_cache, "_ag_payload", None)

    for bad_field_idx, bad_val in (
        (0, 1 << 63),          # ts_ms > INT64_MAX
        (3, -(1 << 63) - 1),   # uncached < INT64_MIN
        (4, 1 << 80),          # cached huge int
        (6, float("inf")),     # int(inf) raises OverflowError
    ):
        row = [1_800_000_000_000, 0, 0, 10, 20, 0, 3, 0, "id-ov", 1, 0, 2, []]
        row[bad_field_idx] = bad_val
        payload = {
            "strings": [""],
            "databases": {"/providers/antigravity/cid-ov.db": {"m": [], "c": [row]}},
        }
        cache.write_text(json.dumps(payload), encoding="utf-8")
        assert usage_cache.load_t3_antigravity(cache, discord_ids=set(), remote_kinds={}) is None
        assert usage_cache._ag_sig is None
        assert usage_cache._ag_payload is None


def test_baseline_cache_compresses_and_roundtrips_exact_bytes():
    assert fs_watcher._MAX_BASELINE_FILES == 3500
    assert fs_watcher._MAX_BASELINE_TOTAL_BYTES == 35 * 1024 * 1024

    cache = fs_watcher._BaselineCache(max_files=10, max_bytes=6000)
    compressible = b"hello world\n" * 400  # 4800 logical bytes, compresses well
    cache.set("/a.txt", compressible)
    assert cache._total == len(compressible)
    assert cache.stored_bytes < len(compressible)
    assert cache.get("/a.txt") == compressible

    tiny = b"abc"
    cache.set("/tiny.txt", tiny)
    assert cache.get("/tiny.txt") == tiny

    random_bytes = os.urandom(512)
    cache.set("/rand.bin", random_bytes)
    assert cache.get("/rand.bin") == random_bytes
    assert cache._total == len(compressible) + len(tiny) + len(random_bytes)

    assert cache.remove("/a.txt") == compressible
    assert cache.get("/a.txt") is None
    assert cache._total == len(tiny) + len(random_bytes)
    assert cache.stored_bytes == len(tiny) + 1 + len(random_bytes) + 1


def test_baseline_cache_logical_eviction_boundaries_and_lru():
    # Compressible boundary: logical len == max_bytes fits; adding 1 more byte evicts LRU
    # even though compressed stored bytes are far below max_bytes.
    comp_limit = 4096
    c_cache = fs_watcher._BaselineCache(max_files=10, max_bytes=comp_limit)
    a = b"A" * 2048
    b = b"B" * 2048
    c_cache.set("/a", a)
    c_cache.set("/b", b)
    assert c_cache._total == comp_limit
    assert c_cache.stored_bytes < 512

    # Touch /a so /b becomes LRU.
    assert c_cache.get("/a") == a
    c_cache.set("/c", b"C" * 1)
    assert c_cache.get("/b") is None
    assert c_cache.get("/a") == a
    assert c_cache.get("/c") == b"C"
    assert c_cache._total == 2049

    # Replace /a with larger compressible payload exceeding logical max_bytes when combined with /c.
    a_big = b"Z" * 4096
    c_cache.set("/a", a_big)
    assert c_cache.get("/c") is None
    assert c_cache.get("/a") == a_big
    assert c_cache._total == 4096
    assert c_cache.stored_bytes < 512

    # Oversized (> max_bytes) compressible item is rejected while matching HEAD eviction.
    c_cache.set("/too_big", b"X" * 4097)
    assert c_cache.get("/too_big") is None
    assert c_cache.get("/a") is None
    assert c_cache._total == 0
    assert c_cache.stored_bytes == 0

    # Incompressible boundary: exact max_bytes MUST be retained even though encoded is max_bytes + 1.
    inc_limit = 1024
    i_cache = fs_watcher._BaselineCache(max_files=10, max_bytes=inc_limit)
    rand_full = os.urandom(inc_limit)
    i_cache.set("/full.bin", rand_full)
    assert i_cache.get("/full.bin") == rand_full
    assert i_cache._total == inc_limit
    assert i_cache.stored_bytes == inc_limit + 1

    # Replacing existing key with max_bytes + 1 drops it and resets totals.
    rand_over = os.urandom(inc_limit + 1)
    i_cache.set("/full.bin", rand_over)
    assert i_cache.get("/full.bin") is None
    assert i_cache._total == 0
    assert i_cache.stored_bytes == 0

    # Incompressible LRU eviction + replacement + removal accounting.
    r1 = os.urandom(400)
    r2 = os.urandom(400)
    r3 = os.urandom(300)
    i_cache.set("/r1", r1)
    i_cache.set("/r2", r2)
    assert i_cache._total == 800
    assert i_cache.stored_bytes == 802
    i_cache.set("/r3", r3)  # 800 + 300 > 1024 -> evicts /r1
    assert i_cache.get("/r1") is None
    assert i_cache.get("/r2") == r2
    assert i_cache.get("/r3") == r3
    assert i_cache._total == 700
    assert i_cache.stored_bytes == 702

    # Replacing /r2 in place with compressible bytes updates both logical and stored totals.
    r2_comp = b"hello\n" * 100  # 600 bytes -> logical 300+600=900 <= 1024
    i_cache.set("/r2", r2_comp)
    assert i_cache._total == 900
    assert i_cache.stored_bytes < 900
    assert i_cache.remove("/r2") == r2_comp
    assert i_cache.remove("/r3") == r3
    assert i_cache._total == 0
    assert i_cache.stored_bytes == 0

    # File count limit LRU eviction.
    f_cache = fs_watcher._BaselineCache(max_files=2, max_bytes=1024)
    f_cache.set("/1", b"one")
    f_cache.set("/2", b"two")
    assert f_cache.get("/1") == b"one"
    f_cache.set("/3", b"three")
    assert f_cache.get("/2") is None
    assert f_cache.get("/1") == b"one"
    assert f_cache.get("/3") == b"three"
    assert f_cache._total == len(b"one") + len(b"three")
    assert f_cache.stored_bytes == len(b"one") + 1 + len(b"three") + 1


def test_conversation_model_info_blobopen_matches_bytes_parser(tmp_path, monkeypatch):
    monkeypatch.setattr(ag, "_model_cache", {})
    # Build >1 MiB protobuf with large filler inside field 1 before/after target subfields.
    filler = _encode_len(1, b"x" * 600_000)
    field1 = filler + _encode_int(3, 1559) + _encode_len(19, b"gemini-4-helium") + filler
    field3 = _encode_len(2, b"y" * 50_000) + _encode_len(28, b"xhigh")
    blob = _encode_len(2, b"ok") + _encode_len(3, field3) + _encode_len(1, field1)

    dbp = tmp_path / "conv.db"
    con = sqlite3.connect(dbp)
    con.execute("CREATE TABLE gen_metadata (idx INTEGER PRIMARY KEY, data BLOB)")
    con.execute("INSERT INTO gen_metadata VALUES (1, ?)", (blob,))
    con.commit()
    con.close()

    expected = ag._extract_model_info_from_bytes(blob)
    assert expected == {"model": "gemini-4-helium", "model_id": 1559, "model_variant": "xhigh"}
    assert ag.conversation_model_info(dbp) == expected

    # Verify fallback when blobopen raises OperationalError.
    monkeypatch.setattr(ag, "_model_cache", {})
    real_open = ag.open_ro_sqlite

    class NoBlobConn:
        def __init__(self, inner):
            self._inner = inner

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def blobopen(self, *args, **kwargs):
            raise sqlite3.OperationalError("no blobopen")

    monkeypatch.setattr(ag, "open_ro_sqlite", lambda p: NoBlobConn(real_open(p)))
    assert ag.conversation_model_info(dbp) == expected


def test_hermes_log_streaming_offsets_and_truncation(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "ensure_data_dirs", lambda: None)
    auth_log = tmp_path / "dashboard-auth.log"
    err_log = tmp_path / "errors.log"
    monkeypatch.setitem(hermes.EXTERNAL_SOURCES, "hermes_db", tmp_path / "missing.db")
    monkeypatch.setitem(hermes.EXTERNAL_SOURCES, "hermes_auth_log", auth_log)
    monkeypatch.setitem(hermes.EXTERNAL_SOURCES, "hermes_errors_log", err_log)

    lines = [
        json.dumps({"event": "refresh_success", "ip": "127.0.0.1", "user_id": "u", "ts": f"2027-01-01T00:00:{i:02d}Z"})
        for i in range(250)
    ]
    auth_log.write_text("\n".join(lines) + "\n", encoding="utf-8")
    err_log.write_text("2027-01-01 ERROR old line\n", encoding="utf-8")

    store = db_mod.Database(tmp_path / "mux.db")
    bus = EventBus(store)
    try:
        # Initial run tails auth_log (>16 KiB) aligned to full lines and skips old err_log.
        emitted1 = hermes.collect_hermes(store, bus)
        assert emitted1 > 0
        st1 = store.get_state("collector:hermes")
        assert st1["auth_offset"] == auth_log.stat().st_size
        assert st1["err_offset"] == err_log.stat().st_size

        # Appending new lines emits only the new records.
        with auth_log.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"event": "login_success", "ip": "127.0.0.1", "user_id": "admin", "ts": "2027-01-01T01:00:00Z"}) + "\n")
        with err_log.open("a", encoding="utf-8") as f:
            f.write("2027-01-01 ERROR boom\n")
            f.write("free_response_channels set in both configs\n")
        assert hermes.collect_hermes(store, bus) == 2

        # Truncating auth_log resets offset to 0 and reads new content cleanly.
        auth_log.write_text(
            json.dumps({"event": "login_failed", "ip": "127.0.0.1", "user_id": "bad", "ts": "2027-01-01T02:00:00Z"}) + "\n",
            encoding="utf-8",
        )
        assert hermes.collect_hermes(store, bus) == 1
    finally:
        store.close()
