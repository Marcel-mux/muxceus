from __future__ import annotations

import array
import json
import logging
import sys
import threading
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
_summary_lock = threading.Lock()
_scan_lock = threading.Lock()
_ag_lock = threading.Lock()
_cache_sig: tuple[str, int, int] | None = None
_cache_payload: dict[str, Any] | None = None
_scan_sig: tuple[str, int, int, int, int] | None = None
_scan_payload: dict[str, Any] | None = None
_ag_sig: tuple[str, int, int] | None = None
_ag_payload: _AntigravityRecords | None = None
_header_cache: dict[tuple[str, int, int], tuple[str, str]] = {}

_SRC_OTHER = 0
_SRC_T3 = 1
_SRC_DESKTOP = 2
_I64_MIN = -(1 << 63)
_I64_MAX = (1 << 63) - 1


class _AntigravityRecords:
    """Compact columnar representation of deduplicated Antigravity usage records."""

    __slots__ = (
        "sources",
        "models",
        "src_idx",
        "model_idx",
        "ts_ms",
        "uncached",
        "cached",
        "output",
        "model_id",
        "model_id_overflow",
    )

    def __init__(self) -> None:
        self.sources: list[tuple[int, str]] = []
        self.models: list[str] = []
        self.src_idx = array.array("I")
        self.model_idx = array.array("I")
        self.ts_ms = array.array("q")
        self.uncached = array.array("q")
        self.cached = array.array("q")
        self.output = array.array("q")
        self.model_id = array.array("q")
        self.model_id_overflow: dict[int, Any] = {}

    def __len__(self) -> int:
        return len(self.ts_ms)

    def __bool__(self) -> bool:
        return bool(self.ts_ms)


class _AntigravityView:
    """Pairs cached Antigravity records with current gateway bindings without re-parsing JSON."""

    __slots__ = ("records", "discord_ids", "remote_kinds")

    def __init__(
        self,
        records: _AntigravityRecords,
        discord_ids: frozenset[str],
        remote_kinds: dict[str, str],
    ) -> None:
        self.records = records
        self.discord_ids = discord_ids
        self.remote_kinds = remote_kinds

    def __len__(self) -> int:
        return len(self.records)

    def __bool__(self) -> bool:
        return bool(self.records)

    def gateway_for_source(self, source_index: int) -> str:
        kind, cid = self.records.sources[source_index]
        if kind == _SRC_T3:
            return "antigravity-t3"
        if kind == _SRC_DESKTOP and cid not in self.discord_ids and cid not in self.remote_kinds:
            return "antigravity-desktop"
        return classify_antigravity_gateway(cid, self.discord_ids, self.remote_kinds.get(cid))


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
    with _summary_lock:
        if _cache_sig == sig:
            return _cache_payload
        try:
            with target.open("r", encoding="utf-8") as fh:
                raw = json.load(fh)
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
    with _scan_lock:
        if _scan_sig == sig:
            return _scan_payload
        try:
            with target.open("r", encoding="utf-8") as fh:
                base = json.load(fh)
            base_models = list(base.get("models") or [])
            merged: dict[str, tuple[dict[str, Any], list[str]]] = {
                k: (v, base_models)
                for k, v in (base.get("files") or {}).items()
                if isinstance(v, dict)
            }
            if csig[1] > 0:
                with changes.open("r", encoding="utf-8") as fh:
                    ch = json.load(fh)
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
        _scan_sig = sig
        _scan_payload = payload
        return payload


def load_t3_antigravity(
    path: Path | None = None,
    *,
    discord_ids: set[str] | None = None,
    remote_ids: set[str] | None = None,
    remote_kinds: dict[str, str] | None = None,
) -> _AntigravityView | None:
    """Decode once per cache revision under a lock; resolve gateway labels on read."""
    target = path or EXTERNAL_SOURCES.get("t3_usage_antigravity")
    if not target:
        return None
    try:
        st = target.stat()
        records = _read_antigravity(target, st.st_mtime_ns, st.st_size)
        if not records:
            return None
        ids = discord_conversation_ids() if discord_ids is None else discord_ids
        if remote_kinds is not None:
            rkinds = dict(remote_kinds)
        elif remote_ids is not None:
            rkinds = {cid: "remote" for cid in remote_ids}
        else:
            rkinds = remote_conversation_kinds()
        return _AntigravityView(records, frozenset(ids), rkinds)
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError) as exc:
        log.warning("Failed to read T3 Antigravity cache %s: %s", target, exc)
        return None


def _read_antigravity(path: Path, mtime_ns: int, size: int) -> _AntigravityRecords | None:
    global _ag_sig, _ag_payload
    sig = (str(path), mtime_ns, size)
    with _ag_lock:
        if _ag_sig == sig:
            return _ag_payload
        with path.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
        strings = raw["strings"]
        records = _AntigravityRecords()
        aliases: dict[Any, int] = {}
        explicit_models: set[int] = set()
        model_to_idx: dict[str, int] = {}

        def intern_model(name: str) -> int:
            idx = model_to_idx.get(name)
            if idx is None:
                idx = len(records.models)
                model_to_idx[name] = idx
                records.models.append(sys.intern(name) if name else "")
            return idx

        for source, entry in raw["databases"].items():
            models = dict(entry.get("m") or [])
            cid = Path(source).stem
            if "/providers/antigravity/" in source:
                src_kind = _SRC_T3
            elif "/.gemini/antigravity/conversations/" in source:
                src_kind = _SRC_DESKTOP
            else:
                src_kind = _SRC_OTHER
            cur_src_idx: int | None = None
            for row in entry.get("c") or []:
                model_id = row[9]
                idx = models.get(model_id)
                explicit = strings[row[1]]
                model = explicit or (strings[idx] if idx is not None else "")
                keys = [row[8], *(row[12] or [])]
                keys = [key for key in keys if key]
                pos = next((aliases[key] for key in keys if key in aliases), None)
                if pos is None:
                    if cur_src_idx is None:
                        cur_src_idx = len(records.sources)
                        records.sources.append((src_kind, cid))
                    pos = len(records)
                    records.src_idx.append(cur_src_idx)
                    records.model_idx.append(intern_model(model))
                    records.ts_ms.append(int(row[0] or 0))
                    records.uncached.append(int(row[3] or 0))
                    records.cached.append(int(row[4] or 0))
                    records.output.append(int(row[6] or 0))
                    if isinstance(model_id, int) and not isinstance(model_id, bool) and _I64_MIN <= model_id <= _I64_MAX:
                        records.model_id.append(model_id)
                    else:
                        records.model_id.append(-1)
                        records.model_id_overflow[pos] = model_id
                # Prefer the first explicit model over an inferred database mapping.
                # Preserve the canonical timestamp and source across copies.
                if explicit and pos not in explicit_models:
                    records.model_idx[pos] = intern_model(model)
                    explicit_models.add(pos)
                for key in keys:
                    aliases[key] = pos
        del raw, aliases, explicit_models, strings
        payload = records if records else None
        _ag_sig = sig
        _ag_payload = payload
        return payload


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


def _rolling_entries(summary, agent, records, start_ms, end_ms):
    rates = _rates_from_summary(summary, agent)
    if isinstance(records, _AntigravityView):
        recs = records.records
        gw_cache = [records.gateway_for_source(i) for i in range(len(recs.sources))]
        models = recs.models
        src_idx = recs.src_idx
        model_idx = recs.model_idx
        ts_arr = recs.ts_ms
        unc_arr = recs.uncached
        cac_arr = recs.cached
        out_arr = recs.output
        mid_arr = recs.model_id
        mid_ov = recs.model_id_overflow
        for i in range(len(ts_arr)):
            ts = ts_arr[i]
            if not start_ms <= ts < end_ms:
                continue
            model = models[model_idx[i]]
            if not model:
                raw_mid = mid_ov[i] if i in mid_ov else mid_arr[i]
                model = f"antigravity-model-{raw_mid}" if agent == "antigravity" else "unknown"
            uncached = unc_arr[i]
            cached = cac_arr[i]
            output = out_arr[i]
            ri, rc, ro = rates.get(model, (0.0, 0.0, 0.0))
            yield (
                agent,
                gw_cache[src_idx[i]],
                model,
                ts,
                None,
                1,
                int(model not in rates),
                uncached * ri + cached * rc + output * ro,
                uncached,
                cached,
                output,
            )
        return
    for gateway, model, row in records:
        ts = int(row[0] or 0)
        if not start_ms <= ts < end_ms:
            continue
        if not model:
            model = f"antigravity-model-{row[9]}" if agent == "antigravity" else "unknown"
        uncached, cached, output = int(row[3] or 0), int(row[4] or 0), int(row[6] or 0)
        ri, rc, ro = rates.get(model, (0.0, 0.0, 0.0))
        yield (
            agent,
            gateway,
            model,
            ts,
            None,
            1,
            int(model not in rates),
            uncached * ri + cached * rc + output * ro,
            uncached,
            cached,
            output,
        )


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
    by_model_last_ts: dict[tuple[str, str, str], int] = {}
    by_gateway: dict[str, dict[str, Any]] = {}

    def entries():
        for agent, records in raw.items():
            yield from _rolling_entries(summary, agent, records, start_ms, now_ms_val)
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
            if not (since_day <= day <= end_day):
                continue
            totals = bucket.get("totals") or {}
            source_path = str(bucket.get("sourcePath") or "")
            gw_name = ("antigravity-t3" if "/providers/antigravity/" in source_path else "antigravity") if agent == "antigravity" else agent
            yield (
                agent,
                gw_name,
                str(bucket.get("model") or "unknown").strip() or "unknown",
                None,
                bucket.get("lastUsed") or bucket.get("day"),
                int(bucket.get("records") or 0),
                int(bucket.get("unpricedRecords") or 0),
                float(bucket.get("costUsd") or 0.0),
                int(totals.get("uncachedInputTokens") or 0),
                int(totals.get("cachedInputTokens") or 0),
                int(totals.get("outputTokens") or 0),
            )

    for agent, gw_name, model, ts_val, day_str, calls, unpriced, cost, uncached_in, cached_in, out_tok in entries():
        provider_label = _PROVIDER_LABELS.get(agent, agent)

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

        mkey = (provider_label, model, gw_name)
        mm = by_model.get(mkey)
        if mm is None:
            init_last = datetime.fromtimestamp(ts_val / 1000, timezone.utc).isoformat() if ts_val is not None else day_str
            mm = {
                "provider": provider_label,
                "model": model,
                "gateway": gw_name,
                "calls": 0,
                "input_tokens": 0,
                "cached_input_tokens": 0,
                "output_tokens": 0,
                "cost_usd": 0.0,
                "last_used": init_last,
                "unpriced_records": 0,
            }
            by_model[mkey] = mm
            if ts_val is not None:
                by_model_last_ts[mkey] = ts_val
        elif ts_val is not None:
            prev_ts = by_model_last_ts.get(mkey)
            if prev_ts is None or ts_val > prev_ts:
                by_model_last_ts[mkey] = ts_val
                mm["last_used"] = datetime.fromtimestamp(ts_val / 1000, timezone.utc).isoformat()
        elif day_str > mm["last_used"]:
            mm["last_used"] = day_str
        mm["calls"] += calls
        mm["input_tokens"] += uncached_in
        mm["cached_input_tokens"] += cached_in
        mm["output_tokens"] += out_tok
        mm["cost_usd"] += cost
        mm["unpriced_records"] += unpriced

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
