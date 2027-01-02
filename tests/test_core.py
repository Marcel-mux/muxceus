from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.auth import (
    _totp_at,
    build_otpauth_uri,
    ensure_bootstrap_admin,
    generate_totp_secret,
    hash_password,
    is_ip_allowed,
    verify_password,
    verify_totp,
)
from backend.config import RuntimeSettings
from backend.controls import ControlPlane
from backend.db import Database
from backend.event_bus import EventBus
from backend.redaction import is_ignored_path, is_sensitive_path, is_within_root, redact_text
from backend.snapshots import capture_snapshot, execute_rollback, get_rollback_preview


def test_redaction_strips_secrets():
    raw = (
        'OPENAI_API_KEY="sk-proj-1234567890abcdef12345678"\n'
        "Authorization: Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghij123456789\n"
        "token=my_super_secret_token_value\n"
        "google=AIzaSyDummyKeyValue1234567890abcdefgh\n"
    )
    out = redact_text(raw)
    assert "sk-proj-1234567890" not in out
    assert "my_super_secret_token_value" not in out
    assert "AIzaSyDummyKeyValue" not in out
    assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in out
    assert "REDACTED" in out


def test_sensitive_and_ignore_classifiers():
    home = str(Path.home()).replace("\\", "/")
    assert is_sensitive_path(f"{home}/.hermes/.env")
    assert is_sensitive_path(f"{home}/projects/example-gateway/.env.local")
    assert is_sensitive_path(f"{home}/.codex/auth.json")
    assert is_sensitive_path(f"{home}/.9router/jwt-secret")
    assert is_sensitive_path(f"{home}/.ssh/id_ed25519")
    assert is_sensitive_path(f"{home}/projects/example-bot/auth_info/creds.json")
    assert not is_sensitive_path(f"{home}/projects/muxceus/backend/app.py")

    assert is_ignored_path(f"{home}/projects/foo/node_modules/bar/index.js")
    assert is_ignored_path(f"{home}/projects/foo/.venv/lib/x.py")
    assert is_ignored_path(f"{home}/.hermes/state.db-wal")
    assert is_ignored_path(f"{home}/.t3/userdata/logs/server.trace.ndjson")
    assert is_ignored_path(f"{home}/projects/muxceus/data/muxceus.db")
    assert is_ignored_path(f"{home}/.gemini/antigravity-cli/daemon/remote_control_v2.json.tmp.1013985287")
    assert is_ignored_path(f"{home}/.gemini/antigravity-cli/daemon/remote_control_v2.json")
    assert is_ignored_path(f"{home}/.gemini/antigravity-cli/brain/4a5b50d1/.system_generated/logs/transcript.jsonl")
    assert is_ignored_path(f"{home}/.gemini/antigravity-cli/cache/last_conversations.json")
    assert is_ignored_path(f"{home}/.gemini/antigravity-cli/mcp/example/list_sessions.json")
    assert is_ignored_path(f"{home}/.gemini/antigravity-cli/conversation_summaries.db")
    assert is_ignored_path(f"{home}/.gemini/antigravity/brain/71b32493/.user_uploaded/uploaded_media_0.wav")
    assert is_ignored_path(f"{home}/.gemini/antigravity/annotations/71b32493.pbtxt")
    assert is_ignored_path(f"{home}/.gemini/antigravity/daemon/ls_123.json.lease")
    assert is_ignored_path(f"{home}/.gemini/antigravity/conversations/71b32493.db")
    assert is_ignored_path(f"{home}/.gemini/antigravity/voice_chats/71b32493.json")
    assert is_ignored_path(f"{home}/.gemini/antigravity/agyhub_summaries_proto.pb")
    assert is_ignored_path(f"{home}/.gemini/antigravity/conversation_summaries.db")
    assert is_ignored_path(f"{home}/.gemini/antigravity/mcp/example/list_sessions.json")
    assert is_ignored_path(f"{home}/.gemini/antigravity/builtin/skills/memory/SKILL.md")
    assert is_ignored_path(f"{home}/.gemini/antigravity/bin/agentapi")
    assert is_ignored_path(f"{home}/.antigravity-hub-server/bin/2.43.1-arm64/language_server")
    assert not is_ignored_path(f"{home}/.gemini/config/settings.json")
    assert is_ignored_path(f"{home}/.hermes/gateway_state.json")
    assert is_ignored_path(f"{home}/.hermes/state/gateway.heartbeat")
    assert is_ignored_path(f"{home}/.hermes/cron/deliveries.db")
    assert is_ignored_path(f"{home}/.hermes/cron/ticker_heartbeat")
    assert is_ignored_path(f"{home}/.hermes/runtime/provider-plugins/owned-abc/plugin.py")
    assert is_ignored_path(f"{home}/.hermes/installs/8a4017c4cabfe15f/leases/environments/env1")
    assert is_ignored_path(f"{home}/.hermes/.space-probe-1798735349")
    assert is_ignored_path(f"{home}/.t3/caches/codex_123.json")
    assert is_ignored_path(f"{home}/.t3/userdata/providers/codex/codex_123/shadow/packages/auto-update-version.tmp.2176525")
    assert is_ignored_path(f"{home}/.t3/userdata/usage/codex-samples/sample-1.jsonl")
    assert is_ignored_path(f"{home}/.t3/userdata/secrets/environment-uptime.bin")
    assert is_ignored_path(f"{home}/.t3/userdata/secrets/dpop-proof-abc123")
    assert is_ignored_path(f"{home}/.t3/userdata/usage-scan-cache-v23.json")
    assert is_ignored_path(f"{home}/.t3/userdata/usage-scan-cache-v23.json.changes")
    assert is_ignored_path(f"{home}/.t3/userdata/usage-antigravity-cache-v2.json.changes")
    assert is_ignored_path(f"{home}/.t3/userdata/usage-summary-cache-v1.json")
    assert is_ignored_path(f"{home}/.t3/userdata/usage-antigravity-cache-v1.json")
    assert is_ignored_path(f"{home}/.config/google-chrome-for-testing/Crash Reports/settings.dat")
    assert is_ignored_path(f"{home}/.config/google-chrome-for-testing-headless/scoped_dir123/Default/Preferences")
    assert not is_ignored_path(f"{home}/projects/muxceus/README.md")
    assert not is_ignored_path(f"{home}/projects/demo/space-probe-notes.md")
    assert not is_ignored_path(f"{home}/projects/demo/config.json.changes")
    assert not is_ignored_path(f"{home}/.hermes/config.yaml")
    assert not is_ignored_path(f"{home}/.hermes/.env")
    assert not is_ignored_path(f"{home}/.t3/userdata/secrets/api-key.json")

    assert is_within_root(f"{home}/projects/muxceus/README.md", home)
    assert not is_within_root("/etc/passwd", home)


def test_scrypt_and_totp():
    h = hash_password("SuperStr0ng!Pass")
    assert verify_password("SuperStr0ng!Pass", h)
    assert not verify_password("wrong", h)

    secret = generate_totp_secret()
    uri = build_otpauth_uri(secret, "admin")
    assert uri.startswith("otpauth://totp/")
    code = _totp_at(secret, int(time.time()) // 30)
    assert verify_totp(secret, code)
    assert not verify_totp(secret, "000000" if code != "000000" else "111111")


def test_ip_allowlist_blocks_unlisted_peers():
    cfg = RuntimeSettings(
        enforce_ip_allowlist=True,
        allowed_tailscale_ips=["127.0.0.1", "::1", "192.0.2.10", "192.0.2.20"],
    )
    assert is_ip_allowed("127.0.0.1", cfg)
    assert is_ip_allowed("192.0.2.10", cfg)
    assert is_ip_allowed("192.0.2.20", cfg)
    assert not is_ip_allowed("198.51.100.99", cfg)


def test_control_plane_guardrails(monkeypatch):
    import backend.controls as controls_mod

    monkeypatch.setattr(
        controls_mod,
        "load_settings",
        lambda: RuntimeSettings(allowed_tailscale_ips=["127.0.0.1", "::1", "192.0.2.10"]),
    )
    with tempfile.TemporaryDirectory() as td:
        db = Database(Path(td) / "test.db")
        bus = EventBus(db)
        ctl = ControlPlane(db, bus)

        r1 = ctl.restart_unit(unit="sshd.service", user_id="admin", client_ip="127.0.0.1", device_name="localhost")
        assert not r1["ok"]
        assert "not in restartable allowlist" in r1["detail"]

        r2 = ctl.kill_process(pid=1, sig="SIGTERM", user_id="admin", client_ip="127.0.0.1", device_name="localhost")
        assert not r2["ok"]

        r3 = ctl.kill_process(pid=os.getpid(), sig="SIGTERM", user_id="admin", client_ip="127.0.0.1", device_name="localhost")
        assert not r3["ok"]

        r4 = ctl.ban_ip(ip="192.0.2.10", jail="sshd", user_id="admin", client_ip="127.0.0.1", device_name="localhost")
        assert not r4["ok"]
        assert "denylist" in r4["detail"].lower()

        r5 = ctl.ban_ip(ip="127.0.0.1", jail="sshd", user_id="admin", client_ip="127.0.0.1", device_name="localhost")
        assert not r5["ok"]

        with db.read() as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM control_audit").fetchone()[0]
        assert cnt == 5


def test_snapshot_and_rollback(monkeypatch):
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        snap_dir = td_path / "snaps"
        snap_dir.mkdir()
        import backend.snapshots as snaps_mod
        monkeypatch.setattr(snaps_mod, "SNAPSHOT_DIR", snap_dir)
        monkeypatch.setattr(snaps_mod, "WATCH_ROOT", td_path)

        db = Database(td_path / "test.db")
        target = td_path / "hello.txt"
        target.write_text("v1 line\n", encoding="utf-8")

        snap_id = capture_snapshot(db, str(target), target.read_bytes())
        assert snap_id is not None

        target.write_text("v2 changed\n", encoding="utf-8")
        with db.write() as conn:
            cur = conn.execute(
                """
                INSERT INTO file_changes (ts, ts_ms, file_path, project, op, actor, confidence, is_sensitive, is_git_repo, snapshot_id)
                VALUES ('2026-12-31T00:00:00Z', 1000, ?, 'test', 'modify', 'tester', 'exact', 0, 0, ?)
                """,
                (str(target), snap_id),
            )
            fc_id = int(cur.lastrowid)

        prev = get_rollback_preview(db, fc_id)
        assert prev["can_rollback"]
        assert prev["strategy"] == "snapshot_restore"
        assert "-v2 changed" in prev["diff"]
        assert "+v1 line" in prev["diff"]

        res = execute_rollback(db, fc_id)
        assert res["ok"]
        assert target.read_text(encoding="utf-8") == "v1 line\n"

        # Sensitive file must never snapshot
        env_file = td_path / ".env"
        env_file.write_text("SECRET=abc", encoding="utf-8")
        assert capture_snapshot(db, str(env_file), env_file.read_bytes()) is None


def test_api_auth_gate_and_ip_block(monkeypatch):
    with tempfile.TemporaryDirectory() as td:
        import backend.app as app_mod
        from backend.config import RuntimeSettings

        tmp_db = Database(Path(td) / "api.db")
        tmp_bus = EventBus(tmp_db)
        monkeypatch.setattr(app_mod, "db", tmp_db)
        monkeypatch.setattr(app_mod, "bus", tmp_bus)
        monkeypatch.setattr(
            app_mod,
            "load_settings",
            lambda: RuntimeSettings(
                enforce_ip_allowlist=True,
                allowed_tailscale_ips=["127.0.0.1", "::1", "192.0.2.10"],
            ),
        )

        client = TestClient(app_mod.app, client=("127.0.0.1", 50000))
        r = client.get("/api/health")
        assert r.status_code == 200

        # Protected routes require auth
        assert client.get("/api/overview").status_code == 401
        assert client.get("/api/controls/units").status_code == 401

        # Non-allowlisted forwarded IP gets 403 even on /api/auth/me
        r_block = client.get("/api/auth/me", headers={"X-Forwarded-For": "198.51.100.99"})
        assert r_block.status_code == 403

        # Allowed owner IP gets 200 on /api/auth/me (unauthenticated)
        r_ok = client.get("/api/auth/me", headers={"X-Forwarded-For": "192.0.2.10"})
        assert r_ok.status_code == 200
        assert r_ok.json()["authenticated"] is False
        assert r_ok.json()["host_label"]

        # Health endpoint rejects forwarded external IP
        assert client.get("/api/health", headers={"X-Forwarded-For": "198.51.100.99"}).status_code == 403

        # PWA assets follow IP allowlist and return proper MIME/cache headers when present.
        assert client.get("/manifest.webmanifest", headers={"X-Forwarded-For": "198.51.100.99"}).status_code == 403
        assert client.get("/sw.js", headers={"X-Forwarded-For": "198.51.100.99"}).status_code == 403
        dist_dir = Path(td) / "dist"
        dist_dir.mkdir()
        (dist_dir / "manifest.webmanifest").write_text('{"name":"Muxceus"}', encoding="utf-8")
        (dist_dir / "sw.js").write_text("self.addEventListener('fetch', () => {});", encoding="utf-8")
        monkeypatch.setattr(app_mod, "FRONTEND_DIST", dist_dir)
        r_manifest = client.get("/manifest.webmanifest", headers={"X-Forwarded-For": "192.0.2.10"})
        assert r_manifest.status_code == 200
        assert r_manifest.headers["content-type"].startswith("application/manifest+json")
        assert "no-cache" in r_manifest.headers.get("cache-control", "")
        assert "manifest-src 'self'" in r_manifest.headers.get("content-security-policy", "")
        r_sw = client.get("/sw.js", headers={"X-Forwarded-For": "192.0.2.10"})
        assert r_sw.status_code == 200
        assert r_sw.headers["content-type"].startswith("text/javascript")
        assert "no-cache" in r_sw.headers.get("cache-control", "")
        assert r_sw.headers.get("service-worker-allowed") == "/"
