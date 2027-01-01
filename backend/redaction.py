from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Iterable

from backend.config import (
    BASE_DIR,
    DATA_DIR,
    DEFAULT_IGNORE_EXACT,
    DEFAULT_IGNORE_SUBSTRINGS,
    DEFAULT_IGNORE_SUFFIXES,
    HOME_DIR,
    WATCH_ROOT,
)

# High-confidence secret token patterns
_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----", re.DOTALL),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (re.compile(r"\b(sk-(?:proj-|ant-|or-v1-|live-|test-)?[A-Za-z0-9_\-]{16,})\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\b(AIza[0-9A-Za-z_\-]{25,})\b"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"\b(ya29\.[0-9A-Za-z_\-\.]{20,})\b"), "[REDACTED_OAUTH_TOKEN]"),
    (re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,})\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\b(github_pat_[A-Za-z0-9_]{30,})\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\b(xox[baprs]-[A-Za-z0-9\-]{16,})\b"), "[REDACTED_SLACK_TOKEN]"),
    (re.compile(r"\b(AKIA[0-9A-Z]{16})\b"), "[REDACTED_AWS_KEY]"),
    # Discord bot token pattern (3 base64 segments)
    (re.compile(r"\b([MN][A-Za-z\d]{23,28}\.[\w-]{6}\.[\w-]{27,45})\b"), "[REDACTED_DISCORD_TOKEN]"),
    # JWT
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"), "[REDACTED_JWT]"),
    # Authorization Bearer / Basic headers
    (re.compile(r"(?i)(Authorization[\"']?\s*[:=]\s*[\"']?(?:Bearer|Basic|Bot)\s+)([A-Za-z0-9\-._~+/=]{8,})"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(Bearer\s+)([A-Za-z0-9\-._~+/=]{16,})"), r"\1[REDACTED]"),
    # Generic key-value assignments (env, json, yaml, toml, query strings)
    (
        re.compile(
            r"(?i)(['\"]?(?:api[_-]?key|secret|token|password|passwd|cookie|xsrf[_-]?token|session[_-]?id|client[_-]?secret|access[_-]?token|refresh[_-]?token|webhook|bot[_-]?token|auth(?:orization)?|private[_-]?key)['\"]?\s*[:=]\s*['\"]?)([^\s'\",;}{]{6,})"
        ),
        r"\1[REDACTED]",
    ),
    # URLs with embedded credentials
    (re.compile(r"(https?://)([^:\s/@]+):([^@\s/]+)@"), r"\1[REDACTED]:[REDACTED]@"),
]

_SENSITIVE_FILENAMES = {
    ".env",
    "auth.json",
    "auth.lock",
    "auth.json.lock",
    "cookie.txt",
    "cookies.txt",
    "cookies.json",
    "jwt-secret",
    "machine-id",
    "authorized_keys",
    "known_hosts",
    "id_rsa",
    "id_ed25519",
    "id_ecdsa",
    "id_dsa",
    "credentials",
    "credentials.json",
    "initial-credentials.json",
    "config.json.secret",
    "service-account.json",
    ".netrc",
    ".pypirc",
    ".npmrc",
    ".git-credentials",
    "shadow",
    "gshadow",
    "passwd",
}

_SENSITIVE_DIR_PARTS = {
    ".ssh",
    ".gnupg",
    ".oci",
    "auth_info",
    "secrets",
}

_SENSITIVE_SUFFIXES = (
    ".key",
    ".pem",
    ".p12",
    ".pfx",
    ".jks",
    ".keystore",
    ".kdbx",
    ".sqlite",
    ".sqlite3",
    ".db",
    ".tar.gz",
    ".tgz",
    ".zip",
)


def redact_text(text: str | None, max_len: int = 12000) -> str:
    if not text:
        return ""
    out = text
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    if len(out) > max_len:
        out = out[:max_len] + f"\n... [truncated {len(out) - max_len} chars]"
    return out


def _is_sensitive_lexical(raw_path: str) -> bool:
    low = raw_path.replace("\\", "/").lower()
    name = os.path.basename(low)
    parts = set(low.split("/"))

    if name in _SENSITIVE_FILENAMES:
        return True
    if name.startswith(".env.") or name.startswith(".env") or ".env." in name or ".env-" in name:
        return True
    if name.startswith("id_rsa") or name.startswith("id_ed25519") or name.startswith("id_ecdsa"):
        return True
    if "auth_info" in low or "credentials" in name or "secret" in name or ("token" in name and name.endswith((".json", ".txt", ".yaml", ".yml", ".toml"))):
        return True
    if parts & _SENSITIVE_DIR_PARTS:
        return True
    if name.endswith(_SENSITIVE_SUFFIXES):
        return True
    if "/.9router/db/" in low or "/.t3/userdata/secrets/" in low or "/backups/" in low:
        return True
    if "/muxceus/data" in low:
        return True
    for protected_dir in (DATA_DIR, BASE_DIR / "data"):
        try:
            norm_dir = os.path.realpath(str(protected_dir)).replace("\\", "/").lower()
            if low == norm_dir or low.startswith(norm_dir + "/"):
                return True
        except OSError:
            continue
    return False


def is_sensitive_path(path: str | Path) -> bool:
    """Return True if either the lexical path or its symlink target is sensitive."""
    raw = str(path)
    if _is_sensitive_lexical(raw):
        return True
    try:
        resolved = os.path.realpath(raw)
        if resolved != raw and _is_sensitive_lexical(resolved):
            return True
    except OSError:
        return True
    return False


def is_ignored_path(path: str | Path, extra_substrings: Iterable[str] = ()) -> bool:
    p = str(path).replace("\\", "/")
    if p in DEFAULT_IGNORE_EXACT:
        return True
    for sub in DEFAULT_IGNORE_SUBSTRINGS:
        if sub in p:
            return True
    for sub in extra_substrings:
        if sub and sub in p:
            return True
    try:
        data_real = os.path.realpath(str(DATA_DIR)).replace("\\", "/")
        if p == data_real or p.startswith(data_real + "/"):
            return True
    except OSError:
        pass
    if "/.git/" in p and not p.endswith("/.git/HEAD") and not p.endswith("/.git/COMMIT_EDITMSG"):
        return True
    # Check rotated logs like foo.log.1, server.trace.ndjson.2
    name = os.path.basename(p).lower()
    if any(name.endswith(sfx) for sfx in DEFAULT_IGNORE_SUFFIXES):
        return True
    if re.search(r"\.(log|ndjson|tmp)\.\d+$", name):
        return True
    if name.startswith(".#") or name.endswith("~"):
        return True
    if "/.t3/userdata/statev2.sqlite" in p:
        return True
    if re.search(r"/\.t3/userdata/usage-.*cache-v\d+\.json(?:\.changes)?$", p):
        return True
    if re.search(r"/\.t3/userdata/secrets/dpop-proof-", p):
        return True
    if re.search(r"/\.hermes/installs/[^/]+/leases/", p):
        return True
    if re.search(r"/\.hermes/\.space-probe-", p):
        return True
    return False


def is_within_root(target: str | Path, root: str | Path = WATCH_ROOT) -> bool:
    try:
        real_root = os.path.realpath(str(root))
        real_target = os.path.realpath(str(target))
        return real_target == real_root or real_target.startswith(real_root + os.sep)
    except OSError:
        return False


def infer_project_from_path(path: str | Path) -> str:
    p = str(path).replace("\\", "/")
    home_str = str(HOME_DIR).replace("\\", "/").rstrip("/")
    watch_str = str(WATCH_ROOT).replace("\\", "/").rstrip("/")
    for base in dict.fromkeys([watch_str, home_str]):
        if not base:
            continue
        projects_prefix = f"{base}/projects/"
        if p.startswith(projects_prefix):
            parts = p[len(projects_prefix):].split("/")
            if parts and parts[0]:
                return parts[0]
        for subdir, label in (
            (".t3/", "t3-code"),
            (".hermes/", "hermes"),
            (".codex/", "codex"),
            (".9router/", "9router"),
            (".ssh/", "ssh-config"),
            (".config/", "dot-config"),
            (".local/", "local-bin"),
        ):
            if p.startswith(f"{base}/{subdir}"):
                return label
        if p.startswith(base + "/"):
            parts = p[len(base) + 1:].split("/")
            if len(parts) > 1 and parts[0]:
                return parts[0]
            return "home-files"
    if p.startswith("/srv/"):
        return "srv"
    return "system"
