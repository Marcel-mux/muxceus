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
