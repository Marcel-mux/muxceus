import { useEffect, useRef, useState } from "react";
import { QrCode, Send } from "lucide-react";
import { apiFetch, errorMessage, useResource } from "../api";
import { BusyLabel, ConfirmModal, LoadState, Modal, PageHeader, fmtBytes, fmtNum } from "../components/ui";
import type { DiscordStatus, RuntimeSettings, SnapshotStats } from "../types";
import "./settings.css";

interface SettingsData {
  settings: RuntimeSettings;
  discord: DiscordStatus;
  snapshots: SnapshotStats;
  db_size_bytes: number;
  watch_root?: string;
}

interface SettingsProps {
  clientIp: string;
  onSessionEnded: (message: string) => void;
  onRotate: (enrollment: Enrollment) => void;
}

type Action = "save" | "test" | "prune" | "password" | "show" | "rotate";
type Notice = { action: Action; text: string; status: "ok" | "error" };
type Confirmation = { action: Action; title: string; description: string; label: string };
export type Enrollment = { qr_data_uri: string; totp_secret?: string };

export function EnrollmentDialog({ qr, done }: { qr: Enrollment; done: () => void }) {
  const rotating = Boolean(qr.totp_secret);
  useEffect(() => {
    if (!rotating) return;
    const warn = (e: BeforeUnloadEvent) => { e.preventDefault(); e.returnValue = true; };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [rotating]);
  return (
    <Modal title={rotating ? "Set up your new authenticator code" : "Authenticator QR code"}
      busy={rotating} onClose={done}
      footer={<button className={rotating ? "btn btn-primary" : "btn"} onClick={done}>
        {rotating ? "I’ve set it up. Sign in" : "Done"}
      </button>}>
      <div className="settings-qr">
        <p>{rotating ? "All sessions have ended. Scan this code or enter the key below before you sign in again." : "Scan this code in your authenticator app. Keep it private."}</p>
        <img width="208" height="208" src={qr.qr_data_uri} alt="QR code for authenticator setup" />
        {qr.totp_secret && <code>{qr.totp_secret}</code>}
      </div>
    </Modal>
  );
}

function readSettings(form: HTMLFormElement) {
  const fields = new FormData(form);
  const lines = (name: string) => String(fields.get(name) ?? "").split("\n").map(s => s.trim()).filter(Boolean);
  return {
    discord_enabled: fields.has("discord_enabled"),
    discord_notify_file_changes: fields.has("discord_notify_file_changes"),
    discord_debounce_seconds: Number(fields.get("discord_debounce_seconds")),
    retention_days: Number(fields.get("retention_days")),
    watch_enabled: fields.has("watch_enabled"),
    extra_ignore_substrings: lines("extra_ignore_substrings"),
    enforce_ip_allowlist: fields.has("enforce_ip_allowlist"),
    allowed_tailscale_ips: lines("allowed_tailscale_ips"),
  };
}

export function SettingsPage(props: SettingsProps) {
  const { data, error, loading, reload } = useResource<SettingsData>("/api/settings");
  return (
    <>
      <PageHeader title="Settings" />
      <LoadState label="settings" loading={loading && !data} error={error} retry={reload} />
      {data && <SettingsEditor {...props} data={data} loading={loading} reload={reload} />}
    </>
  );
}

function SettingsEditor({ clientIp, onSessionEnded, onRotate, data, loading, reload }: SettingsProps & {
  data: SettingsData; loading: boolean; reload: () => void;
}) {
  const { discord, snapshots } = data;
  const [settings, setSettings] = useState(data.settings);
  const [dirty, setDirty] = useState(false);
  const [revision, setRevision] = useState(0);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [pending, setPending] = useState<Confirmation | null>(null);
  const [busy, setBusy] = useState<Action | null>(null);
  const [qr, setQr] = useState<Enrollment | null>(null);
  const [qrPrompt, setQrPrompt] = useState(false);
  const [qrPassword, setQrPassword] = useState("");
  const [qrError, setQrError] = useState("");
  const settingsForm = useRef<HTMLFormElement>(null);
  const passwordForm = useRef<HTMLFormElement>(null);

  const disabled = !!busy || loading;

  function feedback(...actions: Action[]) {
    if (!notice || !actions.includes(notice.action)) return null;
    return (
      <div className={`alert alert-${notice.status}`} role={notice.status === "error" ? "alert" : "status"}>
        {notice.text}
      </div>
    );
  }

  async function run(action: Action) {
    if (disabled) return;
    setBusy(action);
    setNotice(null);
    const post = { method: "POST" };
    try {
      if (action === "save") {
        const res = await apiFetch<{ settings: RuntimeSettings }>("/api/settings", {
          method: "PUT",
          body: JSON.stringify(readSettings(settingsForm.current!)),
        });
        setSettings(res.settings);
        setDirty(false);
        setRevision(n => n + 1);
        setNotice({ action, text: "Settings saved.", status: "ok" });
      } else if (action === "password") {
        const values = Object.fromEntries(new FormData(passwordForm.current!));
        await apiFetch("/api/auth/change-password", { ...post, body: JSON.stringify(values) });
        passwordForm.current?.reset();
        onSessionEnded("Password updated. Sign in again with your new password.");
      } else if (action === "rotate") {
        onRotate(await apiFetch<Enrollment>("/api/auth/rotate-totp", post));
      } else if (action === "show") {
        setQrError("");
        try {
          setQr(await apiFetch<Enrollment>("/api/auth/totp-qr", {
            ...post,
            body: JSON.stringify({ current_password: qrPassword }),
          }));
          setQrPrompt(false);
          setQrPassword("");
        } catch (err) {
          setQrError(errorMessage(err));
        }
        return;
      } else {
        let text: string;
        if (action === "test") {
          const res = await apiFetch<{ ok: boolean; error?: string }>("/api/settings/discord-test", post);
          if (!res.ok) throw new Error(res.error || "Discord did not receive the message.");
          text = `Test message sent to #${discord.channel_name}.`;
        } else {
          const { pruned } = await apiFetch<{ pruned: Record<string, number> }>("/api/settings/prune", post);
          const removed = [
            [pruned.events, "event"], [pruned.file_changes, "file record"],
            [pruned.gateway_samples, "sample"], [pruned.snapshots, "snapshot"],
          ] as const;
          const summary = removed.filter(([n]) => n > 0).map(([n, label]) => `${fmtNum(n)} ${label}${n === 1 ? "" : "s"}`);
          text = summary.length ? `Removed ${summary.join(", ")}.` : "No stored data needed pruning.";
        }
        setNotice({ action, text, status: "ok" });
        reload();
      }
    } catch (err) {
      setNotice({ action, text: errorMessage(err), status: "error" });
    } finally {
      setBusy(null);
      setPending(null);
    }
  }

  const sessionWarning = dirty ? " Unsaved settings will be lost." : "";

  function save(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const next = readSettings(e.currentTarget);
    const removesSelf = next.enforce_ip_allowlist && !next.allowed_tailscale_ips.includes(clientIp)
      && !["127.0.0.1", "::1"].includes(clientIp);
    if (removesSelf || (settings.enforce_ip_allowlist && !next.enforce_ip_allowlist)) {
      setPending({
        action: "save",
        title: removesSelf ? "Remove access for this device?" : "Turn off the IP allowlist?",
        description: removesSelf
          ? `Your current address, ${clientIp}, is missing from the list. Saving may block this device immediately.`
          : "Any device that can reach this dashboard will be able to attempt sign-in.",
        label: "Save settings",
      });
    } else {
      void run("save");
    }
  }

  return (
    <>
      <form ref={settingsForm} className="card settings-panel" onSubmit={save}
        onReset={() => { setDirty(false); setNotice(null); }}
        onChange={() => { setDirty(true); if (notice?.action === "save") setNotice(null); }}>
        <fieldset key={revision} disabled={busy === "save"}>
          <section className="settings-row">
            <div className="settings-group">
              <h2>Discord notifications</h2>
              <p className="muted">#{discord.channel_name} · {fmtNum(discord.sent_count)} sent</p>
              <details>
                <summary>Connection details</summary>
                <dl>
                  <dt>Server ID</dt><dd>{discord.guild_id}</dd>
                  <dt>Channel ID</dt><dd>{discord.channel_id || "Unavailable"}</dd>
                  <dt>Token source</dt><dd>{discord.token_source || "Unavailable"}</dd>
                </dl>
              </details>
              {discord.last_error && <p className="settings-error">{discord.last_error}</p>}
              <div><button className="btn" type="button" onClick={() => run("test")} disabled={disabled}>
                <BusyLabel pending={busy === "test" ? "Sending…" : undefined}><Send size={15} aria-hidden="true" /> Send test message</BusyLabel>
              </button></div>
              {feedback("test")}
            </div>
            <div className="settings-group">
              <label className="check"><input type="checkbox" name="discord_enabled" defaultChecked={settings.discord_enabled} /> Send notifications to Discord</label>
              <label className="check"><input type="checkbox" name="discord_notify_file_changes" defaultChecked={settings.discord_notify_file_changes} /> Include file changes</label>
              <div className="field">
                <label htmlFor="discord-delay">Batch window in seconds</label>
                <input id="discord-delay" className="input" name="discord_debounce_seconds" type="number" min={2} max={300} step="any" required defaultValue={settings.discord_debounce_seconds} />
              </div>
            </div>
          </section>

          <section className="settings-row">
            <div className="settings-group">
              <h2>Storage and file tracking</h2>
              <p className="muted">Database {fmtBytes(data.db_size_bytes)}<br />
                {fmtNum(snapshots.count)} snapshots use {fmtBytes(snapshots.total_gz_bytes)} of {fmtBytes(snapshots.quota_bytes)}.</p>
              <div><button type="button" className="btn btn-danger" disabled={disabled} onClick={() => setPending({
                action: "prune", title: "Prune stored data?", label: "Prune data",
                description: `This permanently removes events, file records, samples and snapshots older than the saved ${settings.retention_days}-day retention period. Older snapshots may also be deleted to meet the storage limit.`,
              })}>Prune data</button></div>
              {feedback("prune")}
            </div>
            <div className="settings-group">
              <div className="field">
                <label htmlFor="retention">Retention in days</label>
                <input id="retention" className="input" name="retention_days" type="number" min={1} max={365} required defaultValue={settings.retention_days} />
              </div>
              <label className="check"><input name="watch_enabled" type="checkbox" defaultChecked={settings.watch_enabled} /> Track file changes{data.watch_root ? ` under ${data.watch_root}` : ""}</label>
              <div className="field">
                <label htmlFor="ignore">Ignore paths containing these strings</label>
                <textarea className="textarea mono" id="ignore" name="extra_ignore_substrings" rows={3} defaultValue={settings.extra_ignore_substrings.join("\n")} spellCheck={false} aria-describedby="ignore-help" />
                <small id="ignore-help" className="muted">Enter one string per line.</small>
              </div>
            </div>
          </section>

          <section className="settings-row">
            <div className="settings-group">
              <h2>Access allowlist</h2>
              <p className="muted">This device uses <span className="mono">{clientIp}</span>.</p>
            </div>
            <div className="settings-group">
              <label className="check"><input type="checkbox" name="enforce_ip_allowlist" defaultChecked={settings.enforce_ip_allowlist} /> Restrict access to the IP allowlist</label>
              <div className="field">
                <label htmlFor="allowed-ips">Allowed IP addresses</label>
                <textarea id="allowed-ips" className="textarea mono" name="allowed_tailscale_ips" rows={5} spellCheck={false} defaultValue={settings.allowed_tailscale_ips.join("\n")} aria-describedby="ip-help" />
                <small id="ip-help" className="muted">Enter one address per line. Localhost stays on the list.</small>
              </div>
            </div>
          </section>
        </fieldset>

        <div className="settings-save">
          {feedback("save")}
          <div className="actions">
            {dirty && <button type="reset" className="btn" disabled={disabled}>Discard changes</button>}
            <button className="btn btn-primary" type="submit" disabled={disabled || !dirty}><BusyLabel pending={busy === "save" ? "Saving…" : undefined}>Save settings</BusyLabel></button>
          </div>
        </div>
      </form>

      <div className="card settings-panel">
        <section className="settings-row">
          <div className="settings-group">
            <h2>Password</h2>
            <p className="muted">Changing your password signs you out on all devices.</p>
          </div>
          <form className="settings-group" ref={passwordForm} onSubmit={e => {
            e.preventDefault();
            setPending({ action: "password", title: "Change password?", label: "Change password",
              description: "You will need to sign in again on all devices." + sessionWarning });
          }}>
            <div className="field">
              <label htmlFor="current-password">Current password</label>
              <input className="input" id="current-password" type="password" name="current_password" autoComplete="current-password" required />
            </div>
            <div className="field">
              <label htmlFor="new-password">New password</label>
              <input className="input" id="new-password" type="password" name="new_password" autoComplete="new-password" minLength={10} required aria-describedby="password-help" />
              <small id="password-help" className="muted">Use at least 10 characters.</small>
            </div>
            <div><button className="btn" type="submit" disabled={disabled}>Change password</button></div>
            {feedback("password")}
          </form>
        </section>
        <section className="settings-row">
          <div className="settings-group">
            <h2>Two-factor authentication</h2>
            <p className="muted">Scan the QR code with your authenticator app.</p>
          </div>
          <div className="settings-group">
            <div className="actions">
              <button className="btn" disabled={disabled} onClick={() => { setQrError(""); setQrPassword(""); setQrPrompt(true); }}>
                <BusyLabel pending={busy === "show" ? "Loading QR code…" : undefined}><QrCode size={15} aria-hidden="true" /> Show QR code</BusyLabel>
              </button>
              <button className="btn btn-danger" disabled={disabled} onClick={() => setPending({
                action: "rotate", title: "Rotate TOTP secret?", label: "Rotate secret",
                description: "Your current codes will stop working and all sessions will end. Have your authenticator ready to scan the new QR code." + sessionWarning,
              })}>Rotate TOTP secret</button>
            </div>
            {feedback("show", "rotate")}
          </div>
        </section>
      </div>

      {pending && <ConfirmModal open title={pending.title} description={pending.description} confirmLabel={pending.label}
        danger={pending.action !== "password"} busy={!!busy} onCancel={() => setPending(null)} onConfirm={() => run(pending.action)} />}

      {qrPrompt && (
        <Modal title="Confirm password to view QR code" busy={busy === "show"}
          onClose={() => { setQrPrompt(false); setQrPassword(""); setQrError(""); }}
          footer={<>
            <button type="button" className="btn" disabled={busy === "show"} onClick={() => { setQrPrompt(false); setQrPassword(""); setQrError(""); }}>Cancel</button>
            <button type="submit" form="totp-qr-form" className="btn btn-primary" disabled={busy === "show" || !qrPassword}>
              {busy === "show" ? "Checking…" : "Show QR code"}
            </button>
          </>}>
          <form id="totp-qr-form" className="settings-group" onSubmit={e => { e.preventDefault(); void run("show"); }}>
            <p className="muted">Enter your current password before viewing the active authenticator seed.</p>
            {qrError && <div className="alert alert-error" role="alert">{qrError}</div>}
            <div className="field">
              <label htmlFor="qr-password">Current password</label>
              <input id="qr-password" className="input" type="password" autoComplete="current-password"
                value={qrPassword} onChange={e => setQrPassword(e.target.value)} required />
            </div>
          </form>
        </Modal>
      )}

      {qr && <EnrollmentDialog qr={qr} done={() => setQr(null)} />}
    </>
  );
}
