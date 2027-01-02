from __future__ import annotations

import json
import logging
import sqlite3
from typing import Any

from backend.collectors.base import open_ro_sqlite, parse_ts_to_iso_ms
from backend.config import EXTERNAL_SOURCES, WATCH_ROOT
from backend.db import Database
from backend.event_bus import EventBus
from backend.redaction import redact_text

log = logging.getLogger("muxceus.collectors.t3code")


def _model_column(conn: sqlite3.Connection) -> str:
    # Older T3 databases do not have the run payload. Read only the model name.
    if any(c[1] == "payload_json" for c in conn.execute("PRAGMA table_info(orchestration_v2_projection_runs)")):
        return """CASE WHEN json_valid(payload_json)
                      THEN CASE WHEN json_type(payload_json, '$.modelSelection.model') = 'text'
                                THEN json_extract(payload_json, '$.modelSelection.model') END END"""
    return "NULL"


def _model_name(value: Any) -> str | None:
    return redact_text(value.strip(), 120) if isinstance(value, str) and value.strip() else None


def enrich_t3_runs(events: list[dict[str, Any]]) -> None:
    """Resolve old run selections by exact run ID without rewriting historical events."""
    missing: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        if event["source"] != "t3code" or event["category"] != "agent":
            continue
        try:
            details = json.loads(event.get("details_json") or "{}")
        except (TypeError, ValueError):
            continue
        if not isinstance(details, dict) or "selected_model" in details:
            continue
        run_id = details.get("run_id")
        if isinstance(run_id, str) and run_id:
            missing.setdefault(run_id, []).append(event)
    if not missing:
        return
    conn = open_ro_sqlite(EXTERNAL_SOURCES["t3_db"])
    if not conn:
        return
    try:
        conn.execute("PRAGMA busy_timeout=100")
        marks = ",".join("?" for _ in missing)
        for row in conn.execute(
            f"SELECT run_id, {_model_column(conn)} AS model FROM orchestration_v2_projection_runs WHERE run_id IN ({marks})",
            tuple(missing),
        ):
            if model := _model_name(row["model"]):
                for event in missing[row["run_id"]]:
                    event["selected_model"] = model
    except sqlite3.Error:
        log.debug("T3 run model lookup unavailable", exc_info=True)
    finally:
        conn.close()


def collect_t3code(db: Database, bus: EventBus) -> int:
    conn = open_ro_sqlite(EXTERNAL_SOURCES["t3_db"])
    if not conn:
        return 0
    emitted = 0
    try:
        state_key = "collector:t3code"
        st = db.get_state(state_key, {})
        initialized = bool(st.get("initialized"))
        seen_runs: dict[str, str] = st.get("seen_runs", {})
        seen_devices: set[str] = set(st.get("seen_devices", []))

        # Map projects & threads for human-readable labels
        projects: dict[str, str] = {}
        try:
            for p in conn.execute("SELECT project_id, title, workspace_root FROM projection_projects"):
                pid = str(p["project_id"])
                title = str(p["title"] or "").strip()
                ws = str(p["workspace_root"] or "").strip()
                scratch_root = str(WATCH_ROOT / ".t3" / "scratch").rstrip("/")
                projects_root = str(WATCH_ROOT / "projects").rstrip("/")
                if ws.rstrip("/") == scratch_root or title.lower() == "no project":
                    projects[pid] = "t3-scratch"
                elif ws and ("/projects/" in ws or "/.t3/projects/" in ws) and ws.rstrip("/") != projects_root:
                    projects[pid] = ws.rstrip("/").rsplit("/", 1)[-1]
                elif title and not title.startswith("/"):
                    projects[pid] = title
                elif ws:
                    projects[pid] = ws.rstrip("/").rsplit("/", 1)[-1]
                else:
                    projects[pid] = pid
        except Exception:
            try:
                for p in conn.execute("SELECT id, title FROM projection_projects"):
                    projects[str(p["id"])] = str(p["title"] or p["id"])
            except Exception:
                pass

        threads: dict[str, dict[str, Any]] = {}
        try:
            for t in conn.execute(
                "SELECT thread_id, project_id, title, default_provider, provider_instance_id FROM orchestration_v2_projection_threads"
            ):
                threads[str(t["thread_id"])] = dict(t)
        except Exception:
            pass

        limit = 40 if not initialized else 60
        rows = conn.execute(
            f"""
            SELECT run_id, thread_id, ordinal, provider, provider_instance_id, status, requested_at, completed_at,
                   {_model_column(conn)} AS selected_model
            FROM orchestration_v2_projection_runs
            ORDER BY requested_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

        new_seen = dict(seen_runs)
        for r in reversed(rows):
            run_id = str(r["run_id"])
            status = str(r["status"] or "unknown")
            if seen_runs.get(run_id) == status:
                continue
            new_seen[run_id] = status
            th = threads.get(str(r["thread_id"]), {})
            proj_id = str(th.get("project_id") or "")
            proj_name = projects.get(proj_id) or (proj_id[:12] if proj_id else "t3-code")
            title = redact_text(str(th.get("title") or "Untitled thread"), 120)
            provider = str(r["provider_instance_id"] or r["provider"] or "unknown")
            # A run selection is not a usage record. Keep it out of model token aggregates.
            selected_model = _model_name(r["selected_model"])
            selection = f" · selected model {selected_model}" if selected_model else ""
            # Friendly agent bucket
            low_p = provider.lower()
            agent = "codex" if "codex" in low_p else ("antigravity" if "antigravity" in low_p or "agy" in low_p else "t3-agent")
            ts_raw = r["completed_at"] if status in ("completed", "failed", "cancelled", "interrupted") and r["completed_at"] else r["requested_at"]
            ts, ts_ms = parse_ts_to_iso_ms(ts_raw)
            duration_ms = None
            if r["requested_at"] and r["completed_at"]:
                _, s_ms = parse_ts_to_iso_ms(r["requested_at"])
                _, e_ms = parse_ts_to_iso_ms(r["completed_at"])
                if e_ms >= s_ms:
                    duration_ms = e_ms - s_ms

            sev = "warning" if status == "failed" else "info"
            gateway = "antigravity-t3" if agent == "antigravity" else ("codex-t3" if agent == "codex" else "t3code")
            ev = {
                "ts": ts,
                "ts_ms": ts_ms,
                "source": "t3code",
                "category": "agent",
                "action": f"run_{status}",
                "severity": sev,
                "actor": f"t3:{agent}",
                "agent": agent,
                "provider": provider,
                "gateway": gateway,
                "project": proj_name,
                "confidence": "exact",
                "status": status,
                "duration_ms": duration_ms,
                "summary": f"T3 Code run #{r['ordinal']} ({status}) on '{title}' [{provider}]{selection}",
                "details": {"run_id": run_id, "thread_id": str(r["thread_id"]), "title": title, "selected_model": selected_model},
                "dedup_key": f"t3:run:{run_id}:{status}",
            }
            if bus.emit(ev, notify_discord=initialized) is not None:
                emitted += 1

        # Auth connected devices
        try:
            for d in conn.execute("SELECT proof_key_thumbprint, client_json, approved_at FROM auth_connect_devices"):
                tp = str(d["proof_key_thumbprint"])
                if tp in seen_devices:
                    continue
                seen_devices.add(tp)
                label = tp[:12]
                try:
                    cobj = json.loads(d["client_json"] or "{}")
                    label = cobj.get("label") or cobj.get("deviceName") or cobj.get("platform") or label
                except Exception:
                    pass
                ts, ts_ms = parse_ts_to_iso_ms(d["approved_at"])
                ev = {
                    "ts": ts,
                    "ts_ms": ts_ms,
                    "source": "t3code",
                    "category": "network",
                    "action": "t3_device_connected",
                    "severity": "info",
                    "actor": "t3-auth",
                    "gateway": "t3code",
                    "device_name": redact_text(str(label), 80),
                    "confidence": "exact",
                    "summary": f"T3 Code connected device registered: {label}",
                    "details": {"thumbprint_prefix": tp[:12]},
                    "dedup_key": f"t3:dev:{tp[:24]}",
                }
                if bus.emit(ev, notify_discord=initialized) is not None:
                    emitted += 1
        except Exception:
            pass

        # Bound seen_runs size
        if len(new_seen) > 800:
            items = list(new_seen.items())[-500:]
            new_seen = dict(items)

        db.set_state(state_key, {"initialized": True, "seen_runs": new_seen, "seen_devices": sorted(seen_devices)[-200:]})
    except Exception as e:
        log.warning("t3code collector error: %s", e)
    finally:
        conn.close()
    return emitted
