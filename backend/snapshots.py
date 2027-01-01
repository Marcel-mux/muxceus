from __future__ import annotations

import difflib
import gzip
import hashlib
import os
import stat
import subprocess
import uuid
from pathlib import Path
from typing import Any

from backend.config import SNAPSHOT_DIR, WATCH_ROOT, ensure_data_dirs, load_settings
from backend.db import Database, now_iso, now_ms
from backend.redaction import is_sensitive_path, is_within_root, redact_text


def _is_probably_binary(data: bytes) -> bool:
    if not data:
        return False
    if b"\x00" in data[:4096]:
        return True
    sample = data[:4096]
    ctrl = sum(1 for b in sample if b < 9 or (13 < b < 32))
    return (ctrl / max(1, len(sample))) > 0.2


def find_git_root(file_path: str | Path) -> str | None:
    cur = Path(file_path).resolve()
    if cur.is_file() or not cur.exists():
        cur = cur.parent
    watch_real = WATCH_ROOT.resolve()
    while True:
        if (cur / ".git").exists():
            return str(cur)
        if cur == watch_real or cur == cur.parent:
            return None
        cur = cur.parent


def capture_snapshot(db: Database, file_path: str, raw_before: bytes | None, *, is_new_file: bool = False) -> int | None:
    """Persist a gzip-compressed pre-change snapshot for non-sensitive text files <= limit."""
    cfg = load_settings()
    if os.path.islink(file_path) or is_sensitive_path(file_path) or not is_within_root(file_path, WATCH_ROOT):
        return None
    if is_new_file or raw_before is None:
        with db.write() as conn:
            cur = conn.execute(
                """
                INSERT INTO snapshots (file_path, created_ts, created_ms, size_orig, size_gz, sha256_before, blob_relpath, is_new_file)
                VALUES (?, ?, ?, 0, 0, NULL, NULL, 1)
                """,
                (file_path, now_iso(), now_ms()),
            )
            return int(cur.lastrowid)

    if len(raw_before) > cfg.snapshot_max_file_bytes or _is_probably_binary(raw_before):
        return None

    ensure_data_dirs()
    sha = hashlib.sha256(raw_before).hexdigest()
    gz = gzip.compress(raw_before, compresslevel=6)
    rel = f"{now_ms()}_{uuid.uuid4().hex[:10]}.gz"
    dest = SNAPSHOT_DIR / rel
    tmp = dest.with_suffix(".gz.tmp")
    tmp.write_bytes(gz)
    os.chmod(tmp, 0o600)
    os.replace(tmp, dest)

    with db.write() as conn:
        cur = conn.execute(
            """
            INSERT INTO snapshots (file_path, created_ts, created_ms, size_orig, size_gz, sha256_before, blob_relpath, is_new_file)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (file_path, now_iso(), now_ms(), len(raw_before), len(gz), sha, rel),
        )
        return int(cur.lastrowid)


def read_snapshot_bytes(db: Database, snapshot_id: int) -> tuple[bytes | None, dict[str, Any] | None]:
    with db.read() as conn:
        row = conn.execute("SELECT * FROM snapshots WHERE id = ?", (snapshot_id,)).fetchone()
    if not row:
        return None, None
    meta = dict(row)
    if meta["is_new_file"]:
        return None, meta
    rel = meta.get("blob_relpath")
    if not rel:
        return None, meta
    bp = (SNAPSHOT_DIR / rel).resolve()
    if not str(bp).startswith(str(SNAPSHOT_DIR.resolve()) + os.sep) or not bp.exists():
        return None, meta
    return gzip.decompress(bp.read_bytes()), meta


def make_unified_diff(file_path: str, before_bytes: bytes | None, after_bytes: bytes | None, max_chars: int = 8000) -> str:
    if is_sensitive_path(file_path):
        return "[METADATA ONLY — sensitive file content hidden]"
    if (before_bytes and _is_probably_binary(before_bytes)) or (after_bytes and _is_probably_binary(after_bytes)):
        bl = len(before_bytes) if before_bytes is not None else 0
        al = len(after_bytes) if after_bytes is not None else 0
        return f"[binary file: {bl}B -> {al}B]"
    before_txt = (before_bytes or b"").decode("utf-8", errors="replace").splitlines(keepends=True)
    after_txt = (after_bytes or b"").decode("utf-8", errors="replace").splitlines(keepends=True)
    diff = "".join(
        difflib.unified_diff(
            before_txt,
            after_txt,
            fromfile=f"a{file_path}",
            tofile=f"b{file_path}",
            n=3,
        )
    )
    if not diff:
        return ""
    return redact_text(diff, max_len=max_chars)


def git_diff_for_file(git_root: str, file_path: str, max_chars: int = 8000) -> str:
    if is_sensitive_path(file_path) or not is_within_root(git_root, WATCH_ROOT):
        return "[METADATA ONLY — sensitive file]"
    try:
        rel = os.path.relpath(file_path, git_root)
        res = subprocess.run(
            ["git", "-C", git_root, "diff", "HEAD", "--", rel],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if res.returncode == 0 and res.stdout.strip():
            return redact_text(res.stdout, max_len=max_chars)
    except Exception:
        pass
    return ""


def _rollback_target_bytes(path: Path) -> bytes | None:
    """Return None only for an absent file. Existing files must be eligible for a safety snapshot."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Only regular files can be backed up before rollback.")

    limit = load_settings().snapshot_max_file_bytes
    too_large = f"The current file exceeds the snapshot limit of {limit:,} bytes."
    if info.st_size > limit:
        raise ValueError(too_large)
    with path.open("rb") as src:
        data = src.read(limit + 1)
    if len(data) > limit:
        raise ValueError(too_large)
    if _is_probably_binary(data):
        raise ValueError("The current file is binary and cannot be backed up before rollback.")
    return data


def get_rollback_preview(db: Database, file_change_id: int) -> dict[str, Any]:
    with db.read() as conn:
        fc = conn.execute("SELECT * FROM file_changes WHERE id = ?", (file_change_id,)).fetchone()
    if not fc:
        raise ValueError("File change record not found")
    fc_d = dict(fc)
    fpath = fc_d["file_path"]
    if not is_within_root(fpath, WATCH_ROOT):
        raise PermissionError(f"Target file is outside {WATCH_ROOT}")
    if is_sensitive_path(fpath):
        return {
            "can_rollback": False,
            "reason": "Sensitive file (.env/auth/key/db) is metadata-only and cannot be rolled back from the dashboard.",
            "strategy": "blocked",
            "diff": "",
            "file_change": fc_d,
        }

    if fc_d.get("rolled_back_at"):
        return {
            "can_rollback": False,
            "reason": f"Already rolled back at {fc_d['rolled_back_at']}",
            "strategy": "done",
            "diff": "",
            "file_change": fc_d,
        }

    cur_bytes = None
    try:
        if fc_d.get("snapshot_id") or (fc_d.get("is_git_repo") and fc_d.get("git_root")):
            cur_bytes = _rollback_target_bytes(Path(fpath))
    except (ValueError, OSError) as exc:
        return {
            "can_rollback": False,
            "reason": str(exc) if isinstance(exc, ValueError) else "Cannot read the current file to back it up.",
            "strategy": "blocked",
            "diff": "",
            "file_change": fc_d,
        }

    # Prefer mini-snapshot rollback when present (exact pre-change state)
    if fc_d.get("snapshot_id"):
        before_bytes, snap_meta = read_snapshot_bytes(db, int(fc_d["snapshot_id"]))
        if snap_meta:
            if snap_meta["is_new_file"]:
                if cur_bytes is None:
                    return {
                        "can_rollback": False,
                        "strategy": "unavailable",
                        "reason": "The newly created file has already been removed.",
                        "diff": "",
                        "file_change": fc_d,
                    }
                return {
                    "can_rollback": True,
                    "strategy": "snapshot_delete",
                    "reason": "This will back up the current file, then delete it.",
                    "diff": make_unified_diff(fpath, cur_bytes, None),
                    "file_change": fc_d,
                }
            if before_bytes is not None:
                return {
                    "can_rollback": True,
                    "strategy": "snapshot_restore",
                    "reason": f"Will restore pre-change snapshot ({snap_meta['size_orig']} bytes, {snap_meta['created_ts']}).",
                    "diff": make_unified_diff(fpath, cur_bytes, before_bytes),
                    "file_change": fc_d,
                }

    # Fallback: git checkout HEAD -- file
    if fc_d.get("is_git_repo") and fc_d.get("git_root"):
        git_root = fc_d["git_root"]
        if is_within_root(git_root, WATCH_ROOT):
            rel = os.path.relpath(fpath, git_root)
            chk = subprocess.run(
                ["git", "-C", git_root, "ls-files", "--error-unmatch", "--", rel],
                capture_output=True,
                text=True,
                timeout=5,
            )
            if chk.returncode == 0:
                diff = git_diff_for_file(git_root, fpath)
                return {
                    "can_rollback": True,
                    "strategy": "git_checkout",
                    "reason": f"Will restore tracked file from git HEAD in {git_root}.",
                    "diff": diff or "(File currently matches HEAD or staged diff is empty)",
                    "file_change": fc_d,
                }

    return {
        "can_rollback": False,
        "reason": "No snapshot or tracked git HEAD version available for this file.",
        "strategy": "unavailable",
        "diff": fc_d.get("diff_summary") or "",
        "file_change": fc_d,
    }


def execute_rollback(db: Database, file_change_id: int) -> dict[str, Any]:
    preview = get_rollback_preview(db, file_change_id)
    if not preview["can_rollback"]:
        raise ValueError(preview["reason"])

    fc_d = preview["file_change"]
    fpath = Path(fc_d["file_path"])
    if not is_within_root(fpath, WATCH_ROOT):
        raise PermissionError(f"Target file is outside {WATCH_ROOT}")
    if is_sensitive_path(fpath):
        raise PermissionError("Sensitive files cannot be rolled back from the dashboard")

    strategy = preview["strategy"]
    current = _rollback_target_bytes(fpath)
    if current is not None and capture_snapshot(db, str(fpath), current) is None:
        raise ValueError("Could not create a safety snapshot. The file was left unchanged.")

    if strategy == "snapshot_delete":
        if current is None:
            raise ValueError("The newly created file has already been removed.")
        fpath.unlink()
        msg = f"Deleted newly created file {fpath}"
    elif strategy == "snapshot_restore":
        before_bytes, _ = read_snapshot_bytes(db, int(fc_d["snapshot_id"]))
        if before_bytes is None:
            raise ValueError("Snapshot blob missing on disk")
        fpath.parent.mkdir(parents=True, exist_ok=True)
        existing_mode = stat.S_IMODE(fpath.lstat().st_mode) if fpath.exists() and not fpath.is_symlink() else 0o600
        tmp = fpath.with_name(f".{fpath.name}.muxceus-rb.tmp")
        tmp.write_bytes(before_bytes)
        try:
            os.chmod(tmp, existing_mode)
        except OSError:
            pass
        os.replace(tmp, fpath)
        msg = f"Restored snapshot ({len(before_bytes)} bytes) to {fpath}"
    elif strategy == "git_checkout":
        git_root = fc_d["git_root"]
        rel = os.path.relpath(str(fpath), git_root)
        res = subprocess.run(
            ["git", "-C", git_root, "checkout", "HEAD", "--", rel],
            capture_output=True,
            text=True,
            timeout=10,
        )
        if res.returncode != 0:
            raise RuntimeError(f"git checkout failed: {res.stderr.strip()}")
        msg = f"Restored {fpath} from git HEAD"
    else:
        raise ValueError(f"Unsupported rollback strategy: {strategy}")

    ts = now_iso()
    with db.write() as conn:
        conn.execute("UPDATE file_changes SET rolled_back_at = ? WHERE id = ?", (ts, file_change_id))

    return {"ok": True, "strategy": strategy, "message": msg, "rolled_back_at": ts, "file_path": str(fpath)}


def get_snapshot_stats(db: Database) -> dict[str, Any]:
    with db.read() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS cnt, COALESCE(SUM(size_orig), 0) AS orig, COALESCE(SUM(size_gz), 0) AS gz FROM snapshots"
        ).fetchone()
    cfg = load_settings()
    return {
        "count": int(row["cnt"]),
        "total_orig_bytes": int(row["orig"]),
        "total_gz_bytes": int(row["gz"]),
        "quota_bytes": cfg.snapshot_quota_bytes,
    }
