from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from backend.collectors.base import open_ro_sqlite
from backend.config import EXTERNAL_SOURCES, PROJECT_ROOTS, WATCH_ROOT
from backend.db import Database, now_ms

_GIT_CACHE_TTL_SEC = 15.0
_git_cache_lock = threading.Lock()
_git_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}

_SKIP_DIR_NAMES = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    ".pytest_cache",
    ".cache",
    ".next",
    "dist",
    "build",
    "scratch",
}

_SYSTEM_BUCKETS = {
    "hermes",
    "t3-code",
    "t3-scratch",
    "codex",
    "antigravity",
    "9router",
    "ssh-config",
    "dot-config",
    "local-bin",
    "root-files",
    "home-files",
    "assets",
    "srv",
    "system",
}


def _is_system_bucket(name: str) -> bool:
    return not name or name.startswith(".") or name in _SYSTEM_BUCKETS


def _git_info(path: Path) -> dict[str, Any] | None:
    if not path.is_dir() or not (path / ".git").exists():
        return None
    key = str(path)
    now = time.monotonic()
    with _git_cache_lock:
        cached = _git_cache.get(key)
        if cached and (now - cached[0]) < _GIT_CACHE_TTL_SEC:
            return cached[1]

    info: dict[str, Any] = {
        "is_repo": True,
        "branch": None,
        "dirty_count": 0,
        "last_commit_at": None,
    }
    try:
        br = subprocess.run(
            ["git", "-C", key, "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        if br.returncode == 0:
            info["branch"] = br.stdout.strip() or None
        st = subprocess.run(
            ["git", "-C", key, "status", "--porcelain", "--untracked-files=no"],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        if st.returncode == 0:
            info["dirty_count"] = sum(1 for ln in st.stdout.splitlines() if ln.strip())
        lg = subprocess.run(
            ["git", "-C", key, "log", "-1", "--format=%cI"],
            capture_output=True,
            text=True,
            timeout=1.5,
        )
        if lg.returncode == 0:
            info["last_commit_at"] = lg.stdout.strip() or None
    except Exception:
        pass

    with _git_cache_lock:
        if len(_git_cache) > 200:
            _git_cache.clear()
        _git_cache[key] = (now, info)
    return info


def _classify_location(path: Path, workspace_root: Path, t3_projects_root: Path) -> str:
    real_s = str(path)
    ws_s = str(workspace_root)
    t3_s = str(t3_projects_root)
    if real_s == ws_s or real_s.startswith(ws_s + os.sep):
        rel = real_s[len(ws_s) + 1:]
        return "nested" if "/" in rel else "workspace"
    if real_s == t3_s or real_s.startswith(t3_s + os.sep):
        return "t3"
    return "external"


def _canonical_key(name: str, path: Path) -> str:
    cleaned = name.strip()
    if cleaned and not cleaned.startswith("/"):
        return cleaned
    return path.name or cleaned or "project"


def _discover_projects(workspace_root: Path, t3_projects_root: Path) -> list[dict[str, Any]]:
    by_real: dict[str, dict[str, Any]] = {}
    t3_real_s = os.path.realpath(str(t3_projects_root))
    ws_real_s = os.path.realpath(str(workspace_root))

    def register(
        raw_path: str | Path,
        *,
        display_name: str | None = None,
        source: str,
        t3_id: str | None = None,
        location_hint: str | None = None,
    ) -> None:
        p = Path(str(raw_path).strip())
        if not str(p) or str(p) in (".", "/"):
            return
        real = Path(os.path.realpath(str(p)))
        real_s = str(real)
        if real_s in (ws_real_s, t3_real_s, os.path.realpath(str(WATCH_ROOT)), "/"):
            return
        if real_s.endswith("/.t3/scratch"):
            return
        basename = p.name or real.name
        if not basename or basename in _SKIP_DIR_NAMES:
            return
        exists = real.is_dir()
        entry = by_real.get(real_s)
        if entry is None:
            loc = location_hint or _classify_location(real, Path(ws_real_s), Path(t3_real_s))
            key = _canonical_key(basename, real)
            label = display_name.strip() if (display_name and display_name.strip() and not display_name.strip().startswith("/")) else key
            entry = {
                "key": key,
                "name": label,
                "path": str(real),
                "location": loc,
                "exists": exists,
                "sources": set(),
                "aliases": {key, basename, label},
                "t3_project_ids": [],
            }
            by_real[real_s] = entry
        entry["sources"].add(source)
        entry["exists"] = entry["exists"] or exists
        if basename:
            entry["aliases"].add(basename)
        if display_name and display_name.strip() and not display_name.strip().startswith("/"):
            clean_title = display_name.strip()
            entry["aliases"].add(clean_title)
            if entry["name"] == entry["key"] and clean_title != entry["key"]:
                entry["name"] = clean_title
        if t3_id:
            entry["t3_project_ids"].append(t3_id)
            entry["aliases"].add(t3_id)
            entry["aliases"].add(t3_id[:12])

    # 1. Primary workspace root (e.g. $HOME/projects/*)
    if workspace_root.is_dir():
        try:
            for child in sorted(workspace_root.iterdir(), key=lambda c: c.name.lower()):
                if not child.is_dir() or child.name in _SKIP_DIR_NAMES or child.name.startswith("."):
                    continue
                register(child, source="workspace", location_hint="workspace")
        except OSError:
            pass

    # 2. T3 Code projects directory (e.g. $HOME/.t3/projects/*)
    if t3_projects_root.is_dir():
        try:
            for child in sorted(t3_projects_root.iterdir(), key=lambda c: c.name.lower()):
                if not child.is_dir() or child.name in _SKIP_DIR_NAMES or child.name.startswith("."):
                    continue
                register(child, source="t3-dir", location_hint="t3")
        except OSError:
            pass

    # 3. Optional extra roots from MUXCEUS_PROJECT_ROOTS
    for extra_root in PROJECT_ROOTS:
        if extra_root.is_dir():
            try:
                for child in sorted(extra_root.iterdir(), key=lambda c: c.name.lower()):
                    if not child.is_dir() or child.name in _SKIP_DIR_NAMES or child.name.startswith("."):
                        continue
                    register(child, source="extra-root")
            except OSError:
                pass

    # 4. T3 Code SQLite projection_projects (active rows + tracked subfolders)
    conn = open_ro_sqlite(EXTERNAL_SOURCES.get("t3_db", ""))
    if conn:
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(projection_projects)").fetchall()}
            if {"project_id", "title", "workspace_root"}.issubset(cols):
                select_cols = "project_id, title, workspace_root"
                select_cols += ", deleted_at" if "deleted_at" in cols else ", NULL AS deleted_at"
                select_cols += ", archived_at" if "archived_at" in cols else ", NULL AS archived_at"
                select_cols += ", tracked_folders_json" if "tracked_folders_json" in cols else ", '[]' AS tracked_folders_json"
                for row in conn.execute(f"SELECT {select_cols} FROM projection_projects"):
                    if row["deleted_at"]:
                        continue
                    title = str(row["title"] or "").strip()
                    ws = str(row["workspace_root"] or "").strip()
                    pid = str(row["project_id"] or "").strip()
                    scratch_root = str(WATCH_ROOT / ".t3" / "scratch").rstrip("/")
                    if not ws or ws.rstrip("/") == scratch_root or ws.rstrip("/").endswith("/.t3/scratch") or title.lower() == "no project":
                        continue
                    if os.path.realpath(ws) != ws_real_s:
                        register(ws, display_name=title or None, source="t3code", t3_id=pid)
                    raw_tracked = row["tracked_folders_json"]
                    if raw_tracked:
                        try:
                            folders = json.loads(raw_tracked)
                            if isinstance(folders, list):
                                for item in folders:
                                    if isinstance(item, dict) and item.get("path"):
                                        fp = str(item["path"]).strip()
                                        fn = str(item.get("name") or "").strip() or None
                                        register(fp, display_name=fn, source="t3code")
                        except Exception:
                            pass
        except Exception:
            pass
        finally:
            conn.close()

    return list(by_real.values())


def list_projects_inventory(
    db: Database,
    *,
    days: int = 0,
    workspace_root: Path | None = None,
    t3_projects_root: Path | None = None,
) -> dict[str, Any]:
    """Return discovered projects merged with activity counts and Git status."""
    ws_root = workspace_root or (WATCH_ROOT / "projects")
    t3_root = t3_projects_root or (WATCH_ROOT / ".t3" / "projects")
    entries = _discover_projects(ws_root, t3_root)

    # Prefer existing filesystem directories when two records share a name or alias.
    ordered_entries = sorted(entries, key=lambda e: (not e["exists"], e["location"] == "nested", e["location"] == "external"))
    alias_to_entry: dict[str, dict[str, Any]] = {}
    for entry in ordered_entries:
        for alias in entry["aliases"]:
            if alias:
                alias_to_entry.setdefault(alias, entry)

    for entry in reversed(ordered_entries):
        alias_to_entry[entry["key"]] = entry

    stats: dict[str, dict[str, Any]] = {
        entry["path"]: {
            "events": 0,
            "agent_events": 0,
            "file_changes": 0,
            "alerts": 0,
            "last_activity_ts": None,
            "last_activity_ms": 0,
            "matched_keys": set(),
        }
        for entry in entries
    }
    system_events = 0
    system_buckets: set[str] = set()

    where_clause = ""
    params: list[Any] = []
    if days > 0:
        cutoff_ms = now_ms() - days * 86_400_000
        where_clause = "WHERE ts_ms >= ?"
        params = [cutoff_ms]

    with db.read() as conn:
        for row in conn.execute(
            f"""
            SELECT project,
                   COUNT(*) AS events,
                   COUNT(CASE WHEN category = 'agent' THEN 1 END) AS agent_events,
                   COUNT(CASE WHEN severity IN ('warning', 'critical') THEN 1 END) AS alerts,
                   MAX(ts_ms) AS last_ms,
                   MAX(ts) AS last_ts
            FROM events
            {where_clause}
            GROUP BY project
            """,
            params,
        ):
            proj = str(row["project"] or "").strip()
            if not proj:
                continue
            target = alias_to_entry.get(proj)
            if target is None:
                if _is_system_bucket(proj):
                    system_events += int(row["events"] or 0)
                    system_buckets.add(proj)
                continue
            slot = stats[target["path"]]
            slot["events"] += int(row["events"] or 0)
            slot["agent_events"] += int(row["agent_events"] or 0)
            slot["alerts"] += int(row["alerts"] or 0)
            slot["matched_keys"].add(proj)
            last_ms = int(row["last_ms"] or 0)
            if last_ms >= slot["last_activity_ms"]:
                slot["last_activity_ms"] = last_ms
                slot["last_activity_ts"] = row["last_ts"]

        for row in conn.execute(
            f"""
            SELECT project, COUNT(*) AS cnt, MAX(ts_ms) AS last_ms, MAX(ts) AS last_ts
            FROM file_changes
            {where_clause}
            GROUP BY project
            """,
            params,
        ):
            proj = str(row["project"] or "").strip()
            if not proj:
                continue
            target = alias_to_entry.get(proj)
            if target is None:
                if _is_system_bucket(proj):
                    system_buckets.add(proj)
                continue
            slot = stats[target["path"]]
            slot["file_changes"] += int(row["cnt"] or 0)
            slot["matched_keys"].add(proj)
            last_ms = int(row["last_ms"] or 0)
            if last_ms >= slot["last_activity_ms"]:
                slot["last_activity_ms"] = last_ms
                slot["last_activity_ts"] = row["last_ts"]

    # Sort projects: active first (by events desc, then last_activity_ms desc), then name asc
    results: list[dict[str, Any]] = []
    for entry in entries:
        st = stats[entry["path"]]
        git = _git_info(Path(entry["path"])) if entry["exists"] else None
        has_activity = st["events"] > 0 or st["file_changes"] > 0
        status = "missing" if not entry["exists"] else ("active" if has_activity else "idle")
        sources = sorted(entry["sources"])
        filter_key = entry["key"]
        if not st["events"] and not st["file_changes"] and entry["key"] in st["matched_keys"]:
            filter_key = entry["key"]
        elif entry["key"] not in st["matched_keys"] and st["matched_keys"]:
            filter_key = sorted(st["matched_keys"])[0]
        results.append({
            "key": entry["key"],
            "filter_key": filter_key,
            "name": entry["name"],
            "path": entry["path"],
            "location": entry["location"],
            "exists": entry["exists"],
            "status": status,
            "sources": sources,
            "has_t3": any(s in ("t3code", "t3-dir") for s in sources),
            "git": git,
            "events": st["events"],
            "agent_events": st["agent_events"],
            "file_changes": st["file_changes"],
            "alerts": st["alerts"],
            "last_activity_ts": st["last_activity_ts"],
            "last_activity_ms": st["last_activity_ms"],
        })

    results.sort(
        key=lambda item: (
            -item["events"],  # File watcher events already contribute to this count.
            -item["last_activity_ms"],
            item["name"].lower(),
        )
    )

    summary = {
        "total": len(results),
        "active": sum(1 for r in results if r["status"] == "active"),
        "idle": sum(1 for r in results if r["status"] == "idle"),
        "missing": sum(1 for r in results if r["status"] == "missing"),
        "dirty_git": sum(1 for r in results if (r["git"] or {}).get("dirty_count", 0) > 0),
        "in_t3": sum(1 for r in results if r["has_t3"]),
        "system_buckets": len(system_buckets),
        "system_events": system_events,
    }
    return {
        "days": days,
        "summary": summary,
        "projects": results,
    }
