import { useEffect, useRef, useState } from "react";
import { Search, SlidersHorizontal } from "lucide-react";
import { useResource } from "../api";
import { displayName } from "../components/eventPresentation";
import { EventList } from "../components/EventList";
import { LoadState, PageHeader, RefreshButton } from "../components/ui";
import type { TrackEvent } from "../types";

const baseSources = [
  "9router", "antigravity", "ceus", "codex", "control-panel", "fail2ban",
  "fs-watcher", "hermes", "muxceus", "ssh", "t3code", "tailscale",
];
const categories = new Map(Object.entries({
  agent_model: "Agents & models", agent: "Agent updates", model: "Model requests",
  gateway: "Service logs", file_changes: "File changes", network: "Network", security: "Security", control: "Control actions",
}));
const levels = ["critical", "warning", "info", "debug"];
const defaults = { q: "", source: "", category: "", severity: "", project: "", hideNoise: true };

function latestEvents(previous: TrackEvent[], incoming: TrackEvent[]) {
  const events = new Map([...previous, ...incoming].map(ev => [ev.id, ev]));
  return [...events.values()].sort((a, b) => b.ts_ms - a.ts_ms || b.id - a.id).slice(0, 120);
}

export function LiveFeedPage({ liveEvents, streamConnected, initialProject = "" }: {
  liveEvents: TrackEvent[]; streamConnected: boolean; initialProject?: string;
}) {
  const [expanded, setExpanded] = useState(false);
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

  // The shared stream keeps the latest 120 events of every kind. A burst of unrelated
  // changes must not evict matching rows from the open feed before the next fetch.
  const [matches, setMatches] = useState<TrackEvent[]>([]);
  useEffect(() => {
    setMatches([]);
  }, [filters]);
  useEffect(() => {
    if (q) return;
    const incoming = liveEvents.filter(ev => {
      if ((hideNoise && ev.action === "ssh_healthcheck") || (source && ev.source !== source) ||
          (severity && ev.severity !== severity) || (project && ev.project !== project)) return false;
      if (category === "agent_model") return ev.category === "agent" || ev.category === "model";
      if (category === "file_changes") return ev.category === "file" ||
        (ev.source === "fs-watcher" && ev.category === "security" && ev.file_path != null);
      return !category || ev.category === category;
    });
    if (incoming.length) setMatches(previous => latestEvents(previous, incoming));
  }, [liveEvents, filters, q, hideNoise, source, category, severity, project]);
  const rows = latestEvents(matches, data?.events ?? []);
  const sources = [...new Set([...baseSources, ...rows.map(ev => ev.source), ...(source ? [source] : [])])].sort();
  const filtered = Boolean(q || source || category || severity || project);

  const extraFilters = [source, category !== "agent_model" && category, severity, !hideNoise].filter(Boolean).length;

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
        {values.map(value => <option key={value} value={value}>
          {name === "category" ? categories.get(value) : name === "source" ? displayName(value) : value}
        </option>)}
      </select>
    </div>;
  }

  return (
    <>
      <PageHeader title="Live feed" subtitle={q ? "Search results are paused. Clear the search to resume live updates."
        : streamConnected ? "New events appear automatically." : "Reconnecting to the event stream. Refresh to check for updates."}
        actions={<RefreshButton loading={loading} onClick={search} />} />
      <section className="card feed-filters" data-expanded={expanded} aria-label="Event filters">
        <form className="filters" onSubmit={e => { e.preventDefault(); search(); }}>
          <div className="field">
            <label htmlFor="search">Search events</label>
            <input className="input" id="search" type="search" value={draft} placeholder="Model, file or agent"
              onChange={e => {
                setDraft(e.target.value);
                if (!e.target.value) setFilters({ ...filters, q: "" });
              }} />
          </div>
          {selectField("source", "Source", sources)}
          {selectField("category", "Category", [...categories.keys()])}
          {selectField("severity", "Severity", levels)}
          <button className="btn btn-primary" type="submit"><Search size={16} aria-hidden="true" />Search</button>
        </form>
        <div className="filter-foot">
          <button className="btn btn-sm feed-toggle" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
            <SlidersHorizontal size={15} aria-hidden="true" /> Filters{extraFilters ? ` (${extraFilters})` : ""}
          </button>
          <label className="check">
            <input type="checkbox" checked={hideNoise} onChange={e => setFilters({ ...filters, hideNoise: e.target.checked })} />
            Hide SSH health checks
          </label>
          <button type="button" className={category === "agent_model" ? "btn btn-sm btn-primary" : "btn btn-sm"} aria-pressed={category === "agent_model"}
            onClick={() => setFilters({ ...filters, category: category === "agent_model" ? "" : "agent_model" })}>
            Agents &amp; models only
          </button>
          {project && <span className="badge badge-slate">Project: {project}</span>}
          <button className="btn btn-sm feed-clear" disabled={!filtered && !draft && hideNoise}
            onClick={() => { setDraft(""); setFilters(defaults); }}>Clear filters</button>
        </div>
      </section>
      <LoadState label="events" loading={loading && !data} error={error} retry={reload} />
      {data && <section className="card">
        <div className="card-header">
          <div>
            <h2>{q ? `Results for “${q}”` : "Latest events"}</h2>
            <span className="muted">The agent runs the task. Gateway shows the access channel. Source is the system that logged it.</span>
          </div>
          <span className="muted">{rows.length} {rows.length === 1 ? "event" : "events"}</span>
        </div>
        <EventList events={rows} filtered={filtered || hideNoise} />
      </section>}
    </>
  );
}
