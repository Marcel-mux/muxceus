from __future__ import annotations

import json
import os
import queue
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from backend.config import DB_PATH, SNAPSHOT_DIR, ensure_data_dirs

_SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA busy_timeout = 5000;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    ts_ms INTEGER NOT NULL,
    source TEXT NOT NULL,
    category TEXT NOT NULL,
    action TEXT NOT NULL,
    severity TEXT NOT NULL DEFAULT 'info',
    actor TEXT NOT NULL DEFAULT 'unknown',
    agent TEXT,
    provider TEXT,
    model TEXT,
    gateway TEXT,
    device_name TEXT,
    device_ip TEXT,
    project TEXT,
    file_path TEXT,
    confidence TEXT,
    status TEXT,
    duration_ms INTEGER,
    input_tokens INTEGER,
    cached_input_tokens INTEGER,
    output_tokens INTEGER,
    cost_usd REAL,
    summary TEXT NOT NULL,
    details_json TEXT,
    dedup_key TEXT UNIQUE,
    discord_sent INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_events_ts_ms ON events(ts_ms DESC);
CREATE INDEX IF NOT EXISTS idx_events_source ON events(source, ts_ms DESC);
CREATE INDEX IF NOT EXISTS idx_events_category ON events(category, ts_ms DESC);
CREATE INDEX IF NOT EXISTS idx_events_severity ON events(severity, ts_ms DESC);
CREATE INDEX IF NOT EXISTS idx_events_agent ON events(agent, ts_ms DESC);
CREATE INDEX IF NOT EXISTS idx_events_project ON events(project, ts_ms DESC);
CREATE INDEX IF NOT EXISTS idx_events_device_ip ON events(device_ip, ts_ms DESC);

CREATE VIRTUAL TABLE IF NOT EXISTS events_fts USING fts5(
    summary, actor, agent, provider, model, gateway, device_name, device_ip, project, file_path, source, action,
    content='events',
    content_rowid='id'
);

CREATE TRIGGER IF NOT EXISTS events_ai AFTER INSERT ON events BEGIN
    INSERT INTO events_fts(rowid, summary, actor, agent, provider, model, gateway, device_name, device_ip, project, file_path, source, action)
    VALUES (new.id, new.summary, new.actor, new.agent, new.provider, new.model, new.gateway, new.device_name, new.device_ip, new.project, new.file_path, new.source, new.action);
END;

CREATE TRIGGER IF NOT EXISTS events_ad AFTER DELETE ON events BEGIN
    INSERT INTO events_fts(events_fts, rowid, summary, actor, agent, provider, model, gateway, device_name, device_ip, project, file_path, source, action)
    VALUES ('delete', old.id, old.summary, old.actor, old.agent, old.provider, old.model, old.gateway, old.device_name, old.device_ip, old.project, old.file_path, old.source, old.action);
END;

CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_path TEXT NOT NULL,
    created_ts TEXT NOT NULL,
    created_ms INTEGER NOT NULL,
    size_orig INTEGER NOT NULL,
    size_gz INTEGER NOT NULL,
    sha256_before TEXT,
    blob_relpath TEXT,
    is_new_file INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_snapshots_path ON snapshots(file_path, created_ms DESC);
CREATE INDEX IF NOT EXISTS idx_snapshots_ms ON snapshots(created_ms ASC);

CREATE TABLE IF NOT EXISTS file_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER REFERENCES events(id) ON DELETE SET NULL,
    ts TEXT NOT NULL,
    ts_ms INTEGER NOT NULL,
    file_path TEXT NOT NULL,
    project TEXT,
    op TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT 'unknown',
    agent TEXT,
    confidence TEXT NOT NULL DEFAULT 'unknown',
    size_before INTEGER,
    size_after INTEGER,
    is_sensitive INTEGER NOT NULL DEFAULT 0,
    is_git_repo INTEGER NOT NULL DEFAULT 0,
    git_root TEXT,
    diff_summary TEXT,
    snapshot_id INTEGER REFERENCES snapshots(id) ON DELETE SET NULL,
    rolled_back_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_file_changes_ts ON file_changes(ts_ms DESC);
CREATE INDEX IF NOT EXISTS idx_file_changes_path ON file_changes(file_path, ts_ms DESC);
CREATE INDEX IF NOT EXISTS idx_file_changes_project ON file_changes(project, ts_ms DESC);

CREATE TABLE IF NOT EXISTS control_audit (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    ts_ms INTEGER NOT NULL,
    user_id TEXT NOT NULL,
    client_ip TEXT NOT NULL,
    device_name TEXT,
    action_type TEXT NOT NULL,
    target TEXT NOT NULL,
    params_json TEXT,
    result TEXT NOT NULL,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS idx_control_audit_ts ON control_audit(ts_ms DESC);

CREATE TABLE IF NOT EXISTS collector_state (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS admin_users (
    username TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    totp_secret TEXT NOT NULL,
    totp_enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    client_ip TEXT,
    device_name TEXT,
    user_agent TEXT,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    last_seen_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS discord_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS gateway_samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    ts_ms INTEGER NOT NULL,
    unit TEXT NOT NULL,
    scope TEXT NOT NULL DEFAULT 'system',
    active_state TEXT NOT NULL,
    sub_state TEXT,
    pid INTEGER,
    mem_bytes INTEGER,
    uptime_sec INTEGER,
    listen_port INTEGER,
    port_open INTEGER NOT NULL DEFAULT 0,
    latency_ms REAL,
    error_count INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_gw_samples_unit ON gateway_samples(unit, ts_ms DESC);

CREATE TABLE IF NOT EXISTS device_registry (
    ip TEXT PRIMARY KEY,
    hostname TEXT,
    dns_name TEXT,
    os TEXT,
    tags_json TEXT,
    is_online INTEGER NOT NULL DEFAULT 0,
    is_owner INTEGER NOT NULL DEFAULT 0,
    first_seen TEXT NOT NULL,
    last_seen TEXT,
    last_event_ts TEXT,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS ceus_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    conversation_id TEXT,
    selected_model TEXT NOT NULL DEFAULT 'gemini-helium-xhigh',
    last_compacted_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ceus_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    model TEXT,
    actual_model TEXT,
    status TEXT NOT NULL DEFAULT 'complete',
    error_code TEXT,
    selected_event_id INTEGER,
    context_domains_json TEXT,
    cited_event_ids_json TEXT,
    input_tokens INTEGER,
    cached_input_tokens INTEGER,
    output_tokens INTEGER,
    thinking_tokens INTEGER,
    duration_ms INTEGER,
    created_ts TEXT NOT NULL,
    created_ms INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_ceus_messages_ms ON ceus_messages(created_ms DESC);

CREATE TABLE IF NOT EXISTS ceus_memory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    content TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'note' CHECK (category IN ('note', 'preference')),
    created_ts TEXT NOT NULL,
    created_ms INTEGER NOT NULL,
    updated_ts TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ceus_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER,
    group_key TEXT NOT NULL UNIQUE,
    severity TEXT NOT NULL CHECK (severity IN ('warning', 'critical', 'recovery')),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'recovered')),
    source TEXT NOT NULL,
    category TEXT NOT NULL,
    action TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    occurrences INTEGER NOT NULL DEFAULT 1,
    first_ts TEXT NOT NULL,
    first_ms INTEGER NOT NULL,
    last_ts TEXT NOT NULL,
    last_ms INTEGER NOT NULL,
    dismissed_at TEXT,
    read_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_ceus_alerts_active ON ceus_alerts(status, last_ms DESC);
"""


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def now_ms() -> int:
    return int(time.time() * 1000)


_READ_POOL_SIZE = 4
_SQLITE_CACHE_SIZE_KIB = 1024


class Database:
    def __init__(self, path: Path | str = DB_PATH):
        self.path = Path(path)
        self._write_lock = threading.RLock()
        self._write_conn: sqlite3.Connection | None = None
        self._read_pool: queue.LifoQueue[sqlite3.Connection] = queue.LifoQueue(maxsize=_READ_POOL_SIZE)
        self._local = threading.local()
        ensure_data_dirs()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    def _open_conn(self, *, set_wal: bool = False) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        if set_wal:
            conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute(f"PRAGMA cache_size = -{_SQLITE_CACHE_SIZE_KIB}")
        return conn

    def _get_write_conn(self) -> sqlite3.Connection:
        if self._write_conn is None:
            self._write_conn = self._open_conn(set_wal=True)
        return self._write_conn

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        if getattr(self._local, "write_depth", 0) > 0 and self._write_conn is not None:
            yield self._write_conn
            return
        read_depth = getattr(self._local, "read_depth", 0)
        if read_depth > 0:
            self._local.read_depth = read_depth + 1
            try:
                yield self._local.read_conn
            finally:
                self._local.read_depth = read_depth
            return
        try:
            conn = self._read_pool.get_nowait()
        except queue.Empty:
            conn = self._open_conn()
        self._local.read_conn = conn
        self._local.read_depth = 1
        try:
            yield conn
        finally:
            self._local.read_depth = 0
            self._local.read_conn = None
            if conn.in_transaction:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
            try:
                self._read_pool.put_nowait(conn)
            except queue.Full:
                conn.close()

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        with self._write_lock:
            conn = self._get_write_conn()
            depth = getattr(self._local, "write_depth", 0)
            self._local.write_depth = depth + 1
            try:
                yield conn
                if depth == 0:
                    conn.commit()
            except Exception:
                if depth == 0:
                    conn.rollback()
                raise
            finally:
                self._local.write_depth = depth

    def close(self) -> None:
        with self._write_lock:
            if self._write_conn is not None:
                self._write_conn.close()
                self._write_conn = None
        while True:
            try:
                conn = self._read_pool.get_nowait()
            except queue.Empty:
                break
            conn.close()

    def init_schema(self) -> None:
        with self._write_lock:
            conn = self._get_write_conn()
            conn.executescript(_SCHEMA_SQL)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(events)").fetchall()}
            if "cached_input_tokens" not in cols:
                conn.execute("ALTER TABLE events ADD COLUMN cached_input_tokens INTEGER")
            conn.commit()
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def insert_event(self, ev: dict[str, Any]) -> int | None:
        ts = ev.get("ts") or now_iso()
        ts_ms = int(ev.get("ts_ms") or now_ms())
        details = ev.get("details")
        details_json = json.dumps(details, ensure_ascii=False) if details is not None else ev.get("details_json")
        dedup_key = ev.get("dedup_key")
        with self.write() as conn:
            try:
                cur = conn.execute(
                    """
                    INSERT INTO events (
                        ts, ts_ms, source, category, action, severity, actor,
                        agent, provider, model, gateway, device_name, device_ip,
                        project, file_path, confidence, status, duration_ms,
                        input_tokens, cached_input_tokens, output_tokens, cost_usd, summary, details_json,
                        dedup_key, discord_sent
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ts,
                        ts_ms,
                        ev.get("source", "system"),
                        ev.get("category", "activity"),
                        ev.get("action", "event"),
                        ev.get("severity", "info"),
                        ev.get("actor", "unknown"),
                        ev.get("agent"),
                        ev.get("provider"),
                        ev.get("model"),
                        ev.get("gateway"),
                        ev.get("device_name"),
                        ev.get("device_ip"),
                        ev.get("project"),
                        ev.get("file_path"),
                        ev.get("confidence"),
                        ev.get("status"),
                        ev.get("duration_ms"),
                        ev.get("input_tokens"),
                        ev.get("cached_input_tokens"),
                        ev.get("output_tokens"),
                        ev.get("cost_usd"),
                        str(ev.get("summary", ""))[:1000],
                        details_json,
                        dedup_key,
                        int(ev.get("discord_sent", 0)),
                    ),
                )
                return int(cur.lastrowid)
            except sqlite3.IntegrityError:
                return None

    def get_state(self, key: str, default: Any = None) -> Any:
        with self.read() as conn:
            row = conn.execute("SELECT value_json FROM collector_state WHERE key = ?", (key,)).fetchone()
            if not row:
                return default
            try:
                return json.loads(row["value_json"])
            except Exception:
                return default

    def set_state(self, key: str, value: Any) -> None:
        with self.write() as conn:
            conn.execute(
                """
                INSERT INTO collector_state (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (key, json.dumps(value), now_iso()),
            )

    def get_discord_state(self, key: str, default: str | None = None) -> str | None:
        with self.read() as conn:
            row = conn.execute("SELECT value FROM discord_state WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_discord_state(self, key: str, value: str) -> None:
        with self.write() as conn:
            conn.execute(
                """
                INSERT INTO discord_state (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, value, now_iso()),
            )

    def append_audit(
        self,
        *,
        user_id: str,
        client_ip: str,
        device_name: str | None,
        action_type: str,
        target: str,
        params: dict[str, Any] | None,
        result: str,
        detail: str = "",
    ) -> int:
        with self.write() as conn:
            cur = conn.execute(
                """
                INSERT INTO control_audit (ts, ts_ms, user_id, client_ip, device_name, action_type, target, params_json, result, detail)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now_iso(),
                    now_ms(),
                    user_id,
                    client_ip,
                    device_name,
                    action_type,
                    target,
                    json.dumps(params or {}),
                    result,
                    detail[:2000],
                ),
            )
            return int(cur.lastrowid)

    def prune(self, retention_days: int = 30, snapshot_quota_bytes: int = 2 * 1024 * 1024 * 1024, snapshot_dir: Path = SNAPSHOT_DIR) -> dict[str, int]:
        cutoff_ms = now_ms() - int(retention_days * 86400 * 1000)
        removed_events = 0
        removed_files = 0
        removed_samples = 0
        removed_snaps = 0
        with self.write() as conn:
            cur = conn.execute("DELETE FROM events WHERE ts_ms < ?", (cutoff_ms,))
            removed_events = cur.rowcount or 0
            cur = conn.execute("DELETE FROM file_changes WHERE ts_ms < ?", (cutoff_ms,))
            removed_files = cur.rowcount or 0
            cur = conn.execute("DELETE FROM gateway_samples WHERE ts_ms < ?", (cutoff_ms,))
            removed_samples = cur.rowcount or 0
            conn.execute("DELETE FROM sessions WHERE expires_at < ?", (int(time.time()),))

            # Expired snapshots
            old_snaps = conn.execute("SELECT id, blob_relpath FROM snapshots WHERE created_ms < ?", (cutoff_ms,)).fetchall()
            for row in old_snaps:
                if row["blob_relpath"]:
                    bp = snapshot_dir / row["blob_relpath"]
                    try:
                        bp.unlink(missing_ok=True)
                    except OSError:
                        pass
                conn.execute("DELETE FROM snapshots WHERE id = ?", (row["id"],))
                removed_snaps += 1

            # Quota FIFO pruning
            total_row = conn.execute("SELECT COALESCE(SUM(size_gz), 0) AS s FROM snapshots").fetchone()
            total_gz = int(total_row["s"] if total_row else 0)
            if total_gz > snapshot_quota_bytes:
                rows = conn.execute("SELECT id, size_gz, blob_relpath FROM snapshots ORDER BY created_ms ASC").fetchall()
                for row in rows:
                    if total_gz <= snapshot_quota_bytes:
                        break
                    if row["blob_relpath"]:
                        try:
                            (snapshot_dir / row["blob_relpath"]).unlink(missing_ok=True)
                        except OSError:
                            pass
                    conn.execute("DELETE FROM snapshots WHERE id = ?", (row["id"],))
                    total_gz -= int(row["size_gz"] or 0)
                    removed_snaps += 1

        return {
            "events": removed_events,
            "file_changes": removed_files,
            "gateway_samples": removed_samples,
            "snapshots": removed_snaps,
        }
