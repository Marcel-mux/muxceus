from __future__ import annotations

import json
import logging
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from backend.collectors.codex import classify_codex_origin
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
_header_cache: dict[tuple[str, int, int], str] = {}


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


def _codex_gateway_for_file(fpath: str) -> str:
    if "/usage/codex-samples/" in fpath.replace("\\", "/"):
        return "codex-t3"
    p = Path(fpath)
    try:
        st = p.stat()
    except OSError:
        return "codex"
    key = (fpath, st.st_mtime_ns, st.st_size)
    cached = _header_cache.get(key)
    if cached is not None:
        return cached
    orig = ""
    src = ""
    try:
        with p.open("r", encoding="utf-8", errors="ignore") as fh:
            ln = fh.readline()
        pl = (json.loads(ln).get("payload") or {}) if ln else {}
        orig = str(pl.get("originator") or "")
        sr = pl.get("source")
        src = json.dumps(sr) if isinstance(sr, dict) else str(sr or "")
    except Exception:
        pass
    _, gw = classify_codex_origin(src, orig)
    _header_cache[key] = gw
    if len(_header_cache) > 1000:
        for old_k in list(_header_cache.keys())[:200]:
            _header_cache.pop(old_k, None)
    return gw


def _codex_rates_from_summary(summary: dict[str, Any]) -> dict[str, tuple[float, float, float]]:
    acc: dict[str, list[float]] = {}
    for b in summary.get("buckets") or []:
        if not isinstance(b, dict) or str(b.get("provider") or "").lower() != "codex":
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


def summarize_codex_by_gateway(
    summary: dict[str, Any],
    scan: dict[str, Any],
    *,
    days: int,
    now_ms_val: int,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Split Codex usage by gateway using T3 scan records and summary unit rates."""
    tz_name = str(summary.get("timeZone") or "UTC")
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = timezone.utc
    end_day = datetime.fromtimestamp(now_ms_val / 1000.0, tz).date()
    since_day = end_day - timedelta(days=max(1, days) - 1)
    rates = _codex_rates_from_summary(summary)

    by_gateway: dict[str, dict[str, Any]] = {}
    by_model: dict[tuple[str, str, str], dict[str, Any]] = {}
    for fpath, (ent, models) in (scan.get("files") or {}).items():
        if ent.get("p") != "codex":
            continue
        gw_name = _codex_gateway_for_file(fpath)
        for row in ent.get("r") or []:
            if not isinstance(row, list) or len(row) < 7:
                continue
            ts_ms = int(row[0] or 0)
            b_day = datetime.fromtimestamp(ts_ms / 1000.0, tz).date()
            if b_day < since_day or b_day > end_day:
                continue
            m_idx = int(row[1]) if row[1] is not None else -1
            model = str(models[m_idx]) if 0 <= m_idx < len(models) else "unknown"
            u_in = int(row[3] or 0)
            c_in = int(row[4] or 0)
            out_t = int(row[6] or 0)
            ri, rc, ro = rates.get(model, (0.0, 0.0, 0.0))
            cost = u_in * ri + c_in * rc + out_t * ro

            gw = by_gateway.setdefault(gw_name, {
                "input_tokens": 0,
                "cached_input_tokens": 0,
                "output_tokens": 0,
                "cost_usd": 0.0,
                "calls": 0,
            })
            gw["input_tokens"] += u_in
            gw["cached_input_tokens"] += c_in
            gw["output_tokens"] += out_t
            gw["cost_usd"] += cost
            gw["calls"] += 1

            mkey = ("openai", model, gw_name)
            mm = by_model.setdefault(mkey, {
                "provider": "openai",
                "model": model,
                "gateway": gw_name,
                "calls": 0,
                "input_tokens": 0,
                "cached_input_tokens": 0,
                "output_tokens": 0,
                "cost_usd": 0.0,
                "last_used": b_day.isoformat(),
                "unpriced_records": 0 if model in rates else 1,
            })
            mm["calls"] += 1
            mm["input_tokens"] += u_in
            mm["cached_input_tokens"] += c_in
            mm["output_tokens"] += out_t
            mm["cost_usd"] += cost
            day_str = b_day.isoformat()
            if day_str > mm["last_used"]:
                mm["last_used"] = day_str
    return by_gateway, list(by_model.values())


def summarize_t3_usage(summary: dict[str, Any], *, days: int, now_ms_val: int) -> dict[str, Any]:
    """Aggregate T3 Code daily buckets for the requested calendar-day window."""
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

    for bucket in summary.get("buckets") or []:
        if not isinstance(bucket, dict):
            continue
        day_str = str(bucket.get("day") or "")
        try:
            b_day = date.fromisoformat(day_str)
        except ValueError:
            continue
        if b_day < since_day or b_day > end_day:
            continue
        agent = str(bucket.get("provider") or "").strip().lower()
        if not agent:
            continue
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
        if agent == "antigravity":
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

        if agent == "antigravity":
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
        "read_at": summary.get("readAt"),
        "time_zone": tz_name,
        "since_day": since_day.isoformat(),
        "until_day": end_day.isoformat(),
    }
