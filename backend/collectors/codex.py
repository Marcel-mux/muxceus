from __future__ import annotations

import json
import logging
from typing import Any

from backend.collectors.base import open_ro_sqlite, parse_ts_to_iso_ms
from backend.collectors.discord_bindings import discord_bindings
from backend.config import EXTERNAL_SOURCES
from backend.db import Database
from backend.event_bus import EventBus
from backend.redaction import infer_project_from_path, redact_text

log = logging.getLogger("muxceus.collectors.codex")


def discord_thread_ids(db: Database | None = None, *, remember: bool = False) -> set[str]:
    return discord_bindings(db, path=EXTERNAL_SOURCES.get("codex_state_json"),
                            key="collector:codex:discord_threads", field="thread_id", remember=remember)


def classify_codex_origin(
    source: str | None, originator: str | None, *, discord_linked: bool = False,
) -> tuple[str, str]:
    """Return (actor, gateway) from Codex thread source/originator."""
    src = str(source or "").strip()
    orig = str(originator or "").strip()
    src_low = src.lower()
    orig_low = orig.lower()
    is_t3 = orig_low == "t3 code" or orig_low.startswith("t3code")
    if "subagent" in src_low:
        nick = ""
        try:
            obj = json.loads(src)
            nick = str(((obj.get("subagent") or {}).get("thread_spawn") or {}).get("agent_nickname") or "").strip()
        except Exception:
            pass
        actor = f"codex:subagent:{nick}" if nick else "codex:subagent"
        return actor, ("codex-t3" if is_t3 else "codex")
    if "android" in orig_low or "mobile" in orig_low:
        return "codex:mobile", "codex-mobile"
    if "discord" in src_low:
        return "codex:discord", "codex-gateway"
    if is_t3:
        return "codex:t3code", "codex-t3"
    if orig_low in ("codex_exec", "codex_cli_rs", "codex_cli") or src_low in ("exec", "cli"):
        if discord_linked:
            return "codex:discord", "codex-gateway"
        return "codex:cli", "codex-cli"
    label = orig or src or "cli"
    return f"codex:{label}", "codex"


def collect_codex(db: Database, bus: EventBus) -> int:
    conn = open_ro_sqlite(EXTERNAL_SOURCES["codex_state_db"])
    if not conn:
        return 0
    emitted = 0
    try:
        discord_ids = discord_thread_ids(db, remember=True)
        state_key = "collector:codex"
        st = db.get_state(state_key, {})
        initialized = bool(st.get("initialized"))
        seen: dict[str, int] = st.get("seen_threads", {})

        rows = conn.execute(
            """
            SELECT id, source, originator, model_provider, model, reasoning_effort, cwd,
                   created_at_ms, updated_at_ms, tokens_used, title
            FROM threads
            ORDER BY updated_at_ms DESC
            LIMIT 30
            """
        ).fetchall()
        new_seen = dict(seen)
        for r in reversed(rows):
            tid = str(r["id"])
            upd = int(r["updated_at_ms"] or 0)
            if seen.get(tid) == upd:
                continue
            new_seen[tid] = upd
            ts, ts_ms = parse_ts_to_iso_ms(upd or r["created_at_ms"])
            cwd = str(r["cwd"] or "")
            proj = infer_project_from_path(cwd) if cwd else "codex"
            title = redact_text(str(r["title"] or tid[:12]), 100)
            actor, gateway = classify_codex_origin(r["source"], r["originator"], discord_linked=tid in discord_ids)
            ev = {
                "ts": ts,
                "ts_ms": ts_ms,
                "source": "codex",
                "category": "agent",
                "action": "thread_activity",
                "severity": "info",
                "actor": actor,
                "agent": "codex",
                "provider": str(r["model_provider"] or "openai"),
                "model": str(r["model"] or "unknown"),
                "gateway": gateway,
                "project": proj,
                "confidence": "exact",
                "input_tokens": int(r["tokens_used"] or 0),
                "summary": f"Codex thread '{title}' [{r['model'] or '?'} / {r['reasoning_effort'] or '-'}] tokens={r['tokens_used'] or 0}",
                "details": {"title": title, "thread_id": tid, "cwd": cwd, "originator": str(r["originator"] or "")},
                "dedup_key": f"codex:t:{tid}:{upd}",
            }
            if bus.emit(ev, notify_discord=initialized) is not None:
                emitted += 1
        if len(new_seen) > 400:
            new_seen = dict(sorted(new_seen.items(), key=lambda kv: kv[1])[-250:])
        db.set_state(state_key, {"initialized": True, "seen_threads": new_seen})
    except Exception as e:
        log.warning("codex collector error: %s", e)
    finally:
        conn.close()
    return emitted
