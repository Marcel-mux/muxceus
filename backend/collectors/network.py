from __future__ import annotations

import json
import logging
import re
import subprocess
from typing import Any

from backend.auth import is_ip_allowed
from backend.collectors.base import parse_ts_to_iso_ms, read_journal_since, resolve_device_by_ip
from backend.config import HOST_LABEL, KNOWN_SELF_IPS, load_settings
from backend.controls import list_fail2ban_bans
from backend.db import Database, now_iso
from backend.event_bus import EventBus
from backend.redaction import redact_text

log = logging.getLogger("muxceus.collectors.network")

_RE_SSH_ACCEPTED = re.compile(r"Accepted\s+(\S+)\s+for\s+(\S+)\s+from\s+([0-9a-fA-F:.]+)\s+port\s+(\d+)")
_RE_SSH_FAILED = re.compile(r"Failed\s+(\S+)\s+for\s+(?:invalid user\s+)?(\S+)\s+from\s+([0-9a-fA-F:.]+)\s+port\s+(\d+)")
_RE_SSH_INVALID = re.compile(r"Invalid user\s+(\S+)\s+from\s+([0-9a-fA-F:.]+)(?:\s+port\s+(\d+))?")
_RE_SSH_CLOSED = re.compile(r"(?:Connection closed|Disconnected from|Connection reset)\s+(?:by\s+)?(?:(?:authenticating|invalid)\s+user\s+(\S+)\s+)?([0-9a-fA-F:.]+)(?:\s+port\s+(\d+))?")


def _upsert_device(db: Database, *, ip: str, hostname: str, dns_name: str, os_name: str, tags: list[str], online: bool, last_seen: str | None) -> bool:
    """Insert or update device in registry. Returns True if this is a brand-new unknown IP."""
    cfg = load_settings()
    is_owner = cfg.enforce_ip_allowlist and is_ip_allowed(ip, cfg)
    ts = now_iso()
    with db.write() as conn:
        existing = conn.execute("SELECT ip, is_online FROM device_registry WHERE ip = ?", (ip,)).fetchone()
        if not existing:
            conn.execute(
                """
                INSERT INTO device_registry (ip, hostname, dns_name, os, tags_json, is_online, is_owner, first_seen, last_seen)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (ip, hostname, dns_name, os_name, json.dumps(tags), int(online), int(is_owner), ts, last_seen),
            )
            return True
        conn.execute(
            """
            UPDATE device_registry
            SET hostname = ?, dns_name = ?, os = ?, tags_json = ?, is_online = ?, is_owner = ?, last_seen = COALESCE(?, last_seen)
            WHERE ip = ?
            """,
            (hostname, dns_name, os_name, json.dumps(tags), int(online), int(is_owner), last_seen, ip),
        )
        return False


def collect_network(db: Database, bus: EventBus) -> int:
    emitted = 0
    state_key = "collector:network"
    st = db.get_state(state_key, {})
    initialized = bool(st.get("initialized"))
    prev_online: dict[str, bool] = st.get("tailscale_online", {})
    prev_bans: set[str] = set(st.get("fail2ban_bans", []))
    ssh_cursor = st.get("ssh_cursor")

    # 1. Tailscale peers
    new_online: dict[str, bool] = {}
    try:
        out = subprocess.check_output(["tailscale", "status", "--json"], text=True, timeout=6)
        data = json.loads(out)
        self_node = data.get("Self") or {}
        for ip in self_node.get("TailscaleIPs") or []:
            if ":" not in ip:
                _upsert_device(
                    db,
                    ip=ip,
                    hostname=str(self_node.get("HostName") or HOST_LABEL),
                    dns_name=str(self_node.get("DNSName") or "").rstrip("."),
                    os_name=str(self_node.get("OS") or "linux"),
                    tags=list(self_node.get("Tags") or []),
                    online=True,
                    last_seen=now_iso(),
                )
        for peer in (data.get("Peer") or {}).values():
            ips = [x for x in (peer.get("TailscaleIPs") or []) if ":" not in x]
            if not ips:
                continue
            ip = ips[0]
            host = str(peer.get("HostName") or ip)
            dns = str(peer.get("DNSName") or "").rstrip(".")
            os_name = str(peer.get("OS") or "")
            tags = list(peer.get("Tags") or [])
            online = bool(peer.get("Online"))
            last_seen = peer.get("LastSeen")
            is_new = _upsert_device(db, ip=ip, hostname=host, dns_name=dns, os_name=os_name, tags=tags, online=online, last_seen=last_seen)
            new_online[ip] = online
            if initialized and is_new:
                ev = {
                    "ts": now_iso(),
                    "ts_ms": parse_ts_to_iso_ms(None)[1],
                    "source": "tailscale",
                    "category": "security",
                    "action": "new_tailscale_device",
                    "severity": "warning",
                    "actor": host,
                    "device_name": host,
                    "device_ip": ip,
                    "confidence": "exact",
                    "summary": f"New Tailscale peer discovered: {host} ({ip}, tags={tags})",
                    "details": {"dns": dns, "os": os_name, "tags": tags},
                    "dedup_key": f"ts:new:{ip}",
                }
                if bus.emit(ev, notify_discord=True) is not None:
                    emitted += 1
            elif initialized and ip in prev_online and prev_online[ip] != online:
                status_word = "online" if online else "offline"
                ev = {
                    "ts": now_iso(),
                    "ts_ms": parse_ts_to_iso_ms(None)[1],
                    "source": "tailscale",
                    "category": "network",
                    "action": f"device_{status_word}",
                    "severity": "info",
                    "actor": host,
                    "device_name": host,
                    "device_ip": ip,
                    "confidence": "exact",
                    "summary": f"Tailscale device {host} ({ip}) is now {status_word}",
                    "details": {"tags": tags, "noise": True},
                    "dedup_key": f"ts:state:{ip}:{status_word}:{parse_ts_to_iso_ms(None)[1] // 60000}",
                }
                if bus.emit(ev, notify_discord=False) is not None:
                    emitted += 1
    except Exception as e:
        log.debug("tailscale status err: %s", e)

    # 2. Fail2ban bans
    f2b = list_fail2ban_bans()
    cur_bans: set[str] = set()
    if f2b.get("available"):
        for j in f2b.get("jails", []):
            jname = j["jail"]
            for ip in j["banned_ips"]:
                key = f"{jname}:{ip}"
                cur_bans.add(key)
                if initialized and key not in prev_bans:
                    dev = resolve_device_by_ip(db, ip) or ip
                    ev = {
                        "ts": now_iso(),
                        "ts_ms": parse_ts_to_iso_ms(None)[1],
                        "source": "fail2ban",
                        "category": "security",
                        "action": "ip_banned",
                        "severity": "warning",
                        "actor": "fail2ban",
                        "device_name": dev,
                        "device_ip": ip,
                        "confidence": "exact",
                        "summary": f"fail2ban banned {ip} ({dev}) in jail '{jname}'",
                        "details": {"jail": jname},
                        "dedup_key": f"f2b:ban:{jname}:{ip}:{parse_ts_to_iso_ms(None)[1] // 60000}",
                    }
                    if bus.emit(ev, notify_discord=True) is not None:
                        emitted += 1

    # 3. SSH journal
    entries, new_ssh_cursor = read_journal_since("ssh", cursor=ssh_cursor, lines=50)
    for obj in entries:
        msg = str(obj.get("MESSAGE") or "").strip()
        if not msg:
            continue
        ts, ts_ms = parse_ts_to_iso_ms(int(obj.get("__REALTIME_TIMESTAMP", 0)) / 1e6 if obj.get("__REALTIME_TIMESTAMP") else None)
        cursor_id = str(obj.get("__CURSOR") or f"{ts_ms}:{msg[:40]}")

        m = _RE_SSH_ACCEPTED.search(msg)
        if m:
            method, user, ip, port = m.groups()
            dev = resolve_device_by_ip(db, ip) or ip
            cfg = load_settings()
            is_owner = cfg.enforce_ip_allowlist and is_ip_allowed(ip, cfg)
            sev = "info" if is_owner else "warning"
            ev = {
                "ts": ts,
                "ts_ms": ts_ms,
                "source": "ssh",
                "category": "network" if is_owner else "security",
                "action": "ssh_login_accepted",
                "severity": sev,
                "actor": user,
                "device_name": dev,
                "device_ip": ip,
                "confidence": "exact",
                "summary": f"SSH accepted ({method}) user={user} from {dev} ({ip}:{port})",
                "details": {"method": method, "port": port, "is_owner_ip": is_owner},
                "dedup_key": f"ssh:acc:{cursor_id}",
            }
            if bus.emit(ev, notify_discord=initialized) is not None:
                emitted += 1
            with db.write() as conn:
                conn.execute("UPDATE device_registry SET last_event_ts = ? WHERE ip = ?", (ts, ip))
            continue

        m = _RE_SSH_FAILED.search(msg)
        if m:
            method, user, ip, port = m.groups()
            dev = resolve_device_by_ip(db, ip) or ip
            ev = {
                "ts": ts,
                "ts_ms": ts_ms,
                "source": "ssh",
                "category": "security",
                "action": "ssh_login_failed",
                "severity": "warning",
                "actor": user,
                "device_name": dev,
                "device_ip": ip,
                "confidence": "exact",
                "summary": f"SSH failed ({method}) user={user} from {dev} ({ip}:{port})",
                "dedup_key": f"ssh:fail:{cursor_id}",
            }
            if bus.emit(ev, notify_discord=initialized) is not None:
                emitted += 1
            continue

        m = _RE_SSH_INVALID.search(msg)
        if m:
            user, ip, port = m.groups()
            dev = resolve_device_by_ip(db, ip) or ip
            ev = {
                "ts": ts,
                "ts_ms": ts_ms,
                "source": "ssh",
                "category": "security",
                "action": "ssh_invalid_user",
                "severity": "warning",
                "actor": user,
                "device_name": dev,
                "device_ip": ip,
                "confidence": "exact",
                "summary": f"SSH invalid user '{user}' from {dev} ({ip})",
                "dedup_key": f"ssh:inv:{cursor_id}",
            }
            if bus.emit(ev, notify_discord=initialized) is not None:
                emitted += 1
            continue

        m = _RE_SSH_CLOSED.search(msg)
        if m:
            user, ip, port = m.groups()
            is_self = ip in KNOWN_SELF_IPS
            dev = resolve_device_by_ip(db, ip) or ip
            if is_self:
                ev = {
                    "ts": ts,
                    "ts_ms": ts_ms,
                    "source": "ssh",
                    "category": "network",
                    "action": "ssh_healthcheck",
                    "severity": "debug",
                    "actor": user or "self-probe",
                    "device_name": dev,
                    "device_ip": ip,
                    "confidence": "exact",
                    "summary": f"Local SSH probe closed from {dev} ({ip})",
                    "details": {"noise": True},
                    "dedup_key": f"ssh:hc:{cursor_id}",
                }
                if bus.emit(ev, notify_discord=False) is not None:
                    emitted += 1
            else:
                is_ts = ip.startswith("100.") or ip.startswith("fd7a:")
                ev = {
                    "ts": ts,
                    "ts_ms": ts_ms,
                    "source": "ssh",
                    "category": "security" if is_ts else "network",
                    "action": "ssh_probe" if is_ts else "ssh_closed",
                    "severity": "warning" if is_ts else "debug",
                    "actor": user or "unknown",
                    "device_name": dev,
                    "device_ip": ip,
                    "confidence": "exact",
                    "summary": f"SSH connection closed/probe from {dev} ({ip}:{port or '?'})",
                    "details": {"noise": not is_ts},
                    "dedup_key": f"ssh:cl:{cursor_id}",
                }
                if bus.emit(ev, notify_discord=initialized and is_ts) is not None:
                    emitted += 1

    db.set_state(
        state_key,
        {
            "initialized": True,
            "tailscale_online": new_online or prev_online,
            "fail2ban_bans": sorted(cur_bans),
            "ssh_cursor": new_ssh_cursor,
        },
    )
    return emitted
