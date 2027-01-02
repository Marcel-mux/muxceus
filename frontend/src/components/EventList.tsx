import { useState } from "react";
import {
  Activity, Blocks, ChevronRight, Cpu, FileDiff, Network, Server, Shield,
  SquareTerminal, TriangleAlert, type LucideIcon,
} from "lucide-react";
import { EmptyState, Modal, SeverityBadge, fmtTime } from "./ui";
import { eventJson, presentEvent } from "./eventPresentation";
import type { TrackEvent } from "../types";
import "./events.css";

const categoryIcons = new Map<string, LucideIcon>([
  ["agent", Blocks], ["model", Cpu], ["file", FileDiff], ["gateway", Server],
  ["network", Network], ["security", Shield], ["control", SquareTerminal],
]);

function EventEntry({ event, timeline }: { event: TrackEvent; timeline?: boolean }) {
  const alert = event.severity === "warning" || event.severity === "critical";
  const Icon = alert ? TriangleAlert : categoryIcons.get(event.category) ?? Activity;
  const { action, subject, facts } = presentEvent(event);
  const icon = <Icon className="event-icon" size={16} aria-hidden="true" data-category={event.category} data-severity={event.severity} />;
  const time = <time dateTime={event.ts}>{fmtTime(event.ts)}</time>;
  const labels = facts.map(([label, value]) =>
    <span className="event-fact" key={label}><span>{label}</span> {value}</span>);
  if (timeline) return <>
    {icon}
    <span className="timeline-copy">
      <span className="sr-only">{event.severity} </span>
      <span className="timeline-summary" title={subject}>{action} · {subject}</span>
      <span className="timeline-meta">{time}</span>
      <span className="event-facts">{labels}</span>
    </span>
  </>;
  return <>
    <span className="event-symbol">{icon}</span>
    <span className="event-copy">
      <span className="event-heading"><strong>{action}</strong><span title={subject}>{subject}</span></span>
      <span className="event-facts">{labels}</span>
    </span>
    <span className="event-stamp">{time}<SeverityBadge severity={event.severity} /></span>
    <ChevronRight size={16} aria-hidden="true" className="event-arrow" />
  </>;
}

function EventDialog({ event, close }: { event: TrackEvent; close: () => void }) {
  const { action, subject, context } = presentEvent(event);
  return <Modal title={`Event #${event.id} · ${event.source}`} onClose={close}>
    <div className="actions">
      <SeverityBadge severity={event.severity} />
      <span className="muted">{fmtTime(event.ts)}</span>
    </div>
    <div><h3>{action}</h3><p>{subject}</p></div>
    <dl className="event-details">
      {context.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
    </dl>
    {(event.confidence === "inferred" || (event.source === "fs-watcher" && event.confidence === "exact")) && <p>Attribution is based on nearby activity. The actual author is unconfirmed.</p>}
    <details className="event-raw">
      <summary>Raw event data</summary>
      <pre className="event-json" tabIndex={0} role="region" aria-label="Event data">{eventJson(event)}</pre>
    </details>
  </Modal>;
}

export function EventList({ events, filtered, timeline }: {
  events: TrackEvent[]; filtered?: boolean; timeline?: boolean;
}) {
  const [selected, setSelected] = useState<TrackEvent | null>(null);
  if (!events.length) return <EmptyState
    title={filtered ? "No matching events" : "No events in this period"}
    detail={filtered ? "Clear a filter or try a different search." : "Events will appear here once activity is recorded."} />;
  return <>
    <ul className={timeline ? "event-list event-timeline" : "event-list"}>
      {events.map(ev => (
        <li key={ev.id}>
          <button className="event-row" onClick={() => setSelected(ev)} aria-haspopup="dialog">
            <EventEntry event={ev} timeline={timeline} />
          </button>
        </li>
      ))}
    </ul>
    {selected && <EventDialog event={selected} close={() => setSelected(null)} />}
  </>;
}
