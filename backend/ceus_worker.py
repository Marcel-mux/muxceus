#!/usr/bin/env python3
"""Isolated local Unix-socket worker for Ceus (Muxceus private assistant).

Standalone Python stdlib module designed to be packaged outside /root and run
under a dedicated unprivileged OS account with a private HOME separate from
root and T3 Code. Exposes no TCP port and never uses a shell.
"""
from __future__ import annotations

import asyncio
import contextlib
import grp
import json
import logging
import os
import re
import shutil
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

log = logging.getLogger("muxceus.ceus_worker")

DEFAULT_MODEL = "gemini-helium-xhigh"
ALLOWED_MODELS: dict[str, dict[str, str]] = {
    "gemini-helium-xhigh": {
        "id": "gemini-helium-xhigh",
        "label": "Helium Extra",
        "description": "Default high-reasoning model for private investigation and Q&A.",
    },
    "gemini-4-hydrogen-xhigh": {
        "id": "gemini-4-hydrogen-xhigh",
        "label": "Hydrogen Extra",
        "description": "Alternative high-reasoning model.",
    },
}

DENY_PERMISSIONS: list[str] = [
    "read_file(*)",
    "write_file(*)",
    "command(*)",
    "mcp(*)",
    "read_url(*)",
    "execute_url(*)",
    "download_url(*)",
]

_CONVERSATION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,80}$")

# Standalone defense-in-depth secret redaction (keeps worker decoupled from /root).
_REDACT_PATTERNS: list[tuple[re.Pattern[str], str]] = [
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
    (re.compile(r"\b([MN][A-Za-z\d]{23,28}\.[\w-]{6}\.[\w-]{27,45})\b"), "[REDACTED_DISCORD_TOKEN]"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"(?i)otpauth://[^\s<>\"']+"), "[REDACTED_OTPAUTH_URI]"),
    (re.compile(r"(?i)(muxceus_session\s*=\s*)([^\s;]+)"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(Authorization[\"']?\s*[:=]\s*[\"']?(?:Bearer|Basic|Bot)\s+)([A-Za-z0-9\-._~+/=]{8,})"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(Bearer\s+)([A-Za-z0-9\-._~+/=]{16,})"), r"\1[REDACTED]"),
    (
        re.compile(
            r"(?i)(['\"]?(?:api[_-]?key|secret|token|password|passwd|cookie|xsrf[_-]?token|session[_-]?id|"
            r"client[_-]?secret|access[_-]?token|refresh[_-]?token|totp[_-]?secret|webhook|bot[_-]?token|"
            r"auth(?:orization)?|private[_-]?key)['\"]?\s*[:=]\s*['\"]?)([^\s'\",;}{]{6,})"
        ),
        r"\1[REDACTED]",
    ),
    (re.compile(r"(https?://)([^:\s/@]+):([^@\s/]+)@"), r"\1[REDACTED]:[REDACTED]@"),
]


def redact_output(text: str) -> str:
    if not text:
        return ""
    out = text
    for pattern, repl in _REDACT_PATTERNS:
        out = pattern.sub(repl, out)
    return out


_SPLIT_GUARD_RE = re.compile(
    r"(?i)(?:authorization|bearer|basic|bot|api[_-]?key|secret|token|password|passwd|"
    r"cookie|totp|xsrf|session[_-]?id|webhook|private[_-]?key|otpauth|muxceus_session)"
    r"[\s\"':=]*$"
)


class _TailRedactor:
    """Buffers trailing incomplete tokens so secrets split across deltas are redacted."""

    def __init__(self, holdback: int = 192):
        self._holdback = holdback
        self._buf = ""

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        self._buf += chunk
        # Keep private key blocks buffered until their END marker or a generous cap.
        if "-----BEGIN " in self._buf and "-----END " not in self._buf and len(self._buf) < 8192:
            return ""
        if len(self._buf) <= self._holdback:
            return ""
        split_at = len(self._buf) - self._holdback
        # Prefer flushing at whitespace/newline boundary to avoid splitting tokens.
        for i in range(split_at, max(0, split_at - 96), -1):
            if self._buf[i].isspace():
                split_at = i + 1
                break
        # Avoid flushing right after a secret label like "Authorization: Bearer ".
        guard = _SPLIT_GUARD_RE.search(self._buf[:split_at])
        if guard and guard.start() > 0:
            split_at = guard.start()
        if split_at <= 0:
            return ""
        head = self._buf[:split_at]
        self._buf = self._buf[split_at:]
        return redact_output(head)

    def flush(self) -> str:
        if not self._buf:
            return ""
        out = redact_output(self._buf)
        self._buf = ""
        return out


def validate_conversation_id(raw: Any) -> str | None:
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        return None
    val = raw.strip()
    if not val or not _CONVERSATION_ID_RE.match(val):
        return None
    return val


def normalize_usage(raw_usage: Any) -> dict[str, int]:
    """Normalize Antigravity CLI result.usage to Muxceus semantics.

    Per https://antigravity.google/docs/cli/headless/, cache_read_tokens is a
    subset of input_tokens and total_tokens equals input_tokens + output_tokens.
    Muxceus stores uncached input_tokens separately from cached_input_tokens.
    """
    if not isinstance(raw_usage, dict):
        return {
            "input_tokens": 0,
            "cached_input_tokens": 0,
            "output_tokens": 0,
            "thinking_tokens": 0,
            "total_tokens": 0,
        }

    def _nonneg_int(val: Any) -> int:
        if isinstance(val, bool) or val is None:
            return 0
        try:
            n = int(val)
        except (TypeError, ValueError):
            return 0
        return n if n > 0 else 0

    raw_in = _nonneg_int(raw_usage.get("input_tokens"))
    cached = _nonneg_int(raw_usage.get("cache_read_tokens"))
    out = _nonneg_int(raw_usage.get("output_tokens"))
    thinking = _nonneg_int(raw_usage.get("thinking_tokens"))
    raw_total = raw_usage.get("total_tokens")
    tot_i = _nonneg_int(raw_total) if raw_total is not None else None

    if cached > 0 and raw_in >= cached:
        if tot_i is not None and tot_i == raw_in + cached + out:
            uncached_in = raw_in
        else:
            uncached_in = raw_in - cached
    else:
        uncached_in = raw_in

    total_tokens = uncached_in + cached + out
    return {
        "input_tokens": uncached_in,
        "cached_input_tokens": cached,
        "output_tokens": out,
        "thinking_tokens": thinking,
        "total_tokens": total_tokens,
    }


def _resolve_cli_model(model_id: str) -> str:
    env_key = {
        "gemini-helium-xhigh": "CEUS_HELIUM_CLI_MODEL",
        "gemini-4-hydrogen-xhigh": "CEUS_HYDROGEN_CLI_MODEL",
    }.get(model_id, "")
    override = os.environ.get(env_key, "").strip() if env_key else ""
    if override and _SAFE_MODEL_RE.match(override):
        return override
    return model_id


def _build_settings_json() -> str:
    return json.dumps({"permissions": {"deny": list(DENY_PERMISSIONS)}}, separators=(",", ":"))


def _is_inside_root_home(path: Path) -> bool:
    try:
        resolved = path.resolve()
    except OSError:
        resolved = path
    root_home = Path("/root")
    return resolved == root_home or root_home in resolved.parents


def _resolve_binary(bin_path: str) -> str | None:
    if not bin_path:
        return None
    if os.path.sep in bin_path:
        p = Path(bin_path)
        return str(p) if p.is_file() and os.access(p, os.X_OK) else None
    found = shutil.which(bin_path, path="/usr/local/bin:/usr/bin:/bin")
    return found


@dataclass
class WorkerConfig:
    socket_path: Path
    private_home: Path
    workspace_dir: Path
    agy_bin: str
    socket_group: str = ""
    socket_mode: int = 0o660
    idle_timeout_sec: float = 600.0
    turn_timeout_sec: float = 120.0
    compact_timeout_sec: float = 60.0
    max_prompt_chars: int = 40_000
    max_request_bytes: int = 192_000
    max_output_chars: int = 32_000
    max_line_bytes: int = 1_048_576
    keepalive_sec: float = 10.0
    require_nonroot: bool = False
    cli_effort: str = ""

    @classmethod
    def from_env(cls) -> WorkerConfig:
        socket_path = Path(os.environ.get("CEUS_SOCKET_PATH", "/run/muxceus-ceus/ceus.sock"))
        private_home = Path(os.environ.get("CEUS_HOME", os.environ.get("HOME", "/var/lib/muxceus-ceus")))
        workspace_dir = Path(os.environ.get("CEUS_WORKSPACE_DIR", str(private_home / "workspace")))
        agy_bin = os.environ.get("CEUS_AGY_BIN", "agy").strip()
        socket_group = os.environ.get("CEUS_SOCKET_GROUP", "").strip()
        mode_raw = os.environ.get("CEUS_SOCKET_MODE", "0660").strip()
        try:
            socket_mode = int(mode_raw, 8)
        except ValueError:
            socket_mode = 0o660
        return cls(
            socket_path=socket_path,
            private_home=private_home,
            workspace_dir=workspace_dir,
            agy_bin=agy_bin,
            socket_group=socket_group,
            socket_mode=socket_mode,
            idle_timeout_sec=max(5.0, float(os.environ.get("CEUS_IDLE_TIMEOUT_SEC", "600"))),
            turn_timeout_sec=max(5.0, float(os.environ.get("CEUS_TURN_TIMEOUT_SEC", "120"))),
            compact_timeout_sec=max(5.0, float(os.environ.get("CEUS_COMPACT_TIMEOUT_SEC", "60"))),
            max_prompt_chars=max(1000, int(os.environ.get("CEUS_MAX_PROMPT_CHARS", "40000"))),
            max_output_chars=max(500, int(os.environ.get("CEUS_MAX_OUTPUT_CHARS", "32000"))),
            require_nonroot=os.environ.get("CEUS_REQUIRE_NONROOT", "0") == "1",
            cli_effort=os.environ.get("CEUS_CLI_EFFORT", "").strip(),
        )


def _clean_env(cfg: WorkerConfig) -> dict[str, str]:
    tmp_dir = cfg.private_home / "tmp"
    cfg_dir = cfg.private_home / ".config"
    data_dir = cfg.private_home / ".local" / "share"
    cache_dir = cfg.private_home / ".cache"
    for d in (cfg.private_home, cfg.workspace_dir, tmp_dir, cfg_dir, data_dir, cache_dir):
        d.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):
            os.chmod(d, 0o700)
    try:
        import pwd
        user_name = pwd.getpwuid(os.geteuid()).pw_name
    except Exception:
        user_name = "muxceus-ceus"
    return {
        "HOME": str(cfg.private_home),
        "USER": user_name,
        "LOGNAME": user_name,
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TMPDIR": str(tmp_dir),
        "XDG_CONFIG_HOME": str(cfg_dir),
        "XDG_DATA_HOME": str(data_dir),
        "XDG_CACHE_HOME": str(cache_dir),
        "NO_COLOR": "1",
    }


def _build_stream_argv(cfg: WorkerConfig, agy_bin: str, model_id: str, conversation_id: str | None) -> list[str]:
    cli_model = _resolve_cli_model(model_id)
    argv = [
        agy_bin,
        "--no-server",
        "--mode", "plan",
        "--disable-slash-commands",
        "--settings", _build_settings_json(),
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--model", cli_model,
        "--print-timeout", f"{int(cfg.turn_timeout_sec)}s",
    ]
    if cfg.cli_effort in {"none", "low", "medium", "high", "xhigh", "max"}:
        argv.extend(["--effort", cfg.cli_effort])
    if conversation_id:
        argv.extend(["--conversation", conversation_id])
    return argv


class _ManagedProcess:
    def __init__(self, proc: asyncio.subprocess.Process, model: str, conversation_id: str | None):
        self.proc = proc
        self.model = model
        self.conversation_id = conversation_id
        self.last_used = time.monotonic()
        self.stderr_bytes = 0
        self.stderr_task = asyncio.create_task(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        stream = self.proc.stderr
        if stream is None:
            return
        try:
            while True:
                chunk = await stream.read(4096)
                if not chunk:
                    break
                self.stderr_bytes += len(chunk)
        except asyncio.CancelledError:
            pass
        except Exception:
            pass

    @property
    def alive(self) -> bool:
        return self.proc.returncode is None

    async def terminate(self) -> None:
        if self.proc.returncode is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                os.killpg(self.proc.pid, signal.SIGTERM)
            try:
                await asyncio.wait_for(self.proc.wait(), timeout=2.0)
            except (asyncio.TimeoutError, ProcessLookupError):
                with contextlib.suppress(ProcessLookupError, OSError):
                    os.killpg(self.proc.pid, signal.SIGKILL)
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(self.proc.wait(), timeout=2.0)
        if not self.stderr_task.done():
            self.stderr_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.stderr_task


async def _send_json(writer: asyncio.StreamWriter, payload: dict[str, Any]) -> None:
    line = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
    writer.write(line)
    await writer.drain()


class CeusWorkerService:
    """Manages one persistent Antigravity CLI stream process with strict isolation."""

    def __init__(self, cfg: WorkerConfig):
        self.cfg = cfg
        self._busy = False
        self._active_cancel: asyncio.Event | None = None
        self._managed: _ManagedProcess | None = None
        self._idle_task: asyncio.Task[None] | None = None
        self._shutting_down = False
        self._lifecycle_lock = asyncio.Lock()

    def _safety_error(self) -> tuple[str, str] | None:
        if self.cfg.require_nonroot and os.geteuid() == 0:
            return "unavailable", "Ceus worker refuses to run as root."
        if _is_inside_root_home(self.cfg.private_home) or _is_inside_root_home(self.cfg.workspace_dir):
            return "unavailable", "Ceus worker requires a private HOME and workspace outside /root."
        agy_bin = _resolve_binary(self.cfg.agy_bin)
        if not agy_bin:
            return "unavailable", "Antigravity CLI is not installed or executable for Ceus."
        return None

    def _health_payload(self) -> dict[str, Any]:
        err = self._safety_error()
        agy_bin = _resolve_binary(self.cfg.agy_bin)
        return {
            "event": "done",
            "ok": True,
            "state": "unavailable" if err else ("busy" if self._busy else "ready"),
            "available": err is None,
            "reason": err[1] if err else "",
            "binary_present": bool(agy_bin),
            "busy": self._busy,
            "worker_alive": bool(self._managed and self._managed.alive),
            "active_model": self._managed.model if (self._managed and self._managed.alive) else None,
            "active_conversation_id": self._managed.conversation_id if (self._managed and self._managed.alive) else None,
            "idle_timeout_sec": int(self.cfg.idle_timeout_sec),
            "turn_timeout_sec": int(self.cfg.turn_timeout_sec),
            "default_model": DEFAULT_MODEL,
            "allowed_models": list(ALLOWED_MODELS.values()),
            "isolated_home": not _is_inside_root_home(self.cfg.private_home),
            "non_root": os.geteuid() != 0,
        }

    def start_idle_reaper(self) -> None:
        if self._idle_task is None:
            self._idle_task = asyncio.create_task(self._idle_reaper_loop())

    async def _idle_reaper_loop(self) -> None:
        interval = min(15.0, max(1.0, self.cfg.idle_timeout_sec / 4.0))
        try:
            while not self._shutting_down:
                await asyncio.sleep(interval)
                if self._busy:
                    continue
                async with self._lifecycle_lock:
                    if not self._busy and self._managed is not None:
                        if not self._managed.alive or (time.monotonic() - self._managed.last_used) >= self.cfg.idle_timeout_sec:
                            log.info("Stopping idle Ceus CLI worker (alive=%s)", self._managed.alive)
                            proc = self._managed
                            self._managed = None
                            await proc.terminate()
        except asyncio.CancelledError:
            pass

    async def _stop_managed(self) -> None:
        async with self._lifecycle_lock:
            proc = self._managed
            self._managed = None
        if proc is not None:
            await proc.terminate()

    async def _ensure_managed(self, model: str, conversation_id: str | None) -> _ManagedProcess:
        async with self._lifecycle_lock:
            cur = self._managed
            if cur is not None:
                same_model = cur.model == model
                same_conv = (cur.conversation_id == conversation_id) if conversation_id is not None else (cur.conversation_id is None)
                if cur.alive and same_model and same_conv:
                    cur.last_used = time.monotonic()
                    return cur
                self._managed = None
                await cur.terminate()

            agy_bin = _resolve_binary(self.cfg.agy_bin)
            if not agy_bin:
                raise RuntimeError("cli_unavailable")
            env = _clean_env(self.cfg)
            argv = _build_stream_argv(self.cfg, agy_bin, model, conversation_id)
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(self.cfg.workspace_dir),
                env=env,
                start_new_session=True,
                limit=self.cfg.max_line_bytes,
            )
            managed = _ManagedProcess(proc, model=model, conversation_id=conversation_id)
            self._managed = managed
            log.info("Spawned isolated Ceus CLI worker (model=%s, resumed=%s)", model, bool(conversation_id))
            return managed

    async def shutdown(self) -> None:
        self._shutting_down = True
        if self._active_cancel is not None:
            self._active_cancel.set()
        if self._idle_task is not None:
            self._idle_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._idle_task
            self._idle_task = None
        await self._stop_managed()

    async def _handle_compact(self, req: dict[str, Any], writer: asyncio.StreamWriter) -> None:
        req_id = str(req.get("request_id") or "")[:64]
        err = self._safety_error()
        if err:
            await _send_json(writer, {"event": "error", "request_id": req_id, "code": err[0], "message": err[1]})
            return
        if self._busy:
            await _send_json(writer, {"event": "error", "request_id": req_id, "code": "busy", "message": "Ceus is currently answering another request."})
            return
        conv_id = validate_conversation_id(req.get("conversation_id"))
        if not conv_id:
            await _send_json(writer, {"event": "error", "request_id": req_id, "code": "bad_request", "message": "No valid conversation ID is available to compact."})
            return

        self._busy = True
        try:
            # Stop the persistent stream process first so the conversation is idle on disk.
            await self._stop_managed()
            agy_bin = _resolve_binary(self.cfg.agy_bin)
            if not agy_bin:
                await _send_json(writer, {"event": "error", "request_id": req_id, "code": "unavailable", "message": "Antigravity CLI is unavailable."})
                return
            env = _clean_env(self.cfg)
            proc = await asyncio.create_subprocess_exec(
                agy_bin,
                "conversations",
                "compact",
                "--yes",
                conv_id,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                cwd=str(self.cfg.workspace_dir),
                env=env,
                start_new_session=True,
            )
            try:
                rc = await asyncio.wait_for(proc.wait(), timeout=self.cfg.compact_timeout_sec)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError, OSError):
                    os.killpg(proc.pid, signal.SIGTERM)
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    with contextlib.suppress(ProcessLookupError, OSError):
                        os.killpg(proc.pid, signal.SIGKILL)
                    with contextlib.suppress(Exception):
                        await proc.wait()
                await _send_json(writer, {"event": "error", "request_id": req_id, "code": "timeout", "message": "Conversation compaction timed out."})
                return

            if rc != 0:
                log.warning("Ceus compact exited with code %s", rc)
                await _send_json(writer, {"event": "error", "request_id": req_id, "code": "cli_error", "message": "Ceus could not compact the conversation right now."})
                return
            log.info("Ceus compact succeeded")
            await _send_json(writer, {"event": "done", "request_id": req_id, "ok": True, "conversation_id": conv_id, "status": "compacted"})
        finally:
            self._busy = False

    async def _handle_chat(self, req: dict[str, Any], writer: asyncio.StreamWriter) -> None:
        req_id = str(req.get("request_id") or "")[:64]
        err = self._safety_error()
        if err:
            await _send_json(writer, {"event": "error", "request_id": req_id, "code": err[0], "message": err[1]})
            return
        if self._busy:
            await _send_json(writer, {"event": "error", "request_id": req_id, "code": "busy", "message": "Ceus is currently handling another request."})
            return

        model = str(req.get("model") or DEFAULT_MODEL).strip()
        if model not in ALLOWED_MODELS:
            await _send_json(writer, {"event": "error", "request_id": req_id, "code": "bad_request", "message": "Requested model is not allowed for Ceus."})
            return

        prompt = req.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            await _send_json(writer, {"event": "error", "request_id": req_id, "code": "bad_request", "message": "Prompt must be a non-empty string."})
            return
        if len(prompt) > self.cfg.max_prompt_chars:
            await _send_json(writer, {"event": "error", "request_id": req_id, "code": "bad_request", "message": "Prompt exceeds the maximum allowed size."})
            return

        raw_conv = req.get("conversation_id")
        if raw_conv is not None and raw_conv != "":
            conv_id = validate_conversation_id(raw_conv)
            if conv_id is None:
                await _send_json(writer, {"event": "error", "request_id": req_id, "code": "bad_request", "message": "Invalid conversation ID format."})
                return
        else:
            conv_id = None

        self._busy = True
        cancel_ev = asyncio.Event()
        self._active_cancel = cancel_ev
        started = time.monotonic()
        managed: _ManagedProcess | None = None
        kill_managed = False
        try:
            managed = await self._ensure_managed(model, conv_id)
            assert managed.proc.stdin is not None and managed.proc.stdout is not None

            await _send_json(writer, {
                "event": "start",
                "request_id": req_id,
                "model": model,
                "conversation_id": managed.conversation_id,
            })

            user_frame = json.dumps(
                {"event": "user", "message": {"content": prompt}},
                ensure_ascii=False,
                separators=(",", ":"),
            ).encode("utf-8") + b"\n"
            try:
                managed.proc.stdin.write(user_frame)
                await managed.proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, OSError):
                kill_managed = True
                await _send_json(writer, {"event": "error", "request_id": req_id, "code": "cli_error", "message": "Ceus worker connection closed before the turn started."})
                return

            actual_model = model
            active_conv_id = managed.conversation_id
            accumulated: list[str] = []
            total_chars = 0
            truncated = False
            redactor = _TailRedactor()
            bad_lines = 0
            deadline = started + self.cfg.turn_timeout_sec
            last_client_write = time.monotonic()

            while True:
                if cancel_ev.is_set():
                    kill_managed = True
                    with contextlib.suppress(BrokenPipeError, ConnectionResetError, OSError):
                        await _send_json(writer, {"event": "error", "request_id": req_id, "code": "cancelled", "message": "The request was cancelled."})
                    return

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    kill_managed = True
                    await _send_json(writer, {"event": "error", "request_id": req_id, "code": "timeout", "message": "Ceus timed out waiting for a response."})
                    return

                wait_slice = min(remaining, self.cfg.keepalive_sec)
                try:
                    raw_line = await asyncio.wait_for(managed.proc.stdout.readline(), timeout=wait_slice)
                except asyncio.TimeoutError:
                    # Send lightweight heartbeat to detect dead clients without polling stdout blindly.
                    try:
                        await _send_json(writer, {"event": "ping", "request_id": req_id})
                        last_client_write = time.monotonic()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        log.info("Ceus client disconnected mid-turn; terminating CLI worker")
                        kill_managed = True
                        return
                    continue
                except (ValueError, asyncio.LimitOverrunError):
                    kill_managed = True
                    await _send_json(writer, {"event": "error", "request_id": req_id, "code": "protocol_error", "message": "Ceus received an oversized response frame."})
                    return

                if not raw_line:
                    kill_managed = True
                    await _send_json(writer, {"event": "error", "request_id": req_id, "code": "cli_error", "message": "Ceus exited unexpectedly before finishing the response."})
                    return

                try:
                    frame = json.loads(raw_line.decode("utf-8", errors="replace"))
                except ValueError:
                    bad_lines += 1
                    if bad_lines > 5:
                        kill_managed = True
                        await _send_json(writer, {"event": "error", "request_id": req_id, "code": "protocol_error", "message": "Ceus returned an unreadable stream."})
                        return
                    continue

                if not isinstance(frame, dict):
                    bad_lines += 1
                    if bad_lines > 5:
                        kill_managed = True
                        await _send_json(writer, {"event": "error", "request_id": req_id, "code": "protocol_error", "message": "Ceus returned an invalid stream format."})
                        return
                    continue

                ev_type = str(frame.get("event") or frame.get("type") or "").strip()

                if ev_type == "init":
                    init_obj = frame.get("init") if isinstance(frame.get("init"), dict) else frame
                    cid = validate_conversation_id(init_obj.get("conversation_id") or frame.get("conversation_id"))
                    if cid:
                        active_conv_id = cid
                        managed.conversation_id = cid
                    raw_m = init_obj.get("model") or frame.get("model")
                    if isinstance(raw_m, str) and _SAFE_MODEL_RE.match(raw_m.strip()):
                        actual_model = raw_m.strip()
                    continue

                if ev_type == "step_update":
                    step = frame.get("step_update") if isinstance(frame.get("step_update"), dict) else {}
                    cid = validate_conversation_id(step.get("conversation_id"))
                    if cid:
                        active_conv_id = cid
                        managed.conversation_id = cid
                    # Strictly ignore tool, checkpoint, user_input, and thinking updates.
                    if step.get("step_type") != "agent_response":
                        continue
                    delta = step.get("text_delta")
                    if not isinstance(delta, str) or not delta:
                        continue
                    if truncated:
                        continue
                    remaining_chars = self.cfg.max_output_chars - total_chars
                    if len(delta) > remaining_chars:
                        delta = delta[:remaining_chars]
                        truncated = True
                    total_chars += len(delta)
                    accumulated.append(delta)
                    safe_chunk = redactor.feed(delta)
                    if safe_chunk:
                        try:
                            await _send_json(writer, {"event": "delta", "request_id": req_id, "text": safe_chunk})
                            last_client_write = time.monotonic()
                        except (BrokenPipeError, ConnectionResetError, OSError):
                            log.info("Ceus client disconnected while streaming; terminating CLI worker")
                            kill_managed = True
                            return
                    elif time.monotonic() - last_client_write >= self.cfg.keepalive_sec:
                        try:
                            await _send_json(writer, {"event": "ping", "request_id": req_id})
                            last_client_write = time.monotonic()
                        except (BrokenPipeError, ConnectionResetError, OSError):
                            kill_managed = True
                            return
                    continue

                if ev_type == "result":
                    res = frame.get("result") if isinstance(frame.get("result"), dict) else frame
                    cid = validate_conversation_id(res.get("conversation_id"))
                    if cid:
                        active_conv_id = cid
                        managed.conversation_id = cid
                    status = str(res.get("status") or "").upper()
                    if status != "SUCCESS":
                        if status in ("CANCELED", "CANCELLED", "INTERRUPTED"):
                            code = "cancelled"
                            msg = "The request was cancelled."
                        else:
                            code = "cli_error"
                            msg = "Ceus could not complete that request."
                        log.warning("Ceus turn ended with status=%s", status or "UNKNOWN")
                        if status != "SUCCESS":
                            kill_managed = status in ("CANCELED", "CANCELLED", "INTERRUPTED", "")
                        await _send_json(writer, {"event": "error", "request_id": req_id, "code": code, "message": msg})
                        return

                    # Flush buffered tail from streamed chunks, or fall back to result.response if no deltas arrived.
                    tail = redactor.flush()
                    if not accumulated and isinstance(res.get("response"), str) and res["response"]:
                        resp_text = res["response"]
                        if len(resp_text) > self.cfg.max_output_chars:
                            resp_text = resp_text[: self.cfg.max_output_chars]
                            truncated = True
                        accumulated.append(resp_text)
                        tail = redact_output(resp_text)

                    if tail:
                        try:
                            await _send_json(writer, {"event": "delta", "request_id": req_id, "text": tail})
                        except (BrokenPipeError, ConnectionResetError, OSError):
                            kill_managed = True
                            return

                    final_text = redact_output("".join(accumulated))
                    raw_dur = res.get("duration_seconds")
                    if isinstance(raw_dur, (int, float)) and raw_dur >= 0:
                        duration_ms = int(round(raw_dur * 1000))
                    else:
                        duration_ms = int(round((time.monotonic() - started) * 1000))

                    raw_m = res.get("model")
                    if isinstance(raw_m, str) and _SAFE_MODEL_RE.match(raw_m.strip()):
                        actual_model = raw_m.strip()

                    usage = normalize_usage(res.get("usage"))
                    managed.last_used = time.monotonic()
                    log.info(
                        "Ceus turn complete (model=%s, duration_ms=%d, out_chars=%d, truncated=%s)",
                        actual_model,
                        duration_ms,
                        len(final_text),
                        truncated,
                    )
                    if truncated:
                        # Stop worker after output-limit truncation to avoid stale partial buffer state.
                        kill_managed = True
                    await _send_json(writer, {
                        "event": "done",
                        "request_id": req_id,
                        "conversation_id": active_conv_id,
                        "model": model,
                        "actual_model": actual_model,
                        "duration_ms": duration_ms,
                        "usage": usage,
                        "text": final_text,
                        "truncated": truncated,
                    })
                    return

                # Ignore unknown informational frames without leaking raw payloads.
        except asyncio.CancelledError:
            kill_managed = True
            raise
        except Exception as exc:
            kill_managed = True
            log.warning("Ceus turn failed with %s", type(exc).__name__)
            with contextlib.suppress(BrokenPipeError, ConnectionResetError, OSError):
                await _send_json(writer, {"event": "error", "request_id": req_id, "code": "cli_error", "message": "Ceus encountered an internal worker error."})
        finally:
            self._active_cancel = None
            self._busy = False
            if kill_managed and managed is not None:
                async with self._lifecycle_lock:
                    if self._managed is managed:
                        self._managed = None
                await managed.terminate()

    async def handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            try:
                raw = await asyncio.wait_for(reader.readline(), timeout=10.0)
            except (asyncio.TimeoutError, ValueError, asyncio.LimitOverrunError):
                await _send_json(writer, {"event": "error", "code": "bad_request", "message": "Invalid request frame."})
                return
            if not raw or len(raw) > self.cfg.max_request_bytes:
                await _send_json(writer, {"event": "error", "code": "bad_request", "message": "Request missing or too large."})
                return
            try:
                req = json.loads(raw.decode("utf-8"))
            except ValueError:
                await _send_json(writer, {"event": "error", "code": "bad_request", "message": "Request must be valid JSON."})
                return
            if not isinstance(req, dict):
                await _send_json(writer, {"event": "error", "code": "bad_request", "message": "Request must be a JSON object."})
                return

            op = str(req.get("op") or "").strip().lower()
            if op == "health":
                await _send_json(writer, self._health_payload())
            elif op == "reset":
                if self._busy:
                    await _send_json(writer, {"event": "error", "code": "busy", "message": "Cannot reset while a request is active."})
                else:
                    await self._stop_managed()
                    await _send_json(writer, {"event": "done", "ok": True, "status": "reset"})
            elif op == "cancel":
                if self._active_cancel is not None:
                    self._active_cancel.set()
                await _send_json(writer, {"event": "done", "ok": True, "status": "cancel_requested"})
            elif op == "compact":
                await self._handle_compact(req, writer)
            elif op == "chat":
                await self._handle_chat(req, writer)
            else:
                await _send_json(writer, {"event": "error", "code": "bad_request", "message": "Unsupported operation."})
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()


async def run_server(cfg: WorkerConfig) -> None:
    if cfg.require_nonroot and os.geteuid() == 0:
        raise RuntimeError("Ceus worker refuses to start as root when CEUS_REQUIRE_NONROOT=1.")
    if _is_inside_root_home(cfg.private_home) or _is_inside_root_home(cfg.workspace_dir):
        raise RuntimeError("Ceus worker HOME and workspace must reside outside /root.")

    cfg.private_home.mkdir(parents=True, exist_ok=True)
    cfg.workspace_dir.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(cfg.private_home, 0o700)
        os.chmod(cfg.workspace_dir, 0o700)

    sock_dir = cfg.socket_path.parent
    sock_dir.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(sock_dir, 0o750)
    if cfg.socket_path.exists():
        cfg.socket_path.unlink()

    service = CeusWorkerService(cfg)
    service.start_idle_reaper()

    old_umask = os.umask(0o077)
    try:
        server = await asyncio.start_unix_server(
            service.handle_client,
            path=str(cfg.socket_path),
            limit=cfg.max_request_bytes,
        )
    finally:
        os.umask(old_umask)

    if cfg.socket_group:
        try:
            gid = grp.getgrnam(cfg.socket_group).gr_gid
            os.chown(cfg.socket_path, -1, gid)
            os.chown(sock_dir, -1, gid)
        except (KeyError, PermissionError, OSError) as exc:
            log.warning("Could not apply socket group (%s)", type(exc).__name__)
    with contextlib.suppress(OSError):
        os.chmod(cfg.socket_path, cfg.socket_mode)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    log.info("Ceus worker listening on Unix socket %s (idle=%ds)", cfg.socket_path, int(cfg.idle_timeout_sec))
    try:
        await stop_event.wait()
    finally:
        server.close()
        with contextlib.suppress(Exception):
            await server.wait_closed()
        await service.shutdown()
        with contextlib.suppress(OSError):
            cfg.socket_path.unlink(missing_ok=True)
        log.info("Ceus worker stopped cleanly")


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = WorkerConfig.from_env()
    try:
        asyncio.run(run_server(cfg))
    except Exception as exc:
        log.error("Ceus worker failed to start: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
