from __future__ import annotations

import ipaddress
import os
import re
import signal
import subprocess
from pathlib import Path
from typing import Any

from backend.config import (
    KNOWN_SELF_IPS,
    PROTECTED_PROCESS_NAMES,
    RESTARTABLE_SYSTEM_UNITS,
    RESTARTABLE_USER_UNITS,
    load_settings,
)
from backend.db import Database, now_iso, now_ms
from backend.event_bus import EventBus
from backend.snapshots import execute_rollback

_SAFE_IP_RE = re.compile(r"^[0-9a-fA-F:.]+$")
_SAFE_JAIL_RE = re.compile(r"^[a-zA-Z0-9_.\-]+$")


def user_systemctl_env() -> dict[str, str]:
    env = dict(os.environ)
    uid = os.getuid()
    runtime_dir = f"/run/user/{uid}"
    env.setdefault("XDG_RUNTIME_DIR", runtime_dir)
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path={runtime_dir}/bus")
    return env


def _run(cmd: list[str], *, user_scope: bool = False, timeout: int = 15) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=user_systemctl_env() if user_scope else None,
    )


def get_own_ancestor_pids() -> set[int]:
    pids: set[int] = {os.getpid(), os.getppid(), 1}
    cur = os.getpid()
    for _ in range(8):
        stat_p = Path(f"/proc/{cur}/stat")
        if not stat_p.exists():
            break
        try:
            txt = stat_p.read_text(encoding="utf-8", errors="ignore")
            rparen = txt.rfind(")")
            fields = txt[rparen + 2:].split()
            ppid = int(fields[1])
            if ppid <= 1 or ppid in pids:
                break
            pids.add(ppid)
            cur = ppid
        except Exception:
            break
    return pids


def _normalize_ip_opt(raw: str) -> str | None:
    try:
        ip = ipaddress.ip_address(raw.strip())
        return str(ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped else ip)
    except ValueError:
        return None


def _is_protected_ip(ip_str: str) -> tuple[bool, str]:
    norm = _normalize_ip_opt(ip_str)
    if norm is None:
        return True, "Invalid IP address"
    ip = ipaddress.ip_address(norm)
    self_ips = {_normalize_ip_opt(x) for x in KNOWN_SELF_IPS}
    if ip.is_loopback or ip.is_unspecified or norm in self_ips:
        return True, "Loopback or host self IP cannot be banned"
    cfg = load_settings()
    allowed = {_normalize_ip_opt(str(x)) for x in cfg.allowed_tailscale_ips}
    if norm in allowed:
        return True, "IP is in owner allowlist denylist"
    return False, ""


def list_restartable_units() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for scope, units in (("system", RESTARTABLE_SYSTEM_UNITS), ("user", RESTARTABLE_USER_UNITS)):
        for unit in units:
            cmd = ["systemctl"] + (["--user"] if scope == "user" else []) + [
                "show", unit, "-p", "ActiveState", "-p", "SubState", "-p", "MainPID", "-p", "MemoryCurrent", "-p", "ActiveEnterTimestamp"
            ]
            try:
                res = _run(cmd, user_scope=(scope == "user"), timeout=5)
                kv = dict(ln.split("=", 1) for ln in res.stdout.splitlines() if "=" in ln)
                mem = kv.get("MemoryCurrent", "")
                mem_i = int(mem) if mem.isdigit() else 0
                pid = int(kv["MainPID"]) if kv.get("MainPID", "").isdigit() else 0
                out.append({
                    "unit": unit,
                    "scope": scope,
                    "active_state": kv.get("ActiveState", "unknown"),
                    "sub_state": kv.get("SubState", ""),
                    "pid": pid,
                    "mem_bytes": mem_i,
                    "active_since": kv.get("ActiveEnterTimestamp", ""),
                    "allowlisted": True,
                })
            except Exception as e:
                out.append({"unit": unit, "scope": scope, "active_state": "error", "sub_state": str(e), "pid": 0, "mem_bytes": 0, "allowlisted": True})
    return out


def list_processes(limit: int = 80) -> list[dict[str, Any]]:
    protected_pids = get_own_ancestor_pids()
    res = _run(["ps", "-eo", "pid,ppid,user,%cpu,%mem,rss,etime,comm,args", "--sort=-rss"], timeout=5)
    procs: list[dict[str, Any]] = []
    for line in res.stdout.splitlines()[1:]:
        parts = line.split(None, 8)
        if len(parts) < 9:
            continue
        try:
            pid = int(parts[0])
            ppid = int(parts[1])
            user = parts[2]
            cpu = float(parts[3])
            mem_pct = float(parts[4])
            rss_kb = int(parts[5])
            etime = parts[6]
            comm = parts[7]
            args = parts[8]
        except ValueError:
            continue
        # Hide kernel threads & noise
        if ppid == 2 or pid == 2:
            continue
        is_protected = pid in protected_pids or comm in PROTECTED_PROCESS_NAMES or "muxceus" in args
        reason = "protected pid/daemon" if is_protected else ""
        procs.append({
            "pid": pid,
            "ppid": ppid,
            "user": user,
            "cpu_pct": cpu,
            "mem_pct": mem_pct,
            "rss_bytes": rss_kb * 1024,
            "etime": etime,
            "comm": comm,
            "cmd": args[:180],
            "protected": is_protected,
            "protected_reason": reason,
        })
        if len(procs) >= limit:
            break
    return procs


def list_fail2ban_bans() -> dict[str, Any]:
    try:
        res = _run(["fail2ban-client", "status"], timeout=5)
        if res.returncode != 0:
            return {"available": False, "jails": [], "error": res.stderr.strip()}
        jails: list[dict[str, Any]] = []
        m = re.search(r"Jail list:\s*(.+)", res.stdout)
        names = [x.strip() for x in m.group(1).split(",") if x.strip()] if m else []
        for jail in names:
            jr = _run(["fail2ban-client", "status", jail], timeout=5)
            banned_match = re.search(r"Banned IP list:\s*(.*)", jr.stdout)
            cur_failed_m = re.search(r"Currently failed:\s*(\d+)", jr.stdout)
            tot_banned_m = re.search(r"Total banned:\s*(\d+)", jr.stdout)
            ips = [x.strip() for x in banned_match.group(1).split() if x.strip()] if banned_match else []
            jails.append({
                "jail": jail,
                "currently_failed": int(cur_failed_m.group(1)) if cur_failed_m else 0,
                "total_banned": int(tot_banned_m.group(1)) if tot_banned_m else 0,
                "banned_ips": ips,
            })
        return {"available": True, "jails": jails}
    except Exception as e:
        return {"available": False, "jails": [], "error": str(e)}


class ControlPlane:
    def __init__(self, db: Database, bus: EventBus):
        self.db = db
        self.bus = bus

    def _audit_and_emit(
        self,
        *,
        user_id: str,
        client_ip: str,
        device_name: str | None,
        action_type: str,
        target: str,
        params: dict[str, Any] | None,
        ok: bool,
        detail: str,
    ) -> dict[str, Any]:
        result = "ok" if ok else "denied_or_failed"
        audit_id = self.db.append_audit(
            user_id=user_id,
            client_ip=client_ip,
            device_name=device_name,
            action_type=action_type,
            target=target,
            params=params,
            result=result,
            detail=detail,
        )
        self.bus.emit(
            {
                "ts": now_iso(),
                "ts_ms": now_ms(),
                "source": "control-panel",
                "category": "control",
                "action": action_type,
                "severity": "warning" if ok else "critical",
                "actor": user_id,
                "device_name": device_name or client_ip,
                "device_ip": client_ip,
                "status": result,
                "summary": f"{user_id} executed {action_type} on {target}: {detail[:240]}",
                "details": {"audit_id": audit_id, "params": params or {}},
                "dedup_key": f"ctrl:{audit_id}",
            },
            notify_discord=True,
        )
        return {"ok": ok, "audit_id": audit_id, "action": action_type, "target": target, "detail": detail}

    def restart_unit(self, *, unit: str, user_id: str, client_ip: str, device_name: str | None) -> dict[str, Any]:
        if unit in RESTARTABLE_SYSTEM_UNITS:
            scope = "system"
            cmd = ["systemctl", "restart", unit]
        elif unit in RESTARTABLE_USER_UNITS:
            scope = "user"
            cmd = ["systemctl", "--user", "restart", unit]
        else:
            return self._audit_and_emit(
                user_id=user_id,
                client_ip=client_ip,
                device_name=device_name,
                action_type="restart_unit",
                target=unit,
                params={"reason": "not_in_allowlist"},
                ok=False,
                detail=f"Blocked: unit '{unit}' is not in restartable allowlist",
            )
        try:
            res = _run(cmd, user_scope=(scope == "user"), timeout=25)
            ok = res.returncode == 0
            detail = f"Restarted ({scope}) {unit}" if ok else (res.stderr.strip() or f"exit {res.returncode}")
            return self._audit_and_emit(
                user_id=user_id,
                client_ip=client_ip,
                device_name=device_name,
                action_type="restart_unit",
                target=unit,
                params={"scope": scope},
                ok=ok,
                detail=detail,
            )
        except Exception as e:
            return self._audit_and_emit(
                user_id=user_id,
                client_ip=client_ip,
                device_name=device_name,
                action_type="restart_unit",
                target=unit,
                params={"scope": scope},
                ok=False,
                detail=str(e),
            )

    def kill_process(self, *, pid: int, sig: str, user_id: str, client_ip: str, device_name: str | None) -> dict[str, Any]:
        if pid <= 2:
            return self._audit_and_emit(
                user_id=user_id,
                client_ip=client_ip,
                device_name=device_name,
                action_type="kill_process",
                target=str(pid),
                params={"signal": sig},
                ok=False,
                detail="Blocked: PID <= 2 is protected",
            )
        if pid in get_own_ancestor_pids():
            return self._audit_and_emit(
                user_id=user_id,
                client_ip=client_ip,
                device_name=device_name,
                action_type="kill_process",
                target=str(pid),
                params={"signal": sig},
                ok=False,
                detail="Blocked: cannot kill muxceus or its parent chain",
            )
        comm_path = Path(f"/proc/{pid}/comm")
        cmd_path = Path(f"/proc/{pid}/cmdline")
        if not comm_path.exists():
            return self._audit_and_emit(
                user_id=user_id,
                client_ip=client_ip,
                device_name=device_name,
                action_type="kill_process",
                target=str(pid),
                params={"signal": sig},
                ok=False,
                detail=f"Process {pid} not found",
            )
        comm = comm_path.read_text(encoding="utf-8", errors="ignore").strip()
        cmdline = cmd_path.read_bytes().replace(b"\x00", b" ").decode("utf-8", errors="ignore").strip()[:120]
        if comm in PROTECTED_PROCESS_NAMES or "muxceus" in cmdline:
            return self._audit_and_emit(
                user_id=user_id,
                client_ip=client_ip,
                device_name=device_name,
                action_type="kill_process",
                target=f"{pid} ({comm})",
                params={"signal": sig},
                ok=False,
                detail=f"Blocked: process '{comm}' is in protected denylist",
            )
        sig_num = signal.SIGKILL if sig.upper() == "SIGKILL" else signal.SIGTERM
        try:
            os.kill(pid, sig_num)
            return self._audit_and_emit(
                user_id=user_id,
                client_ip=client_ip,
                device_name=device_name,
                action_type="kill_process",
                target=f"{pid} ({comm})",
                params={"signal": sig_num.name, "cmd": cmdline},
                ok=True,
                detail=f"Sent {sig_num.name} to PID {pid} ({comm})",
            )
        except Exception as e:
            return self._audit_and_emit(
                user_id=user_id,
                client_ip=client_ip,
                device_name=device_name,
                action_type="kill_process",
                target=f"{pid} ({comm})",
                params={"signal": sig_num.name},
                ok=False,
                detail=str(e),
            )

    def ban_ip(self, *, ip: str, jail: str, user_id: str, client_ip: str, device_name: str | None) -> dict[str, Any]:
        ip = ip.strip()
        jail = (jail or "sshd").strip()
        if not _SAFE_IP_RE.match(ip) or not _SAFE_JAIL_RE.match(jail):
            return self._audit_and_emit(
                user_id=user_id, client_ip=client_ip, device_name=device_name,
                action_type="ban_ip", target=ip, params={"jail": jail},
                ok=False, detail="Invalid IP or jail name",
            )
        protected, reason = _is_protected_ip(ip)
        if protected:
            return self._audit_and_emit(
                user_id=user_id, client_ip=client_ip, device_name=device_name,
                action_type="ban_ip", target=ip, params={"jail": jail},
                ok=False, detail=f"Blocked: {reason}",
            )
        try:
            res = _run(["fail2ban-client", "set", jail, "banip", ip], timeout=10)
            ok = res.returncode == 0
            detail = f"Banned {ip} in fail2ban jail '{jail}'" if ok else (res.stderr.strip() or res.stdout.strip())
            return self._audit_and_emit(
                user_id=user_id, client_ip=client_ip, device_name=device_name,
                action_type="ban_ip", target=ip, params={"jail": jail}, ok=ok, detail=detail,
            )
        except Exception as e:
            return self._audit_and_emit(
                user_id=user_id, client_ip=client_ip, device_name=device_name,
                action_type="ban_ip", target=ip, params={"jail": jail}, ok=False, detail=str(e),
            )

    def unban_ip(self, *, ip: str, jail: str, user_id: str, client_ip: str, device_name: str | None) -> dict[str, Any]:
        ip = ip.strip()
        jail = (jail or "sshd").strip()
        if not _SAFE_IP_RE.match(ip) or not _SAFE_JAIL_RE.match(jail):
            return self._audit_and_emit(
                user_id=user_id, client_ip=client_ip, device_name=device_name,
                action_type="unban_ip", target=ip, params={"jail": jail},
                ok=False, detail="Invalid IP or jail name",
            )
        try:
            res = _run(["fail2ban-client", "set", jail, "unbanip", ip], timeout=10)
            ok = res.returncode == 0
            detail = f"Unbanned {ip} from fail2ban jail '{jail}'" if ok else (res.stderr.strip() or res.stdout.strip())
            return self._audit_and_emit(
                user_id=user_id, client_ip=client_ip, device_name=device_name,
                action_type="unban_ip", target=ip, params={"jail": jail}, ok=ok, detail=detail,
            )
        except Exception as e:
            return self._audit_and_emit(
                user_id=user_id, client_ip=client_ip, device_name=device_name,
                action_type="unban_ip", target=ip, params={"jail": jail}, ok=False, detail=str(e),
            )

    def rollback_file(self, *, file_change_id: int, user_id: str, client_ip: str, device_name: str | None) -> dict[str, Any]:
        try:
            res = execute_rollback(self.db, file_change_id)
            audit = self._audit_and_emit(
                user_id=user_id,
                client_ip=client_ip,
                device_name=device_name,
                action_type="rollback_file",
                target=res["file_path"],
                params={"file_change_id": file_change_id, "strategy": res["strategy"]},
                ok=True,
                detail=res["message"],
            )
            return {**res, "audit_id": audit["audit_id"]}
        except Exception as e:
            return self._audit_and_emit(
                user_id=user_id,
                client_ip=client_ip,
                device_name=device_name,
                action_type="rollback_file",
                target=f"file_change:{file_change_id}",
                params={"file_change_id": file_change_id},
                ok=False,
                detail=str(e),
            )
