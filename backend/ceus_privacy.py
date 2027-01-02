from __future__ import annotations

import ipaddress
import re
from typing import Any

from backend.redaction import is_sensitive_path, redact_text

_EXTRA_SECRET_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?i)otpauth://[^\s<>\"']+"), "[REDACTED_OTPAUTH_URI]"),
    (re.compile(r"(?i)(muxceus_session\s*=\s*)([^\s;\"']+)"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(\b(?:totp|2fa|otp|mfa)(?:[_ -]?(?:code|secret|token))?\s*[:=]\s*['\"]?)([A-Z2-7]{16,}|\d{6})"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(discord(?:app)?\.com/api/webhooks/\d+/)([A-Za-z0-9_\-]{20,})"), r"\1[REDACTED]"),
    (
        re.compile(
            r"(?i)\b([A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD|WEBHOOK|CREDENTIAL)[A-Z0-9_]*\s*=\s*['\"]?)([^\s'\",;]{6,})"
        ),
        r"\1[REDACTED]",
    ),
]

_IPV4_CANDIDATE_RE = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
_IPV6_CANDIDATE_RE = re.compile(
    r"(?<![A-Za-z0-9:])(?:[0-9a-fA-F]{0,4}:){2,7}(?:[0-9a-fA-F]{0,4}|(?:\d{1,3}\.){3}\d{1,3})(?![A-Za-z0-9:])"
)

# Strict allowlist for event details_json forwarded to Ceus.
# Never forward arbitrary keys, prompts, titles, notes, params, targets, IPs, or free-form strings.
_ALLOWED_DETAIL_SPECS: dict[str, type[Any]] = {
    "model_variant": str,
    "actual_model": str,
    "thinking_tokens": int,
    "total_tokens": int,
    "truncated": bool,
    "noise": bool,
    "is_owner_ip": bool,
    "os": str,
    "jail": str,
    "audit_id": int,
    "sensitive": bool,
    "is_git": bool,
    "has_snapshot": bool,
    "size_before": int,
    "size_after": int,
}

_EVENT_ID_RE = re.compile(r"(?i)(?:#|event\s+#?)(\d{1,12})\b")
_SPLIT_GUARD_RE = re.compile(
    r"(?i)(?:authorization|bearer|basic|bot|api[_-]?key|secret|token|password|passwd|"
    r"cookie|totp|2fa|otp|xsrf|session[_-]?id|webhook|private[_-]?key|otpauth|muxceus_session|"
    r"[A-Z0-9_]*(?:API_KEY|SECRET|TOKEN|PASSWORD|PASSWD|WEBHOOK|CREDENTIAL))"
    r"[\s\"':=]*$"
)


def mask_ip_literals(text: str | None) -> str:
    if not text:
        return ""
    out = str(text)

    def _sub_v6(match: re.Match[str]) -> str:
        cand = match.group(0)
        if ":" not in cand:
            return cand
        try:
            ipaddress.IPv6Address(cand)
            return "[ip-omitted]"
        except ValueError:
            return cand

    def _sub_v4(match: re.Match[str]) -> str:
        cand = match.group(0)
        try:
            ipaddress.IPv4Address(cand)
            return "[ip-omitted]"
        except ValueError:
            return cand

    out = _IPV6_CANDIDATE_RE.sub(_sub_v6, out)
    out = _IPV4_CANDIDATE_RE.sub(_sub_v4, out)
    return out


def redact_ceus_text(text: str | None, max_len: int = 32_000) -> str:
    if not text:
        return ""
    out = str(text)
    for pattern, repl in _EXTRA_SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    # Apply core Muxceus secret redaction with generous limit, then enforce cap cleanly.
    out = redact_text(out, max_len=max_len)
    return out


def sanitize_prompt(text: str | None, max_chars: int = 8_000) -> str:
    raw = (text or "").replace("\x00", "").strip()
    if len(raw) > max_chars:
        raise ValueError(f"Message exceeds maximum length of {max_chars} characters.")
    if not raw:
        raise ValueError("Message cannot be empty.")
    return redact_ceus_text(raw, max_len=max_chars)


def neutralize_delimiter(text: str, tag: str) -> str:
    """Prevent untrusted logs or memory text from breaking out of XML-style wrappers."""
    return re.sub(rf"(?i)(</?{re.escape(tag)}\b[^>]*>)", lambda m: m.group(1).replace("<", "&lt;").replace(">", "&gt;"), text)


def extract_event_ids(text: str | None, limit: int = 8) -> list[int]:
    if not text:
        return []
    seen: list[int] = []
    for match in _EVENT_ID_RE.finditer(text):
        val = int(match.group(1))
        if val > 0 and val not in seen:
            seen.append(val)
        if len(seen) >= limit:
            break
    return seen


def safe_detail_mapping(raw: Any, *, max_keys: int = 16, max_val_len: int = 80) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if len(out) >= max_keys:
            break
        key = str(k)
        expected = _ALLOWED_DETAIL_SPECS.get(key)
        if expected is None:
            continue
        if expected is bool:
            if type(v) is bool:
                out[key] = v
        elif expected is int:
            if type(v) is int:
                out[key] = v
        elif expected is str:
            if isinstance(v, str):
                val = mask_ip_literals(redact_ceus_text(v, max_len=min(max_val_len, 80)))
                if is_sensitive_path(val):
                    out[key] = "[sensitive path omitted]"
                elif val:
                    out[key] = val
    return out


class StreamingRedactor:
    """Buffers trailing incomplete tokens so secrets split across streamed chunks are scrubbed."""

    def __init__(self, holdback: int = 192):
        self._holdback = holdback
        self._buf = ""

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        self._buf += chunk
        if "-----BEGIN " in self._buf and "-----END " not in self._buf and len(self._buf) < 8192:
            return ""
        if len(self._buf) <= self._holdback:
            return ""
        split_at = len(self._buf) - self._holdback
        for i in range(split_at, max(0, split_at - 96), -1):
            if self._buf[i].isspace():
                split_at = i + 1
                break
        guard = _SPLIT_GUARD_RE.search(self._buf[:split_at])
        if guard and guard.start() > 0:
            split_at = guard.start()
        if split_at <= 0:
            return ""
        head = self._buf[:split_at]
        self._buf = self._buf[split_at:]
        return redact_ceus_text(head, max_len=len(head) + 256)

    def flush(self) -> str:
        if not self._buf:
            return ""
        out = redact_ceus_text(self._buf, max_len=len(self._buf) + 256)
        self._buf = ""
        return out
