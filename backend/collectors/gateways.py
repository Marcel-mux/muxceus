from __future__ import annotations

import logging
import socket
import time
from typing import Any

from backend.collectors.base import parse_ts_to_iso_ms, read_journal_since
from backend.config import (
    JOURNAL_UNITS,
    MONITORED_PORTS,
    RESTARTABLE_SYSTEM_UNITS,
    RESTARTABLE_USER_UNITS,
)
from backend.controls import _run as run_ctl
from backend.db import Database, now_iso, now_ms
from backend.event_bus import EventBus
from backend.redaction import redact_text

log = logging.getLogger("muxceus.collectors.gateways")


def _probe_tcp(port: int, timeout: float = 0.35) -> tuple[bool, float | None]:
    t0 = time.perf_counter()
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return True, ms
    except OSError:
        return False, None


def collect_gateways(db: Database, bus: EventBus) -> int:
    emitted = 0
    state_key = "collector:gateways"
    st = db.get_state(state_key, {})
    initialized = bool(st.get("initialized"))
    prev_units: dict[str, dict[str, Any]] = st.get("units", {})
    cursors: dict[str, str | None] = st.get("cursors", {})

    new_units: dict[str, dict[str, Any]] = {}
    ts = now_iso()
    ts_ms = now_ms()

    for scope, units in (("system", RESTARTABLE_SYSTEM_UNITS), ("user", RESTARTABLE_USER_UNITS)):
        for unit in units:
            cmd = ["systemctl"] + (["--user"] if scope == "user" else []) + [
                "show", unit, "-p", "ActiveState", "-p", "SubState", "-p", "MainPID", "-p", "MemoryCurrent"
            ]
            active_state = "unknown"
            sub_state = ""
            pid = 0
            mem_bytes = 0
            try:
                res = run_ctl(cmd, user_scope=(scope == "user"), timeout=5)
                kv = dict(ln.split("=", 1) for ln in res.stdout.splitlines() if "=" in ln)
                active_state = kv.get("ActiveState", "unknown")
                sub_state = kv.get("SubState", "")
                pid = int(kv["MainPID"]) if kv.get("MainPID", "").isdigit() else 0
                mem_bytes = int(kv["MemoryCurrent"]) if kv.get("MemoryCurrent", "").isdigit() else 0
            except Exception as e:
                sub_state = str(e)[:60]

            port = MONITORED_PORTS.get(unit)
            port_open, latency_ms = _probe_tcp(port) if port else (False, None)

            with db.write() as conn:
                conn.execute(
                    """
                    INSERT INTO gateway_samples (ts, ts_ms, unit, scope, active_state, sub_state, pid, mem_bytes, listen_port, port_open, latency_ms, error_count)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                    """,
                    (ts, ts_ms, unit, scope, active_state, sub_state, pid, mem_bytes, port, int(port_open), latency_ms),
                )

            new_units[unit] = {"active_state": active_state, "pid": pid}
            old = prev_units.get(unit)
            if initialized and old:
                if old.get("active_state") != active_state:
                    sev = "critical" if active_state in ("failed", "inactive") else "info"
                    ev = {
                        "ts": ts,
                        "ts_ms": ts_ms,
                        "source": unit.replace(".service", ""),
                        "category": "gateway",
                        "action": "service_state_change",
                        "severity": sev,
                        "actor": "systemd",
                        "gateway": unit.replace(".service", ""),
                        "confidence": "exact",
                        "status": active_state,
                        "summary": f"Service {unit} changed state: {old.get('active_state')} -> {active_state}",
                        "dedup_key": f"gw:st:{unit}:{ts_ms}:{active_state}",
                    }
                    if bus.emit(ev, notify_discord=True) is not None:
                        emitted += 1
                elif old.get("pid") and pid and old.get("pid") != pid:
                    ev = {
                        "ts": ts,
                        "ts_ms": ts_ms,
                        "source": unit.replace(".service", ""),
                        "category": "gateway",
                        "action": "service_restarted",
                        "severity": "warning",
                        "actor": "systemd",
                        "gateway": unit.replace(".service", ""),
                        "confidence": "exact",
                        "status": active_state,
                        "summary": f"Service {unit} restarted (PID {old.get('pid')} -> {pid})",
                        "dedup_key": f"gw:pid:{unit}:{pid}:{ts_ms}",
                    }
                    if bus.emit(ev, notify_discord=True) is not None:
                        emitted += 1

    # Journal scan for other gateways
    new_cursors = dict(cursors)
    for unit, src_name, agent_name in JOURNAL_UNITS:
        entries, cur = read_journal_since(unit, cursor=cursors.get(unit), lines=20)
        new_cursors[unit] = cur
        for obj in entries:
            msg = str(obj.get("MESSAGE") or "").strip()
            if not msg:
                continue
            low = msg.lower()
            # Filter noisy heartbeats
            if "shard id none has sent the resume" in low or "shard id none has successfully resumed" in low:
                continue
            is_err = any(k in low for k in ("error", "traceback", "exception", "failed", "crash", "disconnect", "429", "401", "403"))
            is_notable = is_err or any(k in low for k in ("started", "listening", "connected", "ready", "shutdown", "stopping"))
            if not is_notable:
                continue
            j_ts, j_ms = parse_ts_to_iso_ms(int(obj.get("__REALTIME_TIMESTAMP", 0)) / 1e6 if obj.get("__REALTIME_TIMESTAMP") else None)
            sev = "warning" if is_err else "info"
            ev = {
                "ts": j_ts,
                "ts_ms": j_ms,
                "source": src_name,
                "category": "gateway",
                "action": "gateway_error" if is_err else "gateway_log",
                "severity": sev,
                "actor": unit,
                "agent": agent_name,
                "gateway": src_name,
                "confidence": "exact",
                "summary": redact_text(msg, 300),
                "dedup_key": f"gwj:{src_name}:{obj.get('__CURSOR', msg[:60])}",
            }
            if bus.emit(ev, notify_discord=initialized and is_err) is not None:
                emitted += 1

    db.set_state(state_key, {"initialized": True, "units": new_units, "cursors": new_cursors})
    return emitted
