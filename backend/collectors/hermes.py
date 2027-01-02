from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from backend.collectors.base import open_ro_sqlite, parse_ts_to_iso_ms, resolve_device_by_ip
from backend.config import EXTERNAL_SOURCES
from backend.db import Database
from backend.event_bus import EventBus
from backend.redaction import infer_project_from_path, redact_text

log = logging.getLogger("muxceus.collectors.hermes")


def collect_hermes(db: Database, bus: EventBus) -> int:
    emitted = 0
    state_key = "collector:hermes"
    st = db.get_state(state_key, {})
    initialized = bool(st.get("initialized"))
    last_activity: dict[str, float] = st.get("sessions", {})
    auth_offset = int(st.get("auth_offset") or 0)
    err_offset = int(st.get("err_offset") or 0)

    conn = open_ro_sqlite(EXTERNAL_SOURCES["hermes_db"])
    if conn:
        try:
            rows = conn.execute(
                """
                SELECT id, source, chat_type, display_name, model, billing_provider,
                       started_at, last_activity_at, message_count, tool_call_count,
                       input_tokens, cache_read_tokens, output_tokens, estimated_cost_usd, actual_cost_usd, cwd, title
                FROM sessions
                ORDER BY last_activity_at DESC
                LIMIT 35
                """
            ).fetchall()
            new_map = dict(last_activity)
            for r in reversed(rows):
                sid = str(r["id"])
                la = float(r["last_activity_at"] or 0.0)
                if sid in last_activity and abs(la - float(last_activity[sid])) < 1.0:
                    continue
                new_map[sid] = la
                ts, ts_ms = parse_ts_to_iso_ms(la or r["started_at"])
                src_plat = str(r["source"] or "hermes")
                title = redact_text(str(r["title"] or r["display_name"] or sid), 100)
                cwd = str(r["cwd"] or "")
                proj = infer_project_from_path(cwd) if cwd else "hermes"
                ev = {
                    "ts": ts,
                    "ts_ms": ts_ms,
                    "source": "hermes",
                    "category": "agent",
                    "action": "session_activity",
                    "severity": "info",
                    "actor": f"hermes:{src_plat}",
                    "agent": "hermes",
                    "provider": str(r["billing_provider"] or ""),
                    "model": str(r["model"] or ""),
                    "gateway": f"hermes-{src_plat}",
                    "project": proj,
                    "confidence": "exact",
                    "input_tokens": int(r["input_tokens"] or 0),
                    "cached_input_tokens": int(r["cache_read_tokens"] or 0),
                    "output_tokens": int(r["output_tokens"] or 0),
                    "cost_usd": float(r["actual_cost_usd"] if r["actual_cost_usd"] is not None else (r["estimated_cost_usd"] or 0.0)),
                    "summary": f"Hermes ({src_plat}) session '{title}' [{r['model'] or '?'}] msgs={r['message_count']} tools={r['tool_call_count']}",
                    "details": {"title": title, "session_id": sid, "display_name": r["display_name"], "cwd": cwd},
                    "dedup_key": f"hermes:s:{sid}:{int(la)}",
                }
                if bus.emit(ev, notify_discord=initialized) is not None:
                    emitted += 1
            if len(new_map) > 500:
                new_map = dict(sorted(new_map.items(), key=lambda kv: kv[1])[-300:])
            last_activity = new_map
        except Exception as e:
            log.warning("hermes state.db error: %s", e)
        finally:
            conn.close()

    # Dashboard auth log — real Tailscale device IP tracking!
    auth_log: Path = EXTERNAL_SOURCES["hermes_auth_log"]
    if auth_log.exists():
        try:
            size = auth_log.stat().st_size
            if auth_offset > size:
                auth_offset = 0
            if not initialized and auth_offset == 0 and size > 16384:
                auth_offset = max(0, size - 16384)
            with auth_log.open("rb") as f:
                f.seek(auth_offset)
                if not initialized and auth_offset > 0:
                    f.readline()  # align to full line
                while True:
                    raw_ln = f.readline()
                    if not raw_ln:
                        break
                    ln = raw_ln.decode("utf-8", errors="replace").strip()
                    if not ln:
                        continue
                    try:
                        obj = json.loads(ln)
                    except Exception:
                        continue
                    ev_name = str(obj.get("event") or "auth")
                    ip = str(obj.get("ip") or "")
                    uid = str(obj.get("user_id") or "unknown")
                    ts, ts_ms = parse_ts_to_iso_ms(obj.get("ts"))
                    dev = resolve_device_by_ip(db, ip) or ip
                    is_fail = "fail" in ev_name.lower() or "deny" in ev_name.lower() or "invalid" in ev_name.lower()
                    # ws_ticket_minted/refresh_success are low-noise operational records
                    is_login = "login" in ev_name.lower() or is_fail
                    sev = "warning" if is_fail else "info"
                    ev = {
                        "ts": ts,
                        "ts_ms": ts_ms,
                        "source": "hermes",
                        "category": "network",
                        "action": f"dashboard_{ev_name}",
                        "severity": sev,
                        "actor": uid,
                        "gateway": "hermes-dashboard",
                        "device_name": dev,
                        "device_ip": ip,
                        "confidence": "exact",
                        "summary": f"Hermes dashboard {ev_name} by {uid} from {dev} ({ip})",
                        "details": {"noise": not is_login},
                        "dedup_key": f"hermes:auth:{ts}:{ev_name}:{ip}:{uid}",
                    }
                    if bus.emit(ev, notify_discord=initialized and is_login) is not None:
                        emitted += 1
                auth_offset = f.tell()
        except Exception as e:
            log.warning("hermes auth log error: %s", e)

    # Errors log (filter out repetitive config-precedence warning spam)
    err_log: Path = EXTERNAL_SOURCES["hermes_errors_log"]
    if err_log.exists():
        try:
            size = err_log.stat().st_size
            if err_offset > size:
                err_offset = 0
            if not initialized:
                err_offset = size  # start live from tail
            else:
                with err_log.open("rb") as f:
                    f.seek(err_offset)
                    while True:
                        raw_ln = f.readline()
                        if not raw_ln:
                            break
                        ln = raw_ln.decode("utf-8", errors="replace").strip()
                        if not ln:
                            continue
                        if "free_response_channels set in both" in ln or "no_thread_channels set in both" in ln:
                            continue
                        if "ERROR" in ln or "CRITICAL" in ln or "Traceback" in ln:
                            ts, ts_ms = parse_ts_to_iso_ms(None)
                            digest = hashlib.sha256(ln.encode("utf-8", errors="replace")).hexdigest()[:12]
                            ev = {
                                "ts": ts,
                                "ts_ms": ts_ms,
                                "source": "hermes",
                                "category": "gateway",
                                "action": "hermes_error",
                                "severity": "warning",
                                "actor": "hermes-gateway",
                                "agent": "hermes",
                                "gateway": "hermes-gateway",
                                "confidence": "exact",
                                "summary": redact_text(ln, 300),
                                "dedup_key": f"hermes:err:{ts_ms}:{digest}",
                            }
                            if bus.emit(ev, notify_discord=True) is not None:
                                emitted += 1
                    err_offset = f.tell()
        except Exception as e:
            log.warning("hermes errors.log error: %s", e)

    db.set_state(state_key, {"initialized": True, "sessions": last_activity, "auth_offset": auth_offset, "err_offset": err_offset})
    return emitted
