import { useState } from "react";
import { useResource } from "../api";
import { ControlAction, ServiceTable, type Action } from "../components/ControlAction";
import { useTabIndicator } from "../components/TabIndicator";
import { EmptyState, LoadState, PageHeader, RefreshButton, fmtBytes, fmtTime } from "../components/ui";
import type { AuditRecord, Fail2banStatus, ProcessRecord, UnitStatus } from "../types";
import "./operations.css";

const sections = ["Services", "IP bans", "Processes", "Audit log"] as const;
type RequestAction = (action: Action) => void;

export function ControlPanelPage() {
  const [section, setSection] = useState<(typeof sections)[number]>("Services");
  const { containerRef: sectionRef, indicatorRef: sectionIndicatorRef } = useTabIndicator<HTMLDivElement>(section, 'button[aria-pressed="true"]');
  const [pending, setPending] = useState<Action | null>(null);
  const [banInput, setBanInput] = useState("");
  const services = useResource<{ units: UnitStatus[] }>("/api/controls/units");
  const processes = useResource<{ processes: ProcessRecord[] }>("/api/controls/processes");
  const bans = useResource<Fail2banStatus>("/api/controls/bans");
  const audit = useResource<{ audit: AuditRecord[] }>("/api/controls/audit");
  const resources = { Services: services, "IP bans": bans, Processes: processes, "Audit log": audit };
  const current = resources[section];

  function refresh() {
    for (const resource of Object.values(resources)) resource.reload();
  }

  function onResult(ok: boolean) {
    if (ok && pending?.kind === "ban") setBanInput("");
    current.reload();
    audit.reload();
  }

  return (
    <>
      <PageHeader
        title="Control panel"
        subtitle="Each action requires confirmation and is recorded in the audit log."
        actions={<RefreshButton loading={Object.values(resources).some((r) => r.loading)} onClick={refresh} />}
      />
      <div className="segmented-tabs control-sections" role="group" aria-label="Control panel sections" ref={sectionRef}>
        <span className="tab-indicator control-indicator" aria-hidden="true" ref={sectionIndicatorRef} />
        {sections.map((name) => (
          <button
            key={name}
            type="button"
            className="btn"
            aria-pressed={section === name}
            onClick={() => setSection(name)}
          >
            {name}
          </button>
        ))}
      </div>
      <LoadState
        label={section === "IP bans" ? section : section.toLowerCase()}
        loading={current.loading && !current.data}
        error={current.error}
        retry={current.reload}
      />
      {section === "Services" && services.data && (
        <ServiceTable
          units={services.data.units}
          onRestart={(unit) => setPending({ kind: "restart", unit })}
          disabled={services.loading || Boolean(services.error)}
        />
      )}
      {section === "IP bans" && bans.data && (
        <section className="card">
          <div className="card-header"><h2>Fail2ban</h2></div>
          {!bans.data.available ? (
            <EmptyState title="Fail2ban unavailable" detail={bans.data.error || "Check the service on the host, then refresh."} />
          ) : (
            <>
              <div className="card-body">
                {bans.data.jails.some((jail) => jail.jail === "sshd") ? (
                  <form
                    className="ban-form"
                    onSubmit={(event) => {
                      event.preventDefault();
                      if (banInput.trim() && !bans.loading && !bans.error) {
                        setPending({ kind: "ban", ip: banInput.trim(), jail: "sshd" });
                      }
                    }}
                  >
                    <div className="field">
                      <label htmlFor="ban-ip">IP address to ban from SSH</label>
                      <input
                        className="input mono"
                        id="ban-ip"
                        value={banInput}
                        onChange={(event) => setBanInput(event.target.value)}
                        autoComplete="off"
                        autoCapitalize="none"
                        spellCheck={false}
                        required
                      />
                    </div>
                    <button className="btn" type="submit" disabled={!banInput.trim() || bans.loading || Boolean(bans.error)}>Ban IP</button>
                  </form>
                ) : (
                  <span className="muted">SSH bans require an active sshd jail.</span>
                )}
              </div>
              {bans.data.jails.length > 0 && (
                <div className="table-wrap">
                  <table className="responsive" aria-label="Fail2ban jails">
                    <thead>
                      <tr><th>Jail</th><th>Active bans</th><th>IP addresses</th></tr>
                    </thead>
                    <tbody>
                      {bans.data.jails.map((jail) => (
                        <tr key={jail.jail}>
                          <td data-label="Jail" className="mono">{jail.jail}</td>
                          <td data-label="Active bans" className="mono">{jail.banned_ips.length}</td>
                          <td data-label="IP addresses">
                            {jail.banned_ips.length === 0 ? <span className="muted">No active bans</span> : (
                              <div className="ban-list">
                                {jail.banned_ips.map((ip) => (
                                  <div key={ip} className="actions">
                                    <span className="mono">{ip}</span>
                                    <button
                                      className="btn btn-sm"
                                      aria-label={`Unban ${ip} from ${jail.jail}`}
                                      disabled={bans.loading || Boolean(bans.error)}
                                      onClick={() => setPending({ kind: "unban", ip, jail: jail.jail })}
                                    >
                                      Unban
                                    </button>
                                  </div>
                                ))}
                              </div>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </>
          )}
        </section>
      )}
      {section === "Processes" && processes.data && (
        <Processes rows={processes.data.processes} request={setPending} disabled={processes.loading || Boolean(processes.error)} />
      )}
      {section === "Audit log" && audit.data && <AuditLog rows={audit.data.audit} />}
      {pending && <ControlAction action={pending} onClose={() => setPending(null)} onResult={onResult} />}
    </>
  );
}

function Processes({ rows, request, disabled }: { rows: ProcessRecord[]; request: RequestAction; disabled: boolean }) {
  return (
    <section className="card">
      <div className="card-header"><h2>Processes by memory use</h2></div>
      {rows.length === 0 ? (
        <EmptyState title="No processes returned" detail="Refresh to check for running processes." />
      ) : (
        <div className="table-wrap">
          <table className="responsive" aria-label="Processes by memory use">
            <thead>
              <tr><th>Process</th><th>PID</th><th>Memory</th><th>CPU</th><th>Uptime</th><th>Action</th></tr>
            </thead>
            <tbody>
              {rows.slice(0, 40).map((proc) => (
                <tr key={proc.pid}>
                  <td data-label="Process" className="mono">
                    {proc.cmd && proc.cmd !== proc.comm ? (
                      <details className="process-command">
                        <summary>{proc.comm}</summary>
                        <div className="muted">{proc.cmd}</div>
                      </details>
                    ) : proc.comm}
                  </td>
                  <td data-label="PID" className="mono">{proc.pid}</td>
                  <td data-label="Memory" className="mono">{fmtBytes(proc.rss_bytes)}</td>
                  <td data-label="CPU" className="mono muted">{proc.cpu_pct}%</td>
                  <td data-label="Uptime" className="mono muted">{proc.etime}</td>
                  <td data-label="Action">
                    {proc.protected ? <span className="badge badge-slate">Protected</span> : (
                      <button
                        className="btn btn-sm"
                        aria-label={`Stop ${proc.comm} (PID ${proc.pid})`}
                        disabled={disabled}
                        onClick={() => request({ kind: "kill", process: proc })}
                      >
                        Stop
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

function AuditLog({ rows }: { rows: AuditRecord[] }) {
  return (
    <section className="card">
      <div className="card-header"><h2>Recent actions</h2></div>
      {rows.length === 0 ? (
        <EmptyState title="No control actions recorded" detail="Actions and their results will appear here after confirmation." />
      ) : (
        <div className="table-wrap">
          <table className="responsive" aria-label="Recent control actions">
            <thead>
              <tr><th>Time</th><th>User</th><th>Action</th><th>Target</th><th>Result</th><th>Details</th></tr>
            </thead>
            <tbody>
              {rows.map((record) => (
                <tr key={record.id}>
                  <td data-label="Time" className="mono muted">{fmtTime(record.ts)}</td>
                  <td data-label="User">
                    <div>{record.user_id}<div className="mono muted">{record.device_name || record.client_ip}</div></div>
                  </td>
                  <td data-label="Action">{record.action_type.replaceAll("_", " ")}</td>
                  <td data-label="Target" className="mono">{record.target}</td>
                  <td data-label="Result">
                    <span className={`badge ${record.result === "ok" ? "badge-emerald" : "badge-rose"}`}>
                      {record.result === "ok" ? "OK" : record.result.replaceAll("_", " ")}
                    </span>
                  </td>
                  <td data-label="Details">{record.detail}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}
