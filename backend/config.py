from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


def _env_list(name: str) -> list[str]:
    raw = os.environ.get(name, "")
    return [item.strip() for item in raw.split(",") if item.strip()]


def _env_paths(name: str) -> list[Path]:
    return [Path(item).expanduser() for item in _env_list(name)]


def _env_ports(name: str) -> dict[str, int]:
    ports: dict[str, int] = {}
    for item in _env_list(name):
        if ":" not in item:
            continue
        unit, raw_port = item.rsplit(":", 1)
        unit = unit.strip()
        raw_port = raw_port.strip()
        if unit and raw_port.isdigit():
            port = int(raw_port)
            if 1 <= port <= 65535:
                ports[unit] = port
    return ports


def _env_journal_units(name: str) -> list[tuple[str, str, str | None]]:
    """Parse entries like 'unit.service:source-name:agent-name' (agent optional)."""
    units: list[tuple[str, str, str | None]] = []
    for item in _env_list(name):
        parts = [p.strip() for p in item.split(":")]
        if not parts[0]:
            continue
        unit = parts[0]
        src = parts[1] if len(parts) > 1 and parts[1] else unit.removesuffix(".service")
        agent = parts[2] if len(parts) > 2 and parts[2] else None
        units.append((unit, src, agent))
    return units


def _normalize_ip_str(value: str) -> str:
    ip = ipaddress.ip_address(value.strip())
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        return str(ip.ipv4_mapped)
    return str(ip)


def _env_ip_list(name: str) -> list[str]:
    out: list[str] = []
    for item in _env_list(name):
        try:
            out.append(_normalize_ip_str(item))
        except ValueError:
            continue
    return out


BASE_DIR = Path(__file__).resolve().parent.parent
HOME_DIR = Path.home()
DATA_DIR = Path(os.environ.get("MUXCEUS_DATA_DIR", str(BASE_DIR / "data"))).expanduser()
DB_PATH = DATA_DIR / "muxceus.db"
SNAPSHOT_DIR = DATA_DIR / "snapshots"
SETTINGS_FILE = DATA_DIR / "settings.json"
INITIAL_CREDS_FILE = DATA_DIR / "initial-credentials.json"
FRONTEND_DIST = BASE_DIR / "frontend" / "dist"

HOST = os.environ.get("MUXCEUS_HOST", "127.0.0.1")
PORT = int(os.environ.get("MUXCEUS_PORT", "8090"))
HOST_LABEL = os.environ.get("MUXCEUS_HOST_LABEL", "").strip() or socket.gethostname() or "host"
PUBLIC_ORIGIN = os.environ.get("MUXCEUS_ORIGIN", "").strip().rstrip("/")
TRUST_PROXY_HEADERS = os.environ.get("MUXCEUS_TRUST_PROXY", "1").strip().lower() not in ("0", "false", "no")
TRUSTED_PROXY_IPS = frozenset({"127.0.0.1", "::1", *_env_ip_list("MUXCEUS_TRUSTED_PROXIES")})

# Optional private read-only assistant (disabled by default; opt in via MUXCEUS_CEUS_ENABLED=1).
CEUS_ENABLED = os.environ.get("MUXCEUS_CEUS_ENABLED", "0").strip().lower() in ("1", "true", "yes", "on")
CEUS_OWNER_USERNAME = os.environ.get("MUXCEUS_CEUS_OWNER", "admin").strip() or "admin"
CEUS_SOCKET_PATH = Path(os.environ.get("MUXCEUS_CEUS_SOCKET", "/run/muxceus-ceus/ceus.sock")).expanduser()

WATCH_ROOT = Path(os.environ.get("MUXCEUS_WATCH_ROOT", str(HOME_DIR))).expanduser()
WATCH_SEED_ROOTS = _env_paths("MUXCEUS_WATCH_SEED_ROOTS") or [WATCH_ROOT / "projects"]
PROJECT_ROOTS = _env_paths("MUXCEUS_PROJECT_ROOTS")
RETENTION_DAYS_DEFAULT = 30
SNAPSHOT_MAX_FILE_BYTES = 512 * 1024  # 512 KB
SNAPSHOT_QUOTA_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB

DISCORD_GUILD_ID = os.environ.get("MUXCEUS_DISCORD_GUILD_ID", "").strip()
DISCORD_CHANNEL_NAME = os.environ.get("MUXCEUS_DISCORD_CHANNEL_NAME", "muxceus").strip().lstrip("#") or "muxceus"
DISCORD_TOKEN_ENV_FILES = [str(p) for p in _env_paths("MUXCEUS_DISCORD_TOKEN_ENV_FILES")]

# Owner allowlist defaults to localhost only; add Tailscale/LAN IPs via MUXCEUS_ALLOWED_IPS or Settings.
DEFAULT_OWNER_IPS = list(dict.fromkeys(["127.0.0.1", "::1", *_env_ip_list("MUXCEUS_ALLOWED_IPS")]))
KNOWN_SELF_IPS = {"127.0.0.1", "::1", *_env_ip_list("MUXCEUS_SELF_IPS")}

# Guarded systemd control plane allowlists (empty by default; opt in via env vars).
RESTARTABLE_SYSTEM_UNITS = _env_list("MUXCEUS_SYSTEM_UNITS")
RESTARTABLE_USER_UNITS = _env_list("MUXCEUS_USER_UNITS")
MONITORED_PORTS = _env_ports("MUXCEUS_MONITORED_PORTS")
JOURNAL_UNITS = _env_journal_units("MUXCEUS_JOURNAL_UNITS")

PROTECTED_PROCESS_NAMES = {
    "systemd",
    "init",
    "sshd",
    "sshd-session",
    "tailscaled",
    "dbus-daemon",
    "systemd-journald",
    "systemd-logind",
    "systemd-networkd",
    "systemd-resolved",
    "systemd-udevd",
    "fail2ban-server",
    "chronyd",
    "ufw",
    "polkitd",
}

_HOME_STR = str(HOME_DIR).replace("\\", "/")

DEFAULT_IGNORE_SUBSTRINGS = [
    "/node_modules/",
    "/.venv/",
    "/venv/",
    "/__pycache__/",
    "/.pytest_cache/",
    "/.mypy_cache/",
    "/.ruff_cache/",
    "/.next/",
    "/.nuxt/",
    "/dist/",
    "/build/",
    "/.vite/",
    "/.cache/",
    "/.npm/",
    "/.cargo/",
    "/.rustup/",
    "/.local/share/",
    "/.local/state/",
    "/.git/objects/",
    "/.git/logs/",
    "/.git/hooks/",
    "/.git/refs/remotes/",
    str(DATA_DIR).replace("\\", "/").rstrip("/") + "/",
    str(BASE_DIR / "data").replace("\\", "/").rstrip("/") + "/",
    "/muxceus/data/",
    f"{_HOME_STR}/.t3/userdata/logs/",
    f"{_HOME_STR}/.t3/userdata/antigravity-tmp/",
    f"{_HOME_STR}/.t3/userdata/server-browser/",
    f"{_HOME_STR}/.t3/userdata/providers/antigravity/",
    f"{_HOME_STR}/.t3/userdata/usage/codex-samples/",
    f"{_HOME_STR}/.t3/caches/",
    f"{_HOME_STR}/.t3/userdata/providers/codex/",
    f"{_HOME_STR}/.hermes/cache/",
    f"{_HOME_STR}/.hermes/logs/",
    f"{_HOME_STR}/.hermes/profiles/",
    f"{_HOME_STR}/.hermes/runtime/provider-plugins/",
    f"{_HOME_STR}/.hermes/cron/",
    f"{_HOME_STR}/.gemini/antigravity-cli/daemon/",
    f"{_HOME_STR}/.gemini/antigravity-cli/brain/",
    f"{_HOME_STR}/.gemini/antigravity-cli/cache/",
    f"{_HOME_STR}/.gemini/antigravity-cli/mcp/",
    f"{_HOME_STR}/.gemini/antigravity/daemon/",
    f"{_HOME_STR}/.gemini/antigravity/brain/",
    f"{_HOME_STR}/.gemini/antigravity/cache/",
    f"{_HOME_STR}/.gemini/antigravity/mcp/",
    f"{_HOME_STR}/.gemini/antigravity/annotations/",
    f"{_HOME_STR}/.gemini/antigravity/conversations/",
    f"{_HOME_STR}/.gemini/antigravity/voice_chats/",
    f"{_HOME_STR}/.gemini/antigravity/builtin/",
    f"{_HOME_STR}/.gemini/antigravity/bin/",
    f"{_HOME_STR}/.antigravity-hub-server/",
    f"{_HOME_STR}/.config/google-chrome-for-testing/Crash Reports/",
    f"{_HOME_STR}/.config/google-chrome-for-testing-headless/",
    f"{_HOME_STR}/.codex/cache/",
    f"{_HOME_STR}/.codex/tmp/",
    f"{_HOME_STR}/.codex/log/",
    f"{_HOME_STR}/.codex/logs/",
    f"{_HOME_STR}/.codex/shell_snapshots/",
    f"{_HOME_STR}/.codex/thread-writer-locks/",
    f"{_HOME_STR}/.9router/logs/",
    f"{_HOME_STR}/.9router/runtime/",
    f"{_HOME_STR}/.9router/db/",
]

DEFAULT_IGNORE_SUFFIXES = [
    ".sqlite-wal",
    ".sqlite-shm",
    ".sqlite-journal",
    ".db-wal",
    ".db-shm",
    ".db-journal",
    ".log",
    ".tmp",
    ".swp",
    ".swo",
    ".pyc",
    ".pyo",
    ".lock",
    ".pid",
    ".heartbeat",
]

DEFAULT_IGNORE_EXACT = {
    f"{_HOME_STR}/.t3/userdata/statev2.sqlite",
    f"{_HOME_STR}/.t3/userdata/usage-scan-cache-v17.json",
    f"{_HOME_STR}/.hermes/state.db",
    f"{_HOME_STR}/.hermes/gateway_state.json",
    f"{_HOME_STR}/.hermes/channel_directory.json",
    f"{_HOME_STR}/.gemini/antigravity-cli/conversation_summaries.db",
    f"{_HOME_STR}/.gemini/antigravity/conversation_summaries.db",
    f"{_HOME_STR}/.gemini/antigravity/agyhub_summaries_proto.pb",
    f"{_HOME_STR}/.t3/userdata/secrets/environment-uptime.bin",
    f"{_HOME_STR}/.codex/logs_2.sqlite",
    f"{_HOME_STR}/.codex/state_5.sqlite",
    f"{_HOME_STR}/.codex/thread_history_1.sqlite",
    f"{_HOME_STR}/.codex/turn_metadata_1.sqlite",
    f"{_HOME_STR}/.codex/models_cache.json",
    f"{_HOME_STR}/.git/index.lock",
}


def _ext_path(env_key: str, default: Path) -> Path:
    val = os.environ.get(env_key, "").strip()
    return Path(val).expanduser() if val else default


def _ext_path_opt(env_key: str) -> Path | None:
    val = os.environ.get(env_key, "").strip()
    return Path(val).expanduser() if val else None


EXTERNAL_SOURCES = {
    "t3_db": _ext_path("MUXCEUS_T3_DB", HOME_DIR / ".t3/userdata/statev2.sqlite"),
    "t3_usage_summary": _ext_path("MUXCEUS_T3_USAGE_SUMMARY", HOME_DIR / ".t3/userdata/usage-summary-cache-v1.json"),
    "t3_usage_scan_cache": _ext_path("MUXCEUS_T3_USAGE_SCAN_CACHE", HOME_DIR / ".t3/userdata/usage-scan-cache-v23.json"),
    "t3_usage_antigravity": _ext_path(
        "MUXCEUS_T3_USAGE_ANTIGRAVITY",
        HOME_DIR / ".t3/userdata/usage-antigravity-cache-v1.json",
    ),
    "antigravity_summaries_db": _ext_path(
        "MUXCEUS_ANTIGRAVITY_SUMMARIES_DB",
        HOME_DIR / ".gemini/antigravity-cli/conversation_summaries.db",
    ),
    "antigravity_conversations_dir": _ext_path(
        "MUXCEUS_ANTIGRAVITY_CONVERSATIONS_DIR",
        HOME_DIR / ".gemini/antigravity-cli/conversations",
    ),
    "antigravity_desktop_summaries_db": _ext_path(
        "MUXCEUS_ANTIGRAVITY_DESKTOP_SUMMARIES_DB",
        HOME_DIR / ".gemini/antigravity/conversation_summaries.db",
    ),
    "antigravity_desktop_conversations_dir": _ext_path(
        "MUXCEUS_ANTIGRAVITY_DESKTOP_CONVERSATIONS_DIR",
        HOME_DIR / ".gemini/antigravity/conversations",
    ),
    "router9_db": _ext_path("MUXCEUS_ROUTER9_DB", HOME_DIR / ".9router/db/data.sqlite"),
    "hermes_db": _ext_path("MUXCEUS_HERMES_DB", HOME_DIR / ".hermes/state.db"),
    "hermes_auth_log": _ext_path("MUXCEUS_HERMES_AUTH_LOG", HOME_DIR / ".hermes/logs/dashboard-auth.log"),
    "hermes_errors_log": _ext_path("MUXCEUS_HERMES_ERRORS_LOG", HOME_DIR / ".hermes/logs/errors.log"),
    "hermes_gateway_log": _ext_path("MUXCEUS_HERMES_GATEWAY_LOG", HOME_DIR / ".hermes/logs/gateway.log"),
    "codex_state_db": _ext_path("MUXCEUS_CODEX_STATE_DB", HOME_DIR / ".codex/state_5.sqlite"),
    "codex_history_db": _ext_path("MUXCEUS_CODEX_HISTORY_DB", HOME_DIR / ".codex/thread_history_1.sqlite"),
    "agy_state_json": _ext_path_opt("MUXCEUS_AGY_STATE_JSON"),
    "codex_state_json": _ext_path_opt("MUXCEUS_CODEX_STATE_JSON"),
}

DISCORD_SNOWFLAKE_RE = re.compile(r"^\d{15,22}$")
DISCORD_CHANNEL_RE = re.compile(r"^[a-zA-Z0-9_-]{1,100}$")
ALLOWED_SEVERITIES = ("debug", "info", "warning", "critical")


@dataclass
class RuntimeSettings:
    retention_days: int = RETENTION_DAYS_DEFAULT
    snapshot_quota_bytes: int = SNAPSHOT_QUOTA_BYTES
    snapshot_max_file_bytes: int = SNAPSHOT_MAX_FILE_BYTES
    file_debounce_seconds: float = 12.0
    discord_enabled: bool = False
    discord_guild_id: str = DISCORD_GUILD_ID
    discord_channel_name: str = DISCORD_CHANNEL_NAME
    discord_debounce_seconds: float = 12.0
    discord_min_severity: str = "info"  # debug | info | warning | critical
    discord_notify_file_changes: bool = True
    discord_notify_ssh_healthchecks: bool = False
    enforce_ip_allowlist: bool = True
    allowed_tailscale_ips: list[str] = field(default_factory=lambda: list(DEFAULT_OWNER_IPS))
    extra_ignore_substrings: list[str] = field(default_factory=list)
    session_ttl_hours: int = 12
    require_totp: bool = True
    watch_enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "retention_days": self.retention_days,
            "snapshot_quota_bytes": self.snapshot_quota_bytes,
            "snapshot_max_file_bytes": self.snapshot_max_file_bytes,
            "file_debounce_seconds": self.file_debounce_seconds,
            "discord_enabled": self.discord_enabled,
            "discord_guild_id": self.discord_guild_id,
            "discord_channel_name": self.discord_channel_name,
            "discord_debounce_seconds": self.discord_debounce_seconds,
            "discord_min_severity": self.discord_min_severity,
            "discord_notify_file_changes": self.discord_notify_file_changes,
            "discord_notify_ssh_healthchecks": self.discord_notify_ssh_healthchecks,
            "enforce_ip_allowlist": self.enforce_ip_allowlist,
            "allowed_tailscale_ips": self.allowed_tailscale_ips,
            "extra_ignore_substrings": self.extra_ignore_substrings,
            "session_ttl_hours": self.session_ttl_hours,
            "require_totp": self.require_totp,
            "watch_enabled": self.watch_enabled,
        }


_settings_lock = threading.Lock()
_cached_settings: RuntimeSettings | None = None


def ensure_data_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(DATA_DIR, 0o700)
        os.chmod(SNAPSHOT_DIR, 0o700)
    except OSError:
        pass


def load_settings(force_reload: bool = False) -> RuntimeSettings:
    global _cached_settings
    with _settings_lock:
        if _cached_settings is not None and not force_reload:
            return _cached_settings
        ensure_data_dirs()
        cfg = RuntimeSettings()
        if SETTINGS_FILE.exists():
            try:
                raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    _apply_validated_updates(cfg, raw, strict=False)
            except Exception:
                pass
        _cached_settings = cfg
        return cfg


def _apply_validated_updates(cfg: RuntimeSettings, updates: dict[str, Any], *, strict: bool) -> None:
    bool_keys = {
        "discord_enabled",
        "discord_notify_file_changes",
        "discord_notify_ssh_healthchecks",
        "enforce_ip_allowlist",
        "require_totp",
        "watch_enabled",
    }
    allowed_keys = set(cfg.to_dict().keys())
    for k, v in updates.items():
        if k not in allowed_keys:
            if strict:
                raise ValueError(f"Unknown setting: {k}")
            continue
        if k in bool_keys:
            if not isinstance(v, bool):
                if strict:
                    raise ValueError(f"Setting '{k}' must be a boolean")
                continue
        elif k == "retention_days":
            v = max(1, min(365, int(v)))
        elif k == "file_debounce_seconds":
            v = max(1.0, min(120.0, float(v)))
        elif k == "discord_debounce_seconds":
            v = max(2.0, min(300.0, float(v)))
        elif k == "session_ttl_hours":
            v = max(1, min(168, int(v)))
        elif k == "snapshot_max_file_bytes":
            v = max(16 * 1024, min(5 * 1024 * 1024, int(v)))
        elif k == "snapshot_quota_bytes":
            v = max(50 * 1024 * 1024, min(20 * 1024 * 1024 * 1024, int(v)))
        elif k == "discord_guild_id":
            s = str(v).strip()
            if s and not DISCORD_SNOWFLAKE_RE.match(s):
                if strict:
                    raise ValueError("discord_guild_id must be empty or a 15-22 digit Discord snowflake")
                continue
            v = s
        elif k == "discord_channel_name":
            s = str(v).strip().lstrip("#")
            if not DISCORD_CHANNEL_RE.match(s):
                if strict:
                    raise ValueError("discord_channel_name may only contain letters, numbers, '-' and '_'")
                continue
            v = s
        elif k == "discord_min_severity":
            s = str(v).strip().lower()
            if s not in ALLOWED_SEVERITIES:
                if strict:
                    raise ValueError(f"discord_min_severity must be one of {ALLOWED_SEVERITIES}")
                continue
            v = s
        elif k == "allowed_tailscale_ips":
            if not isinstance(v, list):
                if strict:
                    raise ValueError("allowed_tailscale_ips must be a list of IP addresses")
                continue
            cleaned: list[str] = []
            for entry in v:
                s = str(entry).strip()
                if not s:
                    continue
                try:
                    norm = _normalize_ip_str(s)
                except ValueError as exc:
                    if strict:
                        raise ValueError(f"Invalid IP address in allowed_tailscale_ips: {s}") from exc
                    continue
                if norm not in cleaned:
                    cleaned.append(norm)
            for must in ("127.0.0.1", "::1"):
                if must not in cleaned:
                    cleaned.insert(0, must)
            v = cleaned
        elif k == "extra_ignore_substrings":
            if not isinstance(v, list):
                if strict:
                    raise ValueError("extra_ignore_substrings must be a list of strings")
                continue
            v = [str(x).strip() for x in v if str(x).strip()]
        setattr(cfg, k, v)


def save_settings(updates: dict[str, Any]) -> RuntimeSettings:
    global _cached_settings
    with _settings_lock:
        cfg = _cached_settings or RuntimeSettings()
        if _cached_settings is None and SETTINGS_FILE.exists():
            try:
                raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    _apply_validated_updates(cfg, raw, strict=False)
            except Exception:
                pass
        _apply_validated_updates(cfg, updates, strict=True)
        ensure_data_dirs()
        tmp = SETTINGS_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg.to_dict(), indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, SETTINGS_FILE)
        _cached_settings = cfg
        return cfg
