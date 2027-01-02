from __future__ import annotations

import asyncio
import base64
import hmac
import io
import json
import logging
import os
import sqlite3
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlparse

import qrcode
import qrcode.image.svg
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from backend.auth import (
    COOKIE_NAME,
    LoginRateLimiter,
    build_otpauth_uri,
    create_session,
    ensure_bootstrap_admin,
    extract_client_ip,
    get_session,
    hash_password,
    hash_session_token,
    is_ip_allowed,
    reset_admin_credentials,
    revoke_session,
    verify_password,
    verify_totp_step,
)
from backend.collectors.antigravity import (
    classify_antigravity_gateway,
    collect_antigravity,
    discord_conversation_ids,
    remote_conversation_kinds,
)
from backend.collectors.base import resolve_device_by_ip
from backend.collectors.codex import classify_codex_origin, collect_codex, discord_thread_ids
from backend.collectors.fs_watcher import RootFileWatcher
from backend.collectors.gateways import collect_gateways
from backend.collectors.hermes import collect_hermes
from backend.collectors.network import collect_network
from backend.collectors.router9 import collect_router9
from backend.collectors.t3code import collect_t3code, enrich_t3_runs
from backend.collectors.usage_cache import (
    load_t3_codex_scan,
    load_t3_usage_summary,
    load_t3_antigravity,
    summarize_t3_usage,
)
from backend.ceus_service import CeusService
from backend.ceus_store import validate_model
from backend.config import (
    CEUS_ENABLED,
    CEUS_OWNER_USERNAME,
    CEUS_SOCKET_PATH,
    DISCORD_CHANNEL_RE,
    DISCORD_SNOWFLAKE_RE,
    FRONTEND_DIST,
    HOST_LABEL,
    PORT,
    PUBLIC_ORIGIN,
    TRUST_PROXY_HEADERS,
    TRUSTED_PROXY_IPS,
    WATCH_ROOT,
    load_settings,
    save_settings,
)
from backend.controls import (
    ControlPlane,
    list_fail2ban_bans,
    list_processes,
    list_restartable_units,
)
from backend.db import Database, now_iso, now_ms
from backend.discord_notifier import DiscordNotifier
from backend.event_bus import EventBus
from backend.projects import list_projects_inventory
from backend.redaction import redact_text
from backend.snapshots import get_rollback_preview, get_snapshot_stats
from backend.telemetry import read_host_telemetry, sample_cpu

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("muxceus.app")

db = Database()
bus = EventBus(db)
discord_notifier = DiscordNotifier(db, bus)
control_plane = ControlPlane(db, bus)
fs_watcher = RootFileWatcher(db, bus)
rate_limiter = LoginRateLimiter()


def _build_ceus_service() -> CeusService:
    return CeusService(
        db,
        bus,
        socket_path_fn=lambda: CEUS_SOCKET_PATH,
        enabled_fn=lambda: CEUS_ENABLED,
        units_fn=list_restartable_units,
        projects_fn=lambda days: list_projects_inventory(db, days=days),
        agents_fn=lambda days: _compute_agents_models(days),
        telemetry_fn=read_host_telemetry,
        snapshot_stats_fn=lambda: get_snapshot_stats(db),
        discord_status_fn=_ceus_discord_state,
    )


def _ceus_discord_state() -> dict[str, Any]:
    """Safe nonsecret Discord metadata for Ceus host context (never reads bot tokens)."""
    cfg = load_settings()
    return {
        "enabled": bool(cfg.discord_enabled),
        "channel_name": cfg.discord_channel_name,
        "channel_configured": bool(db.get_discord_state("channel_id")),
    }


ceus_service = _build_ceus_service()
bus.add_listener(ceus_service.alerts.handle_event)


def _run_sync_collectors() -> dict[str, int]:
    collectors = {
        "network": collect_network,
        "t3code": collect_t3code,
        "antigravity": collect_antigravity,
        "9router": collect_router9,
        "hermes": collect_hermes,
        "codex": collect_codex,
        "gateways": collect_gateways,
    }
    counts = {}
    for name, collect in collectors.items():
        try:
            counts[name] = collect(db, bus)
        except Exception:
            log.exception("Collector %s failed", name)
    return counts


async def _collector_loop() -> None:
    # Run initial pass quickly
    try:
        counts = await asyncio.to_thread(_run_sync_collectors)
        log.info("Initial collector pass: %s", counts)
    except Exception:
        log.exception("Initial collector pass error")

    tick = 0
    while True:
        try:
            await asyncio.sleep(15.0)
            tick += 1
            await asyncio.to_thread(_run_sync_collectors)
            if tick % 240 == 0:  # ~hourly prune
                cfg = load_settings()
                res = await asyncio.to_thread(db.prune, cfg.retention_days, cfg.snapshot_quota_bytes)
                log.info("Auto-prune completed: %s", res)
        except asyncio.CancelledError:
            break
        except Exception:
            log.exception("Collector loop error")
            await asyncio.sleep(10.0)


@asynccontextmanager
async def lifespan(app: FastAPI):
    loop = asyncio.get_running_loop()
    bus.bind_loop(loop)
    ceus_service.alerts.bind_loop(loop)
    ensure_bootstrap_admin(db)
    try:
        await asyncio.to_thread(ceus_service.alerts.sync_recent_alerts, 24)
    except Exception:
        log.exception("Initial Ceus alert sync failed")
    tasks = [
        asyncio.create_task(_collector_loop(), name="collectors"),
        asyncio.create_task(sample_cpu(), name="host-cpu"),
        asyncio.create_task(discord_notifier.run(), name="discord"),
        asyncio.create_task(fs_watcher.run(), name="fs_watcher"),
    ]
    yield
    discord_notifier.stop()
    fs_watcher.stop()
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(title="Muxceus", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


def _sanitize_event(row: dict[str, Any]) -> dict[str, Any]:
    row.pop("dedup_key", None)
    return row


def _allowed_origins() -> set[tuple[str, str]]:
    allowed: set[tuple[str, str]] = {
        ("http", f"127.0.0.1:{PORT}"),
        ("http", f"localhost:{PORT}"),
        ("http", f"[::1]:{PORT}"),
    }
    if PUBLIC_ORIGIN:
        parsed = urlparse(PUBLIC_ORIGIN)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            allowed.add((parsed.scheme.lower(), parsed.netloc.lower()))
    return allowed


def _is_origin_allowed(origin: str) -> bool:
    if not origin:
        return True
    parsed = urlparse(origin)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return False
    return (parsed.scheme.lower(), parsed.netloc.lower()) in _allowed_origins()


@app.middleware("http")
async def security_and_ip_middleware(request: Request, call_next):
    path = request.url.path
    client_ip = extract_client_ip(request.client.host if request.client else "", request.headers)
    request.state.client_ip = client_ip
    request.state.device_name = resolve_device_by_ip(db, client_ip) or client_ip

    # Allow minimal liveness check from localhost only
    if path == "/api/health":
        if client_ip in ("127.0.0.1", "::1"):
            return JSONResponse({"status": "ok"})
        return JSONResponse({"detail": "forbidden"}, status_code=403)

    cfg = load_settings()
    if not is_ip_allowed(client_ip, cfg):
        bus.emit(
            {
                "ts": now_iso(),
                "ts_ms": now_ms(),
                "source": "muxceus",
                "category": "security",
                "action": "blocked_dashboard_access",
                "severity": "warning",
                "actor": "unauthorized-peer",
                "device_name": request.state.device_name,
                "device_ip": client_ip,
                "confidence": "exact",
                "summary": f"Blocked dashboard access from non-allowlisted IP {client_ip} ({request.state.device_name}) -> {path}",
                "dedup_key": f"mx:ipblock:{client_ip}:{now_ms() // 60000}",
            },
            notify_discord=True,
        )
        return JSONResponse({"detail": "IP not allowed by allowlist"}, status_code=403)

    # CSRF defense for state-mutating API requests (exact origin match + header check)
    if path.startswith("/api/") and request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origin = request.headers.get("origin") or ""
        if origin and not _is_origin_allowed(origin):
            return JSONResponse({"detail": "CSRF check failed"}, status_code=403)
        if path != "/api/auth/login" and request.headers.get("x-requested-with") != "muxceus":
            return JSONResponse({"detail": "Missing X-Requested-With header"}, status_code=403)

    response = await call_next(request)
    if path == "/api/ceus" or path.startswith("/api/ceus/"):
        if "no-store" not in response.headers.get("Cache-Control", "").lower():
            response.headers["Cache-Control"] = "no-store"
        response.headers.setdefault("Pragma", "no-cache")
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'self'; manifest-src 'self'; worker-src 'self'; "
        "frame-ancestors 'none'; base-uri 'self'"
    )
    return response


def require_auth(request: Request) -> dict[str, Any]:
    token = request.cookies.get(COOKIE_NAME)
    sess = get_session(db, token)
    if not sess:
        raise HTTPException(status_code=401, detail="Authentication required")
    return sess


def _is_ceus_owner(username: str | None) -> bool:
    if not username:
        return False
    return hmac.compare_digest(str(username), str(CEUS_OWNER_USERNAME))


def require_ceus_owner(sess: dict[str, Any] = Depends(require_auth)) -> dict[str, Any]:
    if not _is_ceus_owner(sess.get("username")):
        raise HTTPException(status_code=403, detail="Ceus is restricted to the configured owner account")
    return sess


def _require_csrf(request: Request) -> None:
    if request.headers.get("x-requested-with") != "muxceus":
        raise HTTPException(status_code=403, detail="Missing X-Requested-With header")


def _make_qr_svg_data_uri(uri: str) -> str:
    img = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathImage, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"


# --- Auth models & routes ---

class LoginBody(BaseModel):
    username: str = "admin"
    password: str
    totp_code: str = ""


class ChangePasswordBody(BaseModel):
    current_password: str
    new_password: str


class TotpQrBody(BaseModel):
    current_password: str


class SettingsUpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    retention_days: int | None = Field(default=None, ge=1, le=365)
    snapshot_quota_bytes: int | None = Field(default=None, ge=50 * 1024 * 1024, le=20 * 1024 * 1024 * 1024)
    snapshot_max_file_bytes: int | None = Field(default=None, ge=16 * 1024, le=5 * 1024 * 1024)
    file_debounce_seconds: float | None = Field(default=None, ge=1.0, le=120.0)
    discord_enabled: bool | None = None
    discord_guild_id: str | None = None
    discord_channel_name: str | None = None
    discord_debounce_seconds: float | None = Field(default=None, ge=2.0, le=300.0)
    discord_min_severity: Literal["debug", "info", "warning", "critical"] | None = None
    discord_notify_file_changes: bool | None = None
    discord_notify_ssh_healthchecks: bool | None = None
    enforce_ip_allowlist: bool | None = None
    allowed_tailscale_ips: list[str] | None = None
    extra_ignore_substrings: list[str] | None = None
    session_ttl_hours: int | None = Field(default=None, ge=1, le=168)
    require_totp: bool | None = None
    watch_enabled: bool | None = None


class KillBody(BaseModel):
    signal: str = "SIGTERM"


class BanBody(BaseModel):
    ip: str
    jail: str = "sshd"


@app.get("/api/auth/me")
def auth_me(request: Request):
    cfg = load_settings()
    sess = get_session(db, request.cookies.get(COOKIE_NAME))
    base = {
        "require_totp": cfg.require_totp,
        "client_ip": request.state.client_ip,
        "device_name": request.state.device_name,
        "host_label": HOST_LABEL,
        "watch_root": str(WATCH_ROOT),
    }
    if not sess:
        return {"authenticated": False, **base}
    return {
        "authenticated": True,
        "username": sess["username"],
        "is_ceus_owner": _is_ceus_owner(sess["username"]),
        "ceus_enabled": bool(CEUS_ENABLED),
        **base,
    }


@app.post("/api/auth/login")
def auth_login(body: LoginBody, request: Request, response: Response):
    ip = request.state.client_ip
    dev = request.state.device_name
    locked = rate_limiter.check_locked(ip)
    if locked > 0:
        raise HTTPException(status_code=429, detail=f"Too many attempts. Locked for {locked}s.")

    username = body.username.strip()
    with db.read() as conn:
        user = conn.execute("SELECT * FROM admin_users WHERE username = ?", (username,)).fetchone()
    cfg = load_settings()
    pw_ok = bool(user and verify_password(body.password, user["password_hash"]))
    totp_ok = True
    matched_step: int | None = None
    if pw_ok and cfg.require_totp and user["totp_enabled"]:
        last_counter = db.get_state(f"totp_last_counter:{user['username']}", None)
        matched_step = verify_totp_step(user["totp_secret"], body.totp_code, last_counter=last_counter)
        totp_ok = matched_step is not None

    if not pw_ok or not totp_ok:
        lock_sec = rate_limiter.record_failure(ip)
        reason = "invalid_password" if not pw_ok else "invalid_totp"
        now_t = now_ms()
        # Notify immediately on lockout, otherwise at most once per minute per IP.
        should_notify = bool(lock_sec) or (db.get_state(f"login_fail_notify:{ip}", 0) or 0) + 60_000 <= now_t
        if should_notify:
            db.set_state(f"login_fail_notify:{ip}", now_t)
        bus.emit(
            {
                "ts": now_iso(),
                "ts_ms": now_t,
                "source": "muxceus",
                "category": "security",
                "action": "login_failed",
                "severity": "critical" if lock_sec else "warning",
                "actor": username,
                "device_name": dev,
                "device_ip": ip,
                "confidence": "exact",
                "summary": f"Muxceus login failed ({reason}) for {username} from {dev} ({ip})" + (f" [LOCKED {lock_sec}s]" if lock_sec else ""),
                "dedup_key": f"mx:loginfail:{ip}:{now_t}",
            },
            notify_discord=should_notify,
        )
        raise HTTPException(status_code=401, detail="Invalid credentials or 2FA code")

    if matched_step is not None:
        db.set_state(f"totp_last_counter:{user['username']}", matched_step)
    rate_limiter.clear(ip)
    token, exp = create_session(
        db,
        user["username"],
        ip,
        dev,
        request.headers.get("user-agent", ""),
        ttl_hours=cfg.session_ttl_hours,
    )
    remote_peer = request.client.host if request.client else ""
    trusted_https = (
        request.url.scheme == "https"
        or PUBLIC_ORIGIN.startswith("https://")
        or (TRUST_PROXY_HEADERS and remote_peer in TRUSTED_PROXY_IPS and request.headers.get("x-forwarded-proto") == "https")
    )
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=int(cfg.session_ttl_hours * 3600),
        httponly=True,
        secure=trusted_https,
        samesite="strict",
        path="/",
    )
    bus.emit(
        {
            "ts": now_iso(),
            "ts_ms": now_ms(),
            "source": "muxceus",
            "category": "network",
            "action": "dashboard_login",
            "severity": "info",
            "actor": user["username"],
            "device_name": dev,
            "device_ip": ip,
            "confidence": "exact",
            "summary": f"Muxceus login succeeded for {user['username']} from {dev} ({ip})",
            "dedup_key": f"mx:login:{hash_session_token(token)[:12]}:{now_ms()}",
        },
        notify_discord=True,
    )
    return {"ok": True, "username": user["username"], "expires_at": exp}


@app.post("/api/auth/logout")
def auth_logout(request: Request, response: Response):
    _require_csrf(request)
    revoke_session(db, request.cookies.get(COOKIE_NAME))
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@app.post("/api/auth/totp-qr")
def auth_totp_qr(body: TotpQrBody, request: Request, sess: dict[str, Any] = Depends(require_auth)):
    _require_csrf(request)
    with db.read() as conn:
        user = conn.execute("SELECT username, password_hash, totp_secret FROM admin_users WHERE username = ?", (sess["username"],)).fetchone()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if not verify_password(body.current_password, user["password_hash"]):
        raise HTTPException(status_code=403, detail="Current password is incorrect")
    uri = build_otpauth_uri(user["totp_secret"], user["username"])
    return {"qr_data_uri": _make_qr_svg_data_uri(uri), "username": user["username"]}


@app.post("/api/auth/change-password")
def auth_change_password(body: ChangePasswordBody, request: Request, sess: dict[str, Any] = Depends(require_auth)):
    _require_csrf(request)
    if len(body.new_password) < 10:
        raise HTTPException(status_code=400, detail="New password must be at least 10 characters")
    with db.read() as conn:
        user = conn.execute("SELECT * FROM admin_users WHERE username = ?", (sess["username"],)).fetchone()
    if not user or not verify_password(body.current_password, user["password_hash"]):
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    reset_admin_credentials(db, sess["username"], new_password=body.new_password)
    db.append_audit(
        user_id=sess["username"], client_ip=request.state.client_ip, device_name=request.state.device_name,
        action_type="change_password", target=sess["username"], params={}, result="ok", detail="Password rotated",
    )
    return {"ok": True}


@app.post("/api/auth/rotate-totp")
def auth_rotate_totp(request: Request, sess: dict[str, Any] = Depends(require_auth)):
    _require_csrf(request)
    res = reset_admin_credentials(db, sess["username"], reset_totp=True)
    db.append_audit(
        user_id=sess["username"], client_ip=request.state.client_ip, device_name=request.state.device_name,
        action_type="rotate_totp", target=sess["username"], params={}, result="ok", detail="TOTP secret rotated",
    )
    return {"ok": True, "totp_secret": res["totp_secret"], "otpauth_uri": res["otpauth_uri"], "qr_data_uri": _make_qr_svg_data_uri(res["otpauth_uri"])}


# --- Overview & Live Stream ---

@contextmanager
def _report_data():
    """Read totals and counter adjustments from one consistent SQLite snapshot."""
    with db.read() as conn:
        if conn.in_transaction:
            yield conn
        else:
            with conn:
                conn.execute("BEGIN")
                yield conn


_USAGE_COLUMNS = """
    CASE WHEN json_valid(details_json) THEN
        CASE WHEN json_type(details_json, ?1) = 'text' THEN json_extract(details_json, ?1) END
    END AS series,
    input_tokens, cached_input_tokens, output_tokens, cost_usd
"""


# Sensitive file changes are also security alerts. Count each event once in each applicable view.
_FILE_ACTIVITY = "(category = 'file' OR (source = 'fs-watcher' AND category = 'security' AND file_path IS NOT NULL))"
# Ceus runs in an isolated non-root HOME, so its usage is never included in root CLI/T3 scans.
_INDEPENDENT_CEUS_SQL = "(COALESCE(gateway, '') = 'ceus' OR COALESCE(source, '') = 'ceus')"


def _legacy_baselines(conn: sqlite3.Connection, source: str, action: str, id_path: str, start_ms: int):
    # Imports without collector keys cannot use an index by session. Bound the lookback per source.
    latest = {}
    for row in conn.execute(
        f"""
        SELECT {_USAGE_COLUMNS}, action FROM events
        WHERE source = ? AND ts_ms < ? ORDER BY ts_ms DESC, id DESC LIMIT 500
        """,
        (id_path, source, start_ms),
    ):
        if row["action"] == action and row["series"]:
            latest.setdefault(row["series"], row)
    return latest


def _usage_overlaps(conn: sqlite3.Connection, window: tuple[int, int]):
    """Yield the amounts already counted by an earlier snapshot of the same session."""
    for source, action, id_path, prefix in (
        ("codex", "thread_activity", "$.thread_id", "codex:t:"),
        ("hermes", "session_activity", "$.session_id", "hermes:s:"),
    ):
        previous = {}
        legacy = None
        rows = conn.execute(
            f"""
            SELECT {_USAGE_COLUMNS},
                   CASE WHEN source = 'codex' AND json_valid(details_json)
                        THEN json_extract(details_json, '$.originator') END AS originator,
                   dedup_key, COALESCE(agent, source) AS agent,
                   COALESCE(provider, 'unknown') AS provider, model, COALESCE(gateway, source) AS gateway
            FROM events
            WHERE source = ? AND action = ? AND category = 'agent' AND ts_ms >= ? AND ts_ms < ?
            ORDER BY ts_ms, id
            """,
            (id_path, source, action, *window),
        )
        for row in rows:
            series = row["series"]
            if not isinstance(series, str) or not series.strip():
                continue
            if series not in previous:
                # The collectors suffix each unique dedup key with the epoch timestamp.
                # Seek directly to the preceding observation, even outside the report window.
                key = row["dedup_key"] or ""
                start = f"{prefix}{series}:"
                if key.startswith(start) and key[len(start):].isdigit():
                    prior = conn.execute(
                        f"""
                        SELECT {_USAGE_COLUMNS} FROM events WHERE dedup_key >= ? AND dedup_key < ?
                        ORDER BY dedup_key DESC LIMIT 1
                        """,
                        (id_path, start, key),
                    ).fetchone()
                    if prior and prior["series"] == series:
                        previous[series] = prior
                else:
                    if legacy is None:
                        legacy = _legacy_baselines(conn, source, action, id_path, window[0])
                    previous[series] = legacy.get(series)
            prior = previous.get(series)
            previous[series] = row
            if prior is None:
                continue
            for metric in ("input_tokens", "cached_input_tokens", "output_tokens", "cost_usd"):
                # A counter reset starts a new contribution at its current value.
                if prior[metric] and row[metric] is not None and row[metric] >= prior[metric]:
                    yield row, metric, prior[metric]


def _t3_usage(
    days: int,
    end_ms: int,
    ag_ids: set[str],
    ag_remote_kinds: dict[str, str] | None = None,
    codex_discord_ids: set[str] | None = None,
):
    summary = load_t3_usage_summary()
    scan = load_t3_codex_scan()
    antigravity = load_t3_antigravity(discord_ids=ag_ids, remote_kinds=ag_remote_kinds)
    if summary or scan or antigravity:
        cx_ids = discord_thread_ids(db) if codex_discord_ids is None else codex_discord_ids
        return summarize_t3_usage(summary or {}, days=days, now_ms_val=end_ms,
                                  scan=scan, antigravity=antigravity, discord_ids=cx_ids)
    return None


def _relabel_codex_gateway(
    gw: str,
    ag_name: str,
    tid: str | None,
    orig: str | None,
    cx_discord_ids: set[str],
) -> str:
    if ag_name != "codex" or gw not in ("codex", "codex-cli", "codex-gateway", "codex-mobile", "codex-t3"):
        return gw
    linked = bool(tid and tid in cx_discord_ids)
    if orig:
        _, inferred = classify_codex_origin(None, orig, discord_linked=linked)
        if inferred != "codex":
            return inferred
    if gw in ("codex", "codex-cli") and linked:
        return "codex-gateway"
    return gw


def _query_gateway_map(
    conn: sqlite3.Connection,
    window: tuple[int, int],
    ag_ids: set[str],
    ag_remote_kinds: dict[str, str],
    cx_discord_ids: set[str],
    t3: dict[str, Any] | None,
    covered_set: set[str],
) -> dict[str, dict[str, Any]]:
    by_gateway_map: dict[str, dict[str, Any]] = {}
    for row in conn.execute(
        """
        SELECT COALESCE(NULLIF(gateway, ''), source) AS gateway, COALESCE(agent, '') AS agent,
               CASE WHEN source = 'antigravity' AND json_valid(details_json)
                    THEN json_extract(details_json, '$.conversation_id') END AS ag_cid,
               CASE WHEN source = 'codex' AND json_valid(details_json)
                    THEN json_extract(details_json, '$.thread_id') END AS cx_tid,
               CASE WHEN source = 'codex' AND json_valid(details_json)
                    THEN json_extract(details_json, '$.originator') END AS cx_orig,
               COUNT(*) AS runs, SUM(CASE WHEN severity IN ('warning', 'critical') THEN 1 ELSE 0 END) AS errors,
               COALESCE(SUM(input_tokens), 0) AS input_tokens,
               COALESCE(SUM(cached_input_tokens), 0) AS cached_input_tokens,
               COALESCE(SUM(output_tokens), 0) AS output_tokens,
               COALESCE(SUM(cost_usd), 0.0) AS cost_usd
        FROM events WHERE ts_ms >= ? AND ts_ms < ? AND category IN ('agent', 'model')
        GROUP BY COALESCE(NULLIF(gateway, ''), source), COALESCE(agent, ''), ag_cid, cx_tid, cx_orig
        """,
        window,
    ):
        gw = str(row["gateway"])
        ag_name = str(row["agent"])
        if ag_name == "antigravity" and gw in ("antigravity", "antigravity-cli", "agy-gateway", "antigravity-remote", "antigravity-mobile"):
            if t3 and "antigravity" in covered_set and "antigravity" not in t3["rolling_agents"]:
                # Daily summaries cannot distinguish local conversations.
                gw = "antigravity"
            elif row["ag_cid"] and gw != "agy-gateway":
                gw = classify_antigravity_gateway(row["ag_cid"], ag_ids, ag_remote_kinds.get(row["ag_cid"]))
        if ag_name == "codex":
            gw = _relabel_codex_gateway(gw, ag_name, row["cx_tid"], row["cx_orig"], cx_discord_ids)
        if gw == "t3code":
            gw = "antigravity-t3" if ag_name == "antigravity" else ("codex-t3" if ag_name == "codex" else "t3code")
        slot = by_gateway_map.setdefault(gw, {
            "gateway": gw,
            "runs": 0,
            "errors": 0,
            "input_tokens": 0,
            "cached_input_tokens": 0,
            "output_tokens": 0,
            "cost_usd": 0.0,
        })
        slot["runs"] += int(row["runs"] or 0)
        slot["errors"] += int(row["errors"] or 0)
        slot["input_tokens"] += int(row["input_tokens"] or 0)
        slot["cached_input_tokens"] += int(row["cached_input_tokens"] or 0)
        slot["output_tokens"] += int(row["output_tokens"] or 0)
        slot["cost_usd"] += float(row["cost_usd"] or 0.0)
    return by_gateway_map


def _finalize_gateway_usage(
    by_gateway_map: dict[str, dict[str, Any]],
    t3: dict[str, Any] | None,
    covered_set: set[str],
) -> tuple[list[dict[str, Any]], bool]:
    t3_gateways = dict(t3["by_gateway"]) if t3 else {}
    codex_split = bool(t3 and "codex" in t3["rolling_agents"])

    for gw_name, stats in t3_gateways.items():
        slot = by_gateway_map.setdefault(gw_name, {"gateway": gw_name, "runs": 0, "errors": 0})
        slot["input_tokens"] = stats["input_tokens"]
        slot["cached_input_tokens"] = stats["cached_input_tokens"]
        slot["output_tokens"] = stats["output_tokens"]
        slot["cost_usd"] = stats["cost_usd"]
    if t3:
        for gw_name, slot in by_gateway_map.items():
            if "codex" in covered_set and not codex_split and (gw_name == "codex" or gw_name.startswith("codex-")):
                slot["input_tokens"] = None
                slot["cached_input_tokens"] = None
                slot["output_tokens"] = None
                slot["cost_usd"] = None
            elif "codex" in covered_set and codex_split and (gw_name == "codex" or gw_name.startswith("codex-")) and gw_name not in t3_gateways:
                slot["input_tokens"] = 0
                slot["cached_input_tokens"] = 0
                slot["output_tokens"] = 0
                slot["cost_usd"] = 0.0
            elif "antigravity" in covered_set and gw_name in ("antigravity", "antigravity-t3", "antigravity-cli", "agy-gateway", "antigravity-desktop", "antigravity-remote", "antigravity-mobile") and gw_name not in t3_gateways:
                slot["input_tokens"] = 0
                slot["cached_input_tokens"] = 0
                slot["output_tokens"] = 0
                slot["cost_usd"] = 0.0
    by_gateway = sorted(
        by_gateway_map.values(),
        key=lambda r: (r["runs"], (r["input_tokens"] or 0) + (r["cached_input_tokens"] or 0) + (r["output_tokens"] or 0)),
        reverse=True,
    )
    return by_gateway, codex_split


@app.get("/api/overview")
def api_overview(
    sess: dict[str, Any] = Depends(require_auth),
    days: Annotated[int, Query(ge=1, le=30)] = 1,
):
    hour_ms = 3_600_000
    end_ms = now_ms()
    window_ms = days * 24 * hour_ms
    start_ms = end_ms - window_ms
    bucket_ms = hour_ms if days == 1 else 24 * hour_ms
    bucket_count = window_ms // bucket_ms
    retention_days = load_settings().retention_days
    window = (start_ms, end_ms)
    ag_ids = discord_conversation_ids(db)
    ag_remote_kinds = remote_conversation_kinds()
    cx_discord_ids = discord_thread_ids(db)
    t3 = _t3_usage(days, end_ms, ag_ids, ag_remote_kinds, cx_discord_ids)
    covered = sorted(t3["by_agent"].keys()) if t3 else []
    covered_set = set(covered)
    placeholders = ",".join("?" for _ in covered)
    exclude_sql = f" AND (COALESCE(agent, '') NOT IN ({placeholders}) OR {_INDEPENDENT_CEUS_SQL})" if covered else ""
    case_sql = f"(COALESCE(agent, '') NOT IN ({placeholders}) OR {_INDEPENDENT_CEUS_SQL})" if covered else "1 = 1"

    with _report_data() as conn:
        totals = dict(conn.execute(
            f"""
            SELECT
                COUNT(*) AS events,
                COUNT(CASE WHEN severity IN ('warning', 'critical') THEN 1 END) AS alerts,
                COUNT(CASE WHEN {_FILE_ACTIVITY} THEN 1 END) AS files,
                COUNT(CASE WHEN category = 'agent' THEN 1 END) AS agent_events,
                COALESCE(SUM(CASE WHEN {case_sql} THEN input_tokens ELSE 0 END), 0) AS input_tokens,
                COALESCE(SUM(CASE WHEN {case_sql} THEN cached_input_tokens ELSE 0 END), 0) AS cached_input_tokens,
                COALESCE(SUM(CASE WHEN {case_sql} THEN output_tokens ELSE 0 END), 0) AS output_tokens,
                COALESCE(SUM(CASE WHEN {case_sql} THEN cost_usd ELSE 0.0 END), 0.0) AS cost_usd
            FROM events WHERE ts_ms >= ? AND ts_ms < ?
            """,
            (*covered, *covered, *covered, *covered, *window),
        ).fetchone())
        top_models = [
            dict(r) for r in conn.execute(
                f"""
                SELECT COALESCE(model, 'unknown') AS model, COALESCE(provider, 'unknown') AS provider,
                       COUNT(*) AS calls,
                       COALESCE(SUM(input_tokens), 0) AS input_tokens,
                       COALESCE(SUM(cached_input_tokens), 0) AS cached_input_tokens,
                       COALESCE(SUM(output_tokens), 0) AS output_tokens,
                       SUM(COALESCE(input_tokens, 0) + COALESCE(cached_input_tokens, 0) + COALESCE(output_tokens, 0)) AS tokens,
                       COALESCE(SUM(cost_usd), 0.0) AS cost_usd
                FROM events WHERE ts_ms >= ? AND ts_ms < ? AND model IS NOT NULL AND model != ''{exclude_sql}
                GROUP BY model, COALESCE(provider, 'unknown') ORDER BY calls DESC
                """,
                (*window, *covered),
            )
        ]
        by_gateway_map = _query_gateway_map(conn, window, ag_ids, ag_remote_kinds, cx_discord_ids, t3, covered_set)
        top = {(r["provider"], r["model"]): r for r in top_models}
        for row, metric, overlap in _usage_overlaps(conn, window):
            if row["agent"] in covered_set and row["gateway"] != "ceus":
                continue
            totals[metric] -= overlap
            model = top.get((row["provider"], row["model"]))
            if model is not None:
                if metric == "cost_usd":
                    model["cost_usd"] -= overlap
                else:
                    model[metric] -= overlap
                    model["tokens"] -= overlap
            gw_key = _relabel_codex_gateway(row["gateway"], row["agent"], row["series"], row["originator"], cx_discord_ids)
            gw_slot = by_gateway_map.get(gw_key)
            if gw_slot is not None:
                gw_slot[metric] -= overlap
        if t3:
            for ag_stats in t3["by_agent"].values():
                totals["input_tokens"] += ag_stats["input_tokens"]
                totals["cached_input_tokens"] += ag_stats["cached_input_tokens"]
                totals["output_tokens"] += ag_stats["output_tokens"]
                totals["cost_usd"] += ag_stats["cost_usd"]
            for m in t3["by_model"]:
                key = (m["provider"], m["model"])
                tot_tok = m["input_tokens"] + m["cached_input_tokens"] + m["output_tokens"]
                existing = top.get(key)
                if existing is None:
                    existing = {
                        "model": m["model"],
                        "provider": m["provider"],
                        "calls": 0,
                        "input_tokens": 0,
                        "cached_input_tokens": 0,
                        "output_tokens": 0,
                        "tokens": 0,
                        "cost_usd": 0.0,
                    }
                    top[key] = existing
                    top_models.append(existing)
                existing["calls"] += m["calls"]
                existing["input_tokens"] += m["input_tokens"]
                existing["cached_input_tokens"] += m["cached_input_tokens"]
                existing["output_tokens"] += m["output_tokens"]
                existing["tokens"] += tot_tok
                existing["cost_usd"] += m["cost_usd"]
        by_tokens = sorted(top_models, key=lambda r: (r["tokens"], r["calls"]), reverse=True)
        top_three = by_tokens[:3]
        other_models = by_tokens[3:]
        model_share_summary = {
            "top": top_three,
            "others": {
                "count": len(other_models),
                "calls": sum(r["calls"] for r in other_models),
                "tokens": sum(r["tokens"] for r in other_models),
            } if other_models else None,
            "total_tokens": sum(r["tokens"] for r in by_tokens),
            "total_calls": sum(r["calls"] for r in by_tokens),
        }
        top_models.sort(key=lambda r: r["calls"], reverse=True)
        top_models = top_models[:6]
        top_projects = [
            dict(r) for r in conn.execute(
                """
                SELECT COALESCE(project, 'root') AS project, COUNT(*) AS events
                FROM events WHERE ts_ms >= ? AND ts_ms < ? AND project IS NOT NULL AND project != ''
                GROUP BY project ORDER BY events DESC LIMIT 6
                """,
                window,
            )
        ]
        # Only compare periods when the complete baseline fits within retention.
        series_start_ms = start_ms - window_ms if retention_days >= 2 * days else start_ms
        # Count once at heatmap resolution, then roll up to the existing hourly/daily series.
        cells_per_bucket = 6 if days == 1 else 24 if days <= 7 else 8
        cell_ms = bucket_ms // cells_per_bucket
        first_cell = (start_ms - series_start_ms) // cell_ms
        heatmap = {key: [0] * (bucket_count * cells_per_bucket) for key in ("total", "agents", "files", "alerts")}
        buckets = [
            {"bucket_ms": t, "total": 0, "files": 0, "alerts": 0, "agents": 0}
            for t in range(series_start_ms, end_ms, bucket_ms)
        ]
        for row in conn.execute(
            f"""
            SELECT (ts_ms - ?) / ? AS bucket,
                   COUNT(*) AS total,
                   COUNT(CASE WHEN category = 'agent' THEN 1 END) AS agents,
                   COUNT(CASE WHEN {_FILE_ACTIVITY} THEN 1 END) AS files,
                   COUNT(CASE WHEN severity IN ('warning', 'critical') THEN 1 END) AS alerts
            FROM events WHERE ts_ms >= ? AND ts_ms < ?
            GROUP BY bucket
            """,
            (series_start_ms, cell_ms, series_start_ms, end_ms),
        ):
            cell = row["bucket"]
            bucket = buckets[cell // cells_per_bucket]
            for metric, values in heatmap.items():
                bucket[metric] += row[metric]
                if cell >= first_cell:
                    values[cell - first_cell] = row[metric]
        devices = [dict(r) for r in conn.execute("SELECT * FROM device_registry ORDER BY is_online DESC, hostname ASC")]
        recent_events = [
            _sanitize_event(dict(r)) for r in conn.execute(
                "SELECT * FROM events WHERE ts_ms >= ? AND ts_ms < ? ORDER BY ts_ms DESC, id DESC LIMIT 12",
                window,
            )
        ]

    enrich_t3_runs(recent_events)
    by_gateway, _ = _finalize_gateway_usage(by_gateway_map, t3, covered_set)
    units = list_restartable_units()
    online_units = sum(1 for u in units if u["active_state"] == "active")
    online_devices = sum(1 for d in devices if d["is_online"])
    current = buckets[-bucket_count:]
    previous = buckets[:-bucket_count]
    return {
        "days": days,
        "retention_days": retention_days,
        "bucket_hours": bucket_ms // hour_ms,
        "period_totals": totals,
        "heatmap": heatmap,
        "activity_series": current,
        "previous_activity_series": previous,
        # Keep the original contract for existing 24-hour clients.
        **({
            "totals": {f"{metric}_24h": value for metric, value in totals.items()},
            "hourly_series": current,
            "previous_hourly_series": previous,
        } if days == 1 else {}),
        "units_summary": {"active": online_units, "total": len(units), "units": units},
        "devices_summary": {"online": online_devices, "total": len(devices), "devices": devices},
        "host_telemetry": read_host_telemetry(),
        "model_share_summary": model_share_summary,
        "by_gateway": by_gateway,
        "top_models": top_models,
        "top_projects": top_projects,
        "recent_events": recent_events,
        "snapshots": get_snapshot_stats(db),
        "discord": discord_notifier.status(),
        "db_size_bytes": db.path.stat().st_size if db.path.exists() else 0,
    }


@app.get("/api/events")
def api_events(
    q: str = "",
    source: str = "",
    category: str = "",
    severity: str = "",
    agent: str = "",
    model: str = "",
    gateway: str = "",
    device_ip: str = "",
    project: str = "",
    confidence: str = "",
    hide_noise: bool = True,
    before_id: int | None = None,
    limit: int = Query(80, ge=1, le=300),
    sess: dict[str, Any] = Depends(require_auth),
):
    where: list[str] = ["1=1"]
    params: list[Any] = []
    if q.strip():
        safe_q = q.strip().replace('"', '""')
        where.append("e.id IN (SELECT rowid FROM events_fts WHERE events_fts MATCH ?)")
        params.append(f'"{safe_q}"*')
    if category == "agent_model":
        where.append("e.category IN ('agent', 'model')")
        category = ""
    elif category == "file_changes":
        where.append(_FILE_ACTIVITY)
        category = ""
    for col, val in (
        ("source", source),
        ("category", category),
        ("severity", severity),
        ("agent", agent),
        ("model", model),
        ("gateway", gateway),
        ("device_ip", device_ip),
        ("project", project),
        ("confidence", confidence),
    ):
        if val.strip():
            where.append(f"e.{col} = ?")
            params.append(val.strip())
    if hide_noise:
        where.append("e.action != 'ssh_healthcheck'")
    if before_id is not None:
        # Delayed collector updates can have a higher ID but an older timestamp.
        where.append("(e.ts_ms, e.id) < (SELECT ts_ms, id FROM events WHERE id = ?)")
        params.append(before_id)

    sql = f"SELECT e.* FROM events e WHERE {' AND '.join(where)} ORDER BY e.ts_ms DESC, e.id DESC LIMIT ?"
    params.append(limit)
    with db.read() as conn:
        rows = [_sanitize_event(dict(r)) for r in conn.execute(sql, params)]
    enrich_t3_runs(rows)
    return {"events": rows}


@app.get("/api/stream")
async def api_stream(request: Request, sess: dict[str, Any] = Depends(require_auth)):
    q = bus.subscribe()

    async def gen():
        try:
            yield "event: ready\ndata: {\"ok\":true}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15.0)
                    yield f"data: {json.dumps(_sanitize_event(dict(ev)), ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            bus.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# --- Projects ---

@app.get("/api/projects")
def api_projects(
    days: Annotated[int, Query(ge=0, le=365)] = 0,
    sess: dict[str, Any] = Depends(require_auth),
):
    return list_projects_inventory(db, days=days)


# --- Agents & Models ---

def _compute_agents_models(days: int) -> dict[str, Any]:
    end_ms = now_ms()
    window = (end_ms - days * 86_400_000, end_ms)
    ag_ids = discord_conversation_ids(db)
    ag_remote_kinds = remote_conversation_kinds()
    cx_discord_ids = discord_thread_ids(db)
    t3 = _t3_usage(days, end_ms, ag_ids, ag_remote_kinds, cx_discord_ids)
    covered = sorted(t3["by_agent"].keys()) if t3 else []
    covered_set = set(covered)
    placeholders = ",".join("?" for _ in covered)
    exclude_sql = f" AND (COALESCE(agent, '') NOT IN ({placeholders}) OR {_INDEPENDENT_CEUS_SQL})" if covered else ""

    with _report_data() as conn:
        by_agent = [
            dict(r) for r in conn.execute(
                f"""
                SELECT COALESCE(agent, source) AS agent, COUNT(*) AS runs,
                       SUM(CASE WHEN severity IN ('warning', 'critical') THEN 1 ELSE 0 END) AS errors,
                       COALESCE(SUM(input_tokens), 0) AS input_tokens,
                       COALESCE(SUM(cached_input_tokens), 0) AS cached_input_tokens,
                       COALESCE(SUM(output_tokens), 0) AS output_tokens,
                       COALESCE(SUM(cost_usd), 0.0) AS cost_usd,
                       COALESCE(SUM(CASE WHEN {_INDEPENDENT_CEUS_SQL} THEN input_tokens ELSE 0 END), 0) AS _ceus_input_tokens,
                       COALESCE(SUM(CASE WHEN {_INDEPENDENT_CEUS_SQL} THEN cached_input_tokens ELSE 0 END), 0) AS _ceus_cached_input_tokens,
                       COALESCE(SUM(CASE WHEN {_INDEPENDENT_CEUS_SQL} THEN output_tokens ELSE 0 END), 0) AS _ceus_output_tokens,
                       COALESCE(SUM(CASE WHEN {_INDEPENDENT_CEUS_SQL} THEN cost_usd ELSE 0.0 END), 0.0) AS _ceus_cost_usd
                FROM events WHERE ts_ms >= ? AND ts_ms < ? AND category = 'agent'
                GROUP BY COALESCE(agent, source) ORDER BY runs DESC
                """,
                window,
            )
        ]
        by_model = [
            dict(r) for r in conn.execute(
                f"""
                SELECT COALESCE(provider, 'unknown') AS provider, COALESCE(model, 'unknown') AS model,
                       COALESCE(gateway, source) AS gateway, COUNT(*) AS calls,
                       COALESCE(SUM(input_tokens), 0) AS input_tokens,
                       COALESCE(SUM(cached_input_tokens), 0) AS cached_input_tokens,
                       COALESCE(SUM(output_tokens), 0) AS output_tokens,
                       COALESCE(SUM(cost_usd), 0.0) AS cost_usd,
                       MAX(ts) AS last_used
                FROM events WHERE ts_ms >= ? AND ts_ms < ? AND model IS NOT NULL AND model != ''{exclude_sql}
                GROUP BY COALESCE(provider, 'unknown'), model, COALESCE(gateway, source) ORDER BY calls DESC
                """,
                (*window, *covered),
            )
        ]
        by_gateway_map = _query_gateway_map(conn, window, ag_ids, ag_remote_kinds, cx_discord_ids, t3, covered_set)
        agents = {r["agent"]: r for r in by_agent}
        models = {(r["provider"], r["model"], r["gateway"]): r for r in by_model}
        for row, metric, overlap in _usage_overlaps(conn, window):
            if row["agent"] in covered_set and row["gateway"] != "ceus":
                continue
            if row["agent"] in agents:
                agents[row["agent"]][metric] -= overlap
            model = models.get((row["provider"], row["model"], row["gateway"]))
            if model is not None:
                model[metric] -= overlap
            gw_key = _relabel_codex_gateway(row["gateway"], row["agent"], row["series"], row["originator"], cx_discord_ids)
            gw_slot = by_gateway_map.get(gw_key)
            if gw_slot is not None:
                gw_slot[metric] -= overlap
        recent_runs = [
            _sanitize_event(dict(r)) for r in conn.execute(
                """
                SELECT * FROM events WHERE ts_ms >= ? AND ts_ms < ? AND category IN ('agent', 'model')
                ORDER BY ts_ms DESC, id DESC LIMIT 40
                """,
                window,
            )
        ]

    enrich_t3_runs(recent_runs)
    t3_models = list(t3["by_model"]) if t3 else []
    by_gateway, codex_split = _finalize_gateway_usage(by_gateway_map, t3, covered_set)

    if t3:
        for agent_name, stats in t3["by_agent"].items():
            entry = agents.get(agent_name)
            if entry is None:
                entry = {
                    "agent": agent_name,
                    "runs": 0,
                    "errors": 0,
                    "_ceus_input_tokens": 0,
                    "_ceus_cached_input_tokens": 0,
                    "_ceus_output_tokens": 0,
                    "_ceus_cost_usd": 0.0,
                }
                agents[agent_name] = entry
                by_agent.append(entry)
            # Add independent Ceus usage back on top of T3 totals (never double-counted).
            entry["input_tokens"] = stats["input_tokens"] + int(entry.get("_ceus_input_tokens") or 0)
            entry["cached_input_tokens"] = stats["cached_input_tokens"] + int(entry.get("_ceus_cached_input_tokens") or 0)
            entry["output_tokens"] = stats["output_tokens"] + int(entry.get("_ceus_output_tokens") or 0)
            entry["cost_usd"] = stats["cost_usd"] + float(entry.get("_ceus_cost_usd") or 0.0)
        by_agent.sort(key=lambda r: (r["runs"], r["input_tokens"] + r["cached_input_tokens"] + r["output_tokens"]), reverse=True)
        by_model.extend(t3_models)
        by_model.sort(key=lambda r: r["calls"], reverse=True)

    for entry in by_agent:
        entry.pop("_ceus_input_tokens", None)
        entry.pop("_ceus_cached_input_tokens", None)
        entry.pop("_ceus_output_tokens", None)
        entry.pop("_ceus_cost_usd", None)

    payload: dict[str, Any] = {
        "days": days,
        "by_agent": by_agent,
        "by_gateway": by_gateway,
        "by_model": by_model,
        "recent_runs": recent_runs,
    }
    if t3:
        payload["usage_meta"] = {
            "t3_summary_read_at": t3["read_at"],
            "t3_summary_since": t3["since_day"],
            "t3_summary_until": t3["until_day"],
            "t3_summary_tz": t3["time_zone"],
            "t3_covered_agents": covered,
            "t3_rolling_agents": t3["rolling_agents"],
            "codex_gateway_split": codex_split,
        }
    return payload


@app.get("/api/agents-models")
def api_agents_models(days: int = Query(7, ge=1, le=30), sess: dict[str, Any] = Depends(require_auth)):
    return _compute_agents_models(days)


# --- Gateways ---

@app.get("/api/gateways")
def api_gateways(sess: dict[str, Any] = Depends(require_auth)):
    units = list_restartable_units()
    with db.read() as conn:
        latest_samples: dict[str, dict[str, Any]] = {}
        for u in units:
            row = conn.execute(
                "SELECT * FROM gateway_samples WHERE unit = ? ORDER BY ts_ms DESC LIMIT 1",
                (u["unit"],),
            ).fetchone()
            if row:
                latest_samples[u["unit"]] = dict(row)
        gw_events = [
            _sanitize_event(dict(r)) for r in conn.execute(
                "SELECT * FROM events WHERE category = 'gateway' ORDER BY ts_ms DESC LIMIT 40"
            )
        ]
    enriched = []
    for u in units:
        s = latest_samples.get(u["unit"], {})
        enriched.append({**u, "listen_port": s.get("listen_port"), "port_open": bool(s.get("port_open")), "latency_ms": s.get("latency_ms")})
    return {"gateways": enriched, "events": gw_events}


# --- Devices & SSH ---

@app.get("/api/devices")
def api_devices(hide_noise: bool = True, sess: dict[str, Any] = Depends(require_auth)):
    with db.read() as conn:
        devices = [dict(r) for r in conn.execute("SELECT * FROM device_registry ORDER BY is_online DESC, is_owner DESC, hostname ASC")]
        sql = "SELECT * FROM events WHERE category IN ('network', 'security')"
        if hide_noise:
            sql += " AND action != 'ssh_healthcheck'"
        sql += " ORDER BY ts_ms DESC LIMIT 80"
        net_events = [_sanitize_event(dict(r)) for r in conn.execute(sql)]
    return {"devices": devices, "events": net_events, "fail2ban": list_fail2ban_bans()}


# --- Files & Rollback ---

@app.get("/api/files")
def api_files(
    project: str = "",
    op: str = "",
    confidence: str = "",
    q: str = "",
    limit: int = Query(100, ge=1, le=300),
    sess: dict[str, Any] = Depends(require_auth),
):
    where = ["1=1"]
    params: list[Any] = []
    if project.strip():
        where.append("project = ?")
        params.append(project.strip())
    if op.strip():
        where.append("op = ?")
        params.append(op.strip())
    if confidence.strip():
        where.append("confidence = ?")
        params.append(confidence.strip())
    if q.strip():
        where.append("file_path LIKE ?")
        params.append(f"%{q.strip()}%")
    params.append(limit)
    with db.read() as conn:
        rows = [dict(r) for r in conn.execute(f"SELECT * FROM file_changes WHERE {' AND '.join(where)} ORDER BY ts_ms DESC LIMIT ?", params)]
        projects = [r[0] for r in conn.execute("SELECT DISTINCT project FROM file_changes WHERE project IS NOT NULL ORDER BY project ASC")]
    return {"changes": rows, "projects": projects, "snapshots": get_snapshot_stats(db), "watch_root": str(WATCH_ROOT)}


@app.get("/api/files/{change_id}/rollback-preview")
def api_rollback_preview(change_id: int, sess: dict[str, Any] = Depends(require_auth)):
    try:
        return get_rollback_preview(db, change_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except PermissionError as e:
        raise HTTPException(status_code=403, detail=str(e))


@app.post("/api/files/{change_id}/rollback")
def api_rollback_exec(change_id: int, request: Request, sess: dict[str, Any] = Depends(require_auth)):
    _require_csrf(request)
    res = control_plane.rollback_file(
        file_change_id=change_id,
        user_id=sess["username"],
        client_ip=request.state.client_ip,
        device_name=request.state.device_name,
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("detail", "Rollback failed"))
    return res


# --- Controls ---

@app.get("/api/controls/units")
def api_ctl_units(sess: dict[str, Any] = Depends(require_auth)):
    return {"units": list_restartable_units()}


@app.post("/api/controls/units/{unit}/restart")
def api_ctl_restart(unit: str, request: Request, sess: dict[str, Any] = Depends(require_auth)):
    _require_csrf(request)
    res = control_plane.restart_unit(
        unit=unit,
        user_id=sess["username"],
        client_ip=request.state.client_ip,
        device_name=request.state.device_name,
    )
    if not res["ok"]:
        raise HTTPException(status_code=400, detail=res["detail"])
    return res


@app.get("/api/controls/processes")
def api_ctl_procs(sess: dict[str, Any] = Depends(require_auth)):
    return {"processes": list_processes(80)}


@app.post("/api/controls/processes/{pid}/kill")
def api_ctl_kill(pid: int, body: KillBody, request: Request, sess: dict[str, Any] = Depends(require_auth)):
    _require_csrf(request)
    res = control_plane.kill_process(
        pid=pid,
        sig=body.signal,
        user_id=sess["username"],
        client_ip=request.state.client_ip,
        device_name=request.state.device_name,
    )
    if not res["ok"]:
        raise HTTPException(status_code=400, detail=res["detail"])
    return res


@app.get("/api/controls/bans")
def api_ctl_bans(sess: dict[str, Any] = Depends(require_auth)):
    return list_fail2ban_bans()


@app.post("/api/controls/bans")
def api_ctl_ban(body: BanBody, request: Request, sess: dict[str, Any] = Depends(require_auth)):
    _require_csrf(request)
    res = control_plane.ban_ip(
        ip=body.ip, jail=body.jail,
        user_id=sess["username"], client_ip=request.state.client_ip, device_name=request.state.device_name,
    )
    if not res["ok"]:
        raise HTTPException(status_code=400, detail=res["detail"])
    return res


@app.delete("/api/controls/bans")
def api_ctl_unban(body: BanBody, request: Request, sess: dict[str, Any] = Depends(require_auth)):
    _require_csrf(request)
    res = control_plane.unban_ip(
        ip=body.ip, jail=body.jail,
        user_id=sess["username"], client_ip=request.state.client_ip, device_name=request.state.device_name,
    )
    if not res["ok"]:
        raise HTTPException(status_code=400, detail=res["detail"])
    return res


@app.get("/api/controls/audit")
def api_ctl_audit(limit: int = Query(100, ge=1, le=300), sess: dict[str, Any] = Depends(require_auth)):
    with db.read() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM control_audit ORDER BY ts_ms DESC LIMIT ?", (limit,))]
    return {"audit": rows}


# --- Settings ---

@app.get("/api/settings")
def api_get_settings(sess: dict[str, Any] = Depends(require_auth)):
    return {
        "settings": load_settings().to_dict(),
        "discord": discord_notifier.status(),
        "snapshots": get_snapshot_stats(db),
        "db_size_bytes": db.path.stat().st_size if db.path.exists() else 0,
        "watch_root": str(WATCH_ROOT),
    }


@app.put("/api/settings")
def api_put_settings(payload: SettingsUpdateBody, request: Request, sess: dict[str, Any] = Depends(require_auth)):
    _require_csrf(request)
    updates = payload.model_dump(exclude_none=True)
    if "discord_guild_id" in updates and updates["discord_guild_id"] and not DISCORD_SNOWFLAKE_RE.match(updates["discord_guild_id"].strip()):
        raise HTTPException(status_code=400, detail="discord_guild_id must be a 15-22 digit Discord snowflake")
    if "discord_channel_name" in updates and not DISCORD_CHANNEL_RE.match(updates["discord_channel_name"].strip().lstrip("#")):
        raise HTTPException(status_code=400, detail="Invalid discord_channel_name")
    try:
        cfg = save_settings(updates)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.append_audit(
        user_id=sess["username"], client_ip=request.state.client_ip, device_name=request.state.device_name,
        action_type="update_settings", target="settings.json",
        params={"keys": sorted(updates.keys())}, result="ok", detail="Settings updated",
    )
    return {"ok": True, "settings": cfg.to_dict()}


@app.post("/api/settings/discord-test")
async def api_discord_test(request: Request, sess: dict[str, Any] = Depends(require_auth)):
    _require_csrf(request)
    res = await discord_notifier.send_test_message()
    return res


@app.post("/api/settings/prune")
def api_manual_prune(request: Request, sess: dict[str, Any] = Depends(require_auth)):
    _require_csrf(request)
    cfg = load_settings()
    res = db.prune(cfg.retention_days, cfg.snapshot_quota_bytes)
    db.append_audit(
        user_id=sess["username"], client_ip=request.state.client_ip, device_name=request.state.device_name,
        action_type="manual_prune", target="database", params=res, result="ok", detail=str(res),
    )
    return {"ok": True, "pruned": res}


# --- Ceus (Owner-Only Private Assistant & Alert Inbox) ---

class CeusChatBody(BaseModel):
    message: str
    model: str | None = None
    selected_event_id: int | None = None
    timeframe_hours: int | None = None
    context_scope: list[str] | None = None


class CeusModelBody(BaseModel):
    model: str


class CeusResetBody(BaseModel):
    clear_messages: bool = True


class CeusMemoryBody(BaseModel):
    content: str
    category: str = "note"


@app.get("/api/ceus/status")
async def api_ceus_status(sess: dict[str, Any] = Depends(require_ceus_owner)):
    return await ceus_service.status()


@app.get("/api/ceus/history")
def api_ceus_history(
    limit: int = Query(120, ge=1, le=200),
    sess: dict[str, Any] = Depends(require_ceus_owner),
):
    return {
        "state": ceus_service.store.get_state(),
        "messages": ceus_service.store.list_messages(limit=limit),
    }


@app.put("/api/ceus/model")
def api_ceus_set_model(body: CeusModelBody, request: Request, sess: dict[str, Any] = Depends(require_ceus_owner)):
    _require_csrf(request)
    try:
        state = ceus_service.set_model(body.model)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "state": state}


@app.post("/api/ceus/chat")
async def api_ceus_chat(body: CeusChatBody, request: Request, sess: dict[str, Any] = Depends(require_ceus_owner)):
    _require_csrf(request)
    if body.model is not None:
        try:
            validate_model(body.model)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
    if not (body.message or "").strip():
        raise HTTPException(status_code=400, detail="Message cannot be empty.")
    if len(body.message) > 8_000:
        raise HTTPException(status_code=400, detail="Message exceeds maximum length of 8000 characters.")
    if ceus_service._active_lock.locked():
        raise HTTPException(status_code=409, detail="Ceus is already answering another request.")

    async def gen():
        try:
            async for chunk in ceus_service.stream_chat(
                message=body.message,
                model=body.model,
                selected_event_id=body.selected_event_id,
                timeframe_hours=body.timeframe_hours,
                context_scope=body.context_scope,
                is_disconnected=request.is_disconnected,
            ):
                yield chunk
        except ValueError as exc:
            yield f"event: error\ndata: {json.dumps({'code': 'bad_request', 'message': str(exc)})}\n\n"

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-store", "X-Accel-Buffering": "no"},
    )


@app.post("/api/ceus/compact")
async def api_ceus_compact(request: Request, sess: dict[str, Any] = Depends(require_ceus_owner)):
    _require_csrf(request)
    res = await ceus_service.compact()
    if not res.get("ok"):
        status = 409 if res.get("code") == "busy" else (503 if res.get("code") in ("unavailable", "disabled") else 400)
        raise HTTPException(status_code=status, detail=res.get("message", "Could not compact conversation."))
    return res


@app.post("/api/ceus/reset")
async def api_ceus_reset(body: CeusResetBody, request: Request, sess: dict[str, Any] = Depends(require_ceus_owner)):
    _require_csrf(request)
    res = await ceus_service.reset(clear_messages=body.clear_messages)
    if not res.get("ok"):
        raise HTTPException(status_code=409, detail=res.get("message", "Could not reset conversation."))
    return res


@app.get("/api/ceus/memory")
def api_ceus_memory_list(sess: dict[str, Any] = Depends(require_ceus_owner)):
    return {
        "items": ceus_service.store.list_memory(),
        "budget": ceus_service.store.memory_budget(),
    }


@app.post("/api/ceus/memory")
def api_ceus_memory_add(body: CeusMemoryBody, request: Request, sess: dict[str, Any] = Depends(require_ceus_owner)):
    _require_csrf(request)
    try:
        item = ceus_service.store.add_memory(body.content, body.category)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"ok": True, "item": item, "budget": ceus_service.store.memory_budget()}


@app.put("/api/ceus/memory/{mem_id}")
def api_ceus_memory_update(mem_id: int, body: CeusMemoryBody, request: Request, sess: dict[str, Any] = Depends(require_ceus_owner)):
    _require_csrf(request)
    try:
        item = ceus_service.store.update_memory(mem_id, body.content, body.category)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not item:
        raise HTTPException(status_code=404, detail="Memory note not found")
    return {"ok": True, "item": item, "budget": ceus_service.store.memory_budget()}


@app.delete("/api/ceus/memory/{mem_id}")
def api_ceus_memory_delete(mem_id: int, request: Request, sess: dict[str, Any] = Depends(require_ceus_owner)):
    _require_csrf(request)
    if not ceus_service.store.delete_memory(mem_id):
        raise HTTPException(status_code=404, detail="Memory note not found")
    return {"ok": True, "budget": ceus_service.store.memory_budget()}


@app.get("/api/ceus/alerts")
def api_ceus_alerts_list(
    status: str = "",
    include_dismissed: bool = False,
    limit: int = Query(80, ge=1, le=200),
    sess: dict[str, Any] = Depends(require_ceus_owner),
):
    return {
        "alerts": ceus_service.store.list_alerts(status=status, include_dismissed=include_dismissed, limit=limit),
        "unread_count": ceus_service.store.unread_alert_count(),
    }


@app.post("/api/ceus/alerts/read-all")
def api_ceus_alerts_read_all(request: Request, sess: dict[str, Any] = Depends(require_ceus_owner)):
    _require_csrf(request)
    count = ceus_service.store.mark_all_alerts_read()
    return {"ok": True, "updated": count, "unread_count": ceus_service.store.unread_alert_count()}


@app.post("/api/ceus/alerts/{alert_id}/read")
def api_ceus_alerts_read(alert_id: int, request: Request, sess: dict[str, Any] = Depends(require_ceus_owner)):
    _require_csrf(request)
    if not ceus_service.store.mark_alert_read(alert_id):
        raise HTTPException(status_code=404, detail="Alert not found")
    return {"ok": True, "unread_count": ceus_service.store.unread_alert_count()}


@app.post("/api/ceus/alerts/dismiss-all")
def api_ceus_alerts_dismiss_all(request: Request, sess: dict[str, Any] = Depends(require_ceus_owner)):
    _require_csrf(request)
    count = ceus_service.store.dismiss_all_alerts()
    return {"ok": True, "updated": count, "unread_count": ceus_service.store.unread_alert_count()}


@app.post("/api/ceus/alerts/{alert_id}/dismiss")
def api_ceus_alerts_dismiss(alert_id: int, request: Request, sess: dict[str, Any] = Depends(require_ceus_owner)):
    _require_csrf(request)
    if not ceus_service.store.dismiss_alert(alert_id):
        raise HTTPException(status_code=404, detail="Alert not found")
    return {"ok": True, "unread_count": ceus_service.store.unread_alert_count()}


def _session_is_ceus_owner(token: str | None) -> bool:
    sess = get_session(db, token)
    return bool(sess and _is_ceus_owner(sess.get("username")))


@app.get("/api/ceus/stream")
async def api_ceus_stream(request: Request, sess: dict[str, Any] = Depends(require_ceus_owner)):
    token = request.cookies.get(COOKIE_NAME)
    q = ceus_service.alerts.subscribe()

    async def gen():
        try:
            yield f"event: ready\ndata: {json.dumps({'ok': True, 'unread_count': ceus_service.store.unread_alert_count()})}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=15.0)
                    if not await asyncio.to_thread(_session_is_ceus_owner, token):
                        break
                    yield f"event: alert\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    if not await asyncio.to_thread(_session_is_ceus_owner, token):
                        break
                    yield ": keepalive\n\n"
        finally:
            ceus_service.alerts.unsubscribe(q)

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache, no-store", "X-Accel-Buffering": "no"},
    )


# --- Frontend SPA Static Hosting ---

if (FRONTEND_DIST / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIST / "assets")), name="assets")


@app.get("/{full_path:path}")
def serve_spa(full_path: str):
    if full_path.startswith("api/"):
        raise HTTPException(status_code=404, detail="API endpoint not found")
    if FRONTEND_DIST.is_dir():
        dist_root = FRONTEND_DIST.resolve()
        candidate = (FRONTEND_DIST / full_path).resolve()
        if full_path and str(candidate).startswith(str(dist_root) + os.sep) and candidate.is_file():
            if candidate.parent == dist_root and candidate.name == "sw.js":
                return FileResponse(
                    str(candidate),
                    media_type="text/javascript",
                    headers={"Cache-Control": "no-cache, max-age=0", "Service-Worker-Allowed": "/"},
                )
            if candidate.parent == dist_root and candidate.name == "manifest.webmanifest":
                return FileResponse(
                    str(candidate),
                    media_type="application/manifest+json",
                    headers={"Cache-Control": "no-cache"},
                )
            return FileResponse(str(candidate))
        index = FRONTEND_DIST / "index.html"
        if index.is_file():
            return FileResponse(str(index))
    return JSONResponse({"message": "Muxceus API running. Build frontend/dist to view UI."})
