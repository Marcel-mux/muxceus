from __future__ import annotations

import json
import logging
from typing import Any

from backend.collectors.base import open_ro_sqlite, parse_ts_to_iso_ms, read_journal_since
from backend.config import EXTERNAL_SOURCES
from backend.db import Database
from backend.event_bus import EventBus
from backend.redaction import redact_text

log = logging.getLogger("muxceus.collectors.router9")


def collect_router9(db: Database, bus: EventBus) -> int:
    emitted = 0
    state_key = "collector:9router"
    st = db.get_state(state_key, {})
    initialized = bool(st.get("initialized"))
    last_id = int(st.get("last_usage_id") or 0)
    journal_cursor = st.get("journal_cursor")

    conn = open_ro_sqlite(EXTERNAL_SOURCES["router9_db"])
    if conn:
        try:
            # Map connectionId -> name (NEVER read data/secret/email/apiKey)
            conn_names: dict[str, str] = {}
            try:
                for row in conn.execute("SELECT id, name, provider FROM providerConnections"):
                    conn_names[str(row["id"])] = str(row["name"] or row["provider"] or row["id"][:8])
            except Exception:
                pass

            if not initialized:
                # Seed last 100 rows silently for analytics & Overview charts
                rows = conn.execute(
                    """
                    SELECT id, timestamp, provider, model, connectionId, endpoint, promptTokens, completionTokens, tokens, cost, status
                    FROM usageHistory
                    ORDER BY id DESC
                    LIMIT 100
                    """
                ).fetchall()
                rows = list(reversed(rows))
            else:
                rows = conn.execute(
                    """
                    SELECT id, timestamp, provider, model, connectionId, endpoint, promptTokens, completionTokens, tokens, cost, status
                    FROM usageHistory
                    WHERE id > ?
                    ORDER BY id ASC
                    LIMIT 200
                    """,
                    (last_id,),
                ).fetchall()

            for r in rows:
                rid = int(r["id"])
                if rid > last_id:
                    last_id = rid
                ts, ts_ms = parse_ts_to_iso_ms(r["timestamp"])
                status = str(r["status"] or "ok")
                prov = str(r["provider"] or "unknown")
                model = str(r["model"] or "unknown")
                conn_label = conn_names.get(str(r["connectionId"] or ""), "")
                cached_tok = 0
                if r["tokens"]:
                    try:
                        tok_obj = json.loads(r["tokens"])
                        if isinstance(tok_obj, dict):
                            cached_tok = int(tok_obj.get("cached_tokens") or 0)
                    except Exception:
                        pass
                prompt_tok = int(r["promptTokens"] or 0)
                uncached_in = max(0, prompt_tok - cached_tok)
                out_tok = int(r["completionTokens"] or 0)
                sev = "warning" if status.lower() not in ("ok", "success", "200") else "info"
                ev = {
                    "ts": ts,
                    "ts_ms": ts_ms,
                    "source": "9router",
                    "category": "model",
                    "action": "llm_request" if sev == "info" else "llm_error",
                    "severity": sev,
                    "actor": conn_label or f"9router:{prov}",
                    "provider": prov,
                    "model": model,
                    "gateway": "9router",
                    "confidence": "exact",
                    "status": status,
                    "input_tokens": uncached_in,
                    "cached_input_tokens": cached_tok,
                    "output_tokens": out_tok,
                    "cost_usd": float(r["cost"] or 0.0),
                    "summary": f"9Router {prov}/{model} ({status}) in={uncached_in} cached={cached_tok} out={out_tok}",
                    "details": {"endpoint": r["endpoint"], "connection": conn_label},
                    "dedup_key": f"9r:u:{rid}",
                }
                if bus.emit(ev, notify_discord=initialized) is not None:
                    emitted += 1
        except Exception as e:
            log.warning("9router sqlite error: %s", e)
        finally:
            conn.close()

    # Journal errors / restarts
    entries, new_cursor = read_journal_since("9router.service", cursor=journal_cursor, lines=25)
    for obj in entries:
        msg = str(obj.get("MESSAGE") or "").strip()
        if not msg:
            continue
        low = msg.lower()
        if any(k in low for k in ("error", "fail", "429", "401", "403", "timeout", "crash", "exception", "starting", "ready")):
            ts, ts_ms = parse_ts_to_iso_ms(int(obj.get("__REALTIME_TIMESTAMP", 0)) / 1e6 if obj.get("__REALTIME_TIMESTAMP") else None)
            sev = "warning" if any(k in low for k in ("error", "fail", "429", "401", "403", "timeout", "crash", "exception")) else "info"
            ev = {
                "ts": ts,
                "ts_ms": ts_ms,
                "source": "9router",
                "category": "gateway",
                "action": "gateway_error" if sev == "warning" else "gateway_log",
                "severity": sev,
                "actor": "9router.service",
                "gateway": "9router",
                "confidence": "exact",
                "summary": redact_text(msg, 300),
                "dedup_key": f"9r:j:{obj.get('__CURSOR', msg[:80])}",
            }
            if bus.emit(ev, notify_discord=initialized and sev == "warning") is not None:
                emitted += 1

    db.set_state(state_key, {"initialized": True, "last_usage_id": last_id, "journal_cursor": new_cursor})
    return emitted
