import { useState, type FormEvent, type ReactNode } from "react";
import { ArrowRight, Eye, EyeOff, Monitor, Server } from "lucide-react";
import { apiFetch, errorMessage } from "../api";
import { BusyLabel } from "../components/ui";
import { Brand } from "../components/Brand";
import { CrosshairGraphic } from "./CrosshairGraphic";
import type { AuthState } from "../types";
import "./login.css";

export function LoginPage({ authInfo, onSuccess, message, themeToggle }: {
  authInfo: AuthState; onSuccess: () => Promise<boolean>; message: string; themeToggle: ReactNode;
}) {
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [show, setShow] = useState(false);
  const [totp, setTotp] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent) {
    e.preventDefault();
    if (busy) return;
    setError("");
    setBusy(true);
    try {
      await apiFetch("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ username: username.trim(), password, totp_code: totp }),
      });
      if (!await onSuccess()) setError("Could not verify your session. Check your connection and allow cookies, then try again.");
    } catch (err) {
      setError(errorMessage(err));
      setTotp("");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main>
      <section className="login-shell" aria-labelledby="login-heading">
        <div className="login-frame">
          <div className="login-identity">
            <div className="login-lockup">
              <Brand />
              <span>Agent control plane</span>
            </div>
            <CrosshairGraphic />
            <div className="login-host"><Server size={16} aria-hidden="true" />{authInfo.host_label || "host"}</div>
          </div>
          <form className="login-form" onSubmit={submit} aria-busy={busy}>
            <header>
              <h1 id="login-heading">Sign in</h1>
              <p className="muted">Use your administrator account.</p>
            </header>
            {error ? <div className="alert alert-error" role="alert">{error}</div>
              : message && <div className="alert" role="status">{message}</div>}
            <div className="field">
              <label htmlFor="username">Username</label>
              <input id="username" name="username" className="input" value={username} autoCapitalize="none" spellCheck={false}
                onChange={e => setUsername(e.target.value)} autoComplete="username" required />
            </div>
            <div className="field">
              <label htmlFor="password">Password</label>
              <div className="password-field">
                <input id="password" name="password" className="input" type={show ? "text" : "password"}
                  placeholder="Enter your password" value={password} onChange={e => setPassword(e.target.value)}
                  autoComplete="current-password" required />
                <button type="button" className="icon-btn" aria-label={show ? "Hide password" : "Show password"} onClick={() => setShow(!show)}>
                  {show ? <EyeOff size={18} /> : <Eye size={18} />}
                </button>
              </div>
            </div>
            {authInfo.require_totp && <div className="field">
              <label htmlFor="code">Authenticator code</label>
              <input className="input mono otp" id="code" name="totp_code" inputMode="numeric" pattern="[0-9]{6}"
                title="Enter the six digits from your authenticator app." placeholder="6-digit code" value={totp}
                onChange={e => setTotp(e.target.value.replace(/\D/g, "").slice(0, 6))} autoComplete="one-time-code" required />
            </div>}
            <button className="btn btn-primary login-submit" type="submit" disabled={busy}>
              <BusyLabel pending={busy ? "Signing in…" : undefined}>Sign in <ArrowRight size={17} aria-hidden="true" /></BusyLabel>
            </button>
            <span role="status" className="sr-only">{busy ? "Verifying your account" : ""}</span>
            <div className="login-source muted">
              <Monitor size={15} aria-hidden="true" />
              <span>{authInfo.device_name}{authInfo.device_name !== authInfo.client_ip && <> · {authInfo.client_ip}</>}</span>
            </div>
          </form>
          {themeToggle}
        </div>
      </section>
    </main>
  );
}
