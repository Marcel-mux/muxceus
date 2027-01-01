import { useState } from "react";
import { useResource } from "../api";
import { EventList } from "../components/EventList";
import { EmptyState, LoadState, PageHeader, RefreshButton, fmtNum, fmtTime } from "../components/ui";
import type { TrackEvent } from "../types";

interface Usage {
  input_tokens: number | null;
  cached_input_tokens?: number | null;
  output_tokens: number | null;
  cost_usd: number | null;
}
interface GatewayRow extends Usage {
  gateway: string;
  runs: number;
  errors: number;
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
  by_agent: (Usage & { agent: string; runs: number; errors: number })[];
  by_gateway?: GatewayRow[];
  by_model: (Usage & { provider: string; model: string; gateway: string; calls: number; last_used: string })[];
  recent_runs: TrackEvent[];
  usage_meta?: UsageMeta;
}

function fmtUsed(value: string) {
  return /^\d{4}-\d{2}-\d{2}$/.test(value) ? value : fmtTime(value);
}

function UsageColumns({ row }: { row: Usage }) {
  return <>
    <td className="num" data-label="Input tokens">{row.input_tokens == null ? "–" : fmtNum(row.input_tokens)}</td>
    <td className="num" data-label="Cached tokens">{row.cached_input_tokens == null ? "–" : fmtNum(row.cached_input_tokens)}</td>
    <td className="num" data-label="Output tokens">{row.output_tokens == null ? "–" : fmtNum(row.output_tokens)}</td>
    <td className="num" data-label="Est. cost">{row.cost_usd == null ? "–" : `$${row.cost_usd.toFixed(4)}`}</td>
  </>;
}

function UsageHeaders() {
  return <><th className="num">Input tokens</th><th className="num">Cached tokens</th><th className="num">Output tokens</th><th className="num">Est. cost</th></>;
}

export function AgentsModelsPage() {
  const [days, setDays] = useState(7);
  const { data, loading, error, reload } = useResource<Data>(`/api/agents-models?days=${days}`);
  const noActivity = <EmptyState title="No activity in this period" detail="Try a longer period or refresh after the next event." />;
  return (
    <>
      <PageHeader title="Agents & models" subtitle="Input excludes cached reads. Antigravity and Codex totals use T3 Code's daily usage summary when available."
        actions={<>
          <div className="actions" role="group" aria-label="Reporting period">
            {[1, 7, 30].map(d => (
              <button key={d} className={`btn${days === d ? " btn-primary" : ""}`}
                aria-pressed={days === d} onClick={() => setDays(d)}>{d === 1 ? "24h" : d + "d"}</button>
            ))}
          </div>
          <RefreshButton loading={loading} onClick={reload} />
        </>} />
      <LoadState label="agent activity" loading={loading && !data} error={error} retry={reload} />
      {data && <>
        <section className="card">
          <div className="card-header"><h2>Usage by agent</h2><span className="muted">Last {data.days === 1 ? "24 hours" : data.days + " days"}{data.usage_meta?.t3_summary_read_at ? ` · summary ${fmtTime(data.usage_meta.t3_summary_read_at)}` : ""}</span></div>
          {data.by_agent.length ? <div className="table-wrap">
            <table className="responsive">
              <thead><tr><th>Agent</th><th className="num">Events</th><th className="num">Alerts</th><UsageHeaders /></tr></thead>
              <tbody>{data.by_agent.map(a => (
                <tr key={a.agent}>
                  <td data-label="Agent">{a.agent}</td>
                  <td className="num" data-label="Events">{fmtNum(a.runs)}</td>
                  <td className="num" data-label="Alerts">{a.errors ? <span className="badge badge-amber">{fmtNum(a.errors)}</span> : "0"}</td>
                  <UsageColumns row={a} />
                </tr>
              ))}</tbody>
            </table>
          </div> : noActivity}
        </section>
        {data.by_gateway && data.by_gateway.length > 0 && (
          <section className="card">
            <div className="card-header"><h2>By gateway</h2><span className="muted">T3 Code reported as antigravity-t3 &amp; codex-t3</span></div>
            <div className="table-wrap">
              <table className="responsive">
                <thead><tr><th>Gateway</th><th className="num">Events</th><th className="num">Alerts</th><UsageHeaders /></tr></thead>
                <tbody>{data.by_gateway.map(g => (
                  <tr key={g.gateway}>
                    <td data-label="Gateway">{g.gateway}</td>
                    <td className="num" data-label="Events">{fmtNum(g.runs)}</td>
                    <td className="num" data-label="Alerts">{g.errors ? <span className="badge badge-amber">{fmtNum(g.errors)}</span> : "0"}</td>
                    <UsageColumns row={g} />
                  </tr>
                ))}</tbody>
              </table>
            </div>
            {data.usage_meta?.codex_gateway_split === false && (
              <p className="resource-note">Codex token and cost totals are combined across codex-* gateways because T3 Code's scan cache is unavailable.</p>
            )}
          </section>
        )}
        <section className="card">
          <div className="card-header"><h2>Models and providers</h2></div>
          {data.by_model.length ? <div className="table-wrap">
            <table className="responsive">
              <thead><tr><th>Model</th><th>Gateway</th><th className="num">Events</th><UsageHeaders /><th>Last used</th></tr></thead>
              <tbody>{data.by_model.map(m => (
                <tr key={[m.provider, m.model, m.gateway].join("/")}>
                  <td data-label="Model"><div>{m.model}<small>{m.provider}</small></div></td>
                  <td data-label="Gateway">{m.gateway}</td>
                  <td className="num" data-label="Events">{fmtNum(m.calls)}</td>
                  <UsageColumns row={m} />
                  <td data-label="Last used" className="muted">{fmtUsed(m.last_used)}</td>
                </tr>
              ))}</tbody>
            </table>
          </div> : noActivity}
        </section>
        <section className="card">
          <div className="card-header"><h2>Recent activity</h2></div>
          <EventList events={data.recent_runs} models />
        </section>
      </>}
    </>
  );
}
