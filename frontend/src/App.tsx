import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  Activity, Blocks, FileDiff, FolderKanban, LayoutDashboard, LogOut, Menu, Monitor, Network,
  PanelLeftClose, PanelLeftOpen, Server, Settings, TerminalSquare, X,
} from "lucide-react";
import { apiFetch, errorMessage, SESSION_ENDED, useEventStream } from "./api";
import { Brand } from "./components/Brand";
import { CeusPanel } from "./components/CeusPanel";
import { useInstallButton } from "./components/InstallButton";
import { useTabIndicator } from "./components/TabIndicator";
import { useThemeToggle } from "./components/ThemeToggle";
import { LoadState } from "./components/ui";
import type { AuthState, PageKey, TrackEvent } from "./types";
import { LoginPage } from "./pages/LoginPage";
import { OverviewPage } from "./pages/OverviewPage";
import { LiveFeedPage } from "./pages/LiveFeedPage";
import { AgentsModelsPage } from "./pages/AgentsModelsPage";
import { ProjectsPage } from "./pages/ProjectsPage";
import { GatewaysPage } from "./pages/GatewaysPage";
import { DevicesSshPage } from "./pages/DevicesSshPage";
import { FilesRollbackPage } from "./pages/FilesRollbackPage";
import { ControlPanelPage } from "./pages/ControlPanelPage";
import { EnrollmentDialog, SettingsPage, type Enrollment } from "./pages/SettingsPage";

const pages = {
  overview: ["Overview", LayoutDashboard],
  live: ["Live feed", Activity],
  agents: ["Agents & models", Blocks],
  projects: ["Projects", FolderKanban],
  gateways: ["Services", Server],
  devices: ["Devices & SSH", Network],
  files: ["Files & rollback", FileDiff],
  controls: ["Control panel", TerminalSquare],
  settings: ["Settings", Settings],
} as const;

const groups: [string, PageKey[]][] = [
  ["Monitoring", ["overview", "live", "agents", "projects"]],
  ["Infrastructure", ["gateways", "devices", "files"]],
  ["Administration", ["controls", "settings"]],
];

function parseRoute(): { page: PageKey; project: string } {
  const raw = window.location.hash.slice(1);
  const qIdx = raw.indexOf("?");
  const key = qIdx >= 0 ? raw.slice(0, qIdx) : raw;
  const search = qIdx >= 0 ? raw.slice(qIdx + 1) : "";
  const page = Object.hasOwn(pages, key) ? key as PageKey : "overview";
  const project = new URLSearchParams(search).get("project")?.trim() || "";
  return { page, project };
}

function MobileMenu({ open, close, children }: { open: boolean; close: () => void; children: React.ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const dialog = ref.current!;
    if (open && !dialog.open) dialog.showModal();
    if (!open && dialog.open) dialog.close();
  }, [open]);
  useEffect(() => {
    const media = matchMedia("(min-width: 1081px)");
    const closeOnDesktop = () => { if (media.matches) close(); };
    media.addEventListener("change", closeOnDesktop);
    return () => media.removeEventListener("change", closeOnDesktop);
  }, [close]);
  return (
    <dialog ref={ref} className="drawer" aria-label="Menu"
      onCancel={e => { e.preventDefault(); close(); }}
      onClick={e => { if (e.target === e.currentTarget) close(); }}>
      <div className="sidebar">{children}</div>
    </dialog>
  );
}

function SidebarNav({ page, layoutKey, onSelect }: {
  page: PageKey;
  layoutKey: string;
  onSelect: () => void;
}) {
  const { containerRef, indicatorRef } = useTabIndicator<HTMLElement>(page, '.nav-link[aria-current="page"]', layoutKey);
  return (
    <nav aria-label="Main" ref={containerRef} className="side-nav">
      <span ref={indicatorRef} className="tab-indicator nav-indicator" aria-hidden="true" />
      {groups.map(([label, keys]) => <div className="nav-group" key={label}>
        <div className="nav-label">{label}</div>
        {keys.map(key => {
          const [name, Icon] = pages[key];
          return <a key={key} href={`#${key}`} title={name} className="nav-link" aria-label={name}
            aria-current={page === key ? "page" : undefined} onClick={onSelect}>
            <Icon size={18} aria-hidden="true" /><span>{name}</span>
          </a>;
        })}
      </div>)}
    </nav>
  );
}

export default function App() {
  const themeToggle = useThemeToggle();
  const installButton = useInstallButton();
  const [auth, setAuth] = useState<AuthState | null>(null);
  const [authError, setAuthError] = useState("");
  const [message, setMessage] = useState("");
  const [enrollment, setEnrollment] = useState<Enrollment | null>(null);
  const [signingOut, setSigningOut] = useState(false);
  const [route, setRoute] = useState(parseRoute);
  const page = route.page;
  const [menuOpen, setMenuOpen] = useState(false);
  const closeMenu = useCallback(() => setMenuOpen(false), []);
  const [compact, setCompact] = useState(false);
  const [liveEvents, setLiveEvents] = useState<TrackEvent[]>([]);
  const main = useRef<HTMLElement>(null);

  async function checkAuth(signal?: AbortSignal) {
    setAuthError("");
    try {
      const result = await apiFetch<AuthState>("/api/auth/me", { signal });
      if (!signal?.aborted) setAuth(result);
      return result.authenticated;
    } catch (err) {
      if (!signal?.aborted) setAuthError(errorMessage(err));
      return false;
    }
  }

  const endSession = useCallback((notice: string) => {
    setLiveEvents([]);
    setMenuOpen(false);
    setMessage(notice);
    setAuth(prev => prev && { ...prev, authenticated: false, username: undefined });
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    const expired = () => endSession("Your session ended. Sign in again to continue.");
    const handleHash = () => {
      setRoute(parseRoute());
      setMenuOpen(false);
      main.current?.focus({ preventScroll: true });
    };
    window.addEventListener(SESSION_ENDED, expired);
    window.addEventListener("hashchange", handleHash);
    checkAuth(controller.signal);
    return () => {
      controller.abort();
      window.removeEventListener(SESSION_ENDED, expired);
      window.removeEventListener("hashchange", handleHash);
    };
  }, [endSession]);

  useEffect(() => {
    const title = auth?.authenticated ? pages[page][0] : "Sign in";
    document.title = `${title} · Muxceus`;
    window.scrollTo(0, 0);
  }, [page, auth?.authenticated]);

  const onSseEvent = useCallback((ev: TrackEvent) => {
    setLiveEvents(prev => [ev, ...prev].slice(0, 120));
  }, []);
  const connected = useEventStream(!!auth?.authenticated, onSseEvent);

  async function logout() {
    setSigningOut(true);
    setMenuOpen(false);
    setAuthError("");
    try {
      await apiFetch("/api/auth/logout", { method: "POST" });
      endSession("");
      history.replaceState(null, "", location.pathname + location.search);
      setRoute({ page: "overview", project: "" });
    } catch (err) {
      setAuthError("Could not sign out. " + errorMessage(err));
    } finally {
      setSigningOut(false);
    }
  }

  if (!auth) {
    return <main className="startup">{authError && <Brand />}<LoadState label="your session" loading={!authError} error={authError} retry={() => checkAuth()} /></main>;
  }
  if (!auth.authenticated) {
    return <>
      <LoginPage authInfo={auth} message={message} onSuccess={() => checkAuth()} themeToggle={themeToggle} />
      {enrollment && <EnrollmentDialog qr={enrollment} done={() => setEnrollment(null)} />}
    </>;
  }

  const hostLabel = auth.host_label || "host";
  const connection = <span className="connection" role="status">
    <span className={`dot ${connected ? "dot-green" : "dot-amber"}`} />
    {connected ? "Live" : "Connecting…"}
  </span>;
  const navigation = <>
    <div className="sidebar-head">
      <Brand markOnly={compact && !menuOpen} />
      <button type="button" className="icon-btn desktop-toggle" onClick={() => setCompact(!compact)}
        aria-expanded={!compact} aria-label={compact ? "Expand navigation" : "Collapse navigation"}>
        {compact ? <PanelLeftOpen size={18} /> : <PanelLeftClose size={18} />}
      </button>
      <button type="button" className="icon-btn close-menu" onClick={() => setMenuOpen(false)} aria-label="Close menu"><X size={20} /></button>
    </div>
    <SidebarNav page={page} layoutKey={`${compact}:${menuOpen}`} onSelect={() => setMenuOpen(false)} />
    <div className="sidebar-foot">
      {installButton}
      <div className="host"><Server size={16} />{hostLabel} {connection}</div>
      <div className="account">
        <Monitor size={18} aria-hidden="true" />
        <div><strong>{auth.username}</strong><span title={auth.client_ip}>{auth.device_name}</span></div>
        {themeToggle}
        <button className="icon-btn" title="Sign out" aria-label="Sign out" onClick={logout} disabled={signingOut}><LogOut size={17} /></button>
      </div>
    </div>
  </>;

  const isCeusOwner = Boolean(
    auth.authenticated && (auth.ceus_enabled ?? false) && (auth.is_ceus_owner ?? auth.username === "admin"),
  );
  return (
    <div className={`app-shell${compact ? " compact" : ""}${isCeusOwner ? " has-ceus" : ""}`}>
      <a href="#main" className="skip" onClick={e => { e.preventDefault(); main.current?.focus(); }}>Skip to content</a>
      <aside className="sidebar">{navigation}</aside>
      <div className="main-area">
        <header className="mobile-bar">
          <button className="btn" onClick={() => setMenuOpen(true)} aria-haspopup="dialog" aria-expanded={menuOpen}><Menu size={17} /> Menu</button>
          <Brand />{connection}
        </header>
        <MobileMenu open={menuOpen} close={closeMenu}>{navigation}</MobileMenu>
        <main className="content" id="main" tabIndex={-1} ref={main}>
          {authError && <div className="alert alert-error" role="alert">{authError}</div>}
          {page === "overview" && <OverviewPage username={auth.username} hostLabel={hostLabel} />}
          {page === "live" && <LiveFeedPage key={route.project || "all"} liveEvents={liveEvents} streamConnected={connected} initialProject={route.project} />}
          {page === "agents" && <AgentsModelsPage />}
          {page === "projects" && <ProjectsPage />}
          {page === "gateways" && <GatewaysPage />}
          {page === "devices" && <DevicesSshPage />}
          {page === "files" && <FilesRollbackPage key={route.project || "all"} initialProject={route.project} />}
          {page === "controls" && <ControlPanelPage />}
          {page === "settings" && <SettingsPage onSessionEnded={endSession} clientIp={auth.client_ip}
            onRotate={qr => {
              setEnrollment(qr);
              endSession("Your TOTP secret changed. Sign in with a new code.");
            }} />}
        </main>
      </div>
      {isCeusOwner && <CeusPanel key={auth.username} hostLabel={hostLabel} />}
    </div>
  );
}
