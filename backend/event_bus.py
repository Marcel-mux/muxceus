from __future__ import annotations

import asyncio
from typing import Any, Callable

from backend.db import Database


class EventBus:
    """Central event ingestion -> SQLite + SSE subscribers + Discord notifier."""

    def __init__(self, db: Database):
        self.db = db
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self._discord_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=2000)
        self._listeners: list[Callable[[dict[str, Any]], None]] = []
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def add_listener(self, listener: Callable[[dict[str, Any]], None]) -> None:
        if listener not in self._listeners:
            self._listeners.append(listener)

    def remove_listener(self, listener: Callable[[dict[str, Any]], None]) -> None:
        if listener in self._listeners:
            self._listeners.remove(listener)

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=500)
        self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(q)

    @property
    def discord_queue(self) -> asyncio.Queue[dict[str, Any]]:
        return self._discord_queue

    def emit(self, ev: dict[str, Any], *, notify_discord: bool = True, broadcast_sse: bool = True) -> int | None:
        event_id = self.db.insert_event(ev)
        if event_id is None:
            return None
        payload = dict(ev)
        payload["id"] = event_id
        payload.setdefault("ts", "")
        for listener in list(self._listeners):
            try:
                listener(payload)
            except Exception:
                pass
        if self._loop and not self._loop.is_closed():
            if broadcast_sse:
                self._loop.call_soon_threadsafe(self._fanout_sse, payload)
            if notify_discord:
                self._loop.call_soon_threadsafe(self._enqueue_discord, payload)
        return event_id

    def _fanout_sse(self, payload: dict[str, Any]) -> None:
        dead: list[asyncio.Queue[dict[str, Any]]] = []
        for q in self._subscribers:
            try:
                q.put_nowait(payload)
            except asyncio.QueueFull:
                try:
                    q.get_nowait()
                    q.put_nowait(payload)
                except Exception:
                    dead.append(q)
        for q in dead:
            self._subscribers.discard(q)

    def _enqueue_discord(self, payload: dict[str, Any]) -> None:
        try:
            self._discord_queue.put_nowait(payload)
        except asyncio.QueueFull:
            pass
