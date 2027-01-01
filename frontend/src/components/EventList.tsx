import { useState } from "react";
import {
  Activity, Blocks, ChevronRight, Cpu, FileDiff, Network, Server, Shield,
  SquareTerminal, TriangleAlert, type LucideIcon,
} from "lucide-react";
import { EmptyState, Modal, SeverityBadge, fmtTime } from "./ui";
import type { TrackEvent } from "../types";
import "./events.css";

function eventJson({ details_json, ...event }: TrackEvent) {
  let details: unknown = details_json;
  if (details_json) {
    try { details = JSON.parse(details_json); } catch { /* Some sources send plain text. */ }
  }
  return JSON.stringify(details == null ? event : { ...event, details }, null, 2);
}

const categoryIcons = new Map<string, LucideIcon>([
  ["agent", Blocks], ["model", Cpu], ["file", FileDiff], ["gateway", Server],
  ["network", Network], ["security", Shield], ["control", SquareTerminal],
]);

function TimelineEntry({ event }: { event: TrackEvent }) {
  const alert = event.severity === "warning" || event.severity === "critical";
  const Icon = alert ? TriangleAlert : categoryIcons.get(event.category) ?? Activity;
  return <>
    <Icon size={16} aria-hidden="true" data-category={event.category} data-severity={event.severity} />
    <span className="timeline-copy">
      <span className="sr-only">{event.severity} </span>
      <span className="timeline-summary" title={event.summary}>{event.summary}</span>
      <span className="timeline-meta">
        <span>{event.source}</span>
        <time dateTime={event.ts}>{fmtTime(event.ts)}</time>
      </span>
    </span>
  </>;
}

export function EventList({ events, filtered, models, timeline }: {
  events: TrackEvent[]; filtered?: boolean; models?: boolean; timeline?: boolean;
}) {
  const [selected, setSelected] = useState<TrackEvent | null>(null);
  if (!events.length) return <EmptyState
    title={filtered ? "No matching events" : "No events in this period"}
    detail={filtered ? "Clear a filter or try a different search." : "Events will appear here once activity is recorded."} />;
  return (
    <>
      <ul className={timeline ? "event-list event-timeline" : "event-list"}>
        {events.map(ev => (
          <li key={ev.id}>
            <button className="event-row" onClick={() => setSelected(ev)} aria-haspopup="dialog">
              {timeline ? <TimelineEntry event={ev} /> : <>
                <time className="mono event-time" dateTime={ev.ts}>{fmtTime(ev.ts)}</time>
                <span className="event-source">
                  {ev.source}
                  <small>{models ? [ev.provider, ev.model].filter(Boolean).join(" / ") : ev.action}</small>
                </span>
                <SeverityBadge severity={ev.severity} />
                <span className="event-summary">
                  {ev.summary}
                  <small>{[ev.device_name || ev.actor, ev.project || ev.device_ip, !models && ev.model].filter(Boolean).join(" · ")}</small>
                </span>
                <ChevronRight size={16} aria-hidden="true" />
              </>}
            </button>
          </li>
        ))}
      </ul>
      {selected && <Modal title={`Event #${selected.id} · ${selected.source}`} onClose={() => setSelected(null)}>
        <div className="actions"><SeverityBadge severity={selected.severity} />
          <span className="muted">{fmtTime(selected.ts)}</span>
          {selected.confidence && <span className="muted">Attribution · {selected.confidence}</span>}
        </div>
        <p>{selected.summary}</p>
        <pre className="event-json" tabIndex={0} role="region" aria-label="Event data">{eventJson(selected)}</pre>
      </Modal>}
    </>
  );
}
