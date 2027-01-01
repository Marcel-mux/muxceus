from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import struct
import threading
import time
from typing import Any
from urllib.parse import quote

from backend.config import (
    HOST_LABEL,
    INITIAL_CREDS_FILE,
    TRUST_PROXY_HEADERS,
    TRUSTED_PROXY_IPS,
    RuntimeSettings,
    ensure_data_dirs,
)
from backend.db import Database, now_iso

COOKIE_NAME = "muxceus_session"
_SCRYPT_N = 16384
_SCRYPT_R = 8
_SCRYPT_P = 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P, dklen=32)
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${base64.b64encode(salt).decode()}${base64.b64encode(dk).decode()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        parts = stored_hash.split("$")
        if len(parts) != 6 or parts[0] != "scrypt":
            return False
        n, r, p = int(parts[1]), int(parts[2]), int(parts[3])
        salt = base64.b64decode(parts[4])
        expected = base64.b64decode(parts[5])
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=len(expected))
        return hmac.compare_digest(actual, expected)
    except Exception:
        return False


def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _totp_at(secret: str, counter: int, digits: int = 6) -> str:
    padded = secret.upper().replace(" ", "")
    padded += "=" * ((8 - len(padded) % 8) % 8)
    key = base64.b32decode(padded, casefold=True)
    msg = struct.pack(">Q", counter)
    digest = hmac.new(key, msg, hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def verify_totp_step(
    secret: str,
    code: str,
    window: int = 1,
    interval: int = 30,
    last_counter: int | None = None,
) -> int | None:
    """Return the matched RFC 6238 counter if valid and not replayed, else None."""
    cleaned = (code or "").strip().replace(" ", "").replace("-", "")
    if not cleaned.isdigit() or len(cleaned) != 6:
        return None
    now_counter = int(time.time()) // interval
    matched: int | None = None
    for delta in range(-window, window + 1):
        cand_counter = now_counter + delta
        if hmac.compare_digest(_totp_at(secret, cand_counter), cleaned):
            matched = cand_counter
    if matched is None:
        return None
    if last_counter is not None and matched <= last_counter:
        return None
    return matched


def verify_totp(secret: str, code: str, window: int = 1, interval: int = 30) -> bool:
    return verify_totp_step(secret, code, window=window, interval=interval) is not None


def build_otpauth_uri(secret: str, username: str = "admin", issuer: str | None = None) -> str:
    label_issuer = issuer or f"Muxceus-{HOST_LABEL}"
    label = quote(f"{label_issuer}:{username}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={quote(label_issuer)}&algorithm=SHA1&digits=6&period=30"


def hash_session_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def ensure_bootstrap_admin(db: Database, username: str = "admin", creds_path=INITIAL_CREDS_FILE) -> dict[str, Any] | None:
    with db.read() as conn:
        row = conn.execute("SELECT COUNT(*) AS c FROM admin_users").fetchone()
        if row and int(row["c"]) > 0:
            return None
    password = secrets.token_urlsafe(18)
    totp_secret = generate_totp_secret()
    pw_hash = hash_password(password)
    ts = now_iso()
    with db.write() as conn:
        conn.execute(
            """
            INSERT INTO admin_users (username, password_hash, totp_secret, totp_enabled, created_at, updated_at)
            VALUES (?, ?, ?, 1, ?, ?)
            """,
            (username, pw_hash, totp_secret, ts, ts),
        )
    payload = {
        "username": username,
        "password": password,
        "totp_secret": totp_secret,
        "otpauth_uri": build_otpauth_uri(totp_secret, username=username),
        "created_at": ts,
        "note": "Delete this file after logging in and enrolling your authenticator app.",
    }
    ensure_data_dirs()
    tmp = creds_path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, creds_path)
    return {"username": username, "created": True, "creds_file": str(creds_path)}


def reset_admin_credentials(db: Database, username: str = "admin", new_password: str | None = None, reset_totp: bool = False) -> dict[str, Any]:
    with db.read() as conn:
        row = conn.execute("SELECT * FROM admin_users WHERE username = ?", (username,)).fetchone()
    ts = now_iso()
    if not row:
        pw = new_password or secrets.token_urlsafe(18)
        totp = generate_totp_secret()
        with db.write() as conn:
            conn.execute(
                "INSERT INTO admin_users (username, password_hash, totp_secret, totp_enabled, created_at, updated_at) VALUES (?, ?, ?, 1, ?, ?)",
                (username, hash_password(pw), totp, ts, ts),
            )
        return {"username": username, "totp_secret": totp, "otpauth_uri": build_otpauth_uri(totp, username), "created": True}
    pw_hash = hash_password(new_password) if new_password else row["password_hash"]
    totp = generate_totp_secret() if reset_totp else row["totp_secret"]
    with db.write() as conn:
        conn.execute(
            "UPDATE admin_users SET password_hash = ?, totp_secret = ?, updated_at = ? WHERE username = ?",
            (pw_hash, totp, ts, username),
        )
        if new_password or reset_totp:
            conn.execute("DELETE FROM sessions WHERE username = ?", (username,))
    if reset_totp:
        db.set_state(f"totp_last_counter:{username}", None)
    out: dict[str, Any] = {"username": username, "updated": True}
    if reset_totp:
        out["totp_secret"] = totp
        out["otpauth_uri"] = build_otpauth_uri(totp, username)
    return out


class LoginRateLimiter:
    def __init__(
        self,
        max_attempts: int = 5,
        window_sec: int = 300,
        lockout_sec: int = 900,
        max_keys: int = 4096,
    ):
        self.max_attempts = max_attempts
        self.window_sec = window_sec
        self.lockout_sec = lockout_sec
        self.max_keys = max_keys
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}

    def _evict_expired(self, now: float) -> None:
        expired_locks = [k for k, until in self._locked_until.items() if until <= now]
        for k in expired_locks:
            del self._locked_until[k]
        stale_keys = [
            k for k, arr in self._failures.items()
            if not arr or (now - arr[-1]) >= self.window_sec
        ]
        for k in stale_keys:
            del self._failures[k]
        while len(self._failures) > self.max_keys:
            self._failures.pop(next(iter(self._failures)), None)
        while len(self._locked_until) > self.max_keys:
            self._locked_until.pop(next(iter(self._locked_until)), None)

    def check_locked(self, key: str) -> int:
        now = time.time()
        with self._lock:
            until = self._locked_until.get(key, 0.0)
            if until > now:
                return int(until - now) + 1
            if key in self._locked_until:
                del self._locked_until[key]
            return 0

    def record_failure(self, key: str) -> int:
        now = time.time()
        with self._lock:
            self._evict_expired(now)
            arr = [t for t in self._failures.get(key, []) if now - t < self.window_sec]
            arr.append(now)
            self._failures[key] = arr
            if len(arr) >= self.max_attempts:
                self._locked_until[key] = now + self.lockout_sec
                self._failures.pop(key, None)
                return self.lockout_sec
            return 0

    def clear(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)
            self._locked_until.pop(key, None)


def create_session(db: Database, username: str, client_ip: str, device_name: str | None, user_agent: str, ttl_hours: int = 12) -> tuple[str, int]:
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    exp = now + int(ttl_hours * 3600)
    with db.write() as conn:
        conn.execute(
            """
            INSERT INTO sessions (token_hash, username, client_ip, device_name, user_agent, created_at, expires_at, last_seen_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (hash_session_token(token), username, client_ip, device_name, (user_agent or "")[:240], now, exp, now),
        )
    return token, exp


def get_session(db: Database, token: str | None) -> dict[str, Any] | None:
    if not token:
        return None
    h = hash_session_token(token)
    now = int(time.time())
    with db.read() as conn:
        row = conn.execute("SELECT * FROM sessions WHERE token_hash = ?", (h,)).fetchone()
    if not row or int(row["expires_at"]) < now:
        return None
    if now - int(row["last_seen_at"]) > 60:
        with db.write() as conn:
            conn.execute("UPDATE sessions SET last_seen_at = ? WHERE token_hash = ?", (now, h))
    return dict(row)


def revoke_session(db: Database, token: str | None) -> None:
    if not token:
        return
    with db.write() as conn:
        conn.execute("DELETE FROM sessions WHERE token_hash = ?", (hash_session_token(token),))


def _normalize_ip(raw: str | None) -> str:
    if not raw:
        return ""
    val = raw.strip()
    if val.startswith("[") and "]" in val:
        val = val[1:val.index("]")]
    elif ":" in val and val.count(":") == 1:
        host, maybe_port = val.rsplit(":", 1)
        if maybe_port.isdigit():
            val = host
    try:
        ip = ipaddress.ip_address(val)
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            return str(ip.ipv4_mapped)
        return str(ip)
    except ValueError:
        return val


def extract_client_ip(remote_host: str | None, headers: dict[str, str] | Any) -> str:
    peer = _normalize_ip(remote_host)
    if TRUST_PROXY_HEADERS and peer in TRUSTED_PROXY_IPS:
        xff = headers.get("x-forwarded-for") or headers.get("X-Forwarded-For") or ""
        if xff:
            # Walk from the rightmost hop so clients cannot spoof the leftmost XFF entry.
            hops = [_normalize_ip(part) for part in xff.split(",") if _normalize_ip(part)]
            for hop in reversed(hops):
                if hop not in TRUSTED_PROXY_IPS:
                    return hop
            if hops:
                return hops[-1]
        xri = headers.get("x-real-ip") or headers.get("X-Real-IP") or ""
        if xri:
            norm = _normalize_ip(xri)
            if norm:
                return norm
    return peer or "unknown"


def is_ip_allowed(client_ip: str, settings: RuntimeSettings) -> bool:
    if not settings.enforce_ip_allowlist:
        return True
    norm = _normalize_ip(client_ip)
    allowed = {_normalize_ip(x) for x in settings.allowed_tailscale_ips}
    return norm in allowed
