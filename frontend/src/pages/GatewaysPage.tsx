import { useState } from "react";
import { useResource } from "../api";
import { ControlAction, ServiceTable } from "../components/ControlAction";
import { EventList } from "../components/EventList";
import { EmptyState, LoadState, PageHeader, RefreshButton } from "../components/ui";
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
        title="Services"
        subtitle="Gateways, proxies, and daemon services. Status and port checks refresh every 15 seconds."
        actions={<RefreshButton loading={loading} onClick={reload} />}
      />
      <LoadState label="services" loading={loading && !data} error={error} retry={reload} />
      {data && (
        <>
          <ServiceTable units={data.gateways} showChecks onRestart={setPending} disabled={Boolean(error)} />
          <section className="card">
            <div className="card-header"><h2>Recent service events</h2></div>
            {data.events.length === 0 ? (
              <EmptyState title="No service events yet" detail="New service, gateway, and proxy activity will appear here automatically." />
            ) : (
              <EventList events={data.events} />
            )}
          </section>
        </>
      )}
      {pending && <ControlAction action={{ kind: "restart", unit: pending }} onClose={() => setPending(null)} onResult={reload} />}
    </>
  );
}
