from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
from pathlib import Path
from urllib.parse import unquote, urlparse

from backend.collectors.base import open_ro_sqlite, parse_ts_to_iso_ms
from backend.collectors.discord_bindings import discord_bindings
from backend.config import EXTERNAL_SOURCES
from backend.db import Database
from backend.event_bus import EventBus
from backend.redaction import infer_project_from_path, redact_text

log = logging.getLogger("muxceus.collectors.antigravity")

_NS_FRAC_RE = re.compile(r"(\.\d{6})\d+")
_MODEL_NAME_RE = re.compile(r"^[a-zA-Z0-9._:/-]{2,80}$")
_remote_cache_lock = threading.Lock()
_remote_cache: dict[tuple[str, int, int, int, int], str | None] = {}
_model_cache_lock = threading.Lock()
_model_cache: dict[tuple[str, int, int, int, int], dict[str, object]] = {}


def _iter_proto_fields(blob: bytes | bytearray | memoryview | None):
    if not blob:
        return
    view = memoryview(blob)
    i = 0
    n = len(view)
    try:
        while i < n:
            tag = 0
            shift = 0
            while True:
                byte = view[i]
                i += 1
                tag |= (byte & 0x7F) << shift
                if byte < 0x80:
                    break
                shift += 7
                if shift > 63:
                    return
            field_no = tag >> 3
            wire_type = tag & 0x7
            if wire_type == 0:
                val = 0
                shift = 0
                while True:
                    byte = view[i]
                    i += 1
                    val |= (byte & 0x7F) << shift
                    if byte < 0x80:
                        break
                    shift += 7
                    if shift > 63:
                        return
                yield field_no, wire_type, val
            elif wire_type == 1:
                if i + 8 > n:
                    return
                yield field_no, wire_type, view[i:i + 8]
                i += 8
            elif wire_type == 2:
                length = 0
                shift = 0
                while True:
                    byte = view[i]
                    i += 1
                    length |= (byte & 0x7F) << shift
                    if byte < 0x80:
                        break
                    shift += 7
                    if shift > 63:
                        return
                if i + length > n:
                    return
                yield field_no, wire_type, view[i:i + length]
                i += length
            elif wire_type == 5:
                if i + 4 > n:
                    return
                yield field_no, wire_type, view[i:i + 4]
                i += 4
            else:
                return
    except IndexError:
        return


class _BlobCursor:
    """Small buffered reader over sqlite3.Blob so large protobuf fields can be skipped via seek()."""

    __slots__ = ("_blob", "_pos", "_buf", "_buf_start", "_buf_pos", "_chunk")

    def __init__(self, blob: sqlite3.Blob, chunk: int = 4096):
        self._blob = blob
        self._pos = 0
        self._buf = b""
        self._buf_start = 0
        self._buf_pos = 0
        self._chunk = chunk

    @property
    def pos(self) -> int:
        return self._pos

    def read_byte(self, end: int) -> int | None:
        if self._pos >= end:
            return None
        if self._buf_pos >= len(self._buf):
            rem = end - self._pos
            self._buf_start = self._pos
            self._buf = self._blob.read(min(self._chunk, rem))
            self._buf_pos = 0
            if not self._buf:
                return None
        b = self._buf[self._buf_pos]
        self._buf_pos += 1
        self._pos += 1
        return b

    def read_varint(self, end: int) -> int | None:
        val = 0
        shift = 0
        while True:
            b = self.read_byte(end)
            if b is None:
                return None
            val |= (b & 0x7F) << shift
            if b < 0x80:
                return val
            shift += 7
            if shift > 63:
                return None

    def read_exact(self, length: int, end: int) -> bytes | None:
        if self._pos + length > end:
            return None
        avail = len(self._buf) - self._buf_pos
        if length <= avail:
            out = self._buf[self._buf_pos:self._buf_pos + length]
            self._buf_pos += length
            self._pos += length
            return out
        parts = []
        if avail > 0:
            parts.append(self._buf[self._buf_pos:])
            self._pos += avail
            length -= avail
        self._buf = b""
        self._buf_pos = 0
        chunk = self._blob.read(length)
        if len(chunk) != length:
            return None
        self._pos += length
        self._buf_start = self._pos
        if parts:
            parts.append(chunk)
            return b"".join(parts)
        return chunk

    def skip(self, length: int, end: int) -> bool:
        target = self._pos + length
        if target > end:
            return False
        avail = len(self._buf) - self._buf_pos
        if length <= avail:
            self._buf_pos += length
            self._pos = target
            return True
        self._blob.seek(target)
        self._pos = target
        self._buf = b""
        self._buf_pos = 0
        self._buf_start = target
        return True


def _extract_model_info_from_blob(blob: sqlite3.Blob, length: int) -> dict[str, object]:
    cur = _BlobCursor(blob)
    info: dict[str, object] = {}

    def scan_nested(end: int, target_field: int) -> None:
        while cur.pos < end:
            tag = cur.read_varint(end)
            if tag is None:
                return
            sub_no = tag >> 3
            sub_type = tag & 0x7
            if sub_type == 0:
                val = cur.read_varint(end)
                if val is None:
                    return
                if target_field == 1 and sub_no == 3:
                    info["model_id"] = val
            elif sub_type == 1:
                if not cur.skip(8, end):
                    return
            elif sub_type == 2:
                slen = cur.read_varint(end)
                if slen is None or cur.pos + slen > end:
                    return
                want_model = target_field == 1 and sub_no == 19
                want_variant = target_field == 3 and sub_no == 28
                if (want_model or want_variant) and slen <= 256:
                    raw = cur.read_exact(slen, end)
                    if raw is None:
                        return
                    text = _decode_model_string(raw)
                    if text:
                        info["model" if want_model else "model_variant"] = text
                else:
                    if not cur.skip(slen, end):
                        return
            elif sub_type == 5:
                if not cur.skip(4, end):
                    return
            else:
                return

    while cur.pos < length:
        tag = cur.read_varint(length)
        if tag is None:
            break
        field_no = tag >> 3
        wire_type = tag & 0x7
        if wire_type == 0:
            if cur.read_varint(length) is None:
                break
        elif wire_type == 1:
            if not cur.skip(8, length):
                break
        elif wire_type == 2:
            flen = cur.read_varint(length)
            if flen is None or cur.pos + flen > length:
                break
            sub_end = cur.pos + flen
            if field_no in (1, 3):
                scan_nested(sub_end, field_no)
                if cur.pos < sub_end and not cur.skip(sub_end - cur.pos, length):
                    break
            else:
                if not cur.skip(flen, length):
                    break
        elif wire_type == 5:
            if not cur.skip(4, length):
                break
        else:
            break
    return info


def _extract_model_info_from_bytes(blob: bytes | bytearray | None) -> dict[str, object]:
    info: dict[str, object] = {}
    if not blob:
        return info
    for field_no, wire_type, val in _iter_proto_fields(blob):
        if wire_type != 2:
            continue
        if field_no == 1:
            for sub_no, sub_type, sub_val in _iter_proto_fields(val):
                if sub_no == 19 and sub_type == 2:
                    model = _decode_model_string(sub_val)
                    if model:
                        info["model"] = model
                elif sub_no == 3 and sub_type == 0 and isinstance(sub_val, int):
                    info["model_id"] = sub_val
        elif field_no == 3:
            for sub_no, sub_type, sub_val in _iter_proto_fields(val):
                if sub_no == 28 and sub_type == 2:
                    variant = _decode_model_string(sub_val)
                    if variant:
                        info["model_variant"] = variant
    return info


def _has_proto_bytes_field(blob: bytes | None, target_field: int) -> bool:
    for field_no, wire_type, val in _iter_proto_fields(blob):
        if field_no == target_field and wire_type == 2 and val:
            return True
    return False


def _db_file_sig(db_path: Path) -> tuple[str, int, int, int, int] | None:
    try:
        st = db_path.stat()
    except OSError:
        return None
    try:
        wst = db_path.with_name(db_path.name + "-wal").stat()
        wsig = (wst.st_mtime_ns, wst.st_size)
    except OSError:
        wsig = (0, 0)
    return (str(db_path), st.st_mtime_ns, st.st_size, wsig[0], wsig[1])


def _decode_model_string(val: object) -> str | None:
    if not isinstance(val, (bytes, bytearray, memoryview)):
        return None
    try:
        text = bytes(val).decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text if _MODEL_NAME_RE.match(text) else None


def conversation_model_info(db_path: Path) -> dict[str, object]:
    """Extract the latest model, variant (effort), and model_id from gen_metadata."""
    key = _db_file_sig(db_path)
    if key is None:
        return {}
    with _model_cache_lock:
        cached = _model_cache.get(key)
        if cached is not None:
            return cached

    info: dict[str, object] = {}
    conn = open_ro_sqlite(db_path)
    if conn:
        try:
            try:
                meta = conn.execute("SELECT rowid, LENGTH(data) FROM gen_metadata ORDER BY idx DESC LIMIT 1").fetchone()
                if meta and meta[1]:
                    with conn.blobopen("gen_metadata", "data", int(meta[0]), readonly=True) as blob:
                        info = _extract_model_info_from_blob(blob, int(meta[1]))
            except (sqlite3.Error, ValueError, OSError):
                row = conn.execute("SELECT data FROM gen_metadata ORDER BY idx DESC LIMIT 1").fetchone()
                info = _extract_model_info_from_bytes(row[0] if row else None)
        except sqlite3.Error:
            pass
        finally:
            conn.close()

    with _model_cache_lock:
        if len(_model_cache) > 1000:
            for old_k in list(_model_cache.keys())[:200]:
                _model_cache.pop(old_k, None)
        _model_cache[key] = info
    return info


def remote_conversation_kind(db_path: Path) -> str | None:
    """Return 'mobile' (source 18 JETBOX), 'remote' (Remote Control details), or None."""
    key = _db_file_sig(db_path)
    if key is None:
        return None
    with _remote_cache_lock:
        if key in _remote_cache:
            return _remote_cache[key]

    kind: str | None = None
    conn = open_ro_sqlite(db_path)
    if conn:
        try:
            row = conn.execute("SELECT source FROM trajectory_meta LIMIT 1").fetchone()
            if row and row[0] == 18:  # CORTEX_TRAJECTORY_SOURCE_JETBOX
                kind = "mobile"
            if kind is None:
                for (blob,) in conn.execute("SELECT data FROM trajectory_metadata_blob"):
                    if _has_proto_bytes_field(blob, 23):  # remote_control_details
                        kind = "remote"
                        break
            if kind is None:
                for (meta,) in conn.execute("SELECT metadata FROM steps WHERE step_type = 14"):
                    if _has_proto_bytes_field(meta, 37):  # remote_control_details
                        kind = "remote"
                        break
        except sqlite3.Error:
            pass
        finally:
            conn.close()

    with _remote_cache_lock:
        if len(_remote_cache) > 1000:
            for old_k in list(_remote_cache.keys())[:200]:
                _remote_cache.pop(old_k, None)
        _remote_cache[key] = kind
    return kind


def is_remote_conversation_db(db_path: Path) -> bool:
    """Return True when a conversation DB was driven via Antigravity Remote Control (Android app or web)."""
    return remote_conversation_kind(db_path) is not None


def remote_conversation_kinds(conv_dir: Path | None = None) -> dict[str, str]:
    target = conv_dir if conv_dir is not None else EXTERNAL_SOURCES.get("antigravity_conversations_dir")
    if not target or not target.is_dir():
        return {}
    out: dict[str, str] = {}
    try:
        for p in target.glob("*.db"):
            kind = remote_conversation_kind(p)
            if kind:
                out[p.stem] = kind
    except OSError:
        pass
    return out


def remote_conversation_ids(conv_dir: Path | None = None) -> set[str]:
    return set(remote_conversation_kinds(conv_dir))


def _safe_conv_db(cid: str, conv_dir: Path | None = None) -> Path | None:
    if not cid or "/" in cid or "\\" in cid or ".." in cid:
        return None
    target = conv_dir if conv_dir is not None else EXTERNAL_SOURCES.get("antigravity_conversations_dir")
    if not target:
        return None
    return target / f"{cid}.db"


def is_remote_conversation(cid: str, conv_dir: Path | None = None) -> bool:
    path = _safe_conv_db(cid, conv_dir)
    return bool(path and is_remote_conversation_db(path))


def classify_antigravity_gateway(
    cid: str,
    discord_ids: set[str],
    remote_kind: str | None,
) -> str:
    if cid in discord_ids:
        return "agy-gateway"
    if remote_kind == "mobile":
        return "antigravity-mobile"
    if remote_kind == "remote":
        return "antigravity-remote"
    return "antigravity-cli"


def discord_conversation_ids(db: Database | None = None, *, remember: bool = False) -> set[str]:
    return discord_bindings(db, path=EXTERNAL_SOURCES.get("agy_state_json"),
                            key="collector:antigravity:discord_conversations",
                            field="conversation_id", remember=remember)


def _project_from_workspace_uris(raw: str | None) -> str:
    if not raw:
        return "antigravity"
    try:
        items = json.loads(raw)
    except Exception:
        return "antigravity"
    if not isinstance(items, list):
        return "antigravity"
    for uri in items:
        if not isinstance(uri, str) or not uri.strip():
            continue
        parsed = urlparse(uri.strip())
        path = unquote(parsed.path) if parsed.scheme == "file" else uri.strip()
        if path:
            return infer_project_from_path(path) or "antigravity"
    return "antigravity"


def _parse_antigravity_ts(raw: str | None) -> tuple[str, int]:
    if raw:
        # Trim sub-microsecond digits for safe cross-version ISO parsing.
        raw = _NS_FRAC_RE.sub(r"\1", str(raw).strip())
    return parse_ts_to_iso_ms(raw)


def _collect_summaries_source(
    db: Database,
    bus: EventBus,
    *,
    summaries_db: Path | None,
    conv_dir: Path | None,
    state_key: str,
    discord_ids: set[str],
    desktop_only: bool = False,
) -> int:
    if not summaries_db:
        return 0
    conn = open_ro_sqlite(summaries_db)
    if not conn:
        return 0
    emitted = 0
    try:
        st = db.get_state(state_key, {})
        initialized = bool(st.get("initialized"))
        seen: dict[str, int] = st.get("seen_steps", {})

        cols = {r[1] for r in conn.execute("PRAGMA table_info(conversation_summaries)").fetchall()}
        agent_expr = "agent_name" if "agent_name" in cols else "''"
        if "non_top_level" in cols:
            non_top_expr = "non_top_level"
        elif "nesting_depth" in cols and "parent_conversation_id" in cols:
            non_top_expr = "(COALESCE(nesting_depth, 0) > 0 OR COALESCE(parent_conversation_id, '') != '')"
        elif "nesting_depth" in cols:
            non_top_expr = "(COALESCE(nesting_depth, 0) > 0)"
        elif "parent_conversation_id" in cols:
            non_top_expr = "(COALESCE(parent_conversation_id, '') != '')"
        else:
            non_top_expr = "0"

        limit = 30 if not initialized else 60
        rows = conn.execute(
            f"""
            SELECT conversation_id, title, preview, step_count, last_modified_time,
                   workspace_uris, status, {agent_expr} AS agent_name, {non_top_expr} AS non_top_level
            FROM conversation_summaries
            ORDER BY last_modified_time DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

        new_seen = dict(seen)
        for r in reversed(rows):
            cid = str(r["conversation_id"] or "")
            if not cid:
                continue
            conv_db = _safe_conv_db(cid, conv_dir)
            if desktop_only and (conv_db is None or not conv_db.is_file()):
                # Desktop summaries DB mirrors CLI/mobile/Discord sessions; only emit DBs owned here.
                continue
            steps = int(r["step_count"] or 0)
            if cid in seen and seen[cid] == steps:
                continue
            new_seen[cid] = steps

            ts, ts_ms = _parse_antigravity_ts(r["last_modified_time"])
            proj = _project_from_workspace_uris(r["workspace_uris"])
            raw_title = str(r["title"] or "").strip() or str(r["preview"] or "").strip() or cid[:12]
            title = redact_text(raw_title, 120)
            agent_name = str(r["agent_name"] or "").strip()
            actor = f"antigravity:{agent_name}" if agent_name else "antigravity:session"
            label = f"Antigravity ({agent_name})" if agent_name else "Antigravity"
            status_raw = str(r["status"] or "")
            status = status_raw.removeprefix("CASCADE_RUN_STATUS_").lower() or "idle"

            remote_kind = remote_conversation_kind(conv_db) if conv_db else None
            model_info = conversation_model_info(conv_db) if conv_db else {}
            if desktop_only and cid not in discord_ids and remote_kind is None:
                gateway = "antigravity-desktop"
            else:
                gateway = classify_antigravity_gateway(cid, discord_ids, remote_kind)

            details: dict[str, object] = {
                "conversation_id": cid,
                "title": title,
                "step_count": steps,
                "non_top_level": bool(r["non_top_level"]),
            }
            if model_info.get("model_variant"):
                details["model_variant"] = model_info["model_variant"]
            if model_info.get("model_id") is not None:
                details["model_id"] = model_info["model_id"]

            ev = {
                "ts": ts,
                "ts_ms": ts_ms,
                "source": "antigravity",
                "category": "agent",
                "action": "conversation_activity",
                "severity": "info",
                "actor": actor,
                "agent": "antigravity",
                "provider": "google",
                "model": model_info.get("model"),
                "gateway": gateway,
                "project": proj,
                "confidence": "exact",
                "status": status,
                "summary": f"{label} session '{title}' [{proj}] steps={steps}",
                "details": details,
                "dedup_key": f"ag:conv:{cid}:{steps}",
            }
            if bus.emit(ev, notify_discord=initialized and not bool(r["non_top_level"])) is not None:
                emitted += 1

        if len(new_seen) > 500:
            new_seen = dict(list(new_seen.items())[-400:])
        db.set_state(state_key, {"initialized": True, "seen_steps": new_seen})
    except Exception as e:
        log.warning("antigravity summaries collector error (%s): %s", state_key, e)
    finally:
        conn.close()
    return emitted


def collect_antigravity(db: Database, bus: EventBus) -> int:
    """Collect Antigravity CLI/Remote/Mobile and Desktop SSH session metadata without duplicating T3 usage totals."""
    discord_ids = discord_conversation_ids(db, remember=True)
    emitted = _collect_summaries_source(
        db,
        bus,
        summaries_db=EXTERNAL_SOURCES.get("antigravity_summaries_db"),
        conv_dir=EXTERNAL_SOURCES.get("antigravity_conversations_dir"),
        state_key="collector:antigravity",
        discord_ids=discord_ids,
        desktop_only=False,
    )
    emitted += _collect_summaries_source(
        db,
        bus,
        summaries_db=EXTERNAL_SOURCES.get("antigravity_desktop_summaries_db"),
        conv_dir=EXTERNAL_SOURCES.get("antigravity_desktop_conversations_dir"),
        state_key="collector:antigravity:desktop",
        discord_ids=discord_ids,
        desktop_only=True,
    )
    return emitted
