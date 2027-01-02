from __future__ import annotations

import asyncio
import logging
from typing import Any

from backend.ceus_privacy import redact_ceus_text
from backend.ceus_store import CeusStore
from backend.db import Database, now_iso, now_ms
from backend.redaction import is_sensitive_path

log = logging.getLogger("muxceus.ceus_alerts")

_RECOVERY_ACTIONS = {"service_state_change"}
_ACTIVE_STATES = {"active", "running", "ok", "healthy"}
_DOWN_STATES = {"failed", "inactive", "deactivating", "error", "down"}
QUIET_REOPEN_MS = 3_600_000  # Reopen dismissed non-service incidents as fresh after 1h quiet.


class CeusAlertEngine:
    """Proactive deduplicated warning/critical/recovery inbox powered by EventBus + DB.

    Operates completely without AI calls or CLI worker availability.
    Delivers updates strictly to owner-only Ceus stream subscribers.
    """

    def __init__(self, db: Database, store: CeusStore):
        self.db = db
        self.store = store
        self._loop: asyncio.AbstractEventLoop | None = None
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    def _notify_subscribers(self, payload: dict[str, Any]) -> None:
        if not self._loop or self._loop.is_closed():
            return
        self._loop.call_soon_threadsafe(self._fanout, payload)

    def _fanout(self, payload: dict[str, Any]) -> None:
        dead: list[asyncio.Queue[dict[str, Any]]] = []
        for q in self._subscribers:
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except Exception:
                    dead.append(q)
        for q in dead:
            self._subscribers.discard(q)

    @staticmethod
    def _classify(ev: dict[str, Any]) -> tuple[str, str, str, str] | None:
        """Return (group_key, alert_severity, status, title) or None if not alert-worthy."""
        source = str(ev.get("source") or "system")
        gateway = str(ev.get("gateway") or "")
        # Never alert recursively on Ceus's own events.
        if source == "ceus" or gateway == "ceus":
            return None
        action = str(ev.get("action") or "event")
        if action == "ssh_healthcheck":
            return None
        severity = str(ev.get("severity") or "info").lower()
        status = str(ev.get("status") or "").lower()
        project = str(ev.get("project") or "")
        device_ip = str(ev.get("device_ip") or "")

        if action in _RECOVERY_ACTIONS:
            unit_key = gateway or source
            if status in _ACTIVE_STATES and severity not in ("warning", "critical"):
                return f"service:{unit_key}", "recovery", "recovered", f"{unit_key} recovered"
            if status in _DOWN_STATES or severity in ("warning", "critical"):
                sev = "critical" if (severity == "critical" or status in ("failed", "inactive")) else "warning"
                return f"service:{unit_key}", sev, "active", f"{unit_key} is {status or 'degraded'}"
            return None

        if severity not in ("warning", "critical"):
            return None

        if action == "service_restarted":
            unit_key = gateway or source
            return f"service_restart:{unit_key}", "warning", "active", f"{unit_key} restarted"
        if source == "fs-watcher" and ev.get("category") == "security":
            scope = project or "root"
            return f"sensitive:{scope}:{action}", severity, "active", f"Sensitive file change in {scope}"
        if action in ("login_failed", "blocked_dashboard_access"):
            scope = device_ip or "unknown"
            return f"security:{action}:{scope}", severity, "active", action.replace("_", " ").capitalize()

        scope = gateway or project or "global"
        return f"{source}:{action}:{scope}", severity, "active", f"{source} {action.replace('_', ' ')}"

    @staticmethod
    def _is_stale_event(existing: Any, ts_ms: int, ev_id: int | None) -> bool:
        """Return True if (ts_ms, ev_id) is earlier than or equal to the alert's latest processed event."""
        last_ms = int(existing["last_ms"] or 0)
        if ts_ms < last_ms:
            return True
        if ts_ms > last_ms:
            return False
        last_ev_id = existing["event_id"]
        if ev_id is None or last_ev_id is None:
            return True
        return ev_id <= int(last_ev_id)

    def handle_event(self, ev: dict[str, Any], *, broadcast: bool = True) -> dict[str, Any] | None:
        classified = self._classify(ev)
        if classified is None:
            return None
        group_key, alert_sev, target_status, title = classified
        raw_ev_id = ev.get("id")
        try:
            ev_id: int | None = int(raw_ev_id) if raw_ev_id is not None else None
        except (TypeError, ValueError):
            ev_id = None
        ts = str(ev.get("ts") or now_iso())
        ts_ms = int(ev.get("ts_ms") or now_ms())
        fp = ev.get("file_path")
        if fp and is_sensitive_path(fp):
            summary = f"Sensitive file event in {ev.get('project') or 'restricted'} (metadata only)."
        else:
            summary = redact_ceus_text(str(ev.get("summary") or title), max_len=400)

        with self.db.write() as conn:
            existing = conn.execute("SELECT * FROM ceus_alerts WHERE group_key = ?", (group_key,)).fetchone()
            # Reject earlier or equal (ts_ms, event_id) before any state mutation, including recovery.
            if existing is not None and self._is_stale_event(existing, ts_ms, ev_id):
                return None

            if target_status == "recovered":
                if not existing or existing["status"] != "active":
                    return None
                conn.execute(
                    """
                    UPDATE ceus_alerts
                    SET event_id = ?, severity = 'recovery', status = 'recovered',
                        title = ?, summary = ?, last_ts = ?, last_ms = ?,
                        dismissed_at = NULL, read_at = NULL
                    WHERE id = ?
                    """,
                    (ev_id, title, summary, ts, ts_ms, existing["id"]),
                )
                row = conn.execute("SELECT * FROM ceus_alerts WHERE id = ?", (existing["id"],)).fetchone()
                should_popup = True
            elif existing is None:
                cur = conn.execute(
                    """
                    INSERT INTO ceus_alerts (
                        event_id, group_key, severity, status, source, category, action,
                        title, summary, occurrences, first_ts, first_ms, last_ts, last_ms
                    ) VALUES (?, ?, ?, 'active', ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
                    """,
                    (
                        ev_id,
                        group_key,
                        alert_sev,
                        str(ev.get("source") or "system"),
                        str(ev.get("category") or "activity"),
                        str(ev.get("action") or "event"),
                        title,
                        summary,
                        ts,
                        ts_ms,
                        ts,
                        ts_ms,
                    ),
                )
                row = conn.execute("SELECT * FROM ceus_alerts WHERE id = ?", (int(cur.lastrowid),)).fetchone()
                should_popup = True
            else:
                was_recovered = existing["status"] == "recovered"
                is_service_group = group_key.startswith("service:")
                quiet_gap_ms = ts_ms - int(existing["last_ms"] or 0)
                quiet_reopen = bool(
                    not was_recovered
                    and not is_service_group
                    and existing["dismissed_at"] is not None
                    and quiet_gap_ms >= QUIET_REOPEN_MS
                )
                fresh_incident = was_recovered or quiet_reopen
                # Re-open dismissed incident on recovery transition, after a >=1h quiet gap (non-service), or on escalation to critical.
                escalated = (not fresh_incident) and existing["severity"] != "critical" and alert_sev == "critical"
                new_occ = 1 if fresh_incident else int(existing["occurrences"] or 1) + 1
                next_sev = (
                    alert_sev
                    if fresh_incident
                    else ("critical" if (existing["severity"] == "critical" or alert_sev == "critical") else alert_sev)
                )
                reopen = fresh_incident or escalated
                conn.execute(
                    """
                    UPDATE ceus_alerts
                    SET event_id = ?, severity = ?, status = 'active',
                        title = ?, summary = ?, occurrences = ?, last_ts = ?, last_ms = ?,
                        first_ts = CASE WHEN ? THEN ? ELSE first_ts END,
                        first_ms = CASE WHEN ? THEN ? ELSE first_ms END,
                        dismissed_at = CASE WHEN ? THEN NULL ELSE dismissed_at END,
                        read_at = CASE WHEN ? THEN NULL ELSE read_at END
                    WHERE id = ?
                    """,
                    (
                        ev_id,
                        next_sev,
                        title,
                        summary,
                        new_occ,
                        ts,
                        ts_ms,
                        int(fresh_incident),
                        ts,
                        int(fresh_incident),
                        ts_ms,
                        int(reopen),
                        int(reopen),
                        existing["id"],
                    ),
                )
                row = conn.execute("SELECT * FROM ceus_alerts WHERE id = ?", (existing["id"],)).fetchone()
                should_popup = reopen or existing["dismissed_at"] is None

        if not row:
            return None
        alert_dict = dict(row)
        if broadcast:
            self._notify_subscribers({
                "type": "alert",
                "popup": should_popup,
                "alert": alert_dict,
                "unread_count": self.store.unread_alert_count(),
            })
        return alert_dict

    def sync_recent_alerts(self, hours: int = 24) -> int:
        """Scan the most recent 500 qualifying events in ascending order so downtime alerts are captured."""
        cutoff = now_ms() - int(hours * 3_600_000)
        with self.db.read() as conn:
            rows = conn.execute(
                """
                SELECT * FROM (
                    SELECT * FROM events
                    WHERE ts_ms >= ?
                      AND (severity IN ('warning', 'critical') OR action = 'service_state_change')
                      AND action != 'ssh_healthcheck'
                      AND source != 'ceus' AND COALESCE(gateway, '') != 'ceus'
                    ORDER BY ts_ms DESC, id DESC LIMIT 500
                )
                ORDER BY ts_ms ASC, id ASC
                """,
                (cutoff,),
            ).fetchall()
        synced = 0
        for row in rows:
            if self.handle_event(dict(row), broadcast=False) is not None:
                synced += 1
        return synced
