from __future__ import annotations

import json
import re
from typing import Any

from backend.ceus_privacy import redact_ceus_text
from backend.db import Database, now_iso, now_ms

DEFAULT_MODEL = "gemini-helium-xhigh"
ALLOWED_MODELS: tuple[dict[str, str], ...] = (
    {
        "id": "gemini-helium-xhigh",
        "label": "Helium Extra",
        "description": "Default high-reasoning model for private investigation and Q&A.",
    },
    {
        "id": "gemini-4-hydrogen-xhigh",
        "label": "Hydrogen Extra",
        "description": "Alternative high-reasoning model.",
    },
)
ALLOWED_MODEL_IDS = {m["id"] for m in ALLOWED_MODELS}
MODEL_LABELS = {m["id"]: m["label"] for m in ALLOWED_MODELS}

MAX_MEMORY_ITEMS = 40
MAX_MEMORY_ITEM_CHARS = 400
MAX_MEMORY_TOTAL_CHARS = 4_000
MAX_MESSAGE_LIST = 200
_CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def validate_model(model: str | None) -> str:
    val = (model or DEFAULT_MODEL).strip()
    if val not in ALLOWED_MODEL_IDS:
        raise ValueError(f"Unsupported Ceus model. Choose one of: {', '.join(sorted(ALLOWED_MODEL_IDS))}.")
    return val


def validate_conversation_id(raw: str | None) -> str | None:
    if not raw:
        return None
    val = str(raw).strip()
    return val if _CONVERSATION_ID_RE.match(val) else None


class CeusStore:
    """SQLite persistence for Ceus conversation, bounded memory, and alert inbox."""

    def __init__(self, db: Database):
        self.db = db

    def get_state(self) -> dict[str, Any]:
        with self.db.read() as conn:
            row = conn.execute(
                "SELECT conversation_id, selected_model, last_compacted_at, updated_at FROM ceus_state WHERE id = 1"
            ).fetchone()
        if not row:
            return {
                "conversation_id": None,
                "selected_model": DEFAULT_MODEL,
                "last_compacted_at": None,
                "updated_at": None,
            }
        model = row["selected_model"] if row["selected_model"] in ALLOWED_MODEL_IDS else DEFAULT_MODEL
        return {
            "conversation_id": validate_conversation_id(row["conversation_id"]),
            "selected_model": model,
            "last_compacted_at": row["last_compacted_at"],
            "updated_at": row["updated_at"],
        }

    def _upsert_state(
        self,
        *,
        conversation_id: str | None | object = ...,
        selected_model: str | object = ...,
        last_compacted_at: str | None | object = ...,
    ) -> dict[str, Any]:
        cur = self.get_state()
        new_cid = cur["conversation_id"] if conversation_id is ... else validate_conversation_id(conversation_id)  # type: ignore[arg-type]
        new_model = cur["selected_model"] if selected_model is ... else validate_model(str(selected_model))
        new_comp = cur["last_compacted_at"] if last_compacted_at is ... else last_compacted_at
        ts = now_iso()
        with self.db.write() as conn:
            conn.execute(
                """
                INSERT INTO ceus_state (id, conversation_id, selected_model, last_compacted_at, updated_at)
                VALUES (1, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    conversation_id = excluded.conversation_id,
                    selected_model = excluded.selected_model,
                    last_compacted_at = excluded.last_compacted_at,
                    updated_at = excluded.updated_at
                """,
                (new_cid, new_model, new_comp, ts),
            )
        return {
            "conversation_id": new_cid,
            "selected_model": new_model,
            "last_compacted_at": new_comp,
            "updated_at": ts,
        }

    def set_conversation_id(self, conversation_id: str | None) -> dict[str, Any]:
        return self._upsert_state(conversation_id=conversation_id)

    def set_selected_model(self, model: str) -> dict[str, Any]:
        return self._upsert_state(selected_model=validate_model(model))

    def set_last_compacted_at(self, ts: str | None = None) -> dict[str, Any]:
        return self._upsert_state(last_compacted_at=ts or now_iso())

    def reset_conversation(self, *, clear_messages: bool = True) -> dict[str, Any]:
        state = self._upsert_state(conversation_id=None, last_compacted_at=None)
        if clear_messages:
            with self.db.write() as conn:
                conn.execute("DELETE FROM ceus_messages")
        return state

    def append_message(
        self,
        *,
        role: str,
        content: str,
        conversation_id: str | None = None,
        model: str | None = None,
        actual_model: str | None = None,
        status: str = "complete",
        error_code: str | None = None,
        selected_event_id: int | None = None,
        context_domains: list[str] | None = None,
        cited_event_ids: list[int] | None = None,
        input_tokens: int | None = None,
        cached_input_tokens: int | None = None,
        output_tokens: int | None = None,
        thinking_tokens: int | None = None,
        duration_ms: int | None = None,
    ) -> dict[str, Any]:
        if role not in ("user", "assistant"):
            raise ValueError("Invalid message role")
        safe_content = redact_ceus_text(content, max_len=32_000)
        ts = now_iso()
        ts_ms = now_ms()
        domains_json = json.dumps(context_domains or []) if context_domains else None
        cited_json = json.dumps(cited_event_ids or []) if cited_event_ids else None
        with self.db.write() as conn:
            cur = conn.execute(
                """
                INSERT INTO ceus_messages (
                    conversation_id, role, content, model, actual_model, status, error_code,
                    selected_event_id, context_domains_json, cited_event_ids_json,
                    input_tokens, cached_input_tokens, output_tokens, thinking_tokens,
                    duration_ms, created_ts, created_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    validate_conversation_id(conversation_id),
                    role,
                    safe_content,
                    model,
                    actual_model,
                    status,
                    error_code,
                    int(selected_event_id) if selected_event_id else None,
                    domains_json,
                    cited_json,
                    input_tokens,
                    cached_input_tokens,
                    output_tokens,
                    thinking_tokens,
                    duration_ms,
                    ts,
                    ts_ms,
                ),
            )
            msg_id = int(cur.lastrowid)
        return self._format_message({
            "id": msg_id,
            "conversation_id": validate_conversation_id(conversation_id),
            "role": role,
            "content": safe_content,
            "model": model,
            "actual_model": actual_model,
            "status": status,
            "error_code": error_code,
            "selected_event_id": int(selected_event_id) if selected_event_id else None,
            "context_domains_json": domains_json,
            "cited_event_ids_json": cited_json,
            "input_tokens": input_tokens,
            "cached_input_tokens": cached_input_tokens,
            "output_tokens": output_tokens,
            "thinking_tokens": thinking_tokens,
            "duration_ms": duration_ms,
            "created_ts": ts,
            "created_ms": ts_ms,
        })

    @staticmethod
    def _format_message(row: dict[str, Any]) -> dict[str, Any]:
        domains: list[str] = []
        cited: list[int] = []
        if row.get("context_domains_json"):
            try:
                parsed = json.loads(row["context_domains_json"])
                if isinstance(parsed, list):
                    domains = [str(x) for x in parsed]
            except ValueError:
                pass
        if row.get("cited_event_ids_json"):
            try:
                parsed = json.loads(row["cited_event_ids_json"])
                if isinstance(parsed, list):
                    cited = [int(x) for x in parsed if isinstance(x, (int, str)) and str(x).isdigit()]
            except ValueError:
                pass
        return {
            "id": row["id"],
            "conversation_id": row["conversation_id"],
            "role": row["role"],
            "content": row["content"],
            "model": row["model"],
            "actual_model": row["actual_model"],
            "status": row["status"],
            "error_code": row["error_code"],
            "selected_event_id": row["selected_event_id"],
            "context_domains": domains,
            "cited_event_ids": cited,
            "input_tokens": row["input_tokens"],
            "cached_input_tokens": row["cached_input_tokens"],
            "output_tokens": row["output_tokens"],
            "thinking_tokens": row["thinking_tokens"],
            "duration_ms": row["duration_ms"],
            "created_ts": row["created_ts"],
            "created_ms": row["created_ms"],
        }

    def list_messages(self, limit: int = 120) -> list[dict[str, Any]]:
        safe_limit = max(1, min(MAX_MESSAGE_LIST, int(limit)))
        with self.db.read() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM (SELECT * FROM ceus_messages ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
                    (safe_limit,),
                )
            ]
        return [self._format_message(r) for r in rows]

    # --- Persistent bounded memory (owner notes & preferences) ---

    def list_memory(self) -> list[dict[str, Any]]:
        with self.db.read() as conn:
            rows = conn.execute(
                "SELECT id, content, category, created_ts, created_ms, updated_ts FROM ceus_memory ORDER BY id ASC"
            ).fetchall()
        return [dict(r) for r in rows]

    def add_memory(self, content: str, category: str = "note") -> dict[str, Any]:
        cat = category.strip().lower()
        if cat not in ("note", "preference"):
            cat = "note"
        cleaned = redact_ceus_text((content or "").replace("\x00", "").strip(), max_len=MAX_MEMORY_ITEM_CHARS)
        if not cleaned:
            raise ValueError("Memory note cannot be empty.")
        if len(cleaned) > MAX_MEMORY_ITEM_CHARS:
            raise ValueError(f"Memory note must be at most {MAX_MEMORY_ITEM_CHARS} characters.")
        existing = self.list_memory()
        if len(existing) >= MAX_MEMORY_ITEMS:
            raise ValueError(f"Memory limit reached ({MAX_MEMORY_ITEMS} notes). Delete an older note first.")
        total_chars = sum(len(m["content"]) for m in existing) + len(cleaned)
        if total_chars > MAX_MEMORY_TOTAL_CHARS:
            raise ValueError(f"Memory character budget exceeded ({MAX_MEMORY_TOTAL_CHARS} chars max).")
        ts = now_iso()
        ts_ms = now_ms()
        with self.db.write() as conn:
            cur = conn.execute(
                """
                INSERT INTO ceus_memory (content, category, created_ts, created_ms, updated_ts)
                VALUES (?, ?, ?, ?, ?)
                """,
                (cleaned, cat, ts, ts_ms, ts),
            )
            mem_id = int(cur.lastrowid)
        return {
            "id": mem_id,
            "content": cleaned,
            "category": cat,
            "created_ts": ts,
            "created_ms": ts_ms,
            "updated_ts": ts,
        }

    def update_memory(self, mem_id: int, content: str, category: str | None = None) -> dict[str, Any] | None:
        cleaned = redact_ceus_text((content or "").replace("\x00", "").strip(), max_len=MAX_MEMORY_ITEM_CHARS)
        if not cleaned:
            raise ValueError("Memory note cannot be empty.")
        existing = self.list_memory()
        target = next((m for m in existing if int(m["id"]) == int(mem_id)), None)
        if not target:
            return None
        cat = (category or target["category"]).strip().lower()
        if cat not in ("note", "preference"):
            cat = "note"
        other_chars = sum(len(m["content"]) for m in existing if int(m["id"]) != int(mem_id))
        if other_chars + len(cleaned) > MAX_MEMORY_TOTAL_CHARS:
            raise ValueError(f"Memory character budget exceeded ({MAX_MEMORY_TOTAL_CHARS} chars max).")
        ts = now_iso()
        with self.db.write() as conn:
            conn.execute(
                "UPDATE ceus_memory SET content = ?, category = ?, updated_ts = ? WHERE id = ?",
                (cleaned, cat, ts, int(mem_id)),
            )
        return {**target, "content": cleaned, "category": cat, "updated_ts": ts}

    def delete_memory(self, mem_id: int) -> bool:
        with self.db.write() as conn:
            cur = conn.execute("DELETE FROM ceus_memory WHERE id = ?", (int(mem_id),))
            return (cur.rowcount or 0) > 0

    def memory_budget(self) -> dict[str, int]:
        items = self.list_memory()
        return {
            "count": len(items),
            "max_count": MAX_MEMORY_ITEMS,
            "chars": sum(len(m["content"]) for m in items),
            "max_chars": MAX_MEMORY_TOTAL_CHARS,
            "max_item_chars": MAX_MEMORY_ITEM_CHARS,
        }

    # --- Alert inbox ---

    def list_alerts(self, *, status: str = "", include_dismissed: bool = False, limit: int = 80) -> list[dict[str, Any]]:
        where = ["1=1"]
        params: list[Any] = []
        if status in ("active", "recovered"):
            where.append("status = ?")
            params.append(status)
        if not include_dismissed:
            where.append("dismissed_at IS NULL")
        params.append(max(1, min(200, int(limit))))
        with self.db.read() as conn:
            rows = conn.execute(
                f"SELECT * FROM ceus_alerts WHERE {' AND '.join(where)} ORDER BY (status = 'active') DESC, (severity = 'critical') DESC, last_ms DESC LIMIT ?",
                params,
            ).fetchall()
        return [dict(r) for r in rows]

    def unread_alert_count(self) -> int:
        with self.db.read() as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS c FROM ceus_alerts WHERE dismissed_at IS NULL AND read_at IS NULL"
            ).fetchone()
        return int(row["c"] if row else 0)

    def dismiss_alert(self, alert_id: int) -> bool:
        ts = now_iso()
        with self.db.write() as conn:
            cur = conn.execute(
                "UPDATE ceus_alerts SET dismissed_at = ?, read_at = COALESCE(read_at, ?) WHERE id = ?",
                (ts, ts, int(alert_id)),
            )
            return (cur.rowcount or 0) > 0

    def dismiss_all_alerts(self) -> int:
        ts = now_iso()
        with self.db.write() as conn:
            cur = conn.execute(
                "UPDATE ceus_alerts SET dismissed_at = ?, read_at = COALESCE(read_at, ?) WHERE dismissed_at IS NULL",
                (ts, ts),
            )
            return int(cur.rowcount or 0)

    def mark_alert_read(self, alert_id: int) -> bool:
        ts = now_iso()
        with self.db.write() as conn:
            cur = conn.execute(
                "UPDATE ceus_alerts SET read_at = COALESCE(read_at, ?) WHERE id = ?",
                (ts, int(alert_id)),
            )
            return (cur.rowcount or 0) > 0

    def mark_all_alerts_read(self) -> int:
        ts = now_iso()
        with self.db.write() as conn:
            cur = conn.execute(
                "UPDATE ceus_alerts SET read_at = ? WHERE dismissed_at IS NULL AND read_at IS NULL",
                (ts,),
            )
            return int(cur.rowcount or 0)

    def get_alert(self, alert_id: int) -> dict[str, Any] | None:
        with self.db.read() as conn:
            row = conn.execute("SELECT * FROM ceus_alerts WHERE id = ?", (int(alert_id),)).fetchone()
        return dict(row) if row else None
