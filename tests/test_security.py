from __future__ import annotations

import os
import time
from pathlib import Path

from fastapi.testclient import TestClient

from backend import auth as auth_mod
from backend import config as cfg_mod
from backend import db as db_mod
from backend import snapshots as snaps_mod
from backend.event_bus import EventBus
from backend.redaction import is_sensitive_path


def test_symlink_to_sensitive_file_is_blocked(tmp_path, monkeypatch):
    monkeypatch.setattr(snaps_mod, "SNAPSHOT_DIR", tmp_path / "snaps")
    monkeypatch.setattr(snaps_mod, "WATCH_ROOT", tmp_path)
    (tmp_path / "snaps").mkdir()
    monkeypatch.setattr(db_mod, "ensure_data_dirs", lambda: None)
    store = db_mod.Database(tmp_path / "test.db")

    secret = tmp_path / ".env"
    secret.write_text("API_KEY=do_not_read", encoding="utf-8")
    link = tmp_path / "notes.txt"
    os.symlink(secret, link)

    assert is_sensitive_path(link)
    assert snaps_mod.capture_snapshot(store, str(link), b"API_KEY=do_not_read") is None


def test_data_dir_is_dynamically_sensitive(tmp_path, monkeypatch):
    custom_data = tmp_path / "custom-store"
    custom_data.mkdir()
    monkeypatch.setattr("backend.redaction.DATA_DIR", custom_data)
    assert is_sensitive_path(custom_data / "settings.json")


def test_totp_replay_protection():
    secret = auth_mod.generate_totp_secret()
    step = int(time.time()) // 30
    code = auth_mod._totp_at(secret, step)
    matched = auth_mod.verify_totp_step(secret, code)
    assert matched == step
    assert auth_mod.verify_totp_step(secret, code, last_counter=matched) is None


def test_extract_client_ip_uses_rightmost_untrusted_hop():
    # Spoofed leftmost IP must be ignored when proxy appends the real client IP on the right.
    assert auth_mod.extract_client_ip("127.0.0.1", {"X-Forwarded-For": "192.0.2.10, 198.51.100.77"}) == "198.51.100.77"
    # Untrusted peer cannot spoof X-Forwarded-For at all.
    assert auth_mod.extract_client_ip("203.0.113.5", {"X-Forwarded-For": "127.0.0.1"}) == "203.0.113.5"


def test_rate_limiter_bounds_keys():
    limiter = auth_mod.LoginRateLimiter(max_attempts=5, window_sec=300, lockout_sec=900, max_keys=5)
    for i in range(25):
        limiter.record_failure(f"198.51.100.{i}")
    assert len(limiter._failures) <= 6


def test_api_session_token_not_leaked_csrf_and_settings_validation(tmp_path, monkeypatch):
    import backend.app as app_mod

    monkeypatch.setattr(db_mod, "ensure_data_dirs", lambda: None)
    monkeypatch.setattr(cfg_mod, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(cfg_mod, "DATA_DIR", tmp_path)
    monkeypatch.setattr(cfg_mod, "SNAPSHOT_DIR", tmp_path / "snaps")
    monkeypatch.setattr(cfg_mod, "_cached_settings", None)
    monkeypatch.setattr(app_mod, "PUBLIC_ORIGIN", "https://console.example.test")

    store = db_mod.Database(tmp_path / "api.db")
    bus = EventBus(store)
    monkeypatch.setattr(app_mod, "db", store)
    monkeypatch.setattr(app_mod, "bus", bus)
    monkeypatch.setattr(app_mod, "rate_limiter", auth_mod.LoginRateLimiter())

    pw = "CorrectHorseBattery1!"
    totp_secret = auth_mod.generate_totp_secret()
    with store.write() as conn:
        conn.execute(
            "INSERT INTO admin_users (username, password_hash, totp_secret, totp_enabled, created_at, updated_at) VALUES (?, ?, ?, 1, ?, ?)",
            ("admin", auth_mod.hash_password(pw), totp_secret, db_mod.now_iso(), db_mod.now_iso()),
        )

    client = TestClient(app_mod.app, client=("127.0.0.1", 50000), base_url="https://console.example.test")
    csrf = {"X-Requested-With": "muxceus"}

    # Exact Origin CSRF guard rejects prefix-spoofed origins even on login.
    bad_origin = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": pw, "totp_code": "000000"},
        headers={"Origin": "https://console.example.test.evil.com"},
    )
    assert bad_origin.status_code == 403

    step = int(time.time()) // 30
    code = auth_mod._totp_at(totp_secret, step)
    r_login = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": pw, "totp_code": code},
        headers={"Origin": "https://console.example.test"},
    )
    assert r_login.status_code == 200
    raw_token = r_login.cookies.get(auth_mod.COOKIE_NAME)
    assert raw_token and len(raw_token) >= 32

    # Replay of same TOTP code must be rejected.
    r_replay = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": pw, "totp_code": code},
    )
    assert r_replay.status_code == 401

    # Raw session token prefix must never appear in events.dedup_key or /api/events.
    with store.read() as conn:
        keys = [r["dedup_key"] or "" for r in conn.execute("SELECT dedup_key FROM events")]
    assert keys and all(raw_token[:10] not in k for k in keys)
    r_events = client.get("/api/events")
    assert r_events.status_code == 200
    assert all("dedup_key" not in ev for ev in r_events.json()["events"])

    # Viewing TOTP QR requires re-entering the current password.
    assert client.post("/api/auth/totp-qr", json={"current_password": "wrong"}, headers=csrf).status_code == 403
    r_qr = client.post("/api/auth/totp-qr", json={"current_password": pw}, headers=csrf)
    assert r_qr.status_code == 200 and r_qr.json()["qr_data_uri"].startswith("data:image/svg+xml;base64,")

    # PUT /api/settings rejects unknown fields, bad guild IDs, and bad IPs.
    assert client.put("/api/settings", json={"unknown_key": 1}, headers=csrf).status_code == 422
    assert client.put("/api/settings", json={"discord_guild_id": "123/../../channels"}, headers=csrf).status_code == 400
    assert client.put("/api/settings", json={"allowed_tailscale_ips": ["not-an-ip"]}, headers=csrf).status_code == 400
    assert client.put("/api/settings", json={"retention_days": 14}, headers=csrf).status_code == 200

    # Logout enforces X-Requested-With CSRF header.
    assert client.post("/api/auth/logout").status_code == 403
    assert client.post("/api/auth/logout", headers=csrf).status_code == 200
