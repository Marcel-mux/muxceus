from __future__ import annotations

import json
import logging
import re
from urllib.parse import unquote, urlparse

from backend.collectors.base import open_ro_sqlite, parse_ts_to_iso_ms
from backend.config import EXTERNAL_SOURCES
from backend.db import Database
from backend.event_bus import EventBus
from backend.redaction import infer_project_from_path, redact_text

log = logging.getLogger("muxceus.collectors.antigravity")

_NS_FRAC_RE = re.compile(r"(\.\d{6})\d+")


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


def collect_antigravity(db: Database, bus: EventBus) -> int:
    """Collect Antigravity Desktop/CLI session metadata without duplicating T3 usage totals."""
    conn = open_ro_sqlite(EXTERNAL_SOURCES["antigravity_summaries_db"])
    if not conn:
        return 0
    emitted = 0
    try:
        state_key = "collector:antigravity"
        st = db.get_state(state_key, {})
        initialized = bool(st.get("initialized"))
        seen: dict[str, int] = st.get("seen_steps", {})

        limit = 30 if not initialized else 60
        rows = conn.execute(
            """
            SELECT conversation_id, title, preview, step_count, last_modified_time,
                   workspace_uris, status, agent_name, non_top_level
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
                "gateway": "antigravity",
                "project": proj,
                "confidence": "exact",
                "status": status,
                "summary": f"{label} session '{title}' [{proj}] steps={steps}",
                "details": {
                    "conversation_id": cid,
                    "title": title,
                    "step_count": steps,
                    "non_top_level": bool(r["non_top_level"]),
                },
                "dedup_key": f"ag:conv:{cid}:{steps}",
            }
            if bus.emit(ev, notify_discord=initialized and not bool(r["non_top_level"])) is not None:
                emitted += 1

        if len(new_seen) > 500:
            new_seen = dict(list(new_seen.items())[-400:])
        db.set_state(state_key, {"initialized": True, "seen_steps": new_seen})
    except Exception as e:
        log.warning("antigravity summaries collector error: %s", e)
    finally:
        conn.close()
    return emitted
