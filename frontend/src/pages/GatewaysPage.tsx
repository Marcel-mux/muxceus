import { useState } from "react";
import { useResource } from "../api";
import { ControlAction, ServiceTable } from "../components/ControlAction";
import { EmptyState, LoadState, PageHeader, RefreshButton, SeverityBadge, fmtTime } from "../components/ui";
import type { TrackEvent, UnitStatus } from "../types";
import "./operations.css";

export function GatewaysPage() {
  const [pending, setPending] = useState<UnitStatus | null>(null);
  const { data, loading, error, reload } = useResource<{ gateways: UnitStatus[]; events: TrackEvent[] }>(
    "/api/gateways", 15_000
  );

  return (
    <>
      <PageHeader
        title="Gateways"
        subtitle="Service status and port checks refresh every 15 seconds."
        actions={<RefreshButton loading={loading} onClick={reload} />}
      />
      <LoadState label="gateways" loading={loading && !data} error={error} retry={reload} />
      {data && (
        <>
          <ServiceTable units={data.gateways} showChecks onRestart={setPending} disabled={Boolean(error)} />
          <section className="card">
            <div className="card-header"><h2>Recent gateway events</h2></div>
            {data.events.length === 0 ? (
              <EmptyState title="No gateway events yet" detail="New gateway activity will appear here automatically." />
            ) : (
              <div className="table-wrap">
                <table className="responsive network-events" aria-label="Recent gateway events">
                  <thead>
                    <tr><th>Time</th><th>Gateway</th><th>Severity</th><th>Summary</th></tr>
                  </thead>
                  <tbody>
                    {data.events.map((ev) => (
                      <tr key={ev.id}>
                        <td data-label="Time" className="mono muted">{fmtTime(ev.ts)}</td>
                        <td data-label="Gateway" className="mono"><div className="event-source">{ev.gateway || ev.source}</div></td>
                        <td data-label="Severity"><SeverityBadge severity={ev.severity} /></td>
                        <td data-label="Summary">{ev.summary}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}
      {pending && <ControlAction action={{ kind: "restart", unit: pending }} onClose={() => setPending(null)} onResult={reload} />}
    </>
  );
}
