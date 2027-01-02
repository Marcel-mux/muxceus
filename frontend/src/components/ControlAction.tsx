import { useState } from "react";
import { apiFetch, errorMessage } from "../api";
import type { ProcessRecord, UnitStatus } from "../types";
import { ConfirmModal, EmptyState, Modal, fmtBytes } from "./ui";

export type Action =
  | { kind: "restart"; unit: UnitStatus }
  | { kind: "kill"; process: ProcessRecord }
  | { kind: "ban" | "unban"; ip: string; jail: string };

function describe(action: Action) {
  switch (action.kind) {
    case "restart":
      return {
        title: `Restart ${action.unit.unit}?`,
        description: `Restarting this ${action.unit.scope} service may interrupt active requests. The restart attempt will appear in the audit log.`,
        confirmLabel: "Restart service",
        url: `/api/controls/units/${encodeURIComponent(action.unit.unit)}/restart`,
        options: { method: "POST" },
      };
    case "kill":
      return {
        title: `Stop ${action.process.comm} (PID ${action.process.pid})?`,
        description: "SIGTERM asks this process to exit. In-progress work may be lost. The request will appear in the audit log.",
        confirmLabel: "Send SIGTERM",
        url: `/api/controls/processes/${action.process.pid}/kill`,
        options: { method: "POST", body: JSON.stringify({ signal: "SIGTERM" }) },
      };
    case "ban":
    case "unban": {
      const ban = action.kind === "ban";
      return {
        title: `${ban ? "Ban" : "Unban"} ${action.ip}?`,
        description: ban
          ? `Fail2ban will block SSH access from this address in the ${action.jail} jail. The attempt will appear in the audit log.`
          : `Fail2ban will remove this address from the ${action.jail} ban list. The attempt will appear in the audit log.`,
        confirmLabel: ban ? "Ban IP" : "Unban IP",
        url: "/api/controls/bans",
        options: {
          method: ban ? "POST" : "DELETE",
          body: JSON.stringify({ ip: action.ip, jail: action.jail }),
        },
      };
    }
  }
}

export function ControlAction({ action, onClose, onResult }: {
  action: Action;
  onClose: () => void;
  onResult: (ok: boolean) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; detail: string } | null>(null);
  const { url, options, ...confirmation } = describe(action);

  async function submit() {
    if (busy) return;
    setBusy(true);
    let outcome;
    try {
      const response = await apiFetch<{ ok?: boolean; detail: string }>(url, options);
      outcome = { ok: response.ok !== false, detail: response.detail };
    } catch (error) {
      outcome = { ok: false, detail: errorMessage(error) };
    } finally {
      setBusy(false);
    }
    setResult(outcome);
    onResult(outcome.ok);
  }

  if (result) {
    return (
      <Modal
        title={result.ok ? "Request completed" : "Request not confirmed"}
        onClose={onClose}
        footer={<button className="btn" onClick={onClose}>{result.ok ? "Done" : "Close"}</button>}
      >
        <div role={result.ok ? "status" : "alert"} className={result.ok ? "" : "alert alert-error"}>
          {result.detail}
        </div>
        {!result.ok && <p className="muted">Check the audit log before retrying.</p>}
      </Modal>
    );
  }

  return (
    <ConfirmModal
      open
      {...confirmation}
      danger={action.kind !== "unban"}
      busy={busy}
      onConfirm={submit}
      onCancel={onClose}
    />
  );
}

function serviceKind(unit: string): "gateway" | "proxy" | "service" {
  const name = unit.toLowerCase();
  if (/(?:^|[-_.])(router|proxy)(?:$|[-_.])|\d+router/.test(name)) return "proxy";
  if (/(?:^|[-_.])(gateway|bot)(?:$|[-_.])/.test(name)) return "gateway";
  return "service";
}

function ServiceStatus({ state }: { state: string }) {
  const tone = state === "active" ? "emerald" : state === "failed" || state === "error" ? "rose" : "slate";
  return <span className={`badge badge-${tone}`}>{state}</span>;
}

export function ServiceTable({ units, showChecks = false, onRestart, disabled }: {
  units: UnitStatus[];
  showChecks?: boolean;
  onRestart: (unit: UnitStatus) => void;
  disabled: boolean;
}) {
  const title = showChecks ? "Managed services" : "Restartable services";
  const active = units.filter((unit) => unit.active_state === "active").length;
  return (
    <section className="card">
      <div className="card-header">
        <h2>{title}</h2>
        {units.length > 0 && <span className="muted">{active} of {units.length} active</span>}
      </div>
      {units.length === 0 ? (
        <EmptyState title="No services configured" detail="Check the list of managed units on the host." />
      ) : (
        <div className="table-wrap">
          <table className="responsive service-table" aria-label={title}>
            <thead>
              <tr>
                <th>Service</th><th>State</th>
                {showChecks && <><th>Port check</th><th>Memory</th></>}
                <th>PID</th><th>Action</th>
              </tr>
            </thead>
            <tbody>
              {units.map((unit) => (
                <tr key={unit.unit}>
                  <td data-label="Service">
                    <div>
                      <span className="mono">{unit.unit}</span>
                      <div className="muted">{showChecks ? `${unit.scope} · ${serviceKind(unit.unit)}` : unit.scope}</div>
                    </div>
                  </td>
                  <td data-label="State">
                    <div>
                      <ServiceStatus state={unit.active_state} />
                      {showChecks && unit.sub_state && unit.sub_state !== unit.active_state && (
                        <div className="muted service-substate">{unit.sub_state}</div>
                      )}
                    </div>
                  </td>
                  {showChecks && (
                    <>
                      <td data-label="Port check">
                        {unit.listen_port == null ? <span className="muted">No sample</span> : (
                          <div>
                            <span className="mono">{unit.listen_port}</span>{" "}
                            {unit.port_open ? "open" : <span className="badge badge-rose">closed</span>}
                            {unit.port_open && unit.latency_ms != null && <div className="muted">{unit.latency_ms} ms</div>}
                          </div>
                        )}
                      </td>
                      <td data-label="Memory" className="mono nowrap">{unit.mem_bytes ? fmtBytes(unit.mem_bytes) : "N/A"}</td>
                    </>
                  )}
                  <td data-label="PID" className="mono muted">{unit.pid || "N/A"}</td>
                  <td data-label="Action">
                    {unit.allowlisted === false ? <span className="muted">Protected</span> : (
                      <button
                        className="btn btn-sm"
                        aria-label={`Restart ${unit.unit}`}
                        disabled={disabled}
                        onClick={() => onRestart(unit)}
                      >
                        Restart
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
