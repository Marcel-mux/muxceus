import { useMemo, useState } from "react";
import { ArrowDown, ArrowUp, ArrowUpDown } from "lucide-react";
import { useResource } from "../api";
import { channelName } from "../components/eventPresentation";
import { EventList } from "../components/EventList";
import { PeriodControls, useTabIndicator } from "../components/TabIndicator";
import { EmptyState, LoadState, PageHeader, fmtNum, fmtTime } from "../components/ui";
import type { TrackEvent } from "../types";
import "./operations.css";

interface Usage {
  input_tokens: number | null;
  cached_input_tokens?: number | null;
  output_tokens: number | null;
  cost_usd: number | null;
}
interface AgentRow extends Usage {
  agent: string;
  runs: number;
  errors: number;
}
interface GatewayRow extends Usage {
  gateway: string;
  runs: number;
  errors: number;
}
interface ModelRow extends Usage {
  provider: string;
  model: string;
  gateway: string;
  calls: number;
  last_used: string;
}
interface UsageMeta {
  t3_summary_read_at?: string | null;
  t3_summary_since?: string;
  t3_summary_until?: string;
  t3_summary_tz?: string;
  t3_covered_agents?: string[];
  codex_gateway_split?: boolean;
}
interface Data {
  days: number;
  by_agent: AgentRow[];
  by_gateway?: GatewayRow[];
  by_model: ModelRow[];
  recent_runs: TrackEvent[];
  usage_meta?: UsageMeta;
}

type SortDir = "asc" | "desc";
type SortValue = string | number | null | undefined;
interface SortColumn<T> {
  key: string;
  label: string;
  numeric?: boolean;
  defaultDir?: SortDir;
  value: (row: T) => SortValue;
}

const collator = new Intl.Collator("en", { numeric: true, sensitivity: "base" });

function parseUsed(value?: string | null): number | null {
  if (!value) return null;
  const ms = Date.parse(value);
  return Number.isNaN(ms) ? null : ms;
}

function useTableSort<T>(rows: T[], columns: readonly SortColumn<T>[], initialKey: string, initialDir: SortDir = "desc") {
  const [sort, setSort] = useState<{ key: string; dir: SortDir }>({ key: initialKey, dir: initialDir });

  function toggle(key: string) {
    const col = columns.find(c => c.key === key);
    setSort(prev => {
      if (prev.key === key) return { key, dir: prev.dir === "asc" ? "desc" : "asc" };
      return { key, dir: col?.defaultDir ?? (col?.numeric ? "desc" : "asc") };
    });
  }

  function selectKey(key: string) {
    const col = columns.find(c => c.key === key);
    setSort({ key, dir: col?.defaultDir ?? (col?.numeric ? "desc" : "asc") });
  }

  function toggleDir() {
    setSort(prev => ({ ...prev, dir: prev.dir === "asc" ? "desc" : "asc" }));
  }

  const sorted = useMemo(() => {
    const col = columns.find(c => c.key === sort.key);
    if (!col) return rows;
    const factor = sort.dir === "asc" ? 1 : -1;
    return rows
      .map((row, idx) => ({ row, idx, val: col.value(row) }))
      .sort((a, b) => {
        const aMissing = a.val == null || a.val === "";
        const bMissing = b.val == null || b.val === "";
        if (aMissing && bMissing) return a.idx - b.idx;
        if (aMissing) return 1;
        if (bMissing) return -1;
        if (typeof a.val === "number" && typeof b.val === "number") {
          return a.val === b.val ? a.idx - b.idx : (a.val - b.val) * factor;
        }
        const cmp = collator.compare(String(a.val), String(b.val));
        return cmp === 0 ? a.idx - b.idx : cmp * factor;
      })
      .map(item => item.row);
  }, [rows, columns, sort]);

  return { sort, sorted, toggle, selectKey, toggleDir };
}

function SortTh<T>({ col, sort, onToggle }: {
  col: SortColumn<T>;
  sort: { key: string; dir: SortDir };
  onToggle: (key: string) => void;
}) {
  const active = sort.key === col.key;
  const ariaSort = active ? (sort.dir === "asc" ? "ascending" : "descending") : "none";
  const Icon = !active ? ArrowUpDown : sort.dir === "asc" ? ArrowUp : ArrowDown;
  return (
    <th scope="col" className={col.numeric ? "num" : undefined} aria-sort={ariaSort}>
      <button type="button" className="sort-btn" onClick={() => onToggle(col.key)}>
        <span>{col.label}</span>
        <Icon size={13} aria-hidden="true" />
      </button>
    </th>
  );
}

function MobileSortBar<T>({ label, columns, sort, onSelectKey, onToggleDir }: {
  label: string;
  columns: readonly SortColumn<T>[];
  sort: { key: string; dir: SortDir };
  onSelectKey: (key: string) => void;
  onToggleDir: () => void;
}) {
  const DirIcon = sort.dir === "asc" ? ArrowUp : ArrowDown;
  const activeLabel = columns.find(c => c.key === sort.key)?.label ?? sort.key;
  return (
    <div className="mobile-sort">
      <label>
        <span className="dim">Sort</span>
        <select
          className="select"
          aria-label={`Sort ${label} by`}
          value={sort.key}
          onChange={e => onSelectKey(e.target.value)}
        >
          {columns.map(col => (
            <option key={col.key} value={col.key}>{col.label}</option>
          ))}
        </select>
      </label>
      <button
        type="button"
        className="btn"
        aria-label={`Reverse ${activeLabel} sort (${sort.dir === "asc" ? "ascending" : "descending"})`}
        onClick={onToggleDir}
      >
        <DirIcon size={15} aria-hidden="true" />
      </button>
    </div>
  );
}

const compactNum = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });

function totalTokens(row: Usage): number | null {
  if (row.input_tokens == null && row.cached_input_tokens == null && row.output_tokens == null) return null;
  return (row.input_tokens ?? 0) + (row.cached_input_tokens ?? 0) + (row.output_tokens ?? 0);
}

function fmtUsed(value: string) {
  return /^\d{4}-\d{2}-\d{2}$/.test(value) ? value : fmtTime(value);
}

function UsageColumns({ row }: { row: Usage }) {
  const total = totalTokens(row);
  return <>
    <td className="num" data-label="Input">{row.input_tokens == null ? "–" : fmtNum(row.input_tokens)}</td>
    <td className="num" data-label="Cached">{row.cached_input_tokens == null ? "–" : fmtNum(row.cached_input_tokens)}</td>
    <td className="num" data-label="Output">{row.output_tokens == null ? "–" : fmtNum(row.output_tokens)}</td>
    <td className="num" data-label="Total" title={total != null && total >= 1000 ? compactNum.format(total) : undefined}>
      <strong>{total == null ? "–" : fmtNum(total)}</strong>
    </td>
    <td className="num" data-label="Est. cost">{row.cost_usd == null ? "–" : `$${row.cost_usd.toFixed(4)}`}</td>
  </>;
}

const agentColumns: readonly SortColumn<AgentRow>[] = [
  { key: "agent", label: "Agent", value: r => r.agent },
  { key: "runs", label: "Events", numeric: true, value: r => r.runs },
  { key: "errors", label: "Alerts", numeric: true, value: r => r.errors },
  { key: "input_tokens", label: "Input", numeric: true, value: r => r.input_tokens },
  { key: "cached_input_tokens", label: "Cached", numeric: true, value: r => r.cached_input_tokens },
  { key: "output_tokens", label: "Output", numeric: true, value: r => r.output_tokens },
  { key: "total_tokens", label: "Total", numeric: true, value: r => totalTokens(r) },
  { key: "cost_usd", label: "Est. cost", numeric: true, value: r => r.cost_usd },
];

const gatewayColumns: readonly SortColumn<GatewayRow>[] = [
  { key: "gateway", label: "Gateway", value: r => channelName(r.gateway) },
  { key: "runs", label: "Events", numeric: true, value: r => r.runs },
  { key: "errors", label: "Alerts", numeric: true, value: r => r.errors },
  { key: "input_tokens", label: "Input", numeric: true, value: r => r.input_tokens },
  { key: "cached_input_tokens", label: "Cached", numeric: true, value: r => r.cached_input_tokens },
  { key: "output_tokens", label: "Output", numeric: true, value: r => r.output_tokens },
  { key: "total_tokens", label: "Total", numeric: true, value: r => totalTokens(r) },
  { key: "cost_usd", label: "Est. cost", numeric: true, value: r => r.cost_usd },
];

const modelColumns: readonly SortColumn<ModelRow>[] = [
  { key: "model", label: "Model", value: r => r.model },
  { key: "gateway", label: "Gateway", value: r => channelName(r.gateway) },
  { key: "calls", label: "Events", numeric: true, value: r => r.calls },
  { key: "input_tokens", label: "Input", numeric: true, value: r => r.input_tokens },
  { key: "cached_input_tokens", label: "Cached", numeric: true, value: r => r.cached_input_tokens },
  { key: "output_tokens", label: "Output", numeric: true, value: r => r.output_tokens },
  { key: "total_tokens", label: "Total", numeric: true, value: r => totalTokens(r) },
  { key: "cost_usd", label: "Est. cost", numeric: true, value: r => r.cost_usd },
  { key: "last_used", label: "Last used", defaultDir: "desc", value: r => parseUsed(r.last_used) },
];

function AgentTable({ rows }: { rows: AgentRow[] }) {
  const { sort, sorted, toggle, selectKey, toggleDir } = useTableSort(rows, agentColumns, "runs", "desc");
  return (
    <div className="table-wrap">
      <MobileSortBar label="agents" columns={agentColumns} sort={sort} onSelectKey={selectKey} onToggleDir={toggleDir} />
      <table className="responsive">
        <thead><tr>{agentColumns.map(col => <SortTh key={col.key} col={col} sort={sort} onToggle={toggle} />)}</tr></thead>
        <tbody>{sorted.map(a => (
          <tr key={a.agent}>
            <td data-label="Agent">{a.agent}</td>
            <td className="num" data-label="Events">{fmtNum(a.runs)}</td>
            <td className="num" data-label="Alerts">{a.errors ? <span className="badge badge-amber">{fmtNum(a.errors)}</span> : "0"}</td>
            <UsageColumns row={a} />
          </tr>
        ))}</tbody>
      </table>
    </div>
  );
}

function GatewayName({ id }: { id: string }) {
  const name = channelName(id);
  return name === id ? id : <div>{name}<small>{id}</small></div>;
}

function GatewayTable({ rows }: { rows: GatewayRow[] }) {
  const { sort, sorted, toggle, selectKey, toggleDir } = useTableSort(rows, gatewayColumns, "runs", "desc");
  return (
    <div className="table-wrap">
      <MobileSortBar label="gateways" columns={gatewayColumns} sort={sort} onSelectKey={selectKey} onToggleDir={toggleDir} />
      <table className="responsive">
        <thead><tr>{gatewayColumns.map(col => <SortTh key={col.key} col={col} sort={sort} onToggle={toggle} />)}</tr></thead>
        <tbody>{sorted.map(g => (
          <tr key={g.gateway}>
            <td data-label="Gateway"><GatewayName id={g.gateway} /></td>
            <td className="num" data-label="Events">{fmtNum(g.runs)}</td>
            <td className="num" data-label="Alerts">{g.errors ? <span className="badge badge-amber">{fmtNum(g.errors)}</span> : "0"}</td>
            <UsageColumns row={g} />
          </tr>
        ))}</tbody>
      </table>
    </div>
  );
}

function ModelTable({ rows }: { rows: ModelRow[] }) {
  const { sort, sorted, toggle, selectKey, toggleDir } = useTableSort(rows, modelColumns, "calls", "desc");
  return (
    <div className="table-wrap">
      <MobileSortBar label="models" columns={modelColumns} sort={sort} onSelectKey={selectKey} onToggleDir={toggleDir} />
      <table className="responsive">
        <thead><tr>{modelColumns.map(col => <SortTh key={col.key} col={col} sort={sort} onToggle={toggle} />)}</tr></thead>
        <tbody>{sorted.map(m => (
          <tr key={[m.provider, m.model, m.gateway].join("/")}>
            <td data-label="Model"><div>{m.model}<small>{m.provider}</small></div></td>
            <td data-label="Gateway"><GatewayName id={m.gateway} /></td>
            <td className="num" data-label="Events">{fmtNum(m.calls)}</td>
            <UsageColumns row={m} />
            <td data-label="Last used" className="muted">{fmtUsed(m.last_used)}</td>
          </tr>
        ))}</tbody>
      </table>
    </div>
  );
}

function normalizeProvider(provider?: string | null): string {
  const cleaned = (provider ?? "").trim();
  return cleaned || "unknown";
}

type LeaderboardDimension = "agent" | "model" | "provider" | "gateway";
type LeaderboardMetric = "tokens" | "events" | "cost";

interface LeaderboardEntry {
  key: string;
  label: string;
  meta?: string;
  events: number;
  tokens: number | null;
  cost: number | null;
}

const leaderboardTabs: readonly { key: LeaderboardDimension; label: string }[] = [
  { key: "agent", label: "Agent" },
  { key: "model", label: "Model" },
  { key: "provider", label: "Provider" },
  { key: "gateway", label: "Gateway" },
];

const leaderboardMetrics: readonly { key: LeaderboardMetric; label: string }[] = [
  { key: "tokens", label: "Tokens" },
  { key: "events", label: "Events" },
  { key: "cost", label: "Cost" },
];

function buildLeaderboard(data: Data, dimension: LeaderboardDimension): LeaderboardEntry[] {
  if (dimension === "agent") {
    return data.by_agent.map(a => ({
      key: a.agent,
      label: a.agent,
      meta: a.errors ? `${fmtNum(a.errors)} alert${a.errors === 1 ? "" : "s"}` : undefined,
      events: a.runs,
      tokens: totalTokens(a),
      cost: a.cost_usd,
    }));
  }
  if (dimension === "gateway") {
    return (data.by_gateway ?? []).map(g => ({
      key: g.gateway,
      label: g.gateway,
      meta: [channelName(g.gateway) !== g.gateway && channelName(g.gateway),
        g.errors && `${fmtNum(g.errors)} alert${g.errors === 1 ? "" : "s"}`].filter(Boolean).join(" · "),
      events: g.runs,
      tokens: totalTokens(g),
      cost: g.cost_usd,
    }));
  }
  if (dimension === "model") {
    const map = new Map<string, { label: string; provider: string; gateways: Set<string>; events: number; tokens: number; hasTokens: boolean; cost: number; hasCost: boolean }>();
    for (const m of data.by_model) {
      const provider = normalizeProvider(m.provider);
      const key = `${provider}/${m.model}`;
      let slot = map.get(key);
      if (!slot) {
        slot = { label: m.model, provider, gateways: new Set(), events: 0, tokens: 0, hasTokens: false, cost: 0, hasCost: false };
        map.set(key, slot);
      }
      if (m.gateway) slot.gateways.add(m.gateway);
      slot.events += m.calls;
      const tot = totalTokens(m);
      if (tot != null) {
        slot.tokens += tot;
        slot.hasTokens = true;
      }
      if (m.cost_usd != null) {
        slot.cost += m.cost_usd;
        slot.hasCost = true;
      }
    }
    return [...map.entries()].map(([key, slot]) => {
      const gwLabel = slot.gateways.size === 1 ? [...slot.gateways][0] : `${slot.gateways.size} gateways`;
      return {
        key,
        label: slot.label,
        meta: slot.gateways.size ? `${slot.provider} · ${gwLabel}` : slot.provider,
        events: slot.events,
        tokens: slot.hasTokens ? slot.tokens : null,
        cost: slot.hasCost ? slot.cost : null,
      };
    });
  }
  const map = new Map<string, { models: Set<string>; gateways: Set<string>; events: number; tokens: number; hasTokens: boolean; cost: number; hasCost: boolean }>();
  for (const m of data.by_model) {
    const provider = normalizeProvider(m.provider);
    let slot = map.get(provider);
    if (!slot) {
      slot = { models: new Set(), gateways: new Set(), events: 0, tokens: 0, hasTokens: false, cost: 0, hasCost: false };
      map.set(provider, slot);
    }
    slot.models.add(m.model);
    if (m.gateway) slot.gateways.add(m.gateway);
    slot.events += m.calls;
    const tot = totalTokens(m);
    if (tot != null) {
      slot.tokens += tot;
      slot.hasTokens = true;
    }
    if (m.cost_usd != null) {
      slot.cost += m.cost_usd;
      slot.hasCost = true;
    }
  }
  return [...map.entries()].map(([provider, slot]) => ({
    key: provider,
    label: provider,
    meta: `${slot.models.size} ${slot.models.size === 1 ? "model" : "models"}${slot.gateways.size ? ` · ${slot.gateways.size} ${slot.gateways.size === 1 ? "gateway" : "gateways"}` : ""}`,
    events: slot.events,
    tokens: slot.hasTokens ? slot.tokens : null,
    cost: slot.hasCost ? slot.cost : null,
  }));
}

function fmtPct(value: number, total: number): string {
  if (!total) return "0%";
  const pct = (100 * value) / total;
  if (pct > 0 && pct < 1) return "<1%";
  return `${Math.round(pct)}%`;
}

function fmtCost(value: number): string {
  if (value > 0 && value < 0.01) return `$${value.toFixed(4)}`;
  return `$${value.toFixed(2)}`;
}

function LeaderboardCard({ data }: { data: Data }) {
  const [dimension, setDimension] = useState<LeaderboardDimension>("model");
  const [metric, setMetric] = useState<LeaderboardMetric>("tokens");
  const [showAll, setShowAll] = useState(false);

  const dimIndicator = useTabIndicator<HTMLDivElement>(dimension, 'button[aria-pressed="true"]', data.days);
  const metricIndicator = useTabIndicator<HTMLDivElement>(metric, 'button[aria-pressed="true"]', data.days);

  const entries = useMemo(() => {
    const raw = buildLeaderboard(data, dimension);
    return [...raw].sort((a, b) => {
      if (metric === "tokens") {
        const at = a.tokens ?? -1;
        const bt = b.tokens ?? -1;
        if (bt !== at) return bt - at;
        if (b.events !== a.events) return b.events - a.events;
        const ac = a.cost ?? -1;
        const bc = b.cost ?? -1;
        if (bc !== ac) return bc - ac;
      } else if (metric === "cost") {
        const ac = a.cost ?? -1;
        const bc = b.cost ?? -1;
        if (bc !== ac) return bc - ac;
        const at = a.tokens ?? -1;
        const bt = b.tokens ?? -1;
        if (bt !== at) return bt - at;
        if (b.events !== a.events) return b.events - a.events;
      } else {
        if (b.events !== a.events) return b.events - a.events;
        const at = a.tokens ?? -1;
        const bt = b.tokens ?? -1;
        if (bt !== at) return bt - at;
        const ac = a.cost ?? -1;
        const bc = b.cost ?? -1;
        if (bc !== ac) return bc - ac;
      }
      return collator.compare(a.label, b.label);
    });
  }, [data, dimension, metric]);

  const totalTok = entries.reduce((sum, e) => sum + (e.tokens ?? 0), 0);
  const totalEvents = entries.reduce((sum, e) => sum + e.events, 0);
  const totalCost = entries.reduce((sum, e) => sum + (e.cost ?? 0), 0);
  const hasAnyCost = entries.some(e => e.cost != null);
  const activeTotal = metric === "tokens" ? totalTok : metric === "events" ? totalEvents : totalCost;
  const metricLabel = metric === "tokens" ? "total tokens" : metric === "events" ? "events" : "estimated cost";
  const visible = showAll ? entries : entries.slice(0, 10);

  return (
    <section className="card leaderboard-card" aria-labelledby="leaderboard-title">
      <div className="card-header leaderboard-header">
        <div>
          <h2 id="leaderboard-title">Usage leaderboard</h2>
          <span className="muted">Share of {metricLabel} · last {data.days === 1 ? "24 hours" : `${data.days} days`}</span>
        </div>
        <div className="leaderboard-controls">
          <div className="segmented-tabs leaderboard-tabs" role="group" aria-label="Leaderboard grouping" ref={dimIndicator.containerRef}>
            <span className="tab-indicator control-indicator" aria-hidden="true" ref={dimIndicator.indicatorRef} />
            {leaderboardTabs.map(tab => (
              <button
                key={tab.key}
                type="button"
                className="btn btn-sm"
                aria-pressed={dimension === tab.key}
                onClick={() => { setDimension(tab.key); setShowAll(false); }}
              >
                {tab.label}
              </button>
            ))}
          </div>
          <div className="segmented-tabs leaderboard-metrics" role="group" aria-label="Rank metric" ref={metricIndicator.containerRef}>
            <span className="tab-indicator period-indicator" aria-hidden="true" ref={metricIndicator.indicatorRef} />
            {leaderboardMetrics.map(item => (
              <button
                key={item.key}
                type="button"
                className="btn btn-sm"
                aria-pressed={metric === item.key}
                onClick={() => setMetric(item.key)}
              >
                {item.label}
              </button>
            ))}
          </div>
        </div>
      </div>
      {entries.length === 0 ? (
        <EmptyState title="No ranked usage in this period" detail="Try a longer period or refresh after the next event." />
      ) : (
        <>
          <ol className="leaderboard-list">
            {visible.map((entry, idx) => {
              const value = metric === "tokens" ? (entry.tokens ?? 0) : metric === "events" ? entry.events : (entry.cost ?? 0);
              const width = activeTotal > 0 ? Math.min(100, (100 * value) / activeTotal) : 0;
              const stat = metric === "tokens"
                ? {
                    text: entry.tokens == null ? "–" : fmtNum(entry.tokens),
                    label: "tokens",
                    share: entry.tokens != null ? fmtPct(entry.tokens, totalTok) : null,
                    title: entry.tokens != null ? `${compactNum.format(entry.tokens)} tokens` : undefined,
                  }
                : metric === "events"
                  ? {
                      text: fmtNum(entry.events),
                      label: "events",
                      share: fmtPct(entry.events, totalEvents),
                      title: undefined,
                    }
                  : {
                      text: entry.cost == null ? "–" : fmtCost(entry.cost),
                      label: "cost",
                      share: entry.cost != null ? fmtPct(entry.cost, totalCost) : null,
                      title: entry.cost != null ? `$${entry.cost.toFixed(4)} est.` : undefined,
                    };
              return (
                <li key={entry.key} className={`leaderboard-row${idx === 0 ? " is-leader" : ""}`}>
                  <span className={`leaderboard-rank${idx < 3 ? ` rank-${idx + 1}` : ""}`} aria-label={`Rank ${idx + 1}`}>
                    #{idx + 1}
                  </span>
                  <div className="leaderboard-main">
                    <div className="leaderboard-label-row">
                      <span className="leaderboard-name" title={entry.label}>{entry.label}</span>
                      {entry.meta && <span className="leaderboard-meta dim">{entry.meta}</span>}
                    </div>
                    <div className="leaderboard-bar" aria-hidden="true">
                      <span data-nonzero={value > 0 ? "true" : undefined} style={{ width: `${width}%` }} />
                    </div>
                  </div>
                  <div className="leaderboard-stat is-primary" title={stat.title}>
                    <strong>{stat.text}</strong>
                    <span className="dim">{stat.label}{stat.share ? ` · ${stat.share}` : ""}</span>
                  </div>
                </li>
              );
            })}
          </ol>
          <div className="resource-note leaderboard-foot">
            <span>
              {fmtNum(totalTok)} total tokens · {fmtNum(totalEvents)} events
              {hasAnyCost ? ` · $${totalCost.toFixed(2)} est.` : ""}
            </span>
            <span>{dimension === "model" || dimension === "provider"
              ? "Events count model usage records."
              : "Events count logged updates, including run status changes."}</span>
            {entries.length > 10 && (
              <button type="button" className="btn btn-sm" onClick={() => setShowAll(prev => !prev)}>
                {showAll ? "Show top 10" : `Show all (${entries.length})`}
              </button>
            )}
          </div>
        </>
      )}
    </section>
  );
}

export function AgentsModelsPage() {
  const [days, setDays] = useState(7);
  const { data, loading, error, reload } = useResource<Data>(`/api/agents-models?days=${days}`, undefined, true);
  const noActivity = <EmptyState title="No activity in this period" detail="Try a longer period or refresh after the next event." />;
  return (
    <>
      <PageHeader title="Agents & models" subtitle="Input excludes cached reads. Total includes input, cached and output tokens."
        actions={<PeriodControls value={days} onChange={setDays} loading={loading} reload={reload} />} />
      <LoadState label="agent activity" loading={loading && !data} error={error} retry={reload} />
      {data && <>
        <LeaderboardCard data={data} />
        <section className="card">
          <div className="card-header"><h2>Agent</h2><span className="muted">Last {data.days === 1 ? "24 hours" : data.days + " days"}{data.usage_meta?.t3_summary_read_at ? ` · summary ${fmtTime(data.usage_meta.t3_summary_read_at)}` : ""}</span></div>
          {data.by_agent.length ? <AgentTable rows={data.by_agent} /> : noActivity}
        </section>
        {data.by_gateway && data.by_gateway.length > 0 && (
          <section className="card">
            <div className="card-header"><h2>Gateway</h2><span className="muted">Access channel used by each agent, such as T3 Code, CLI or Discord.</span></div>
            <GatewayTable rows={data.by_gateway} />
            {data.usage_meta?.codex_gateway_split === false && (
              <p className="resource-note">Codex token and cost totals are combined across codex-* gateways because T3 Code's scan cache is unavailable.</p>
            )}
          </section>
        )}
        <section className="card">
          <div className="card-header"><h2>Models and providers</h2></div>
          {data.by_model.length ? <ModelTable rows={data.by_model} /> : noActivity}
        </section>
        <section className="card">
          <div className="card-header"><h2>Recent activity</h2><span className="muted">A run can produce multiple updates.</span></div>
          <EventList events={data.recent_runs} />
        </section>
      </>}
    </>
  );
}
