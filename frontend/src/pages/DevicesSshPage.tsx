import { useState } from "react";
import { useResource } from "../api";
import { ControlAction } from "../components/ControlAction";
import { EmptyState, LoadState, PageHeader, RefreshButton, SeverityBadge, fmtTime } from "../components/ui";
import type { DeviceRecord, Fail2banStatus, TrackEvent } from "../types";
import "./operations.css";

interface DevicesData {
  devices: DeviceRecord[];
  events: TrackEvent[];
  fail2ban: Fail2banStatus;
}

function deviceTags(raw: string) {
  try {
    const tags: unknown = JSON.parse(raw);
    return Array.isArray(tags) ? tags.join(", ") : "";
  } catch {
    return "";
  }
}

export function DevicesSshPage() {
  const [hideNoise, setHideNoise] = useState(true);
  const [banTarget, setBanTarget] = useState<string | null>(null);
  const { data, loading, error, reload } = useResource<DevicesData>(`/api/devices?hide_noise=${hideNoise}`);
  const ssh = data?.fail2ban.available && data.fail2ban.jails.find((j) => j.jail === "sshd");
  const online = data?.devices.filter((device) => device.is_online).length;

  return (
    <>
      <PageHeader
        title="Devices & SSH"
        actions={
          <>
            <label className="check">
              <input type="checkbox" checked={hideNoise} onChange={(e) => setHideNoise(e.target.checked)} />
              Hide SSH health checks
            </label>
            <RefreshButton loading={loading} onClick={reload} />
          </>
        }
      />
      <LoadState label="devices and SSH activity" loading={loading && !data} error={error} retry={reload} />
      {data && (
        <>
          <section className="card">
            <div className="card-header">
              <h2>Tailscale devices</h2>
              {data.devices.length > 0 && <span className="muted">{online} of {data.devices.length} online</span>}
            </div>
            {data.devices.length === 0 ? (
              <EmptyState title="No devices recorded" detail="Check Tailscale on the host, then refresh." />
            ) : (
              <div className="table-wrap">
                <table className="responsive" aria-label="Tailscale devices">
                  <thead>
                    <tr><th>Device</th><th>Status</th><th>Tailscale IP</th><th>Allowlist</th><th>Last seen</th><th>SSH access</th></tr>
                  </thead>
                  <tbody>
                    {data.devices.map((device) => {
                      const tags = deviceTags(device.tags_json);
                      return (
                        <tr key={device.ip}>
                          <td data-label="Device">
                            <div>
                              <span className="mono">{device.hostname || device.ip}</span>
                              {device.dns_name && <div className="muted">{device.dns_name}</div>}
                              {tags && <div className="mono muted">{tags}</div>}
                            </div>
                          </td>
                          <td data-label="Status">
                            <span className={`badge ${device.is_online ? "badge-emerald" : "badge-slate"}`}>
                              {device.is_online ? "Online" : "Offline"}
                            </span>
                          </td>
                          <td data-label="Tailscale IP">
                            <div>
                              <span className="mono">{device.ip}</span>
                              {device.os && <div className="muted">{device.os}</div>}
                            </div>
                          </td>
                          <td data-label="Allowlist">{device.is_owner ? "Listed" : "Not listed"}</td>
                          <td data-label="Last seen" className="mono muted">{fmtTime(device.last_seen || device.last_event_ts)}</td>
                          <td data-label="SSH access">
                            {device.is_owner ? (
                              <span className="muted">Protected</span>
                            ) : !ssh ? (
                              <span className="muted">Unavailable</span>
                            ) : ssh.banned_ips.includes(device.ip) ? (
                              <span className="badge badge-amber">Banned</span>
                            ) : (
                              <button
                                className="btn btn-sm"
                                aria-label={`Ban IP ${device.ip}`}
                                disabled={Boolean(error)}
                                onClick={() => setBanTarget(device.ip)}
                              >
                                Ban IP
                              </button>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="card">
            <div className="card-header"><h2>Fail2ban</h2></div>
            {!data.fail2ban.available ? (
              <EmptyState title="Fail2ban unavailable" detail={data.fail2ban.error || "Check the service on the host, then refresh."} />
            ) : data.fail2ban.jails.length === 0 ? (
              <EmptyState title="No active jails" detail="SSH bans require an active sshd jail." />
            ) : (
              <div className="table-wrap">
                <table className="responsive" aria-label="Fail2ban status">
                  <thead>
                    <tr><th>Jail</th><th>Current failures</th><th>Total bans</th><th>Active bans</th></tr>
                  </thead>
                  <tbody>
                    {data.fail2ban.jails.map((j) => (
                      <tr key={j.jail}>
                        <td data-label="Jail" className="mono">{j.jail}</td>
                        <td data-label="Current failures" className="mono">{j.currently_failed}</td>
                        <td data-label="Total bans" className="mono">{j.total_banned}</td>
                        <td data-label="Active bans" className="mono muted">{j.banned_ips.join(", ") || "None"}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section className="card">
            <div className="card-header"><h2>SSH and network activity</h2></div>
            {data.events.length === 0 ? (
              <EmptyState
                title="No matching network events"
                detail={hideNoise ? "Show SSH health checks to include routine connections." : "Refresh after the next connection."}
              />
            ) : (
              <div className="table-wrap">
                <table className="responsive network-events" aria-label="SSH and network activity">
                  <thead>
                    <tr><th>Time</th><th>Source</th><th>Severity</th><th>Device</th><th>Summary</th></tr>
                  </thead>
                  <tbody>
                    {data.events.map((ev) => (
                      <tr key={ev.id}>
                        <td data-label="Time" className="mono muted">{fmtTime(ev.ts)}</td>
                        <td data-label="Source">
                          <div className="event-source">
                            <span className="mono">{ev.source}</span>
                            <div className="muted">{ev.action}</div>
                          </div>
                        </td>
                        <td data-label="Severity"><SeverityBadge severity={ev.severity} /></td>
                        <td data-label="Device" className="mono">
                          <div className="event-device">{ev.device_name || ev.device_ip || "Unknown"}</div>
                        </td>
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
      {banTarget && (
        <ControlAction
          action={{ kind: "ban", ip: banTarget, jail: "sshd" }}
          onResult={reload}
          onClose={() => setBanTarget(null)}
        />
      )}
    </>
  );
}
