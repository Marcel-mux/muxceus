from types import SimpleNamespace

import pytest

from backend import db as db_module
from backend import snapshots
from backend.config import RuntimeSettings


@pytest.fixture
def storage(tmp_path, monkeypatch):
    snapshot_dir = tmp_path / "snapshots"
    snapshot_dir.mkdir()
    monkeypatch.setattr(snapshots, "SNAPSHOT_DIR", snapshot_dir)
    monkeypatch.setattr(snapshots, "WATCH_ROOT", tmp_path)
    monkeypatch.setattr(snapshots, "load_settings", lambda: RuntimeSettings(snapshot_max_file_bytes=16))
    monkeypatch.setattr(snapshots, "ensure_data_dirs", lambda: None)
    monkeypatch.setattr(db_module, "ensure_data_dirs", lambda: None)

    def git_read_only(cmd, **kwargs):
        assert cmd[:3] == ["git", "-C", str(tmp_path)]
        assert cmd[3] in ("ls-files", "diff")
        return SimpleNamespace(returncode=0, stdout="")

    monkeypatch.setattr(snapshots.subprocess, "run", git_read_only)
    return db_module.Database(tmp_path / "events.db"), tmp_path / "example.txt"


def add_change(db, path, strategy):
    snapshot_id = None
    if strategy == "snapshot_delete":
        snapshot_id = snapshots.capture_snapshot(db, str(path), None, is_new_file=True)
    elif strategy == "snapshot_restore":
        snapshot_id = snapshots.capture_snapshot(db, str(path), b"original")
    with db.write() as conn:
        return conn.execute(
            """
            INSERT INTO file_changes (ts, ts_ms, file_path, op, is_git_repo, git_root, snapshot_id)
            VALUES ('2026-01-01T00:00:00Z', 1000, ?, ?, ?, ?, ?)
            """,
            (str(path), "create" if strategy == "snapshot_delete" else "modify",
             strategy == "git_checkout", str(path.parent), snapshot_id),
        ).lastrowid


@pytest.mark.parametrize("strategy", ["snapshot_delete", "snapshot_restore", "git_checkout"])
@pytest.mark.parametrize("content, reason", [(b"a\x00b", "binary"), (b"a" * 17, "snapshot limit")])
def test_preview_blocks_unsupported_current_file(storage, strategy, content, reason):
    db, path = storage
    path.write_bytes(content)
    change_id = add_change(db, path, strategy)

    preview = snapshots.get_rollback_preview(db, change_id)
    assert not preview["can_rollback"]
    assert reason in preview["reason"]
    assert preview["diff"] == ""
    with pytest.raises(ValueError, match=reason):
        snapshots.execute_rollback(db, change_id)
    assert path.read_bytes() == content


@pytest.mark.parametrize("strategy", ["snapshot_delete", "snapshot_restore", "git_checkout"])
def test_failed_safety_snapshot_aborts_rollback(storage, monkeypatch, strategy):
    db, path = storage
    path.write_bytes(b"keep this")
    change_id = add_change(db, path, strategy)
    assert snapshots.get_rollback_preview(db, change_id)["strategy"] == strategy
    monkeypatch.setattr(snapshots, "capture_snapshot", lambda *args: None)

    with pytest.raises(ValueError, match="safety snapshot"):
        snapshots.execute_rollback(db, change_id)
    assert path.read_bytes() == b"keep this"
    with db.read() as conn:
        assert conn.execute("SELECT rolled_back_at FROM file_changes WHERE id = ?", (change_id,)).fetchone()[0] is None


def test_delete_backs_up_current_file_at_size_limit(storage):
    db, path = storage
    path.write_bytes(b"x" * 16)
    change_id = add_change(db, path, "snapshot_delete")
    assert snapshots.execute_rollback(db, change_id)["ok"]
    assert not path.exists()
    with db.read() as conn:
        backup = conn.execute("SELECT id FROM snapshots WHERE is_new_file = 0").fetchone()
    assert snapshots.read_snapshot_bytes(db, backup["id"])[0] == b"x" * 16


def test_missing_file_can_be_restored_but_cannot_be_deleted_again(storage):
    db, path = storage
    delete_id = add_change(db, path, "snapshot_delete")
    assert not snapshots.get_rollback_preview(db, delete_id)["can_rollback"]
    restore_id = add_change(db, path, "snapshot_restore")
    assert snapshots.execute_rollback(db, restore_id)["ok"]
    assert path.read_bytes() == b"original"
