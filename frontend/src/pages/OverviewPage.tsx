import { useState, type CSSProperties } from "react";
import {
  Activity, ArrowDownToLine, ArrowRight, ArrowUpRight, ArrowUpFromLine, Bell, Blocks, ChevronRight,
  Coins, Cpu, Database, FileDiff, Folder, HardDrive, MemoryStick, type LucideIcon,
} from "lucide-react";
import { useResource } from "../api";
import { useRollingNumber } from "../components/RollingNumber";
import { PeriodControls, useTabIndicator } from "../components/TabIndicator";
import { EmptyState, LoadState, PageHeader, fmtBytes, fmtNum } from "../components/ui";
import { EventList } from "../components/EventList";
import type { DiscordStatus, SnapshotStats, TrackEvent, UnitStatus } from "../types";
import { ActivityChart, AgentHeatmap, compact, periodLabel, type Bucket } from "./OverviewCharts";
import "./overview.css";

interface Capacity {
  used_bytes: number;
  total_bytes: number;
}

interface HostTelemetryData {
  cpu_percent: number | null;
  ram: Capacity | null;
  storage: Capacity | null;
}

interface TopModelItem {
  model: string;
  provider: string;
  calls: number;
  tokens: number;
}

interface ModelShareSummary {
  top: TopModelItem[];
  others: { count: number; calls: number; tokens: number } | null;
  total_tokens: number;
  total_calls: number;
}

interface GatewayActivityItem {
  gateway: string;
  runs: number;
  errors: number;
  input_tokens: number | null;
  cached_input_tokens?: number | null;
  output_tokens: number | null;
  cost_usd: number | null;
}

interface OverviewData {
  days: number;
  retention_days: number;
  bucket_hours: number;
  period_totals: {
    events: number;
    alerts: number;
    files: number;
    agent_events: number;
    input_tokens: number;
    cached_input_tokens?: number;
    output_tokens: number;
    cost_usd: number;
  };
  units_summary: { active: number; total: number; units: UnitStatus[] };
  host_telemetry?: HostTelemetryData;
  model_share_summary?: ModelShareSummary;
  by_gateway?: GatewayActivityItem[];
  top_models: TopModelItem[];
  top_projects: { project: string; events: number }[];
  heatmap: Record<Exclude<keyof Bucket, "bucket_ms">, number[]>;
  activity_series: Bucket[];
  previous_activity_series: Bucket[];
  recent_events: TrackEvent[];
  snapshots: SnapshotStats;
  discord: DiscordStatus;
  db_size_bytes: number;
}

const metrics = [
  ["total", "Events", "events", Activity],
  ["agents", "Agent events", "agent_events", Blocks],
  ["files", "File changes", "files", FileDiff],
  ["alerts", "Alerts", "alerts", Bell],
] as const;

function MetricCard({ label, count, prior, days, metricKey, Icon, selected, onSelect }: {
  label: string; count: number; prior: number; days: number; metricKey: string;
  Icon: LucideIcon; selected: boolean; onSelect: () => void;
}) {
  const rolled = useRollingNumber(count);
  const delta = prior ? Math.round(100 * (count - prior) / prior) : null;
  const change = delta == null ? "" : (delta > 0 ? "+" : "") + compact.format(delta) + "%";
  const decline = delta != null && (metricKey === "alerts" ? delta > 0 : delta < 0);
  const description = change && `${change} compared with ${fmtNum(prior)} in the previous ${periodLabel(days)}`;
  return <button type="button" className="card" aria-pressed={selected} aria-controls="activity-chart"
    onClick={e => {
      onSelect();
      if (e.detail > 0) {
        document.getElementById("activity-chart")?.scrollIntoView({
          block: "nearest", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
        });
      }
    }}
    title={count >= 100000 ? fmtNum(count) : description || undefined}>
    <span className="metric-name">{label}</span>
    <span className="metric-value">
      <strong>{count >= 100000 ? compact.format(Math.round(rolled)) : fmtNum(Math.round(rolled))}</strong>
      {change && <span aria-hidden="true" className={decline ? "decline" : ""} title={description}>{change}</span>}
    </span>
    <Icon className="metric-icon" aria-hidden="true" />
  </button>;
}

function Metrics({ data, index, select }: { data: OverviewData; index: number; select: (index: number) => void }) {
  const { containerRef, indicatorRef } = useTabIndicator<HTMLDivElement>(index, 'button[aria-pressed="true"]', data.days);
  return <div className="metrics" role="group" aria-label="Chart metric" ref={containerRef}>
    {metrics.map(([key, label, field, Icon], i) => {
      const count = data.period_totals[field];
      const prior = data.previous_activity_series.reduce((sum, h) => sum + h[key], 0);
      return <MetricCard key={key} metricKey={key} label={label} count={count} prior={prior}
        days={data.days} Icon={Icon} selected={i === index} onSelect={() => select(i)} />;
    })}
    <span className="tab-indicator metric-indicator" aria-hidden="true" ref={indicatorRef} />
  </div>;
}

function capacityPercent(capacity: Capacity | null | undefined) {
  return capacity ? 100 * capacity.used_bytes / capacity.total_bytes : null;
}

function HostTelemetry({ data }: { data?: HostTelemetryData }) {
  const metrics = [
    { label: "CPU", Icon: Cpu, percent: data?.cpu_percent ?? null },
    { label: "RAM", Icon: MemoryStick, percent: capacityPercent(data?.ram), capacity: data?.ram },
    { label: "Storage (/)", Icon: HardDrive, percent: capacityPercent(data?.storage), capacity: data?.storage },
  ];
  return <section className="card host-telemetry" aria-labelledby="host-telemetry-title">
    <h2 id="host-telemetry-title">Host telemetry</h2>
    <dl>
      {metrics.map(({ label, Icon, percent, capacity }) => {
        const value = percent == null ? null : Number(percent.toFixed(1));
        return <div className="telemetry-metric" key={label}>
          <dt><Icon size={14} aria-hidden="true" />{label}</dt>
          <dd className="telemetry-value">{value == null ? "Unavailable" : `${value}%`}</dd>
          <dd className="telemetry-bar" aria-hidden="true">
            {percent != null && <span style={{ width: percent + "%" }} />}
          </dd>
          {capacity && <dd className="telemetry-capacity">
            <span>{fmtBytes(capacity.used_bytes, 1)}</span> / <span>{fmtBytes(capacity.total_bytes, 1)}</span>
          </dd>}
        </div>;
      })}
    </dl>
  </section>;
}

function deriveModelSummary(data: OverviewData): ModelShareSummary {
  if (data.model_share_summary) return data.model_share_summary;
  const sorted = [...data.top_models].sort((a, b) => (b.tokens - a.tokens) || (b.calls - a.calls));
  const top = sorted.slice(0, 3);
  const rest = sorted.slice(3);
  const topTokens = top.reduce((sum, m) => sum + m.tokens, 0);
  const totalFromTotals = data.period_totals.input_tokens + (data.period_totals.cached_input_tokens ?? 0) + data.period_totals.output_tokens;
  const totalTokens = Math.max(totalFromTotals, sorted.reduce((sum, m) => sum + m.tokens, 0));
  const otherTokens = Math.max(0, totalTokens - topTokens);
  const otherCalls = rest.reduce((sum, m) => sum + m.calls, 0);
  return {
    top,
    others: rest.length > 0 || otherTokens > 0
      ? { count: rest.length, calls: otherCalls, tokens: otherTokens }
      : null,
    total_tokens: totalTokens,
    total_calls: sorted.reduce((sum, m) => sum + m.calls, 0),
  };
}

function fmtSharePct(amount: number, total: number): string {
  if (!total) return "0%";
  const pct = 100 * amount / total;
  if (pct > 0 && pct < 1) return "<1%";
  return `${Math.round(pct)}%`;
}

function ModelActivityCard({ data }: { data: OverviewData }) {
  const summary = deriveModelSummary(data);
  const totalTokens = summary.total_tokens;
  const displayedTokens = useRollingNumber(totalTokens, 420);
  const [selection, select] = useState<string | null>(null);
  const rest = summary.others;
  const modelCount = summary.top.length + (rest?.count ?? 0);
  const modelLabel = `${modelCount} ${modelCount === 1 ? "model" : "models"}`;
  const entries = summary.top.map(m => ({
    id: `${m.provider}/${m.model}`, name: m.model, provider: m.provider, tokens: m.tokens,
  }));
  if (rest && (rest.count || rest.tokens)) {
    entries.push({
      id: "others", name: rest.count ? `Others (${rest.count})` : "Others",
      provider: "", tokens: rest.tokens,
    });
  }

  // Keep the same model selected through a refresh, even if its rank changes.
  const active = entries.find(entry => entry.id === selection) ?? entries[0];
  let offset = 0;
  let shade = 0;
  const slices = entries.map(entry => {
    const selected = entry === active;
    const color = selected ? "var(--accent)" : `var(--cat-${++shade})`;
    const share = totalTokens ? 100 * entry.tokens / totalTokens : 0;
    const start = offset;
    offset += share;
    return { ...entry, selected, color, share, start, pct: fmtSharePct(entry.tokens, totalTokens) };
  });
  const visibleSlices = slices.filter(slice => slice.share > 0).length;
  return <section className="card model-activity-card" aria-labelledby="model-activity-title">
    <div className="model-activity-head">
      <h2 id="model-activity-title">Model activity</h2>
      <a className="text-link" href="#agents">Leaderboard <ChevronRight size={14} /></a>
    </div>
    {!active ? (
      <p className="model-activity-empty dim">No model activity in the last {periodLabel(data.days)}</p>
    ) : (
      <div className="model-distribution">
        <div className="model-ring" title={`${fmtNum(totalTokens)} total tokens`}>
          <span className="sr-only">{fmtNum(totalTokens)} total tokens across {modelLabel}</span>
          <svg viewBox="0 0 200 200" fill="none" aria-hidden="true">
            {!totalTokens && <circle cx="100" cy="100" r="83" stroke="var(--border)" strokeWidth="20" />}
            <g transform="rotate(-90 100 100)">
              {slices.map(({ id, name, tokens, selected, color, share, start, pct }, index) => {
                if (!share) return null;
                // Keep a continuous ring for a single 100% slice and cap gaps on tiny arcs so they never collapse.
                const isFull = visibleSlices === 1 || share >= 100;
                const gap = isFull ? 0 : Math.min(0.7, share * 0.25);
                return <g key={index} className="model-arc" data-selected={selected}>
                  <circle className="model-segment" cx="100" cy="100" r="83" pathLength="100" stroke={color}
                    strokeWidth="20" strokeLinecap="butt"
                    strokeDasharray={isFull ? undefined : `${share - gap} 100`}
                    strokeDashoffset={isFull ? undefined : -start - gap / 2} />
                  {/* A wider touch target covers the full share. List buttons provide keyboard access. */}
                  <circle className="model-hit" cx="100" cy="100" r="83" pathLength="100"
                    stroke="transparent" strokeWidth="32"
                    strokeDasharray={isFull ? undefined : `${share} 100`}
                    strokeDashoffset={isFull ? undefined : -start} onClick={() => select(id)}>
                    <title>{name} · {fmtNum(tokens)} tokens · {pct}</title>
                  </circle>
                </g>;
              })}
            </g>
            <text x="100" y="79" className="ring-label">TOTAL TOKENS</text>
            <text x="100" y="114" className="ring-total">{compact.format(Math.round(displayedTokens))}</text>
            <text x="100" y="137">{modelLabel}</text>
          </svg>
        </div>
        <div className="model-focus" aria-live="polite" aria-atomic="true">
          <span className="model-caption">{!totalTokens ? "No tokens" : active === entries[0] ? "Top model" : "Selected"}</span>
          <strong key={active.id} title={active.provider ? `${active.name} (${active.provider})` : active.name}>{active.name}</strong>
          <span className="model-focus-tokens">{fmtNum(active.tokens)} tokens</span>
          <b key={`pct:${active.id}`}>{fmtSharePct(active.tokens, totalTokens)}</b>
        </div>
        <div className="model-breakdown">
          <div className="model-caption" aria-hidden="true"><span>Breakdown</span><span>Share</span></div>
          <ul className="model-share-list">
            {slices.map(({ id, name, provider, tokens, selected, color, pct }) => (
              <li key={id} className="model-share-item">
                <button type="button" onClick={() => select(id)} aria-pressed={selected}
                  title={`${name}${provider ? " (" + provider + ")" : ""} · ${fmtNum(tokens)} tokens`}>
                  <span className="model-key" style={{ backgroundColor: color }} />
                  <span className="model-share-name">{name}</span>
                  <span className="model-share-val">{compact.format(tokens)}<span className="sr-only"> tokens</span></span>
                  <span className="model-share-pct">{pct}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      </div>
    )}
  </section>;
}

function Health({ data, username, hostLabel }: { data: OverviewData; username?: string; hostLabel?: string }) {
  const services = data.units_summary;
  const inactive = services.total - services.active;
  return <div className="health-row">
    <section className="card welcome">
      <div>
        <p>Welcome back,</p>
        <h2 title={username}>{username || "Administrator"}</h2>
        <p className="welcome-host">{hostLabel || "host"}</p>
        <p>{!services.total ? "No services configured" : inactive
          ? `${inactive} inactive ${inactive === 1 ? "service" : "services"}` : "All services active"}</p>
      </div>
      <a className="text-link" href="#live">Open live feed <ArrowRight size={15} /></a>
    </section>
    <HostTelemetry data={data.host_telemetry} />
    <ModelActivityCard data={data} />
  </div>;
}

function AgentFigure({ label, value, Icon }: {
  label: string; value: number; Icon: LucideIcon;
}) {
  const rolled = useRollingNumber(value);
  return <div>
    <dt><Icon size={18} aria-hidden="true" />{label}</dt>
    <dd title={label === "Est. cost" ? "$" + value : fmtNum(value) + " tokens"}>
      {label === "Est. cost" ? "$" + rolled.toFixed(2) : compact.format(Math.round(rolled))}
    </dd>
  </div>;
}

function AgentActivity({ data }: { data: OverviewData }) {
  const { input_tokens, cached_input_tokens, output_tokens, cost_usd, agent_events } = data.period_totals;
  const figures = [
    ["Input", input_tokens, ArrowDownToLine],
    ["Cached", cached_input_tokens ?? 0, Database],
    ["Output", output_tokens, ArrowUpFromLine],
    ["Est. cost", cost_usd, Coins],
  ] as const;
  return <section className="card agent-activity">
    <div className="agent-summary">
      <h2><a href="#agents">Agent activity <ArrowUpRight size={16} /></a></h2>
      <b>{fmtNum(agent_events)} events</b>
    </div>
    <AgentHeatmap values={data.heatmap.agents}
      start={data.activity_series[0].bucket_ms} days={data.days} />
    <dl className="agent-figures">
      {figures.map(([label, value, Icon]) => <AgentFigure key={label} label={label} value={value} Icon={Icon} />)}
    </dl>
  </section>;
}

function Share({ amount, total }: { amount: number; total: number }) {
  if (!total) return <>–</>;
  const percentage = 100 * amount / total;
  return <div className="share">
    <span>{percentage > 0 && percentage < 1 ? "<1" : Math.round(percentage)}%</span>
    <span aria-hidden="true"><i style={{ width: Math.min(100, percentage) + "%" }} /></span>
  </div>;
}

type GatewayMetric = "tokens" | "events" | "cost";

const gatewayMetrics: readonly { key: GatewayMetric; label: string; unit: string }[] = [
  { key: "tokens", label: "Tokens", unit: "tokens" },
  { key: "events", label: "Events", unit: "events" },
  { key: "cost", label: "Cost", unit: "estimated cost" },
];

const gatewayLabels = new Map(Object.entries({
  "codex-t3": "Codex T3",
  "antigravity-t3": "Antigravity T3",
  "codex-cli": "Codex CLI",
  "antigravity-cli": "Antigravity CLI",
  "codex-mobile": "Codex Mobile",
  "antigravity-mobile": "Antigravity Mobile",
  "antigravity-remote": "Antigravity Remote",
  "antigravity-desktop": "Antigravity Desktop",
  "codex-gateway": "Codex Discord",
  "agy-gateway": "Antigravity Discord",
  "hermes-discord": "Hermes Discord",
  "hermes-cron": "Hermes Cron",
  "hermes-local": "Hermes Local",
  "hermes-whatsapp": "Hermes WhatsApp",
  "hermes-dashboard": "Hermes Dashboard",
  "hermes-gateway": "Hermes Gateway",
  "9router": "9Router",
  ceus: "Ceus",
  t3code: "T3 Code",
  codex: "Codex (unspecified)",
  antigravity: "Antigravity (unspecified)",
  hermes: "Hermes (unspecified)",
}));

function gatewayDisplayName(id: string): string {
  return gatewayLabels.get(id) ?? id;
}

function gatewayMetricValue(row: GatewayActivityItem, metric: GatewayMetric): number | null {
  if (metric === "events") return row.runs;
  if (metric === "cost") return row.cost_usd == null ? null : (Math.abs(row.cost_usd) < 1e-9 ? 0 : row.cost_usd);
  if (row.input_tokens == null && row.cached_input_tokens == null && row.output_tokens == null) return null;
  return (row.input_tokens ?? 0) + (row.cached_input_tokens ?? 0) + (row.output_tokens ?? 0);
}

function formatCompactCost(value: number): string {
  if (value === 0) return "$0.00";
  if (value > 0 && value < 0.0001) return "<$0.0001";
  if (value > 0 && value < 0.01) return `$${value.toFixed(4)}`;
  if (Math.abs(value) < 1000) return `$${value.toFixed(2)}`;
  return `$${compact.format(value)}`;
}

function formatExactCost(value: number): string {
  if (value === 0) return "$0.00";
  if (value > 0 && value < 0.000001) return "<$0.000001";
  return value.toLocaleString("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumFractionDigits: Math.abs(value) < 0.01 ? 6 : 4,
  });
}

function formatCompactMetric(value: number, metric: GatewayMetric): string {
  if (metric === "cost") return formatCompactCost(value);
  return compact.format(Math.round(value));
}

function formatExactMetric(value: number, metric: GatewayMetric): string {
  if (metric === "cost") return formatExactCost(value);
  return `${fmtNum(value)} ${metric === "events" ? (value === 1 ? "event" : "events") : (value === 1 ? "token" : "tokens")}`;
}

function GatewayMetricValue({ value, metric, exact, share }: {
  value: number | null;
  metric: GatewayMetric;
  exact: string;
  share: string | null;
}) {
  const rolled = useRollingNumber(value ?? 0, 420, value != null);
  if (value == null) {
    return <span className="gateway-row-val is-unavailable" title="Data unavailable">Unavailable</span>;
  }
  const display = formatCompactMetric(rolled, metric);
  const detail = share ? `${exact} · ${share} share` : exact;
  return (
    <span className="gateway-row-val" title={detail}>
      <span aria-hidden="true">{display}</span>
      <span className="sr-only">{detail}</span>
    </span>
  );
}

function GatewayActivityCard({ gateways, days }: { gateways: GatewayActivityItem[]; days: number }) {
  const [metric, setMetric] = useState<GatewayMetric>("tokens");
  const { containerRef, indicatorRef } = useTabIndicator<HTMLDivElement>(metric, 'button[aria-pressed="true"]', days);
  const activeMetric = gatewayMetrics.find(item => item.key === metric) ?? gatewayMetrics[0];

  const ranked = gateways
    .map((row, idx) => ({ gateway: row.gateway, value: gatewayMetricValue(row, metric), idx }))
    .sort((a, b) => {
      if (a.value == null && b.value == null) return a.idx - b.idx;
      if (a.value == null) return 1;
      if (b.value == null) return -1;
      if (b.value !== a.value) return b.value - a.value;
      return a.idx - b.idx;
    });

  const total = ranked.reduce((sum, row) => sum + (row.value ?? 0), 0);
  const visible = ranked.slice(0, 6);
  const allUnavailable = ranked.length > 0 && ranked.every(row => row.value == null);
  const allZero = ranked.length > 0 && !allUnavailable && total === 0;
  const caption = allUnavailable
    ? `${activeMetric.label} unavailable`
    : allZero
      ? `No ${activeMetric.unit} recorded`
      : ranked.length > 6
        ? `Top 6 of ${ranked.length} · share of ${activeMetric.unit}`
        : `Share of ${activeMetric.unit}`;

  return <section className="card gateway-activity" aria-labelledby="gateway-activity-title">
    <div className="card-header gateway-activity-head">
      <h2 id="gateway-activity-title">Gateway activity</h2>
      <a className="text-link" href="#agents">View all <ChevronRight size={14} /></a>
    </div>
    <div className="gateway-activity-toolbar">
      <div className="segmented-tabs gateway-metric-tabs" role="group" aria-label="Gateway metric" ref={containerRef}>
        <span className="tab-indicator period-indicator" aria-hidden="true" ref={indicatorRef} />
        {gatewayMetrics.map(item => (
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
      {ranked.length > 0 && <span className="gateway-activity-caption dim">{caption}</span>}
    </div>
    {ranked.length === 0 ? (
      <EmptyState title={`No gateway activity in the last ${periodLabel(days)}`} />
    ) : (
      <ol className="gateway-list">
        {visible.map((row, idx) => {
          const isLeader = idx === 0 && row.value != null && row.value > 0 && total > 0;
          const width = row.value != null && total > 0 ? Math.min(100, (100 * row.value) / total) : 0;
          const share = row.value != null && total > 0 ? fmtSharePct(row.value, total) : (row.value === 0 ? "0%" : null);
          const exact = row.value == null ? "Unavailable" : formatExactMetric(row.value, metric);
          const displayName = gatewayDisplayName(row.gateway);
          const labelTitle = displayName === row.gateway ? row.gateway : `${displayName} (${row.gateway})`;
          return (
            <li
              key={row.gateway}
              className={`gateway-row${isLeader ? " is-leader" : ""}${row.value == null ? " is-unavailable" : ""}`}
              style={{ "--row-index": idx } as CSSProperties}
            >
              <div className="gateway-row-top">
                <span className="gateway-row-name" title={labelTitle}>{displayName}</span>
                <GatewayMetricValue key={metric} value={row.value} metric={metric} exact={exact} share={share} />
              </div>
              <div className="gateway-track" aria-hidden="true">
                {row.value != null && (
                  <span data-nonzero={row.value > 0 ? "true" : undefined} style={{ width: `${width}%` }} />
                )}
              </div>
            </li>
          );
        })}
      </ol>
    )}
  </section>;
}

function Reports({ data }: { data: OverviewData }) {
  const { units_summary, period_totals: totals, days } = data;
  const units = [...units_summary.units].sort((a, b) => Number(a.active_state === "active") - Number(b.active_state === "active"));
  return <div className="reports">
    <section className="card active-projects">
      <div className="card-header"><h2>Active projects</h2><a className="text-link" href="#projects">View projects <ChevronRight size={14} /></a></div>
      {data.top_projects.length ? <div className="table-wrap">
        <table className="project-table">
          <thead><tr><th>Project</th><th className="num">Events</th><th>Event share</th></tr></thead>
          <tbody>{data.top_projects.map(p => <tr key={p.project}>
            <td><div className="project-name"><Folder size={17} />{p.project}</div></td>
            <td className="num">{fmtNum(p.events)}</td>
            <td><Share amount={p.events} total={totals.events} /></td>
          </tr>)}</tbody>
        </table>
      </div> : <EmptyState title={`No project events in the last ${periodLabel(days)}`} />}
    </section>
    <section className="card latest-events">
      <div className="card-header"><h2>Latest events</h2><a className="text-link" href="#live">Live feed <ChevronRight size={14} /></a></div>
      <EventList events={data.recent_events} timeline />
    </section>
    <GatewayActivityCard gateways={data.by_gateway ?? []} days={data.days} />
    <section className="card services-card">
      <div className="card-header">
        <div className="services-heading">
          <h2>Services</h2>
          {units_summary.total > 0 && <span className="dim">{units_summary.active}/{units_summary.total} active</span>}
        </div>
        <a className="text-link" href="#gateways">View all <ChevronRight size={14} /></a>
      </div>
      {units.length === 0 ? <EmptyState title="No services configured" /> :
        <ul className="service-list">
          {units.slice(0, 6).map(u => (
            <li key={u.unit}>
              <span className={`dot ${u.active_state === "active" ? "dot-green" : "dot-red"}`} />
              <span>{u.unit.replace(/\.service$/, "")}</span>
              <span className={u.active_state === "active" ? "muted" : "offline"}>{u.active_state === "active" ? fmtBytes(u.mem_bytes) : u.active_state}</span>
            </li>
          ))}
        </ul>}
    </section>
  </div>;
}

export function OverviewPage({ username, hostLabel }: { username?: string; hostLabel?: string }) {
  const [days, setDays] = useState(1);
  const { data, loading, error, reload } = useResource<OverviewData>(`/api/overview?days=${days}`, 15000, true);
  const [index, select] = useState(0);
  const [metric, label] = metrics[index];
  return <>
    <div className="dashboard-header">
      <PageHeader title="Overview" actions={<PeriodControls value={days} onChange={setDays} loading={loading} reload={reload} />} />
    </div>
    <LoadState label="the overview" loading={loading && !data} error={error} retry={reload} />
    {data && <>
      {data.retention_days < data.days && <p className="dim">
        Event history is limited to {data.retention_days} {data.retention_days === 1 ? "day" : "days"} by retention settings.
      </p>}
      <Metrics data={data} index={index} select={select} />
      <Health data={data} username={username} hostLabel={hostLabel} />
      <div className="charts-row">
        <ActivityChart buckets={data.activity_series} previous={data.previous_activity_series}
          days={data.days} bucketHours={data.bucket_hours} metric={metric} label={label} />
        <AgentActivity data={data} />
      </div>
      <Reports data={data} />
      <footer className="overview-meta">
        <span>Database · {fmtBytes(data.db_size_bytes)}</span>
        <span>{fmtNum(data.snapshots.count)} snapshots · {fmtBytes(data.snapshots.total_gz_bytes)} of {fmtBytes(data.snapshots.quota_bytes)}</span>
        <a className="text-link" href="#settings">Discord · {!data.discord.enabled ? "Disabled" : data.discord.last_error ? "Delivery error" : data.discord.channel_id ? "#" + data.discord.channel_name : "Pending"}</a>
      </footer>
    </>}
  </>;
}
