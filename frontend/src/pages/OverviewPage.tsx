import { useState } from "react";
import {
  Activity, ArrowDownToLine, ArrowRight, ArrowUpRight, ArrowUpFromLine, Bell, Blocks, ChevronRight,
  Coins, Cpu, Database, FileDiff, Folder, HardDrive, MemoryStick, Server, type LucideIcon,
} from "lucide-react";
import { useResource } from "../api";
import { useRollingNumber } from "../components/RollingNumber";
import { EmptyState, LoadState, PageHeader, RefreshButton, fmtBytes, fmtNum } from "../components/ui";
import { EventList } from "../components/EventList";
import type { DiscordStatus, SnapshotStats, TrackEvent, UnitStatus } from "../types";
import { ActivityChart, AgentHeatmap, Gauge, compact, periodLabel, type Bucket } from "./OverviewCharts";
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
  top_models: { model: string; provider: string; calls: number; tokens: number }[];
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
  return <div className="metrics" role="group" aria-label="Chart metric">
    {metrics.map(([key, label, field, Icon], i) => {
      const count = data.period_totals[field];
      const prior = data.previous_activity_series.reduce((sum, h) => sum + h[key], 0);
      return <MetricCard key={key} metricKey={key} label={label} count={count} prior={prior}
        days={data.days} Icon={Icon} selected={i === index} onSelect={() => select(i)} />;
    })}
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

function Health({ data, username, hostLabel }: { data: OverviewData; username?: string; hostLabel?: string }) {
  const services = data.units_summary;
  const active = services.total ? 100 * services.active / services.total : null;
  const rolledActive = useRollingNumber(active ?? 0, 580, active != null);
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
    <a href="#gateways" className="card health-card">
      <h2>Service health</h2>
      <span className="dim">Active services</span>
      <div className="service-arc">
        <Gauge filled={active ?? 0} />
        <Server size={18} aria-hidden="true" />
      </div>
      <div className="health-value">
        <span aria-hidden="true">0%</span>
        <div><strong>{active == null ? "–" : Math.round(rolledActive) + "%"}</strong>
          <span>{services.total ? `${services.active} of ${services.total} active` : "No services"}</span>
        </div>
        <span aria-hidden="true">100%</span>
      </div>
    </a>
    <HostTelemetry data={data.host_telemetry} />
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
    <AgentHeatmap key={data.days} values={data.heatmap.agents}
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

function Reports({ data }: { data: OverviewData }) {
  const { units_summary, period_totals: totals, days } = data;
  const tokens = totals.input_tokens + (totals.cached_input_tokens ?? 0) + totals.output_tokens;
  const units = [...units_summary.units].sort((a, b) => Number(a.active_state === "active") - Number(b.active_state === "active"));
  return <div className="reports">
    <section className="card">
      <div className="card-header"><h2>Active projects</h2><a className="text-link" href="#files">View files <ChevronRight size={14} /></a></div>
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
    <section className="card">
      <div className="card-header"><h2>Model activity</h2><a className="text-link" href="#agents">View usage <ChevronRight size={14} /></a></div>
      {data.top_models.length ? <div className="table-wrap">
        <table className="responsive">
          <thead><tr><th>Model</th><th className="num">Events</th><th className="num">Tokens</th><th>Token share</th></tr></thead>
          <tbody>{data.top_models.map(m => <tr key={m.model + "/" + m.provider}>
            <td data-label="Model"><div>{m.model}<small>{m.provider}</small></div></td>
            <td data-label="Events" className="num">{fmtNum(m.calls)}</td>
            <td data-label="Tokens" className="num">{fmtNum(m.tokens)}</td>
            <td data-label="Token share"><Share amount={m.tokens} total={tokens} /></td>
          </tr>)}</tbody>
        </table>
      </div> : <EmptyState title={`No model activity in the last ${periodLabel(days)}`} />}
      <p className="resource-note">
        {fmtNum(totals.input_tokens)} input · {fmtNum(totals.cached_input_tokens)} cached · {fmtNum(totals.output_tokens)} output · ${totals.cost_usd.toFixed(2)} est.
      </p>
    </section>
    <section className="card">
      <div className="card-header"><h2>Services</h2>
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
  const { data, loading, error, reload } = useResource<OverviewData>(`/api/overview?days=${days}`, 15000);
  const [index, select] = useState(0);
  const [metric, label] = metrics[index];
  return <>
    <div className="dashboard-header">
      <PageHeader title="Overview" actions={<>
        <div className="overview-period" role="group" aria-label="Reporting period">
          {[1, 7, 30].map(period => (
            <button key={period} type="button" className={`btn${days === period ? " btn-primary" : ""}`}
              aria-pressed={days === period} onClick={() => setDays(period)}>
              {period === 1 ? "24h" : period + "d"}
            </button>
          ))}
        </div>
        <RefreshButton loading={loading} onClick={reload} />
      </>} />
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
