from __future__ import annotations

import os
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def open_ro_sqlite(path: Path | str) -> sqlite3.Connection | None:
    p = Path(path)
    if not p.exists():
        return None
    try:
        conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn
    except Exception:
        return None


def parse_ts_to_iso_ms(val: Any) -> tuple[str, int]:
    if val is None or val == "":
        now = datetime.now(timezone.utc)
        return now.strftime("%Y-%m-%dT%H:%M:%SZ"), int(now.timestamp() * 1000)
    if isinstance(val, (int, float)):
        num = float(val)
        # Heuristic: > 1e12 is already milliseconds
        if num > 1e12:
            ms = int(num)
            sec = num / 1000.0
        else:
            sec = num
            ms = int(num * 1000)
        dt = datetime.fromtimestamp(sec, tz=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ"), ms
    s = str(val).strip()
    try:
        if s.endswith("Z"):
            dt = datetime.fromisoformat(s[:-1] + "+00:00")
        else:
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        dt_utc = dt.astimezone(timezone.utc)
        return dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), int(dt_utc.timestamp() * 1000)
    except Exception:
        now = datetime.now(timezone.utc)
        return now.strftime("%Y-%m-%dT%H:%M:%SZ"), int(now.timestamp() * 1000)


def read_journal_since(unit: str, cursor: str | None = None, lines: int = 80) -> tuple[list[dict[str, Any]], str | None]:
    import json

    cmd = ["journalctl", "-u", unit, "--no-pager", "-o", "json"]
    if cursor:
        cmd.extend(["--after-cursor", cursor, "-n", "200"])
    else:
        cmd.extend(["-n", str(lines)])
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=8)
        if res.returncode != 0:
            return [], cursor
        entries: list[dict[str, Any]] = []
        last_cursor = cursor
        for ln in res.stdout.splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
                entries.append(obj)
                if obj.get("__CURSOR"):
                    last_cursor = obj["__CURSOR"]
            except Exception:
                continue
        return entries, last_cursor
    except Exception:
        return [], cursor


def resolve_device_by_ip(db: Any, ip: str | None) -> str | None:
    if not ip:
        return None
    try:
        with db.read() as conn:
            row = conn.execute("SELECT hostname FROM device_registry WHERE ip = ?", (ip,)).fetchone()
            if row and row["hostname"]:
                return str(row["hostname"])
    except Exception:
        pass
    return {
        "127.0.0.1": "localhost",
        "::1": "localhost",
    }.get(ip)
