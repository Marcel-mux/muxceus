from __future__ import annotations

import asyncio
import logging
import os
import time
import zlib
from collections import OrderedDict
from pathlib import Path
from typing import Any

from watchfiles import Change, awatch

from backend.config import WATCH_ROOT, WATCH_SEED_ROOTS, load_settings
from backend.db import Database, now_iso, now_ms
from backend.event_bus import EventBus
from backend.redaction import (
    infer_project_from_path,
    is_ignored_path,
    is_sensitive_path,
    is_within_root,
)
from backend.snapshots import (
    _is_probably_binary,
    capture_snapshot,
    find_git_root,
    git_diff_for_file,
    make_unified_diff,
)

log = logging.getLogger("muxceus.collectors.fs_watcher")

_MAX_BASELINE_FILES = 3500
_MAX_BASELINE_TOTAL_BYTES = 35 * 1024 * 1024  # 35 MiB logical baseline cap
_RAW_TAG = b"R"
_ZLIB_TAG = b"Z"

_AGENT_PROC_HINTS = (
    ("codex", "codex"),
    ("antigravity", "antigravity"),
    ("agy", "antigravity"),
    ("hermes", "hermes"),
    ("t3", "t3code"),
    ("claude", "claude"),
    ("git", "git"),
)


class _BaselineCache:
    """Bounded LRU in-memory text baseline so passive inotify events yield real diffs & rollback snapshots."""

    def __init__(self, max_files: int = _MAX_BASELINE_FILES, max_bytes: int = _MAX_BASELINE_TOTAL_BYTES):
        self.max_files = max_files
        self.max_bytes = max_bytes
        self._items: OrderedDict[str, tuple[bytes, int]] = OrderedDict()
        self._total = 0  # Logical uncompressed byte count for exact eviction parity.
        self._stored_total = 0  # Encoded (compressed or tagged raw) byte count.

    @property
    def stored_bytes(self) -> int:
        return self._stored_total

    @staticmethod
    def _encode(data: bytes) -> bytes:
        if len(data) >= 64:
            comp = zlib.compress(data, level=1)
            if len(comp) < len(data):
                return _ZLIB_TAG + comp
        return _RAW_TAG + data

    @staticmethod
    def _decode(stored: bytes) -> bytes:
        if stored[:1] == _ZLIB_TAG:
            return zlib.decompress(stored[1:])
        return stored[1:]

    def get(self, path: str) -> bytes | None:
        val = self._items.get(path)
        if val is not None:
            self._items.move_to_end(path)
            return self._decode(val[0])
        return None

    def set(self, path: str, data: bytes) -> None:
        raw_len = len(data)
        old = self._items.pop(path, None)
        if old is not None:
            self._stored_total -= len(old[0])
            self._total -= old[1]
        while (len(self._items) >= self.max_files or self._total + raw_len > self.max_bytes) and self._items:
            _, evicted = self._items.popitem(last=False)
            self._stored_total -= len(evicted[0])
            self._total -= evicted[1]
        if raw_len <= self.max_bytes:
            encoded = self._encode(data)
            self._items[path] = (encoded, raw_len)
            self._total += raw_len
            self._stored_total += len(encoded)

    def remove(self, path: str) -> bytes | None:
        old = self._items.pop(path, None)
        if old is not None:
            self._stored_total -= len(old[0])
            self._total -= old[1]
            return self._decode(old[0])
        return None


def _attribute_change(db: Database, file_path: str, project: str) -> tuple[str, str | None, str]:
    """A command line, working directory or recent run is only indirect evidence of a writer."""
    # 1. Check active /proc agent processes
    try:
        for entry in os.scandir("/proc"):
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            if pid == os.getpid():
                continue
            try:
                cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", errors="ignore")
                if not cmd:
                    continue
                low_cmd = cmd.lower()
                matched_agent = None
                for needle, label in _AGENT_PROC_HINTS:
                    if needle in low_cmd:
                        matched_agent = label
                        break
                if not matched_agent:
                    continue
                if file_path in cmd:
                    return f"{matched_agent} (pid:{pid})", matched_agent, "inferred"
                try:
                    cwd = os.readlink(f"/proc/{pid}/cwd")
                except OSError:
                    cwd = ""
                if cwd and cwd != str(WATCH_ROOT) and cwd != "/" and file_path.startswith(cwd + "/"):
                    return f"{matched_agent} (pid:{pid})", matched_agent, "inferred"
            except OSError:
                continue
    except OSError:
        pass

    # 2. Check recent agent events within last 3 minutes matching the SAME project.
    # Never borrow completed or cross-project agent runs (avoids blaming T3 for SSH/manual edits).
    now_val = now_ms()
    cutoff = now_val - 180_000
    try:
        with db.read() as conn:
            row = conn.execute(
                """
                SELECT actor, agent FROM events
                WHERE category = 'agent' AND ts_ms >= ? AND project = ?
                  AND source != 't3code'
                  AND COALESCE(status, '') NOT IN ('completed', 'failed', 'cancelled', 'interrupted')
                ORDER BY ts_ms DESC, id DESC LIMIT 1
                """,
                (cutoff, project),
            ).fetchone()
            if row:
                return str(row["actor"]), row["agent"], "inferred"

            # 3. Check a genuinely uncompleted running turn within last 10 minutes in the SAME project.
            row2 = conn.execute(
                """
                SELECT e.actor, e.agent FROM events e
                WHERE e.category = 'agent'
                  AND e.status = 'running'
                  AND e.project = ?
                  AND e.ts_ms >= ?
                  AND NOT (
                    e.source = 't3code'
                    AND json_valid(e.details_json)
                    AND json_extract(e.details_json, '$.run_id') IS NOT NULL
                    AND EXISTS (
                      SELECT 1 FROM events done
                      WHERE done.source = 't3code'
                        AND done.status IN ('completed', 'failed', 'cancelled', 'interrupted')
                        AND json_valid(done.details_json)
                        AND json_extract(done.details_json, '$.run_id') = json_extract(e.details_json, '$.run_id')
                        AND done.ts_ms >= e.ts_ms
                    )
                  )
                ORDER BY e.ts_ms DESC, e.id DESC LIMIT 1
                """,
                (project, now_val - 600_000),
            ).fetchone()
            if row2:
                return str(row2["actor"]), row2["agent"], "inferred"
    except Exception:
        pass

    return "unknown", None, "unknown"


class RootFileWatcher:
    def __init__(self, db: Database, bus: EventBus):
        self.db = db
        self.bus = bus
        self._baseline = _BaselineCache()
        self._last_emitted: dict[str, float] = {}
        self._running = False
        self._seeded_count = 0

    def seed_baseline(self) -> int:
        cfg = load_settings()
        count = 0
        max_sz = min(cfg.snapshot_max_file_bytes, 256 * 1024)
        seed_roots = WATCH_SEED_ROOTS
        for root in seed_roots:
            if not root.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                # Prune ignored directories early so walk is super fast
                dirnames[:] = [
                    d for d in dirnames
                    if d not in ("node_modules", ".venv", "venv", "__pycache__", ".git", ".next", "dist", "build", ".cache", "data", ".pytest_cache")
                    and not is_ignored_path(f"{dirpath}/{d}/", cfg.extra_ignore_substrings)
                ]
                for fn in filenames:
                    if count >= _MAX_BASELINE_FILES:
                        break
                    fp = f"{dirpath}/{fn}"
                    if is_ignored_path(fp, cfg.extra_ignore_substrings) or is_sensitive_path(fp):
                        continue
                    try:
                        if os.path.islink(fp) or not is_within_root(fp, WATCH_ROOT):
                            continue
                        st = os.lstat(fp)
                        if st.st_size > max_sz or st.st_size == 0:
                            continue
                        raw = Path(fp).read_bytes()
                        if _is_probably_binary(raw):
                            continue
                        self._baseline.set(fp, raw)
                        count += 1
                    except OSError:
                        continue
                if count >= _MAX_BASELINE_FILES:
                    break
        self._seeded_count = count
        return count

    def _watch_filter(self, change: Change, path: str) -> bool:
        cfg = load_settings()
        if not cfg.watch_enabled:
            return False
        if is_ignored_path(path, cfg.extra_ignore_substrings):
            return False
        return True

    def _handle_change(self, change: Change, path: str) -> None:
        cfg = load_settings()
        if is_ignored_path(path, cfg.extra_ignore_substrings):
            return
        if os.path.isdir(path) and change != Change.deleted:
            return

        now_m = time.monotonic()
        debounce = min(max(cfg.file_debounce_seconds / 2.0, 1.5), 6.0)
        if path in self._last_emitted and (now_m - self._last_emitted[path]) < debounce:
            return
        self._last_emitted[path] = now_m
        # Trim debounce map
        if len(self._last_emitted) > 2000:
            cutoff = now_m - 60.0
            self._last_emitted = {k: v for k, v in self._last_emitted.items() if v >= cutoff}

        op = {
            Change.added: "create",
            Change.modified: "modify",
            Change.deleted: "delete",
        }.get(change, "modify")

        project = infer_project_from_path(path)
        is_link = os.path.islink(path)
        outside_root = not is_within_root(path, WATCH_ROOT)
        sensitive = is_sensitive_path(path) or is_link or outside_root
        git_root = None if (is_link or outside_root) else find_git_root(path)
        is_git = bool(git_root)
        actor, agent, confidence = _attribute_change(self.db, path, project)

        size_before: int | None = None
        size_after: int | None = None
        diff_summary = ""
        snapshot_id: int | None = None

        if sensitive:
            diff_summary = "[METADATA ONLY — sensitive or symlinked path content not read or snapshotted]"
            try:
                if op != "delete" and not is_link and os.path.isfile(path):
                    size_after = os.lstat(path).st_size
            except OSError:
                pass
        else:
            before_bytes = self._baseline.get(path)
            if before_bytes is not None:
                size_before = len(before_bytes)

            if op == "delete":
                removed = self._baseline.remove(path)
                if removed is not None:
                    size_before = len(removed)
                    snapshot_id = capture_snapshot(self.db, path, removed)
                    diff_summary = make_unified_diff(path, removed, None)
                else:
                    diff_summary = "[file deleted — no baseline cached]"
            else:
                after_bytes: bytes | None = None
                try:
                    st = os.lstat(path)
                    if os.path.islink(path) or not os.path.isfile(path):
                        return
                    size_after = st.st_size
                    if st.st_size <= cfg.snapshot_max_file_bytes:
                        after_bytes = Path(path).read_bytes()
                except OSError:
                    return

                if op == "create":
                    snapshot_id = capture_snapshot(self.db, path, None, is_new_file=True)
                    if after_bytes is not None and not _is_probably_binary(after_bytes):
                        diff_summary = make_unified_diff(path, b"", after_bytes)
                        self._baseline.set(path, after_bytes)
                else:
                    if before_bytes is not None and after_bytes is not None:
                        if before_bytes == after_bytes:
                            return  # no-op touch
                        if not _is_probably_binary(before_bytes):
                            snapshot_id = capture_snapshot(self.db, path, before_bytes)
                            diff_summary = make_unified_diff(path, before_bytes, after_bytes)
                        self._baseline.set(path, after_bytes)
                    else:
                        if is_git and git_root:
                            diff_summary = git_diff_for_file(git_root, path)
                        if after_bytes is not None and not _is_probably_binary(after_bytes):
                            self._baseline.set(path, after_bytes)

        ts = now_iso()
        ts_ms = now_ms()
        sev = "warning" if sensitive else "info"
        summary = f"{op.upper()} {path}" + (" [SENSITIVE METADATA]" if sensitive else "")

        event_id = self.bus.emit(
            {
                "ts": ts,
                "ts_ms": ts_ms,
                "source": "fs-watcher",
                "category": "security" if sensitive else "file",
                "action": f"sensitive_{op}" if sensitive else op,
                "severity": sev,
                "actor": actor,
                "agent": agent,
                "project": project,
                "file_path": path,
                "confidence": confidence,
                "summary": summary,
                "details": {
                    "sensitive": sensitive,
                    "is_git": is_git,
                    "size_before": size_before,
                    "size_after": size_after,
                    "has_snapshot": bool(snapshot_id),
                },
                "dedup_key": f"fs:{op}:{path}:{ts_ms // 1000}",
            },
            notify_discord=True,
        )

        with self.db.write() as conn:
            conn.execute(
                """
                INSERT INTO file_changes (
                    event_id, ts, ts_ms, file_path, project, op, actor, agent, confidence,
                    size_before, size_after, is_sensitive, is_git_repo, git_root, diff_summary, snapshot_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id, ts, ts_ms, path, project, op, actor, agent, confidence,
                    size_before, size_after, int(sensitive), int(is_git), git_root, diff_summary[:12000], snapshot_id,
                ),
            )

    async def run(self) -> None:
        self._running = True
        await asyncio.to_thread(self.seed_baseline)
        log.info("fs_watcher seeded %d baseline files under %s", self._seeded_count, ", ".join(str(p) for p in WATCH_SEED_ROOTS))
        try:
            async for changes in awatch(
                str(WATCH_ROOT),
                watch_filter=self._watch_filter,
                step=700,
                ignore_permission_denied=True,
            ):
                if not self._running:
                    break
                for change, path in changes:
                    try:
                        await asyncio.to_thread(self._handle_change, change, path)
                    except Exception as e:
                        log.debug("fs_watcher item error (%s): %s", path, e)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            log.warning("fs_watcher stopped with error: %s", e)

    def stop(self) -> None:
        self._running = False
