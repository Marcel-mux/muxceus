from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from pathlib import Path
from typing import Any, AsyncIterator, Callable

from backend.ceus_alerts import CeusAlertEngine
from backend.ceus_context import build_ceus_turn_payload
from backend.ceus_privacy import StreamingRedactor, redact_ceus_text, sanitize_prompt
from backend.ceus_store import (
    ALLOWED_MODELS,
    DEFAULT_MODEL,
    MODEL_LABELS,
    CeusStore,
    validate_conversation_id,
    validate_model,
)
from backend.db import Database, now_iso, now_ms
from backend.event_bus import EventBus

log = logging.getLogger("muxceus.ceus")

_UNAVAILABLE_HINT = (
    "Ceus worker service is not connected. Start muxceus-ceus.service with its isolated non-root HOME "
    "and Antigravity CLI login to chat. Alert inbox and history remain available."
)


class CeusService:
    """Orchestrates owner-only Ceus chat, compaction, memory, alerts, and Unix-socket worker RPC."""

    def __init__(
        self,
        db: Database,
        bus: EventBus,
        *,
        socket_path_fn: Callable[[], Path],
        enabled_fn: Callable[[], bool],
        units_fn: Callable[[], list[dict[str, Any]]],
        projects_fn: Callable[[int], dict[str, Any]],
        agents_fn: Callable[[int], dict[str, Any]],
        telemetry_fn: Callable[[], dict[str, Any]],
        snapshot_stats_fn: Callable[[], dict[str, Any]],
        discord_status_fn: Callable[[], dict[str, Any]] | None = None,
    ):
        self.db = db
        self.bus = bus
        self.store = CeusStore(db)
        self.alerts = CeusAlertEngine(db, self.store)
        self._socket_path_fn = socket_path_fn
        self._enabled_fn = enabled_fn
        self._units_fn = units_fn
        self._projects_fn = projects_fn
        self._agents_fn = agents_fn
        self._telemetry_fn = telemetry_fn
        self._snapshot_stats_fn = snapshot_stats_fn
        self._discord_status_fn = discord_status_fn
        self._active_lock = asyncio.Lock()

    async def _worker_rpc_once(self, payload: dict[str, Any], *, timeout: float = 8.0) -> dict[str, Any]:
        sock_path = self._socket_path_fn()
        if not sock_path.exists():
            return {"event": "error", "code": "unavailable", "message": _UNAVAILABLE_HINT}
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_unix_connection(str(sock_path)),
                timeout=3.0,
            )
        except (OSError, asyncio.TimeoutError):
            return {"event": "error", "code": "unavailable", "message": _UNAVAILABLE_HINT}
        try:
            data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
            writer.write(data)
            await writer.drain()
            raw = await asyncio.wait_for(reader.readline(), timeout=timeout)
            if not raw:
                return {"event": "error", "code": "unavailable", "message": "Ceus worker closed the connection."}
            parsed = json.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else {"event": "error", "code": "protocol_error", "message": "Invalid worker response."}
        except asyncio.TimeoutError:
            return {"event": "error", "code": "timeout", "message": "Ceus worker did not respond in time."}
        except (OSError, ValueError):
            return {"event": "error", "code": "unavailable", "message": _UNAVAILABLE_HINT}
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def status(self) -> dict[str, Any]:
        state = self.store.get_state()
        enabled = self._enabled_fn()
        worker: dict[str, Any]
        if not enabled:
            worker = {
                "available": False,
                "state": "disabled",
                "reason": "Ceus assistant is disabled. Set MUXCEUS_CEUS_ENABLED=1 to enable it. Alert inbox remains active.",
                "busy": False,
                "worker_alive": False,
            }
        else:
            res = await self._worker_rpc_once({"op": "health"}, timeout=5.0)
            if res.get("event") == "error":
                worker = {
                    "available": False,
                    "state": "offline",
                    "reason": str(res.get("message") or _UNAVAILABLE_HINT),
                    "busy": False,
                    "worker_alive": False,
                }
            else:
                worker = {
                    "available": bool(res.get("available")),
                    "state": str(res.get("state") or "offline"),
                    "reason": str(res.get("reason") or ""),
                    "binary_present": bool(res.get("binary_present")),
                    "busy": bool(res.get("busy")) or self._active_lock.locked(),
                    "worker_alive": bool(res.get("worker_alive")),
                    "idle_timeout_sec": res.get("idle_timeout_sec"),
                    "isolated_home": bool(res.get("isolated_home")),
                    "non_root": bool(res.get("non_root")),
                }
        return {
            "enabled": enabled,
            "state": state,
            "default_model": DEFAULT_MODEL,
            "models": list(ALLOWED_MODELS),
            "worker": worker,
            "unread_alerts": self.store.unread_alert_count(),
            "memory_budget": self.store.memory_budget(),
        }

    def set_model(self, model: str) -> dict[str, Any]:
        return self.store.set_selected_model(validate_model(model))

    async def compact(self) -> dict[str, Any]:
        if not self._enabled_fn():
            return {"ok": False, "code": "disabled", "message": "Ceus assistant is disabled."}
        if self._active_lock.locked():
            return {"ok": False, "code": "busy", "message": "Wait for the active reply to finish before compacting."}
        async with self._active_lock:
            state = self.store.get_state()
            conv_id = validate_conversation_id(state.get("conversation_id"))
            if not conv_id:
                return {"ok": False, "code": "no_conversation", "message": "No conversation exists yet to compact."}
            res = await self._worker_rpc_once(
                {"op": "compact", "request_id": uuid.uuid4().hex[:16], "conversation_id": conv_id},
                timeout=70.0,
            )
            if res.get("event") == "error":
                return {"ok": False, "code": str(res.get("code") or "error"), "message": str(res.get("message") or "Could not compact conversation.")}
            updated = self.store.set_last_compacted_at()
            return {"ok": True, "state": updated, "status": "compacted"}

    async def reset(self, *, clear_messages: bool = True) -> dict[str, Any]:
        if self._active_lock.locked():
            return {"ok": False, "code": "busy", "message": "Wait for the active reply to finish before starting a new conversation."}
        async with self._active_lock:
            if self._enabled_fn():
                await self._worker_rpc_once({"op": "reset"}, timeout=5.0)
            state = self.store.reset_conversation(clear_messages=clear_messages)
        return {"ok": True, "state": state}

    def _record_usage_event(
        self,
        *,
        request_id: str,
        selected_model: str,
        actual_model: str,
        duration_ms: int,
        usage: dict[str, int],
        truncated: bool,
    ) -> int | None:
        label = MODEL_LABELS.get(selected_model, selected_model)
        # Sanitized usage metadata only: NO prompt, NO response, NO conversation ID, NO Discord, NO general SSE.
        ev = {
            "ts": now_iso(),
            "ts_ms": now_ms(),
            "source": "ceus",
            "category": "agent",
            "action": "ceus_turn",
            "severity": "info",
            "actor": "ceus:owner",
            "agent": "antigravity",
            "provider": "google",
            "model": actual_model or selected_model,
            "gateway": "ceus",
            "project": "muxceus",
            "confidence": "exact",
            "status": "truncated" if truncated else "completed",
            "duration_ms": int(duration_ms),
            "input_tokens": int(usage.get("input_tokens") or 0),
            "cached_input_tokens": int(usage.get("cached_input_tokens") or 0),
            "output_tokens": int(usage.get("output_tokens") or 0),
            "cost_usd": None,
            "summary": f"Ceus turn completed ({label})",
            "details": {
                "model_variant": selected_model,
                "actual_model": actual_model or selected_model,
                "thinking_tokens": int(usage.get("thinking_tokens") or 0),
                "total_tokens": int(usage.get("total_tokens") or 0),
                "truncated": bool(truncated),
            },
            "dedup_key": f"ceus:turn:{request_id}",
        }
        return self.bus.emit(ev, notify_discord=False, broadcast_sse=False)

    async def stream_chat(
        self,
        *,
        message: str,
        model: str | None = None,
        selected_event_id: int | None = None,
        timeframe_hours: int | None = None,
        context_scope: list[str] | None = None,
        is_disconnected: Callable[[], Any] | None = None,
    ) -> AsyncIterator[str]:
        """Stream redacted SSE frames to the authenticated owner requester only."""
        def _sse(event: str, data: dict[str, Any]) -> str:
            return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

        if not self._enabled_fn():
            yield _sse("error", {"code": "disabled", "message": "Ceus assistant is disabled. Alert inbox remains active."})
            return

        if self._active_lock.locked():
            yield _sse("error", {"code": "busy", "message": "Ceus is already answering another request. Wait for it to finish."})
            return

        async with self._active_lock:
            clean_prompt = sanitize_prompt(message)
            state = self.store.get_state()
            chosen_model = validate_model(model or state["selected_model"])
            conv_id = validate_conversation_id(state.get("conversation_id"))
            request_id = uuid.uuid4().hex

            if chosen_model != state["selected_model"]:
                self.store.set_selected_model(chosen_model)

            turn_ctx = await asyncio.to_thread(
                build_ceus_turn_payload,
                prompt=clean_prompt,
                db=self.db,
                store=self.store,
                units_fn=self._units_fn,
                projects_fn=self._projects_fn,
                agents_fn=self._agents_fn,
                telemetry_fn=self._telemetry_fn,
                snapshot_stats_fn=self._snapshot_stats_fn,
                discord_status_fn=self._discord_status_fn,
                selected_event_id=selected_event_id,
                timeframe_hours=timeframe_hours,
                context_scope=context_scope,
            )

            if is_disconnected is not None and await is_disconnected():
                return

            user_msg = self.store.append_message(
                role="user",
                content=clean_prompt,
                conversation_id=conv_id,
                model=chosen_model,
                selected_event_id=selected_event_id,
                context_domains=turn_ctx["domains"],
                cited_event_ids=turn_ctx["event_ids"],
            )

            sock_path = self._socket_path_fn()
            if not sock_path.exists():
                err_msg = self.store.append_message(
                    role="assistant",
                    content=_UNAVAILABLE_HINT,
                    conversation_id=conv_id,
                    model=chosen_model,
                    status="error",
                    error_code="unavailable",
                )
                yield _sse("error", {"code": "unavailable", "message": _UNAVAILABLE_HINT, "user_message": user_msg, "assistant_message": err_msg})
                return

            reader: asyncio.StreamReader | None = None
            writer: asyncio.StreamWriter | None = None
            redactor = StreamingRedactor()
            accumulated: list[str] = []
            active_conv = conv_id
            actual_model = chosen_model
            completed = False

            try:
                reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(str(sock_path), limit=1_048_576), timeout=3.0)
                req = {
                    "op": "chat",
                    "request_id": request_id,
                    "prompt": turn_ctx["composed_prompt"],
                    "model": chosen_model,
                    "conversation_id": conv_id,
                }
                writer.write(json.dumps(req, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n")
                await writer.drain()

                yield _sse("start", {
                    "request_id": request_id,
                    "model": chosen_model,
                    "conversation_id": conv_id,
                    "context_domains": turn_ctx["domains"],
                    "timeframe_hours": turn_ctx["timeframe_hours"],
                    "user_message": user_msg,
                })

                last_keepalive = time.monotonic()
                while True:
                    if is_disconnected is not None and await is_disconnected():
                        with contextlib.suppress(Exception):
                            await self._worker_rpc_once({"op": "cancel"}, timeout=2.0)
                        self.store.append_message(
                            role="assistant",
                            content=redact_ceus_text("".join(accumulated)) or "Request cancelled.",
                            conversation_id=active_conv,
                            model=chosen_model,
                            actual_model=actual_model,
                            status="cancelled",
                            error_code="cancelled",
                        )
                        completed = True
                        return

                    try:
                        raw_line = await asyncio.wait_for(reader.readline(), timeout=2.0)
                    except asyncio.TimeoutError:
                        if time.monotonic() - last_keepalive >= 15.0:
                            last_keepalive = time.monotonic()
                            yield ": keepalive\n\n"
                        continue

                    if not raw_line:
                        break

                    try:
                        frame = json.loads(raw_line.decode("utf-8"))
                    except ValueError:
                        continue
                    if not isinstance(frame, dict):
                        continue

                    ev = frame.get("event")
                    if ev == "ping":
                        yield ": keepalive\n\n"
                        continue
                    if ev == "start":
                        cid = validate_conversation_id(frame.get("conversation_id"))
                        if cid:
                            active_conv = cid
                            self.store.set_conversation_id(cid)
                        continue
                    if ev == "delta":
                        chunk = frame.get("text")
                        if isinstance(chunk, str) and chunk:
                            accumulated.append(chunk)
                            safe_chunk = redactor.feed(chunk)
                            if safe_chunk:
                                yield _sse("delta", {"text": safe_chunk})
                        continue
                    if ev == "error":
                        code = str(frame.get("code") or "cli_error")
                        err_text = redact_ceus_text(str(frame.get("message") or "Ceus could not complete that request."), max_len=400)
                        err_msg = self.store.append_message(
                            role="assistant",
                            content=err_text,
                            conversation_id=active_conv,
                            model=chosen_model,
                            actual_model=actual_model,
                            status="cancelled" if code == "cancelled" else "error",
                            error_code=code,
                        )
                        completed = True
                        yield _sse("error", {"code": code, "message": err_text, "assistant_message": err_msg})
                        return
                    if ev == "done":
                        cid = validate_conversation_id(frame.get("conversation_id"))
                        if cid:
                            active_conv = cid
                            self.store.set_conversation_id(cid)
                        raw_actual = frame.get("actual_model")
                        if isinstance(raw_actual, str) and raw_actual.strip():
                            actual_model = raw_actual.strip()[:80]
                        tail = redactor.flush()
                        if tail:
                            yield _sse("delta", {"text": tail})
                        full_text = redact_ceus_text(str(frame.get("text") or "".join(accumulated)), max_len=32_000)
                        usage = frame.get("usage") if isinstance(frame.get("usage"), dict) else {}
                        duration_ms = int(frame.get("duration_ms") or 0)
                        truncated = bool(frame.get("truncated"))
                        asst_msg = self.store.append_message(
                            role="assistant",
                            content=full_text,
                            conversation_id=active_conv,
                            model=chosen_model,
                            actual_model=actual_model,
                            status="truncated" if truncated else "complete",
                            selected_event_id=selected_event_id,
                            context_domains=turn_ctx["domains"],
                            cited_event_ids=turn_ctx["event_ids"],
                            input_tokens=int(usage.get("input_tokens") or 0),
                            cached_input_tokens=int(usage.get("cached_input_tokens") or 0),
                            output_tokens=int(usage.get("output_tokens") or 0),
                            thinking_tokens=int(usage.get("thinking_tokens") or 0),
                            duration_ms=duration_ms,
                        )
                        self._record_usage_event(
                            request_id=request_id,
                            selected_model=chosen_model,
                            actual_model=actual_model,
                            duration_ms=duration_ms,
                            usage=usage,
                            truncated=truncated,
                        )
                        completed = True
                        yield _sse("done", {
                            "conversation_id": active_conv,
                            "model": chosen_model,
                            "actual_model": actual_model,
                            "truncated": truncated,
                            "usage": usage,
                            "duration_ms": duration_ms,
                            "assistant_message": asst_msg,
                        })
                        return

                if not completed:
                    err_text = "Ceus worker disconnected before completing the response."
                    err_msg = self.store.append_message(
                        role="assistant",
                        content=err_text,
                        conversation_id=active_conv,
                        model=chosen_model,
                        actual_model=actual_model,
                        status="error",
                        error_code="unavailable",
                    )
                    yield _sse("error", {"code": "unavailable", "message": err_text, "assistant_message": err_msg})
            except (OSError, asyncio.TimeoutError):
                err_msg = self.store.append_message(
                    role="assistant",
                    content=_UNAVAILABLE_HINT,
                    conversation_id=active_conv,
                    model=chosen_model,
                    status="error",
                    error_code="unavailable",
                )
                yield _sse("error", {"code": "unavailable", "message": _UNAVAILABLE_HINT, "assistant_message": err_msg})
            except asyncio.CancelledError:
                with contextlib.suppress(Exception):
                    await self._worker_rpc_once({"op": "cancel"}, timeout=2.0)
                raise
            finally:
                if writer is not None:
                    writer.close()
                    with contextlib.suppress(Exception):
                        await writer.wait_closed()
