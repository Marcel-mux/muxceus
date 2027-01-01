from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import defaultdict
from typing import Any

import httpx

from backend.config import (
    DISCORD_CHANNEL_RE,
    DISCORD_SNOWFLAKE_RE,
    DISCORD_TOKEN_ENV_FILES,
    HOST_LABEL,
    PUBLIC_ORIGIN,
    WATCH_ROOT,
    load_settings,
)
from backend.db import Database
from backend.event_bus import EventBus
from backend.redaction import redact_text

log = logging.getLogger("muxceus.discord")

_SEVERITY_RANK = {"debug": 0, "info": 1, "warning": 2, "critical": 3}
_SEVERITY_COLOR = {
    "debug": 0x64748B,     # slate
    "info": 0x22D3EE,      # cyan
    "warning": 0xF59E0B,   # amber
    "critical": 0xEF4444,  # rose
}
_CATEGORY_COLOR = {
    "file": 0x38BDF8,
    "agent": 0xA78BFA,
    "model": 0x34D399,
    "gateway": 0x60A5FA,
    "network": 0xF59E0B,
    "control": 0xF43F5E,
    "security": 0xEF4444,
}


def _read_discord_token() -> tuple[str | None, str | None]:
    """Read a Discord bot token from MUXCEUS_DISCORD_BOT_TOKEN or configured env files."""
    env_override = os.environ.get("MUXCEUS_DISCORD_BOT_TOKEN")
    if env_override:
        return env_override, "env"
    for path in DISCORD_TOKEN_ENV_FILES:
        if not os.path.exists(path):
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                for line in f:
                    ln = line.strip()
                    if not ln or ln.startswith("#") or "=" not in ln:
                        continue
                    k, v = ln.split("=", 1)
                    if k.strip() in ("DISCORD_BOT_TOKEN", "DISCORD_TOKEN"):
                        tok = v.strip().strip('"').strip("'")
                        if tok:
                            return tok, os.path.basename(path)
        except OSError:
            continue
    return None, None


class DiscordNotifier:
    """Posts debounced activity embeds directly via the Discord REST API."""

    def __init__(self, db: Database, bus: EventBus):
        self.db = db
        self.bus = bus
        cached = db.get_discord_state("channel_id")
        self._channel_id: str | None = cached if (cached and DISCORD_SNOWFLAKE_RE.match(cached)) else None
        self._bot_source: str | None = None
        self._last_error: str | None = None
        self._last_sent_at: str | None = None
        self._sent_count: int = 0
        self._running = False
        self._pending_batches: dict[str, list[dict[str, Any]]] = defaultdict(list)
        self._batch_first_ts: dict[str, float] = {}

    def status(self) -> dict[str, Any]:
        cfg = load_settings()
        tok, src = _read_discord_token()
        return {
            "enabled": cfg.discord_enabled,
            "guild_id": cfg.discord_guild_id,
            "channel_name": cfg.discord_channel_name,
            "channel_id": self._channel_id,
            "token_available": bool(tok),
            "token_source": src or self._bot_source,
            "sent_count": self._sent_count,
            "last_sent_at": self._last_sent_at,
            "last_error": self._last_error,
        }

    async def ensure_channel(self, client: httpx.AsyncClient, token: str) -> str | None:
        cfg = load_settings()
        guild_id = cfg.discord_guild_id.strip()
        ch_name = cfg.discord_channel_name.lower().lstrip("#")
        if not DISCORD_SNOWFLAKE_RE.match(guild_id):
            self._last_error = "Invalid or unconfigured discord_guild_id"
            return None
        if not DISCORD_CHANNEL_RE.match(ch_name):
            self._last_error = "Invalid discord_channel_name"
            return None
        headers = {
            "Authorization": f"Bot {token}",
            "User-Agent": f"Muxceus/0.1 ({HOST_LABEL} observability)",
        }

        if self._channel_id and DISCORD_SNOWFLAKE_RE.match(self._channel_id):
            try:
                r = await client.get(f"https://discord.com/api/v10/channels/{self._channel_id}", headers=headers)
                if r.status_code == 200:
                    data = r.json()
                    if str(data.get("guild_id")) == guild_id:
                        return self._channel_id
            except Exception as e:
                log.debug("channel verify failed: %s", e)

        r = await client.get(f"https://discord.com/api/v10/guilds/{guild_id}/channels", headers=headers)
        if r.status_code != 200:
            self._last_error = f"Discord list channels failed: HTTP {r.status_code}"
            return None
        for ch in r.json():
            if ch.get("type") == 0 and str(ch.get("name", "")).lower() == ch_name:
                cid = str(ch.get("id", ""))
                if DISCORD_SNOWFLAKE_RE.match(cid):
                    self._channel_id = cid
                    self.db.set_discord_state("channel_id", self._channel_id)
                    self._last_error = None
                    return self._channel_id

        payload = {
            "name": ch_name,
            "type": 0,
            "topic": f"Muxceus ({HOST_LABEL}) — agent runs, model/gateway events, SSH/network access & debounced file changes under {WATCH_ROOT}.",
        }
        cr = await client.post(
            f"https://discord.com/api/v10/guilds/{guild_id}/channels",
            headers={**headers, "Content-Type": "application/json"},
            json=payload,
        )
        if cr.status_code in (200, 201):
            created = cr.json()
            cid = str(created.get("id", ""))
            if not DISCORD_SNOWFLAKE_RE.match(cid):
                self._last_error = "Discord returned invalid channel id"
                return None
            self._channel_id = cid
            self.db.set_discord_state("channel_id", self._channel_id)
            self._last_error = None
            desc = f"Live telemetry stream active for **{HOST_LABEL}**."
            if PUBLIC_ORIGIN:
                desc += f"\nDashboard: `{PUBLIC_ORIGIN}`"
            await self._post_embeds(
                client,
                token,
                self._channel_id,
                [{
                    "title": "Muxceus Connected",
                    "description": desc,
                    "color": 0x10B981,
                }],
            )
            return self._channel_id

        self._last_error = f"Discord create #{ch_name} failed: HTTP {cr.status_code} {cr.text[:160]}"
        return None

    async def _post_embeds(self, client: httpx.AsyncClient, token: str, channel_id: str, embeds: list[dict[str, Any]]) -> bool:
        if not DISCORD_SNOWFLAKE_RE.match(channel_id):
            self._last_error = "Invalid Discord channel id"
            return False
        headers = {
            "Authorization": f"Bot {token}",
            "Content-Type": "application/json",
            "User-Agent": f"Muxceus/0.1 ({HOST_LABEL} observability)",
        }
        for _attempt in range(3):
            r = await client.post(
                f"https://discord.com/api/v10/channels/{channel_id}/messages",
                headers=headers,
                json={"embeds": embeds[:10], "allowed_mentions": {"parse": []}},
            )
            if r.status_code in (200, 201):
                self._sent_count += 1
                self._last_sent_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                self._last_error = None
                return True
            if r.status_code == 429:
                retry_after = 2.0
                try:
                    retry_after = float(r.json().get("retry_after", 2.0))
                except Exception:
                    pass
                await asyncio.sleep(min(retry_after + 0.3, 15.0))
                continue
            self._last_error = f"Discord send failed: HTTP {r.status_code}"
            if r.status_code == 404:
                self._channel_id = None
            return False
        return False

    def _should_notify(self, ev: dict[str, Any]) -> bool:
        cfg = load_settings()
        if not cfg.discord_enabled:
            return False
        if ev.get("details", {}).get("noise") or ev.get("action") == "ssh_healthcheck":
            return cfg.discord_notify_ssh_healthchecks
        if ev.get("category") == "file" and not cfg.discord_notify_file_changes:
            return False
        min_rank = _SEVERITY_RANK.get(cfg.discord_min_severity, 1)
        ev_rank = _SEVERITY_RANK.get(str(ev.get("severity", "info")), 1)
        if ev_rank < min_rank:
            return False
        if ev.get("source") == "9router" and ev.get("category") == "model" and ev_rank < 2:
            return False
        return True

    def _format_single_embed(self, ev: dict[str, Any]) -> dict[str, Any]:
        sev = str(ev.get("severity", "info"))
        cat = str(ev.get("category", "activity"))
        color = _SEVERITY_COLOR[sev] if sev in ("warning", "critical") else _CATEGORY_COLOR.get(cat, _SEVERITY_COLOR.get(sev, 0x22D3EE))
        title = redact_text(f"[{ev.get('source', 'host').upper()}] {ev.get('action', 'event')}", max_len=180)
        desc = redact_text(str(ev.get("summary", "")), max_len=1200)
        fields: list[dict[str, Any]] = []
        for label, key in [
            ("Actor", "actor"),
            ("Agent", "agent"),
            ("Model", "model"),
            ("Gateway", "gateway"),
            ("Device", "device_name"),
            ("IP", "device_ip"),
            ("Project", "project"),
            ("Confidence", "confidence"),
        ]:
            val = ev.get(key)
            if val:
                fields.append({"name": label, "value": f"`{redact_text(str(val), 80)}`", "inline": True})
        if ev.get("file_path"):
            fields.append({"name": "File", "value": f"`{redact_text(str(ev['file_path']), 200)}`", "inline": False})
        return {
            "title": title,
            "description": desc,
            "color": color,
            "fields": fields[:12],
            "timestamp": ev.get("ts") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "footer": {"text": f"muxceus • {cat} • {sev}"},
        }

    def _format_batch_embed(self, batch_key: str, items: list[dict[str, Any]]) -> dict[str, Any]:
        first = items[0]
        cat = str(first.get("category", "file"))
        project = first.get("project") or "workspace"
        actor = first.get("actor") or "unknown"
        if cat == "file":
            lines = []
            seen: dict[str, str] = {}
            for it in items:
                fp = str(it.get("file_path") or it.get("summary") or "")
                op = str(it.get("action") or "modify")
                seen[fp] = op
            for fp, op in list(seen.items())[:15]:
                lines.append(f"• `{op}` {redact_text(fp, 120)}")
            extra = len(seen) - 15
            if extra > 0:
                lines.append(f"… +{extra} more files")
            return {
                "title": f"[FILES] {len(seen)} file(s) changed in {project}",
                "description": "\n".join(lines)[:1800],
                "color": _CATEGORY_COLOR["file"],
                "fields": [
                    {"name": "Actor", "value": f"`{actor}`", "inline": True},
                    {"name": "Confidence", "value": f"`{first.get('confidence') or 'unknown'}`", "inline": True},
                    {"name": "Events", "value": f"`{len(items)}`", "inline": True},
                ],
                "timestamp": items[-1].get("ts") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "footer": {"text": "muxceus • debounced file batch"},
            }
        summaries = [f"• {redact_text(str(it.get('summary', '')), 120)}" for it in items[:10]]
        if len(items) > 10:
            summaries.append(f"… +{len(items) - 10} more")
        return {
            "title": f"[{first.get('source', 'host').upper()}] {len(items)}× {first.get('action', 'events')}",
            "description": "\n".join(summaries)[:1800],
            "color": _SEVERITY_COLOR.get(str(first.get("severity", "info")), 0x22D3EE),
            "timestamp": items[-1].get("ts") or time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "footer": {"text": "muxceus • debounced batch"},
        }

    async def send_test_message(self) -> dict[str, Any]:
        tok, src = _read_discord_token()
        if not tok:
            return {"ok": False, "error": "No Discord bot token configured (set MUXCEUS_DISCORD_BOT_TOKEN or MUXCEUS_DISCORD_TOKEN_ENV_FILES)"}
        self._bot_source = src
        async with httpx.AsyncClient(timeout=12.0) as client:
            ch_id = await self.ensure_channel(client, tok)
            if not ch_id:
                return {"ok": False, "error": self._last_error or "Unable to resolve channel"}
            ok = await self._post_embeds(
                client,
                tok,
                ch_id,
                [{
                    "title": "Muxceus Test Ping",
                    "description": f"Channel `#{load_settings().discord_channel_name}` is connected and receiving notifications.",
                    "color": 0x10B981,
                    "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    "footer": {"text": f"token source: {src} (never stored)"},
                }],
            )
            return {"ok": ok, "channel_id": ch_id, "error": self._last_error}

    async def run(self) -> None:
        self._running = True
        async with httpx.AsyncClient(timeout=12.0) as client:
            while self._running:
                try:
                    try:
                        ev = await asyncio.wait_for(self.bus.discord_queue.get(), timeout=2.0)
                        if self._should_notify(ev):
                            cfg = load_settings()
                            sev = str(ev.get("severity", "info"))
                            cat = str(ev.get("category", "activity"))
                            if sev == "critical" or cat in ("control", "security"):
                                tok, src = _read_discord_token()
                                if tok:
                                    self._bot_source = src
                                    ch_id = await self.ensure_channel(client, tok)
                                    if ch_id:
                                        ok = await self._post_embeds(client, tok, ch_id, [self._format_single_embed(ev)])
                                        if ok and ev.get("id"):
                                            with self.db.write() as conn:
                                                conn.execute("UPDATE events SET discord_sent = 1 WHERE id = ?", (ev["id"],))
                            else:
                                key = f"file:{ev.get('project') or 'workspace'}:{ev.get('actor') or 'unknown'}" if cat == "file" else f"{ev.get('source')}:{ev.get('action')}"
                                self._pending_batches[key].append(ev)
                                self._batch_first_ts.setdefault(key, time.monotonic())
                    except asyncio.TimeoutError:
                        pass

                    cfg = load_settings()
                    now = time.monotonic()
                    ready_keys = [
                        k for k, t0 in list(self._batch_first_ts.items())
                        if now - t0 >= cfg.discord_debounce_seconds or len(self._pending_batches[k]) >= 25
                    ]
                    if ready_keys:
                        tok, src = _read_discord_token()
                        if not tok:
                            for k in ready_keys:
                                self._pending_batches.pop(k, None)
                                self._batch_first_ts.pop(k, None)
                            continue
                        self._bot_source = src
                        ch_id = await self.ensure_channel(client, tok)
                        if not ch_id:
                            continue
                        embeds: list[dict[str, Any]] = []
                        sent_ids: list[int] = []
                        for k in ready_keys[:10]:
                            items = self._pending_batches.pop(k, [])
                            self._batch_first_ts.pop(k, None)
                            if not items:
                                continue
                            if len(items) == 1:
                                embeds.append(self._format_single_embed(items[0]))
                            else:
                                embeds.append(self._format_batch_embed(k, items))
                            sent_ids.extend(int(it["id"]) for it in items if it.get("id"))
                        if embeds:
                            ok = await self._post_embeds(client, tok, ch_id, embeds)
                            if ok and sent_ids:
                                with self.db.write() as conn:
                                    conn.executemany("UPDATE events SET discord_sent = 1 WHERE id = ?", [(i,) for i in sent_ids])
                except asyncio.CancelledError:
                    break
                except Exception as e:
                    self._last_error = redact_text(str(e), 200)
                    log.exception("discord notifier loop error")
                    await asyncio.sleep(3.0)

    def stop(self) -> None:
        self._running = False
