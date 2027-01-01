import { useEffect, useRef, useState } from "react";
import { Search } from "lucide-react";
import { useResource } from "../api";
import { EventList } from "../components/EventList";
import { LoadState, PageHeader, RefreshButton } from "../components/ui";
import type { TrackEvent } from "../types";

const baseSources = [
  "9router", "antigravity", "codex", "control-panel", "fail2ban",
  "fs-watcher", "hermes", "muxceus", "ssh", "t3code", "tailscale",
];
const categories = ["agent", "model", "gateway", "file", "network", "security", "control"];
const levels = ["critical", "warning", "info", "debug"];
const defaults = { q: "", source: "", category: "", severity: "", project: "", hideNoise: true };

export function LiveFeedPage({ liveEvents, streamConnected, initialProject = "" }: {
  liveEvents: TrackEvent[]; streamConnected: boolean; initialProject?: string;
}) {
  const [draft, setDraft] = useState("");
  const [filters, setFilters] = useState({ ...defaults, project: initialProject });
  const { q, source, category, severity, project, hideNoise } = filters;
  const params = new URLSearchParams({ limit: "120", hide_noise: String(hideNoise) });
  for (const [key, value] of Object.entries({ q, source, category, severity, project })) {
    if (value) params.set(key, value);
  }

  const { data, error, loading, reload } = useResource<{ events: TrackEvent[] }>(`/api/events?${params}`);
  const wasConnected = useRef(streamConnected);
  useEffect(() => {
    if (streamConnected && !wasConnected.current && !q) reload();
    wasConnected.current = streamConnected;
  }, [streamConnected, reload, q]);

  const events = new Map(data?.events.map(event => [event.id, event]));
  if (!q) {
    for (const ev of liveEvents) {
      if (events.has(ev.id) || (hideNoise && ev.action === "ssh_healthcheck") ||
          (source && ev.source !== source) || (category && ev.category !== category) ||
          (severity && ev.severity !== severity) || (project && ev.project !== project)) continue;
      events.set(ev.id, ev);
    }
  }
  const rows = [...events.values()].sort((a, b) => b.ts_ms - a.ts_ms || b.id - a.id).slice(0, 120);
  const sources = [...new Set([...baseSources, ...rows.map(ev => ev.source), ...(source ? [source] : [])])].sort();
  const filtered = Boolean(q || source || category || severity || project);

  function search() {
    if (draft.trim() === q) reload();
    else setFilters({ ...filters, q: draft.trim() });
  }

  function selectField(name: "source" | "category" | "severity", label: string, values: string[]) {
    return <div className="field">
      <label htmlFor={name}>{label}</label>
      <select id={name} className="select" value={filters[name]}
        onChange={e => setFilters({ ...filters, [name]: e.target.value, q: draft.trim() })}>
        <option value="">All</option>
        {values.map(value => <option key={value} value={value}>{value}</option>)}
      </select>
    </div>;
  }

  return (
    <>
      <PageHeader title="Live feed" subtitle={q ? "Search results are paused. Clear the search to resume live updates."
        : streamConnected ? "New events appear automatically." : "Reconnecting to the event stream. Refresh to check for updates."}
        actions={<RefreshButton loading={loading} onClick={search} />} />
      <section className="card" aria-label="Event filters">
        <form className="filters" onSubmit={e => { e.preventDefault(); search(); }}>
          <div className="field">
            <label htmlFor="search">Search events</label>
            <input className="input" id="search" type="search" value={draft} placeholder="Model, file, IP or project"
              onChange={e => {
                setDraft(e.target.value);
                if (!e.target.value) setFilters({ ...filters, q: "" });
              }} />
          </div>
          {selectField("source", "Source", sources)}
          {selectField("category", "Category", categories)}
          {selectField("severity", "Severity", levels)}
          <button className="btn btn-primary" type="submit"><Search size={16} aria-hidden="true" />Search</button>
        </form>
        <div className="filter-foot">
          <label className="check">
            <input type="checkbox" checked={hideNoise} onChange={e => setFilters({ ...filters, hideNoise: e.target.checked })} />
            Hide SSH health checks
          </label>
          {project && <span className="badge badge-slate">Project: {project}</span>}
          <button className="btn btn-sm" disabled={!filtered && !draft && hideNoise}
            onClick={() => { setDraft(""); setFilters(defaults); }}>Clear filters</button>
        </div>
      </section>
      <LoadState label="events" loading={loading && !data} error={error} retry={reload} />
      {data && <section className="card">
        <div className="card-header">
          <h2>{q ? `Results for “${q}”` : "Latest events"}</h2>
          <span className="muted">{rows.length} {rows.length === 1 ? "event" : "events"}</span>
        </div>
        <EventList events={rows} filtered={filtered || hideNoise} />
      </section>}
    </>
  );
}
