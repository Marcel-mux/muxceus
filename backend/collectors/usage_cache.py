from __future__ import annotations

import json
import logging
import threading
from functools import lru_cache
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from backend.collectors.antigravity import (
    classify_antigravity_gateway,
    discord_conversation_ids,
    remote_conversation_kinds,
)
from backend.collectors.codex import classify_codex_origin, discord_thread_ids
from backend.config import EXTERNAL_SOURCES

log = logging.getLogger("muxceus.collectors.usage_cache")

_PROVIDER_LABELS = {
    "antigravity": "google",
    "codex": "openai",
}

_cache_lock = threading.Lock()
_cache_sig: tuple[str, int, int] | None = None
_cache_payload: dict[str, Any] | None = None
_scan_sig: tuple[str, int, int, int, int] | None = None
_scan_payload: dict[str, Any] | None = None
_header_cache: dict[tuple[str, int, int], tuple[str, str]] = {}


def load_t3_usage_summary(path: Path | None = None) -> dict[str, Any] | None:
    """Read T3 Code's cached daily usage summary (read-only, cached by mtime+size)."""
    global _cache_sig, _cache_payload
    target = path or EXTERNAL_SOURCES.get("t3_usage_summary")
    if not target:
        return None
    try:
        st = target.stat()
    except OSError:
        return None
    sig = (str(target), st.st_mtime_ns, st.st_size)
    with _cache_lock:
        if _cache_sig == sig:
            return _cache_payload
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        entries = raw.get("entries") or []
        summary = None
        best_read_at = ""
        for entry in entries:
            cand = entry.get("summary") if isinstance(entry, dict) else None
            if not isinstance(cand, dict) or not isinstance(cand.get("buckets"), list):
                continue
            read_at = str(cand.get("readAt") or "")
            if summary is None or read_at >= best_read_at:
                summary = cand
                best_read_at = read_at
    except Exception as exc:
        log.warning("Failed to read T3 usage summary %s: %s", target, exc)
        return None
    with _cache_lock:
        _cache_sig = sig
        _cache_payload = summary
    return summary


def _codex_gateway_for_file(fpath: str, discord_ids: set[str]) -> str:
    if "/usage/codex-samples/" in fpath.replace("\\", "/"):
        return "codex-t3"
    p = Path(fpath)
    try:
        st = p.stat()
    except OSError:
        return "codex"
    key = (fpath, st.st_mtime_ns, st.st_size)
    cached = _header_cache.get(key)
    if cached is None:
        try:
            with p.open("r", encoding="utf-8", errors="ignore") as fh:
                pl = json.loads(fh.readline()).get("payload") or {}
            orig = str(pl.get("originator") or "")
            sr = pl.get("source")
            src = json.dumps(sr) if isinstance(sr, dict) else str(sr or "")
            _, gateway = classify_codex_origin(src, orig)
            cached = (gateway, str(pl.get("id") or ""))
        except (OSError, ValueError, AttributeError):
            return "codex"
        # Discord can bind a thread without changing the rollout file.
        _header_cache[key] = cached
    gw, tid = cached
    if gw == "codex-cli" and tid in discord_ids:
        gw = "codex-gateway"
    if len(_header_cache) > 1000:
        for old_k in list(_header_cache.keys())[:200]:
            _header_cache.pop(old_k, None)
    return gw


def _rates_from_summary(summary: dict[str, Any], agent: str) -> dict[str, tuple[float, float, float]]:
    acc: dict[str, list[float]] = {}
    for b in summary.get("buckets") or []:
        if not isinstance(b, dict) or str(b.get("provider") or "").lower() != agent:
            continue
        cc = b.get("categoryCostUsd") or {}
        t = b.get("totals") or {}
        model = str(b.get("model") or "")
        if not model or not cc:
            continue
        slot = acc.setdefault(model, [0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
        slot[0] += float(cc.get("input") or 0.0)
        slot[1] += float(t.get("uncachedInputTokens") or 0)
        slot[2] += float(cc.get("cacheRead") or 0.0)
        slot[3] += float(t.get("cachedInputTokens") or 0)
        slot[4] += float(cc.get("output") or 0.0)
        slot[5] += float(t.get("outputTokens") or 0)
    return {
        m: (
            s[0] / s[1] if s[1] else 0.0,
            s[2] / s[3] if s[3] else 0.0,
            s[4] / s[5] if s[5] else 0.0,
        )
        for m, s in acc.items()
    }


def _resolve_codex_scan_path(path: Path | None) -> Path | None:
    target = path or EXTERNAL_SOURCES.get("t3_usage_scan_cache")
    if not target:
        return None
    if target.exists():
        return target
    if path is None and target.parent.is_dir():
        candidates = sorted(
            target.parent.glob("usage-scan-cache-v*.json"),
            key=lambda p: p.stat().st_mtime_ns,
            reverse=True,
        )
        if candidates:
            return candidates[0]
    return None


def load_t3_codex_scan(path: Path | None = None) -> dict[str, Any] | None:
    """Read T3 Code's Codex scan cache (+ .changes overlay) keeping each file's model table."""
    global _scan_sig, _scan_payload
    target = _resolve_codex_scan_path(path)
    if not target:
        return None
    changes = target.with_name(target.name + ".changes")
    try:
        st = target.stat()
    except OSError:
        return None
    try:
        cst = changes.stat()
        csig = (cst.st_mtime_ns, cst.st_size)
    except OSError:
        csig = (0, 0)
    sig = (str(target), st.st_mtime_ns, st.st_size, csig[0], csig[1])
    with _cache_lock:
        if _scan_sig == sig:
            return _scan_payload
    try:
        base = json.loads(target.read_text(encoding="utf-8"))
        base_models = list(base.get("models") or [])
        merged: dict[str, tuple[dict[str, Any], list[str]]] = {
            k: (v, base_models)
            for k, v in (base.get("files") or {}).items()
            if isinstance(v, dict)
        }
        if csig[1] > 0:
            ch = json.loads(changes.read_text(encoding="utf-8"))
            ch_models = list(ch.get("models") or base_models)
            for k, v in (ch.get("files") or {}).items():
                if v is None:
                    merged.pop(k, None)
                elif isinstance(v, dict):
                    merged[k] = (v, ch_models)
        payload = {"files": merged}
    except Exception as exc:
        log.warning("Failed to read T3 Codex scan cache %s: %s", target, exc)
        return None
    with _cache_lock:
        _scan_sig = sig
        _scan_payload = payload
    return payload


def load_t3_antigravity(
    path: Path | None = None,
    *,
    discord_ids: set[str] | None = None,
    remote_ids: set[str] | None = None,
    remote_kinds: dict[str, str] | None = None,
):
    """Decode once per cache revision. Copies can have different timestamps."""
    target = path or EXTERNAL_SOURCES.get("t3_usage_antigravity")
    if not target:
        return None
    try:
        st = target.stat()
        ids = discord_conversation_ids() if discord_ids is None else discord_ids
        if remote_kinds is not None:
            rkinds = remote_kinds
        elif remote_ids is not None:
            rkinds = {cid: "remote" for cid in remote_ids}
        else:
            rkinds = remote_conversation_kinds()
        return _read_antigravity(
            target,
            st.st_mtime_ns,
            st.st_size,
            frozenset(ids),
            frozenset(rkinds.items()),
        )
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
        log.warning("Failed to read T3 Antigravity cache %s: %s", target, exc)
        return None


@lru_cache(maxsize=1)
def _read_antigravity(
    path: Path,
    mtime_ns: int,
    size: int,
    discord_ids: frozenset[str],
    remote_kind_items: frozenset[tuple[str, str]],
):
    raw = json.loads(path.read_text(encoding="utf-8"))
    strings = raw["strings"]
    remote_kind_map = dict(remote_kind_items)
    records = []
    aliases = {}
    explicit_models = set()
    for source, entry in raw["databases"].items():
        models = dict(entry.get("m") or [])
        cid = Path(source).stem
        if "/providers/antigravity/" in source:
            gateway = "antigravity-t3"
        elif "/.gemini/antigravity/conversations/" in source and cid not in discord_ids and cid not in remote_kind_map:
            gateway = "antigravity-desktop"
        else:
            gateway = classify_antigravity_gateway(cid, set(discord_ids), remote_kind_map.get(cid))
        for row in entry.get("c") or []:
            model_id = row[9]
            idx = models.get(model_id)
            model = strings[row[1]] or (strings[idx] if idx is not None else "")
            keys = [row[8], *(row[12] or [])]
            keys = [key for key in keys if key]
            pos = next((aliases[key] for key in keys if key in aliases), None)
            if pos is None:
                pos = len(records)
                records.append((gateway, model, row))
            # Prefer the first explicit model over an inferred database mapping.
            # Preserve the canonical timestamp and gateway across copies.
            if strings[row[1]] and pos not in explicit_models:
                records[pos] = (records[pos][0], model, records[pos][2])
                explicit_models.add(pos)
            for key in keys:
                aliases[key] = pos
    return records or None


def _codex_records(scan, discord_ids: set[str]):
    for path, (entry, models) in scan["files"].items():
        if entry.get("p") != "codex":
            continue
        gateway = _codex_gateway_for_file(path, discord_ids)
        for row in entry.get("r") or []:
            if not isinstance(row, list) or len(row) < 7:
                continue
            idx = row[1]
            model = models[idx] if isinstance(idx, int) and 0 <= idx < len(models) else "unknown"
            yield gateway, model, row


def _rolling_buckets(summary, agent, records, start_ms, end_ms):
    rates = _rates_from_summary(summary, agent)
    for gateway, model, row in records:
        ts = int(row[0] or 0)
        if not start_ms <= ts < end_ms:
            continue
        if not model:
            model = f"antigravity-model-{row[9]}" if agent == "antigravity" else "unknown"
        uncached, cached, output = (int(row[i] or 0) for i in (3, 4, 6))
        ri, rc, ro = rates.get(model, (0.0, 0.0, 0.0))
        yield {
            "provider": agent, "gateway": gateway, "model": model,
            "lastUsed": datetime.fromtimestamp(ts / 1000, timezone.utc).isoformat(),
            "records": 1, "unpricedRecords": int(model not in rates),
            "costUsd": uncached * ri + cached * rc + output * ro,
            "totals": {"uncachedInputTokens": uncached, "cachedInputTokens": cached, "outputTokens": output},
        }


def summarize_t3_usage(summary: dict[str, Any], *, days: int, now_ms_val: int,
                       scan=None, antigravity=None, discord_ids: set[str] | None = None) -> dict[str, Any]:
    """Prefer timestamped rows per provider, with daily fallback for missing caches."""
    start_ms = now_ms_val - days * 86_400_000
    raw = {}
    if scan and any(e.get("p") == "codex" and e.get("r") for e, _ in scan["files"].values()):
        raw["codex"] = _codex_records(scan, discord_thread_ids() if discord_ids is None else discord_ids)
    if antigravity:
        raw["antigravity"] = antigravity
    tz_name = str(summary.get("timeZone") or "UTC")
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = timezone.utc
        tz_name = "UTC"

    end_day = datetime.fromtimestamp(now_ms_val / 1000.0, tz).date()
    since_day = end_day - timedelta(days=max(1, days) - 1)

    by_agent: dict[str, dict[str, Any]] = {}
    by_model: dict[tuple[str, str, str], dict[str, Any]] = {}
    by_gateway: dict[str, dict[str, Any]] = {}

    def buckets():
        for agent, records in raw.items():
            yield from _rolling_buckets(summary, agent, records, start_ms, now_ms_val)
        for bucket in summary.get("buckets") or []:
            if not isinstance(bucket, dict):
                continue
            agent = str(bucket.get("provider") or "").strip().lower()
            if not agent or agent in raw:
                continue
            try:
                day = date.fromisoformat(str(bucket.get("day")))
            except ValueError:
                continue
            if since_day <= day <= end_day:
                yield bucket

    for bucket in buckets():
        agent = str(bucket["provider"]).strip().lower()
        day_str = bucket.get("lastUsed") or bucket.get("day")
        model = str(bucket.get("model") or "unknown").strip() or "unknown"
        provider_label = _PROVIDER_LABELS.get(agent, agent)
        totals = bucket.get("totals") or {}
        uncached_in = int(totals.get("uncachedInputTokens") or 0)
        cached_in = int(totals.get("cachedInputTokens") or 0)
        out_tok = int(totals.get("outputTokens") or 0)
        cost = float(bucket.get("costUsd") or 0.0)
        calls = int(bucket.get("records") or 0)
        unpriced = int(bucket.get("unpricedRecords") or 0)

        ag = by_agent.setdefault(agent, {
            "input_tokens": 0,
            "cached_input_tokens": 0,
            "output_tokens": 0,
            "cost_usd": 0.0,
            "calls": 0,
            "unpriced_records": 0,
        })
        ag["input_tokens"] += uncached_in
        ag["cached_input_tokens"] += cached_in
        ag["output_tokens"] += out_tok
        ag["cost_usd"] += cost
        ag["calls"] += calls
        ag["unpriced_records"] += unpriced

        source_path = str(bucket.get("sourcePath") or "")
        if agent in raw:
            gw_name = bucket["gateway"]
        elif agent == "antigravity":
            gw_name = "antigravity-t3" if "/providers/antigravity/" in source_path else "antigravity"
        else:
            gw_name = agent

        mkey = (provider_label, model, gw_name)
        mm = by_model.setdefault(mkey, {
            "provider": provider_label,
            "model": model,
            "gateway": gw_name,
            "calls": 0,
            "input_tokens": 0,
            "cached_input_tokens": 0,
            "output_tokens": 0,
            "cost_usd": 0.0,
            "last_used": day_str,
            "unpriced_records": 0,
        })
        mm["calls"] += calls
        mm["input_tokens"] += uncached_in
        mm["cached_input_tokens"] += cached_in
        mm["output_tokens"] += out_tok
        mm["cost_usd"] += cost
        mm["unpriced_records"] += unpriced
        if day_str > mm["last_used"]:
            mm["last_used"] = day_str

        if agent in raw or agent == "antigravity":
            gw = by_gateway.setdefault(gw_name, {
                "input_tokens": 0,
                "cached_input_tokens": 0,
                "output_tokens": 0,
                "cost_usd": 0.0,
                "calls": 0,
            })
            gw["input_tokens"] += uncached_in
            gw["cached_input_tokens"] += cached_in
            gw["output_tokens"] += out_tok
            gw["cost_usd"] += cost
            gw["calls"] += calls

    return {
        "by_agent": by_agent,
        "by_model": list(by_model.values()),
        "by_gateway": by_gateway,
        "rolling_agents": sorted(raw),
        "read_at": summary.get("readAt"),
        "time_zone": tz_name,
        "since_day": (datetime.fromtimestamp(start_ms / 1000, tz).date() if raw else since_day).isoformat(),
        "until_day": end_day.isoformat(),
    }
