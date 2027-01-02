from functools import partialmethod

import pytest

from backend import db
from backend.config import RuntimeSettings


HOUR_MS = 3_600_000
NOW = 1_800_000_962_431  # Deliberately between clock hours.
START = NOW - 24 * HOUR_MS


@pytest.fixture
def dashboard(tmp_path, monkeypatch):
    # The first import of backend.app also opens a database.
    monkeypatch.setattr(db, "ensure_data_dirs", lambda: None)
    monkeypatch.setattr(db.Database, "__init__", partialmethod(db.Database.__init__, tmp_path / "events.db"))
    from backend import app

    monkeypatch.setattr(app, "db", db.Database())
    monkeypatch.setattr(app, "now_ms", lambda: NOW)
    monkeypatch.setattr(app, "load_settings", lambda: RuntimeSettings(retention_days=30))
    monkeypatch.setattr(app, "list_restartable_units", lambda: [])
    monkeypatch.setattr(app, "get_snapshot_stats", lambda _: {})
    monkeypatch.setattr(app.discord_notifier, "status", lambda: {})
    monkeypatch.setattr(app, "load_t3_usage_summary", lambda: None)
    monkeypatch.setattr(app, "load_t3_codex_scan", lambda: None)
    monkeypatch.setattr(app, "load_t3_antigravity", lambda **kwargs: None)
    return app


def test_empty_overview_has_zero_totals_and_contiguous_hours(dashboard):
    result = dashboard.api_overview(sess={})
    assert result["totals"] == {
        "events_24h": 0,
        "alerts_24h": 0,
        "files_24h": 0,
        "agent_events_24h": 0,
        "input_tokens_24h": 0,
        "cached_input_tokens_24h": 0,
        "output_tokens_24h": 0,
        "cost_usd_24h": 0.0,
    }
    assert result["previous_hourly_series"] + result["hourly_series"] == [
        {"bucket_ms": t, "total": 0, "files": 0, "alerts": 0, "agents": 0}
        for t in range(START - 24 * HOUR_MS, NOW, HOUR_MS)
    ]
    assert result["by_gateway"] == []


@pytest.mark.parametrize("days, minutes, count", [(1, 10, 144), (7, 60, 168), (30, 180, 240)])
def test_heatmap_counts_exact_intervals_and_matches_series(dashboard, days, minutes, count):
    start = NOW - days * 24 * HOUR_MS
    second = start + minutes * 60_000
    for ts in (start - 1, start, second - 1, NOW - 1, NOW):
        dashboard.db.insert_event({"ts_ms": ts, "category": "agent"})
    dashboard.db.insert_event({"ts_ms": second, "category": "file", "severity": "warning"})
    result = dashboard.api_overview(sess={}, days=days)
    cells = result["heatmap"]
    assert cells["total"] == [2, 1] + [0] * (count - 3) + [1]
    assert cells["agents"] == [2] + [0] * (count - 2) + [1]
    assert cells["alerts"] == cells["files"] == [0, 1] + [0] * (count - 2)
    series = result["activity_series"]
    size = count // len(series)
    for metric, values in cells.items():
        assert [sum(values[i:i + size]) for i in range(0, count, size)] == [b[metric] for b in series]


def test_overview_compares_adjacent_days_without_double_counting(dashboard):
    previous = START - 24 * HOUR_MS
    for ts in [previous - 1, previous, START - 1, START, NOW - 1, NOW]:
        dashboard.db.insert_event({"ts_ms": ts, "category": "agent", "severity": "warning"})
    dashboard.db.insert_event({"ts_ms": previous, "category": "file"})
    result = dashboard.api_overview(sess={})
    before, current = result["previous_hourly_series"], result["hourly_series"]
    assert len(before) == len(current) == 24
    assert before[0] == {"bucket_ms": previous, "total": 2, "files": 1, "alerts": 1, "agents": 1}
    for day in [before, current]:
        assert [r["agents"] for r in day] == [1] + [0] * 22 + [1]
    assert sum(r["total"] for r in before) == 3
    assert sum(r["total"] for r in current) == result["totals"]["events_24h"] == 2


def test_one_day_retention_skips_the_incomplete_baseline(dashboard, monkeypatch):
    monkeypatch.setattr(dashboard, "load_settings", lambda: RuntimeSettings(retention_days=1))
    for ts in [START - 1, START]:
        dashboard.db.insert_event({"ts_ms": ts, "category": "file"})
    result = dashboard.api_overview(sess={})
    assert result["previous_hourly_series"] == []
    assert len(result["hourly_series"]) == 24
    assert result["hourly_series"][0]["files"] == result["totals"]["files_24h"] == 1


@pytest.mark.parametrize("days, compare", [(7, True), (30, False)])
def test_overview_expands_all_activity_reports_and_groups_by_day(dashboard, days, compare):
    day_ms = 24 * HOUR_MS
    start = NOW - days * day_ms
    rows = [
        (start - days * day_ms - 1, "too-old"),
        (start - days * day_ms, "first-comparison"),
        (start - 1, "last-comparison"),
        (start, "first"),
        (start + day_ms, "second"),
        (NOW - 1, "last"),
        (NOW, "future"),
    ]
    for ts, name in rows:
        dashboard.db.insert_event({
            "ts_ms": ts, "project": name, "model": name, "category": "agent",
            "input_tokens": 10, "cost_usd": 0.1,
        })

    result = dashboard.api_overview(sess={}, days=days)
    assert result["days"] == days
    assert result["bucket_hours"] == 24
    current = result["activity_series"]
    assert [bucket["bucket_ms"] for bucket in current] == list(range(start, NOW, day_ms))
    assert [bucket["agents"] for bucket in current] == [1, 1] + [0] * (days - 3) + [1]
    previous = result["previous_activity_series"]
    assert len(previous) == (days if compare else 0)
    assert sum(bucket["total"] for bucket in previous) == (2 if compare else 0)
    assert result["period_totals"]["events"] == 3
    assert result["period_totals"]["input_tokens"] == 30
    assert result["period_totals"]["cost_usd"] == pytest.approx(0.3)
    assert {row["model"] for row in result["top_models"]} == {"first", "second", "last"}
    assert {row["project"] for row in result["top_projects"]} == {"first", "second", "last"}
    assert [row["project"] for row in result["recent_events"]] == ["last", "second", "first"]


def test_overview_uses_one_rolling_window_and_counts_partial_token_data(dashboard):
    for ts in (START - 1, NOW, NOW + 1):
        dashboard.db.insert_event({"ts_ms": ts, "model": "excluded", "project": "excluded"})
    activity = {"model": "sample", "project": "test"}
    dashboard.db.insert_event({**activity, "ts_ms": START, "category": "agent", "input_tokens": 100})
    dashboard.db.insert_event({**activity, "ts_ms": START + HOUR_MS - 1, "output_tokens": 42})
    dashboard.db.insert_event({"ts_ms": START + HOUR_MS, "category": "file", "severity": "warning"})
    dashboard.db.insert_event({"ts_ms": NOW - 1, "category": "file", "severity": "critical"})

    result = dashboard.api_overview(sess={})
    assert result["totals"] == {
        "events_24h": 4,
        "alerts_24h": 2,
        "files_24h": 2,
        "agent_events_24h": 1,
        "input_tokens_24h": 100,
        "cached_input_tokens_24h": 0,
        "output_tokens_24h": 42,
        "cost_usd_24h": 0.0,
    }
    assert [r["tokens"] for r in result["top_models"]] == [142]
    assert result["top_projects"] == [{"project": "test", "events": 2}]
    assert [r["ts_ms"] for r in result["recent_events"]] == [
        NOW - 1, START + HOUR_MS, START + HOUR_MS - 1, START,
    ]
    hours = result["hourly_series"]
    assert [r["total"] for r in hours] == [2, 1] + [0] * 21 + [1]
    assert hours[0]["agents"] == 1
    assert hours[1] == {"bucket_ms": START + HOUR_MS, "total": 1, "files": 1, "alerts": 1, "agents": 0}
    assert hours[-1] == {"bucket_ms": NOW - HOUR_MS, "total": 1, "files": 1, "alerts": 1, "agents": 0}


def test_recent_runs_follow_the_selected_period(dashboard):
    for ts in (START - 1, START, NOW - 1, NOW):
        dashboard.db.insert_event({"ts_ms": ts, "category": "agent", "model": "sample"})
    dashboard.db.insert_event({"ts_ms": NOW - 2, "category": "file"})

    for days, expected in [(1, [NOW - 1, START]), (7, [NOW - 1, START, START - 1])]:
        result = dashboard.api_agents_models(days=days, sess={})
        assert [r["ts_ms"] for r in result["recent_runs"]] == expected
        assert result["by_agent"][0]["runs"] == len(expected)
        assert result["by_model"][0]["calls"] == len(expected)


def test_events_cursor_follows_display_order_for_delayed_and_simultaneous_events(dashboard):
    ids = [dashboard.db.insert_event({"ts_ms": START + offset}) for offset in (4, 1, 3, 3, 2)]
    expected = [ids[0], ids[3], ids[2], ids[4], ids[1]]
    first = dashboard.api_events(limit=2, sess={})["events"]
    second = dashboard.api_events(limit=2, before_id=first[-1]["id"], sess={})["events"]
    third = dashboard.api_events(limit=2, before_id=second[-1]["id"], sess={})["events"]
    assert [event["id"] for event in first + second + third] == expected


def test_usage_counts_snapshot_deltas_across_windows_and_models(dashboard):
    def sample(ts, source, series, model, tokens, output=None, cost=None):
        if source == "codex":
            action, field, key = "thread_activity", "thread_id", f"codex:t:{series}:{ts}"
        else:
            action, field, key = "session_activity", "session_id", f"hermes:s:{series}:{ts // 1000}"
        dashboard.db.insert_event({
            "source": source, "category": "agent", "action": action, "ts_ms": ts,
            "details": {field: series}, "dedup_key": key, "model": model, "input_tokens": tokens,
            "output_tokens": output, "cost_usd": cost,
        })

    sample(START - 1000, "codex", "a", "old", 100)
    sample(START - 1000, "hermes", "a", "h", 12, 4, 0.2)
    sample(START, "codex", "a", "c", 160)
    sample(START + 1000, "codex", "b", "c", 15)
    sample(START + 2000, "codex", "a", "d", 195)
    sample(START + 3000, "codex", "a", "d", 7)  # counter reset
    sample(START + 4000, "hermes", "a", "h", 22, 7, 0.35)
    sample(START + 5000, "hermes", "a", "h", 22, 7, 0.35)

    overview = dashboard.api_overview(sess={})
    assert overview["totals"]["events_24h"] == 6
    assert overview["totals"]["input_tokens_24h"] == 127
    assert overview["totals"]["output_tokens_24h"] == 3
    assert overview["totals"]["cost_usd_24h"] == pytest.approx(0.15)
    assert {r["model"]: r["tokens"] for r in overview["top_models"]} == {"c": 75, "d": 42, "h": 13}
    report = dashboard.api_agents_models(days=1, sess={})
    by_agent = {r["agent"]: r for r in report["by_agent"]}
    assert by_agent["codex"]["input_tokens"] == 117
    assert by_agent["hermes"]["input_tokens"] == 10
    assert by_agent["hermes"]["output_tokens"] == 3
    assert by_agent["hermes"]["cost_usd"] == pytest.approx(0.15)
    models = {r["model"]: r for r in report["by_model"]}
    assert models["d"]["input_tokens"] == 42
    assert models["h"]["cost_usd"] == pytest.approx(0.15)
    assert report["recent_runs"][0]["input_tokens"] == 22


def test_usage_preserves_requests_and_unidentified_samples(dashboard):
    sample = {"source": "codex", "category": "agent", "action": "thread_activity", "model": "c"}
    for ts, tokens in [(START - 1, 100), (START, 150), (START + 1, 180)]:
        dashboard.db.insert_event({**sample, "ts_ms": ts, "input_tokens": tokens, "details": {"thread_id": "test"}})
    malformed = (None, "invalid", "{}", '{"thread_id":""}', '{"thread_id":[]}', '{"thread_id":[]}')
    for details in malformed:
        dashboard.db.insert_event({**sample, "ts_ms": START + 2, "details_json": details, "input_tokens": 10})
    for _ in range(2):
        dashboard.db.insert_event({
            **sample, "source": "9router", "category": "model", "action": "llm_request",
            "ts_ms": START + 3, "details": {"thread_id": "test"}, "input_tokens": 100,
        })
    assert dashboard.api_overview(sess={})["totals"]["input_tokens_24h"] == 80 + 60 + 200
    report = dashboard.api_agents_models(days=1, sess={})
    assert {r["agent"]: r["input_tokens"] for r in report["by_agent"]} == {"codex": 140}
    assert {r["gateway"]: r["input_tokens"] for r in report["by_model"]} == {"codex": 140, "9router": 200}


def test_overview_model_share_summary_picks_top_three_by_tokens_and_aggregates_others(dashboard):
    models = [
        ("m-chatty", "p", 50, 100),
        ("m-top1", "p", 2, 1000),
        ("m-top2", "p", 3, 700),
        ("m-top3", "p", 4, 400),
        ("m-tail", "p", 1, 50),
    ]
    for model, provider, calls, tokens in models:
        for i in range(calls):
            dashboard.db.insert_event({
                "source": "9router", "category": "model", "action": "llm_request",
                "provider": provider, "model": model, "ts_ms": NOW - 1000 - i,
                "input_tokens": tokens // calls,
                "output_tokens": (tokens % calls) if i == 0 else 0,
            })
    result = dashboard.api_overview(days=1, sess={})
    summary = result["model_share_summary"]
    assert [(m["model"], m["tokens"]) for m in summary["top"]] == [
        ("m-top1", 1000),
        ("m-top2", 700),
        ("m-top3", 400),
    ]
    assert summary["others"] == {"count": 2, "calls": 51, "tokens": 150}
    assert summary["total_tokens"] == 2250
    assert summary["total_calls"] == 60
    assert result["top_models"][0]["model"] == "m-chatty"


def test_t3_usage_summary_supplies_real_cache_and_cost_without_double_counting(dashboard, monkeypatch):
    # Raw codex thread event & antigravity run event exist in SQLite.
    dashboard.db.insert_event({
        "source": "codex", "category": "agent", "action": "thread_activity", "agent": "codex",
        "actor": "codex:t3code", "gateway": "codex-t3",
        "model": "raw-codex", "ts_ms": NOW - 1000, "input_tokens": 999999,
    })
    dashboard.db.insert_event({
        "source": "codex", "category": "agent", "action": "thread_activity", "agent": "codex",
        "actor": "codex:mobile", "gateway": "codex-mobile",
        "model": "raw-codex", "ts_ms": NOW - 900, "input_tokens": 123,
    })
    dashboard.db.insert_event({
        "source": "t3code", "category": "agent", "action": "run_completed", "agent": "antigravity",
        "actor": "t3:antigravity", "gateway": "antigravity-t3",
        "ts_ms": NOW - 2000,
    })
    dashboard.db.insert_event({
        "source": "antigravity", "category": "agent", "action": "conversation_activity", "agent": "antigravity",
        "actor": "antigravity:session", "gateway": "antigravity",
        "ts_ms": NOW - 1900,
    })
    dashboard.db.insert_event({
        "source": "hermes", "category": "agent", "action": "session_activity", "agent": "hermes",
        "gateway": "hermes-cron",
        "model": "h", "ts_ms": NOW - 3000, "input_tokens": 100, "cached_input_tokens": 50,
        "output_tokens": 20, "cost_usd": 0.05, "details": {"session_id": "s1"}, "dedup_key": "hermes:s:s1:1",
    })
    dashboard.db.insert_event({
        "source": "hermes", "category": "agent", "action": "session_activity", "agent": "hermes",
        "gateway": "hermes-cron",
        "model": "h", "ts_ms": NOW - 1500, "input_tokens": 160, "cached_input_tokens": 90,
        "output_tokens": 30, "cost_usd": 0.08, "details": {"session_id": "s1"}, "dedup_key": "hermes:s:s1:2",
    })
    summary = {
        "timeZone": "UTC",
        "readAt": "2027-01-15T00:00:00Z",
        "buckets": [
            {
                "day": "2027-01-15", "provider": "antigravity", "model": "gemini-4-helium",
                "sourcePath": "/home/example/.t3/userdata/providers/antigravity/abc/antigravity-acp/conversations",
                "totals": {"uncachedInputTokens": 1000, "cachedInputTokens": 5000, "outputTokens": 200},
                "costUsd": 1.25, "records": 3,
            },
            {
                "day": "2027-01-15", "provider": "codex", "model": "gpt-6.3-astra",
                "sourcePath": "/home/example/.codex/sessions",
                "totals": {"uncachedInputTokens": 300, "cachedInputTokens": 2000, "outputTokens": 40},
                "costUsd": 0.75, "records": 2,
            },
            {
                "day": "2027-01-10", "provider": "antigravity", "model": "gemini-4-hydrogen",
                "sourcePath": "/home/example/.gemini/antigravity-cli/conversations",
                "totals": {"uncachedInputTokens": 400, "cachedInputTokens": 800, "outputTokens": 50},
                "costUsd": 0.50, "records": 1,
            },
        ],
    }
    monkeypatch.setattr(app_module := dashboard, "load_t3_usage_summary", lambda: summary)
    # NOW = 1_800_000_962_431 => 2027-01-15T08:36:02Z (UTC)
    report_1d = app_module.api_agents_models(days=1, sess={})
    by_agent = {r["agent"]: r for r in report_1d["by_agent"]}
    assert by_agent["antigravity"] == {
        "agent": "antigravity", "runs": 2, "errors": 0,
        "input_tokens": 1000, "cached_input_tokens": 5000, "output_tokens": 200, "cost_usd": 1.25,
    }
    assert by_agent["codex"] == {
        "agent": "codex", "runs": 2, "errors": 0,
        "input_tokens": 300, "cached_input_tokens": 2000, "output_tokens": 40, "cost_usd": 0.75,
    }
    assert by_agent["hermes"] == {
        "agent": "hermes", "runs": 2, "errors": 0,
        "input_tokens": 160, "cached_input_tokens": 90, "output_tokens": 30, "cost_usd": pytest.approx(0.08),
    }
    assert {m["model"] for m in report_1d["by_model"]} == {"gemini-4-helium", "gpt-6.3-astra", "h"}
    overview = app_module.api_overview(sess={})
    assert overview["totals"]["input_tokens_24h"] == 1000 + 300 + 160
    assert overview["totals"]["cached_input_tokens_24h"] == 5000 + 2000 + 90
    assert overview["totals"]["output_tokens_24h"] == 200 + 40 + 30
    assert overview["totals"]["cost_usd_24h"] == pytest.approx(1.25 + 0.75 + 0.08)

    report_7d = app_module.api_agents_models(days=7, sess={})
    ag_7d = {r["agent"]: r for r in report_7d["by_agent"]}["antigravity"]
    assert ag_7d["input_tokens"] == 1400
    assert ag_7d["cached_input_tokens"] == 5800
    assert ag_7d["cost_usd"] == pytest.approx(1.75)

    gateways = {r["gateway"]: r for r in report_7d["by_gateway"]}
    assert gateways["antigravity-t3"]["input_tokens"] == 1000
    assert gateways["antigravity"]["input_tokens"] == 400
    assert gateways["codex-t3"]["runs"] == 1
    assert gateways["codex-mobile"]["runs"] == 1
    assert gateways["codex-mobile"]["input_tokens"] is None
    assert gateways["hermes-cron"]["input_tokens"] == 160
    assert gateways["hermes-cron"]["cached_input_tokens"] == 90
    assert {m["gateway"] for m in report_7d["by_model"]} >= {"antigravity-t3", "antigravity", "codex", "hermes-cron"}
    assert overview["by_gateway"] == report_1d["by_gateway"]
    assert app_module.api_overview(days=7, sess={})["by_gateway"] == report_7d["by_gateway"]


def test_codex_scan_cache_splits_codex_t3_and_mobile_with_real_rates(dashboard, monkeypatch, tmp_path):
    t3_file = tmp_path / "codex_t3.jsonl"
    t3_file.write_text('{"payload":{"originator":"T3 Code","source":"vscode"}}\n', encoding="utf-8")
    mob_file = tmp_path / "codex_mob.jsonl"
    mob_file.write_text('{"payload":{"originator":"codex_chatgpt_android_remote","source":"vscode"}}\n', encoding="utf-8")
    summary = {
        "timeZone": "UTC",
        "readAt": "2027-01-15T00:00:00Z",
        "buckets": [
            {
                "day": "2027-01-15", "provider": "codex", "model": "gpt-6.3-astra",
                "totals": {"uncachedInputTokens": 1000, "cachedInputTokens": 10000, "outputTokens": 100},
                "categoryCostUsd": {"input": 0.008, "cacheRead": 0.004, "output": 0.004},
                "costUsd": 0.016, "records": 3,
            }
        ],
    }
    scan = {
        "files": {
            str(t3_file): ({"p": "codex", "r": [[NOW - 1000, 0, 0, 700, 8000, 0, 80], [NOW - 500, 0, 0, 100, 1000, 0, 10]]}, ["gpt-6.3-astra"]),
            str(mob_file): ({"p": "codex", "r": [[NOW - 200, 0, 0, 200, 1000, 0, 10]]}, ["gpt-6.3-astra"]),
        }
    }
    monkeypatch.setattr(dashboard, "load_t3_usage_summary", lambda: summary)
    monkeypatch.setattr(dashboard, "load_t3_codex_scan", lambda: scan)
    report = dashboard.api_agents_models(days=1, sess={})
    assert report["usage_meta"]["codex_gateway_split"] is True
    gws = {r["gateway"]: r for r in report["by_gateway"]}
    assert gws["codex-t3"]["input_tokens"] == 800
    assert gws["codex-t3"]["cached_input_tokens"] == 9000
    assert gws["codex-t3"]["output_tokens"] == 90
    assert gws["codex-t3"]["cost_usd"] == pytest.approx(0.0136)
    assert gws["codex-mobile"]["input_tokens"] == 200
    assert gws["codex-mobile"]["cost_usd"] == pytest.approx(0.0024)
    assert {m["gateway"] for m in report["by_model"]} == {"codex-t3", "codex-mobile"}
    assert dashboard.api_overview(days=1, sess={})["by_gateway"] == report["by_gateway"]


@pytest.mark.parametrize("days", [1, 7, 30])
def test_rolling_usage_matches_across_reports(dashboard, monkeypatch, tmp_path, days):
    import json
    from backend.collectors.usage_cache import load_t3_antigravity, load_t3_codex_scan

    start = NOW - days * 24 * HOUR_MS
    summary = {"timeZone": "Asia/Makassar", "buckets": [
        {"day": "2027-01-15", "provider": agent, "model": model, "records": 99,
         "totals": {"uncachedInputTokens": 999}, "categoryCostUsd": {"input": 9.99}}
        for agent, model in [("codex", "gpt"), ("antigravity", "gemini")]
    ]}
    path = tmp_path / "scan.json"
    sample = "/usage/codex-samples/t3"
    old = {"p": "codex", "r": [[NOW - 1, 0, 0, 999, 0, 0, 0]]}
    path.write_text(json.dumps({"models": ["old"], "files": {sample: old, "deleted": old}}))
    times = [start - 1, start, NOW - 1, NOW, NOW + 1]
    rows = [[ts, 0, 0, 10, 20, 0, 3] for ts in times]
    path.with_suffix(".json.changes").write_text(json.dumps({
        "models": ["gpt"], "files": {sample: {"p": "codex", "r": rows}, "deleted": None},
    }))
    ag = tmp_path / "ag.json"
    calls = [row + [0, str(i), 42, 0, 2, [f"alias-{i}"]] for i, row in enumerate(rows)]
    ag.write_text(json.dumps({"strings": ["", "gemini"], "databases": {
        "/providers/antigravity/a": {"m": [[42, 1]], "c": calls},
        "/other": {"m": [], "c": [
            [NOW - 5, *rows[0][1:], 0, "copy", 42, 0, 2, ["alias-0"]],
            [NOW - 4, *rows[1][1:], 0, "copy2", 42, 0, 2, ["alias-1"]],
        ]},
    }}))
    monkeypatch.setattr(dashboard, "load_t3_usage_summary", lambda: summary)
    monkeypatch.setattr(dashboard, "load_t3_codex_scan", lambda: load_t3_codex_scan(path))
    monkeypatch.setattr(dashboard, "load_t3_antigravity", lambda **kwargs: load_t3_antigravity(ag, **kwargs))
    report = dashboard.api_agents_models(days=days, sess={})
    overview = dashboard.api_overview(days=days, sess={})
    assert {r["gateway"] for r in report["by_gateway"]} == {"codex-t3", "antigravity-t3"}
    assert overview["by_gateway"] == report["by_gateway"]
    assert {r["model"] for r in report["by_model"]} == {"gpt", "gemini"}
    for group in (report["by_agent"], report["by_gateway"], report["by_model"], overview["top_models"]):
        assert len(group) == 2
        for row in group:
            assert (row["input_tokens"], row["cached_input_tokens"], row["output_tokens"]) == (20, 40, 6)
            assert row["cost_usd"] == pytest.approx(0.2)
    assert [m["calls"] for m in overview["top_models"]] == [2, 2]
    assert overview["period_totals"]["input_tokens"] == 40
    assert overview["period_totals"]["cached_input_tokens"] == 80
    assert overview["period_totals"]["output_tokens"] == 12


def test_t3_models_are_not_truncated_after_merge(dashboard, monkeypatch):
    models = [f"model-{i}" for i in range(41)]
    rows = [[NOW - 1, i, 0, 1, 0, 0, 0] for i in range(len(models))]
    scan = {"files": {"/usage/codex-samples/a": ({"p": "codex", "r": rows}, models)}}
    monkeypatch.setattr(dashboard, "load_t3_codex_scan", lambda: scan)
    report = dashboard.api_agents_models(days=30, sess={})
    assert len(report["by_model"]) == len(models)
    assert sum(r["input_tokens"] for r in report["by_model"]) == report["by_agent"][0]["input_tokens"]


def test_codex_discord_binding_splits_cli_without_changing_agent_totals(dashboard, tmp_path, monkeypatch):
    import json
    from backend.collectors.codex import discord_thread_ids
    from backend.config import EXTERNAL_SOURCES

    state = tmp_path / "state.codex.json"
    monkeypatch.setitem(EXTERNAL_SOURCES, "codex_state_json", state)
    files = {}
    for n, (source, origin) in enumerate([
        ("vscode", "T3 Code"), ("vscode", "codex_chatgpt_android_remote"),
        ("cli", "codex_cli_rs"), ("exec", "codex_exec"), ("exec", "codex_exec"),
    ], 1):
        path = tmp_path / f"{n}.jsonl"
        path.write_text(json.dumps({"payload": {"id": f"tid-{n}", "source": source, "originator": origin}}))
        files[str(path)] = ({"p": "codex", "r": [[NOW - 1, 0, 0, n, n * 10, 0, n * 2]]}, ["gpt"])
    monkeypatch.setattr(dashboard, "load_t3_codex_scan", lambda: {"files": files})
    before = dashboard.api_agents_models(days=1, sess={})
    assert {g["gateway"]: g["input_tokens"] for g in before["by_gateway"]} == {
        "codex-t3": 1, "codex-mobile": 2, "codex-cli": 12,
    }
    state.write_text(json.dumps({"channels": {"a": {"thread_id": "tid-4"}, "b": {"thread_id": None}}}))
    assert discord_thread_ids(dashboard.db, remember=True) == {"tid-4"}
    for content in [state.read_text(), '{"channels": {}}', '{']:
        state.write_text(content)
        report = dashboard.api_agents_models(days=1, sess={})
        assert report["by_agent"] == before["by_agent"]
        for group in ("by_gateway", "by_model"):
            assert {r["gateway"]: r["input_tokens"] for r in report[group]} == {
                "codex-t3": 1, "codex-mobile": 2, "codex-cli": 8, "codex-gateway": 4,
            }
        assert dashboard.api_overview(days=1, sess={})["top_models"][0]["tokens"] == 195


def test_antigravity_discord_split_relabels_history_and_keeps_totals(dashboard, tmp_path, monkeypatch):
    import json
    from backend.collectors.antigravity import discord_conversation_ids
    from backend.collectors.usage_cache import load_t3_antigravity
    from backend.config import EXTERNAL_SOURCES

    state = tmp_path / "state.agy.json"
    monkeypatch.setitem(EXTERNAL_SOURCES, "agy_state_json", state)
    cache = tmp_path / "usage.json"
    databases = {}
    for i, path in enumerate(["/providers/antigravity/a.db", "/cli/b.db", "/cli/c.db",
                              "/.gemini/antigravity/conversations/d.db"], 1):
        row = [NOW - i, 0, 0, i, i * 10, 0, i * 2, 0, str(i), 42, 0, 2, []]
        databases[path] = {"c": [row]}
    cache.write_text(json.dumps({"strings": ["gemini"], "databases": databases}))
    monkeypatch.setattr(dashboard, "load_t3_antigravity", lambda **kw: load_t3_antigravity(cache, **kw))
    for cid in ("b", "c"):
        dashboard.db.insert_event({
            "source": "antigravity", "category": "agent", "action": "conversation_activity",
            "agent": "antigravity", "gateway": "antigravity", "details": {"conversation_id": cid},
            "ts_ms": NOW - 100, "dedup_key": f"ag:conv:{cid}:1",
        })
    before = dashboard.api_agents_models(days=1, sess={})
    state.write_text('{"channels":{"1":{"conversation_id":"b"},"2":{"conversation_id":"a"}}}')
    discord_conversation_ids(dashboard.db, remember=True)
    state.write_text('{"channels":{}}')
    after = dashboard.api_agents_models(days=1, sess={})
    assert after["by_agent"] == before["by_agent"]
    for group in ("by_gateway", "by_model"):
        assert {r["gateway"]: r["input_tokens"] for r in after[group]} == {
            "antigravity-t3": 1, "agy-gateway": 2, "antigravity-cli": 3, "antigravity-desktop": 4,
        }
    assert {r["gateway"] for r in after["by_gateway"] if r["runs"] == 1} == {"antigravity-cli", "agy-gateway"}
    assert dashboard.api_overview(days=1, sess={})["top_models"][0]["tokens"] == 130


def test_antigravity_remote_split_relabels_history_and_keeps_totals(dashboard, tmp_path, monkeypatch):
    import json
    import sqlite3
    from backend.collectors.usage_cache import load_t3_antigravity
    from backend.config import EXTERNAL_SOURCES

    conv_dir = tmp_path / "conversations"
    conv_dir.mkdir()
    monkeypatch.setitem(EXTERNAL_SOURCES, "antigravity_conversations_dir", conv_dir)
    monkeypatch.setitem(EXTERNAL_SOURCES, "agy_state_json", tmp_path / "state.agy.json")

    con = sqlite3.connect(conv_dir / "mob.db")
    con.execute("CREATE TABLE trajectory_meta (source INTEGER)")
    con.execute("INSERT INTO trajectory_meta VALUES (18)")
    con.execute("CREATE TABLE trajectory_metadata_blob (data BLOB)")
    con.execute("CREATE TABLE steps (step_type INTEGER, metadata BLOB)")
    con.commit()
    con.close()

    con = sqlite3.connect(conv_dir / "rem.db")
    con.execute("CREATE TABLE trajectory_meta (source INTEGER)")
    con.execute("INSERT INTO trajectory_meta VALUES (1)")
    con.execute("CREATE TABLE trajectory_metadata_blob (data BLOB)")
    con.execute("INSERT INTO trajectory_metadata_blob VALUES (?)", (b"\xba\x01\x02\x10\x02",))
    con.execute("CREATE TABLE steps (step_type INTEGER, metadata BLOB)")
    con.commit()
    con.close()

    cache = tmp_path / "usage.json"
    databases = {
        "/providers/antigravity/t3.db": {"c": [[NOW - 1, 0, 0, 1, 10, 0, 2, 0, "1", 42, 0, 2, []]]},
        str(conv_dir / "mob.db"): {"c": [[NOW - 2, 0, 0, 2, 20, 0, 4, 0, "2", 42, 0, 2, []]]},
        str(conv_dir / "rem.db"): {"c": [[NOW - 3, 0, 0, 3, 30, 0, 6, 0, "3", 42, 0, 2, []]]},
        str(conv_dir / "cli.db"): {"c": [[NOW - 4, 0, 0, 4, 40, 0, 8, 0, "4", 42, 0, 2, []]]},
    }
    cache.write_text(json.dumps({"strings": ["gemini"], "databases": databases}))
    monkeypatch.setattr(dashboard, "load_t3_antigravity", lambda **kw: load_t3_antigravity(cache, **kw))

    for cid in ("mob", "rem", "cli"):
        dashboard.db.insert_event({
            "source": "antigravity", "category": "agent", "action": "conversation_activity",
            "agent": "antigravity", "gateway": "antigravity-remote", "details": {"conversation_id": cid},
            "ts_ms": NOW - 100, "dedup_key": f"ag:conv:{cid}:1",
        })

    report = dashboard.api_agents_models(days=1, sess={})
    assert {r["agent"]: r["input_tokens"] for r in report["by_agent"]} == {"antigravity": 10}
    for group in ("by_gateway", "by_model"):
        assert {r["gateway"]: r["input_tokens"] for r in report[group]} == {
            "antigravity-t3": 1, "antigravity-mobile": 2, "antigravity-remote": 3, "antigravity-cli": 4,
        }
    assert {r["gateway"] for r in report["by_gateway"] if r["runs"] == 1} == {
        "antigravity-mobile", "antigravity-remote", "antigravity-cli",
    }
    assert dashboard.api_overview(days=1, sess={})["by_gateway"] == report["by_gateway"]


def test_codex_runs_relabel_by_gateway_without_double_counting(dashboard, tmp_path, monkeypatch):
    import json
    from backend.collectors.codex import discord_thread_ids
    from backend.config import EXTERNAL_SOURCES

    state = tmp_path / "state.codex.json"
    state.write_text(json.dumps({"channels": {"ch1": {"thread_id": "tid-discord"}}}))
    monkeypatch.setitem(EXTERNAL_SOURCES, "codex_state_json", state)
    discord_thread_ids(dashboard.db, remember=True)
    state.write_text('{"channels": {}}')

    rows = [
        ("tid-t3", "codex-t3", "T3 Code", 100, 10),
        ("tid-mob", "codex-t3", "codex_chatgpt_android_remote", 200, 20),
        ("tid-discord", "codex-cli", "codex_exec", 300, 30),
        ("tid-cli", "codex", "codex_cli_rs", 400, 40),
    ]
    for i, (tid, gw, orig, inp, out) in enumerate(rows):
        dashboard.db.insert_event({
            "source": "codex", "category": "agent", "action": "thread_activity",
            "agent": "codex", "provider": "openai", "model": "gpt-6", "gateway": gw,
            "details": {"thread_id": tid, "originator": orig},
            "input_tokens": inp, "output_tokens": out, "cost_usd": 0.1 * (i + 1),
            "ts_ms": NOW - 1000 - i, "dedup_key": f"codex:t:{tid}:{NOW - i}",
        })
    # Earlier snapshot for tid-discord to verify _usage_overlaps subtracts from the relabeled gateway.
    dashboard.db.insert_event({
        "source": "codex", "category": "agent", "action": "thread_activity",
        "agent": "codex", "provider": "openai", "model": "gpt-6", "gateway": "codex-cli",
        "details": {"thread_id": "tid-discord", "originator": "codex_exec"},
        "input_tokens": 50, "output_tokens": 5, "cost_usd": 0.05,
        "ts_ms": NOW - 2000, "dedup_key": f"codex:t:tid-discord:{NOW - 2000}",
    })

    report = dashboard.api_agents_models(days=1, sess={})
    assert {r["agent"]: (r["runs"], r["input_tokens"], r["output_tokens"]) for r in report["by_agent"]} == {
        "codex": (5, 1000, 100),
    }
    gws = {r["gateway"]: r for r in report["by_gateway"]}
    assert set(gws) == {"codex-t3", "codex-mobile", "codex-gateway", "codex-cli"}
    assert gws["codex-t3"]["runs"] == 1 and gws["codex-t3"]["input_tokens"] == 100
    assert gws["codex-mobile"]["runs"] == 1 and gws["codex-mobile"]["input_tokens"] == 200
    assert gws["codex-gateway"]["runs"] == 2 and gws["codex-gateway"]["input_tokens"] == 300
    assert gws["codex-cli"]["runs"] == 1 and gws["codex-cli"]["input_tokens"] == 400
    assert sum(g["runs"] for g in gws.values()) == report["by_agent"][0]["runs"]
    assert sum(g["input_tokens"] for g in gws.values()) == report["by_agent"][0]["input_tokens"]
    assert dashboard.api_overview(days=1, sess={})["by_gateway"] == report["by_gateway"]


def test_feed_filters_and_sensitive_file_counts(dashboard):
    for category, source in [("agent", "codex"), ("model", "9router"), ("gateway", "9router"),
                             ("security", "ssh"), ("file", "fs-watcher"), ("security", "fs-watcher")]:
        dashboard.db.insert_event({
            "category": category, "source": source, "ts_ms": NOW - 1,
            "severity": "warning" if category == "security" else "info",
            "file_path": "/sample" if source == "fs-watcher" else None,
        })
    activity = dashboard.api_events(category="agent_model", limit=2, sess={})["events"]
    assert [row["category"] for row in activity] == ["model", "agent"]
    files = dashboard.api_events(category="file_changes", limit=10, sess={})["events"]
    assert [row["category"] for row in files] == ["security", "file"]
    report = dashboard.api_overview(sess={})
    assert report["period_totals"]["files"] == sum(report["heatmap"]["files"]) == 2
    assert report["period_totals"]["alerts"] == 2
    assert report["period_totals"]["events"] == 6


def test_non_t3_models_are_not_truncated_before_ranking(dashboard):
    for i in range(45):
        dashboard.db.insert_event({"source": "9router", "category": "model", "model": f"model-{i}",
                                   "ts_ms": NOW - 1, "input_tokens": i + 1})
    models = dashboard.api_agents_models(days=1, sess={})["by_model"]
    assert len(models) == 45
    assert sum(m["input_tokens"] for m in models) == dashboard.api_overview(sess={})["model_share_summary"]["total_tokens"]


def test_collector_failure_does_not_skip_other_sources(dashboard, monkeypatch, caplog):
    def fail(*args):
        raise RuntimeError("temporarily unavailable")

    monkeypatch.setattr(dashboard, "collect_network", fail)
    for name in ("t3code", "antigravity", "router9", "hermes", "codex", "gateways"):
        monkeypatch.setattr(dashboard, f"collect_{name}", lambda db, bus: 1)
    counts = dashboard._run_sync_collectors()
    assert "Collector network failed" in caplog.text
    assert len(counts) == 6 and counts["gateways"] == 1


@pytest.mark.parametrize("days", [1, 7, 30])
def test_overview_and_agents_models_gateway_parity_and_single_pass(dashboard, monkeypatch, days):
    from backend.collectors.codex import discord_thread_ids
    from backend.config import EXTERNAL_SOURCES
    import json

    state = dashboard.db.path.parent / "state.codex.json"
    state.write_text(json.dumps({"channels": {"c1": {"thread_id": "tid-disc"}}}))
    monkeypatch.setitem(EXTERNAL_SOURCES, "codex_state_json", state)
    discord_thread_ids(dashboard.db, remember=True)
    state.write_text('{"channels": {}}')

    # Events spanning 24h, 7d, and 30d boundaries, including relabeled Codex Discord,
    # Hermes snapshot overlaps, 9router, and generic t3code events.
    day_ms = 24 * HOUR_MS
    samples = [
        (NOW - 1000, {"source": "codex", "category": "agent", "action": "thread_activity", "agent": "codex", "gateway": "codex-cli", "details": {"thread_id": "tid-disc", "originator": "codex_exec"}, "input_tokens": 120, "output_tokens": 12, "cost_usd": 0.12, "dedup_key": f"codex:t:tid-disc:{NOW - 1000}"}),
        (NOW - 2000, {"source": "codex", "category": "agent", "action": "thread_activity", "agent": "codex", "gateway": "codex-cli", "details": {"thread_id": "tid-disc", "originator": "codex_exec"}, "input_tokens": 50, "output_tokens": 5, "cost_usd": 0.05, "dedup_key": f"codex:t:tid-disc:{NOW - 2000}"}),
        (NOW - 1500, {"source": "hermes", "category": "agent", "action": "session_activity", "agent": "hermes", "gateway": "hermes-cron", "model": "h1", "details": {"session_id": "hs1"}, "input_tokens": 200, "cached_input_tokens": 80, "output_tokens": 20, "cost_usd": 0.04, "dedup_key": f"hermes:s:hs1:{NOW - 1500}"}),
        (NOW - 3 * day_ms, {"source": "hermes", "category": "agent", "action": "session_activity", "agent": "hermes", "gateway": "hermes-cron", "model": "h1", "details": {"session_id": "hs1"}, "input_tokens": 90, "cached_input_tokens": 30, "output_tokens": 10, "cost_usd": 0.02, "dedup_key": f"hermes:s:hs1:{NOW - 3 * day_ms}"}),
        (NOW - 10 * day_ms, {"source": "9router", "category": "model", "action": "llm_request", "gateway": "9router", "model": "local-m", "input_tokens": 400, "cached_input_tokens": 100, "output_tokens": 50, "cost_usd": 0.002}),
        (NOW - 500, {"source": "t3code", "category": "agent", "action": "run_completed", "agent": "antigravity", "gateway": "t3code"}),
    ]
    for ts, payload in samples:
        dashboard.db.insert_event({"ts_ms": ts, **payload})

    # Verify _t3_usage and _usage_overlaps are each called once per /api/overview request.
    counts = {"t3": 0, "overlaps": 0, "cx_ids": 0}
    orig_t3 = dashboard._t3_usage
    orig_overlaps = dashboard._usage_overlaps
    orig_cx_ids = dashboard.discord_thread_ids

    def spy_t3(*args, **kwargs):
        counts["t3"] += 1
        return orig_t3(*args, **kwargs)

    def spy_overlaps(*args, **kwargs):
        counts["overlaps"] += 1
        yield from orig_overlaps(*args, **kwargs)

    def spy_cx_ids(*args, **kwargs):
        counts["cx_ids"] += 1
        return orig_cx_ids(*args, **kwargs)

    monkeypatch.setattr(dashboard, "_t3_usage", spy_t3)
    monkeypatch.setattr(dashboard, "_usage_overlaps", spy_overlaps)
    monkeypatch.setattr(dashboard, "discord_thread_ids", spy_cx_ids)

    overview = dashboard.api_overview(days=days, sess={})
    assert counts == {"t3": 1, "overlaps": 1, "cx_ids": 1}

    report = dashboard.api_agents_models(days=days, sess={})
    assert overview["by_gateway"] == report["by_gateway"]
    assert "top_models" in overview
    assert "model_share_summary" in overview
    if days == 1:
        assert "totals" in overview
    else:
        assert "totals" not in overview
    gws = {g["gateway"]: g for g in overview["by_gateway"]}
    assert gws["codex-gateway"]["input_tokens"] == 120
    assert gws["antigravity-t3"]["runs"] == 1
    if days >= 7:
        assert gws["hermes-cron"]["input_tokens"] == 200
    else:
        assert gws["hermes-cron"]["input_tokens"] == 110
    if days >= 30:
        assert gws["9router"]["input_tokens"] == 400
    else:
        assert "9router" not in gws
