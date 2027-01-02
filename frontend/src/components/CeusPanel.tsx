import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  Activity, ArrowLeft, ArrowUp, ArrowUpRight, Bell, CheckCheck, ChartNoAxesColumn,
  CircleAlert, Square, SquarePen, X,
} from "lucide-react";
import { apiFetch, errorMessage, SESSION_ENDED } from "../api";
import { CeusMark, type Expression } from "./CeusMark";
import { CeusReply } from "./CeusReply";
import { fmtTime } from "./ui";
import type {
  CeusAlert,
  CeusMessage,
  CeusStatusResponse,
} from "../types";
import "./ceus.css";

type CeusTab = "chat" | "alerts";

const MAX_ALERT_LIST = 80;

interface ToastEntry {
  groupKey: string;
  alertId: number;
  eventId: number | null;
  severity: "warning" | "critical" | "recovery";
  title: string;
  summary: string;
  occurrences: number;
  ts: string;
}

const QUICK_PROMPTS = [
  [Activity, "How’s my server doing?", "Check my server CPU, RAM, disk and service health."],
  [CircleAlert, "Check recent errors", "Summarize errors and alerts from the last 24 hours."],
  [ChartNoAxesColumn, "Show token usage", "Which agents used the most tokens this week?"],
] as const;

function parseSseFrames(buffer: string): { frames: { event: string; data: string }[]; rest: string } {
  const chunks = buffer.split("\n\n");
  const rest = chunks.pop() ?? "";
  const frames: { event: string; data: string }[] = [];
  for (const raw of chunks) {
    if (!raw.trim() || raw.startsWith(":")) continue;
    let event = "message";
    const dataLines: string[] = [];
    for (const line of raw.split("\n")) {
      if (line.startsWith("event:")) event = line.slice(6).trim();
      else if (line.startsWith("data:")) dataLines.push(line.slice(5).trimStart());
    }
    if (dataLines.length) frames.push({ event, data: dataLines.join("\n") });
  }
  return { frames, rest };
}

export function CeusPanel({ hostLabel = "this host" }: { hostLabel?: string }) {
  const [open, setOpen] = useState(false);
  const [tab, setTab] = useState<CeusTab>("chat");
  const [status, setStatus] = useState<CeusStatusResponse | null>(null);
  const [statusError, setStatusError] = useState("");
  const [messages, setMessages] = useState<CeusMessage[]>([]);
  const [hovered, setHovered] = useState(false);
  const [greeting, setGreeting] = useState(false);
  const [focused, setFocused] = useState(false);
  const [pending, setPending] = useState("");
  const [attachedEvent, setAttachedEvent] = useState<{ id: number; label: string } | null>(null);
  const [draft, setDraft] = useState("");
  const [streaming, setStreaming] = useState(false);
  const [streamText, setStreamText] = useState("");
  const [chatError, setChatError] = useState("");
  const [actionBusy, setActionBusy] = useState(false);
  const [confirmReset, setConfirmReset] = useState(false);

  const [alerts, setAlerts] = useState<CeusAlert[]>([]);
  const [unreadCount, setUnreadCount] = useState(0);
  const [includeDismissed, setIncludeDismissed] = useState(false);
  const [alertsError, setAlertsError] = useState("");
  const [toasts, setToasts] = useState<ToastEntry[]>([]);

  const fabRef = useRef<HTMLButtonElement>(null);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const logRef = useRef<HTMLDivElement>(null);
  const stickToEnd = useRef(true);
  const historyVersion = useRef(0);
  const abortRef = useRef<AbortController | null>(null);
  const includeDismissedRef = useRef(false);
  const toastTimersRef = useRef<Map<string, number>>(new Map());
  const pausedToastsRef = useRef<Set<string>>(new Set());

  const clearToastTimer = useCallback((groupKey: string) => {
    const id = toastTimersRef.current.get(groupKey);
    if (id != null) {
      window.clearTimeout(id);
      toastTimersRef.current.delete(groupKey);
    }
  }, []);

  const scheduleAutoHide = useCallback((entry: ToastEntry) => {
    clearToastTimer(entry.groupKey);
    // Critical alerts are sticky until explicitly dismissed or investigated.
    if (entry.severity === "critical") return;
    if (pausedToastsRef.current.has(entry.groupKey)) return;
    const timer = window.setTimeout(() => {
      toastTimersRef.current.delete(entry.groupKey);
      setToasts(prev => prev.filter(t => t.groupKey !== entry.groupKey));
    }, 8000);
    toastTimersRef.current.set(entry.groupKey, timer);
  }, [clearToastTimer]);

  const pushToast = useCallback((entry: ToastEntry) => {
    setToasts(prev => {
      const idx = prev.findIndex(t => t.groupKey === entry.groupKey);
      if (idx >= 0) {
        const copy = [...prev];
        copy.splice(idx, 1);
        return [entry, ...copy].slice(0, 4);
      }
      return [entry, ...prev].slice(0, 4);
    });
    scheduleAutoHide(entry);
  }, [scheduleAutoHide]);

  const loadAlerts = useCallback(async (withDismissed?: boolean) => {
    const include = withDismissed ?? includeDismissedRef.current;
    try {
      const qs = new URLSearchParams({ limit: String(MAX_ALERT_LIST), include_dismissed: String(include) });
      const data = await apiFetch<{ alerts: CeusAlert[]; unread_count: number }>(`/api/ceus/alerts?${qs}`);
      setAlerts(data.alerts.slice(0, MAX_ALERT_LIST));
      setUnreadCount(data.unread_count);
      setAlertsError("");
    } catch (err) {
      setAlertsError(errorMessage(err));
    }
  }, []);

  const loadStatusAndHistory = useCallback(async () => {
    if (abortRef.current) return;
    const version = ++historyVersion.current;
    try {
      const [st, hist] = await Promise.all([
        apiFetch<CeusStatusResponse>("/api/ceus/status"),
        apiFetch<{ state: CeusStatusResponse["state"]; messages: CeusMessage[] }>("/api/ceus/history?limit=120"),
      ]);
      if (historyVersion.current !== version) return;
      setStatus(st);
      setMessages(hist.messages);
      setUnreadCount(st.unread_alerts);
      setStatusError("");
    } catch (err) {
      if (historyVersion.current === version) setStatusError(errorMessage(err));
    }
  }, []);

  // Never preload the conversation until the owner opens the assistant.
  useEffect(() => {
    if (!open) return;
    setGreeting(true);
    const timer = window.setTimeout(() => setGreeting(false), 1900);
    return () => window.clearTimeout(timer);
  }, [open]);

  // Abort active chat stream and clear toast timers strictly on unmount (logout).
  useEffect(() => {
    const timers = toastTimersRef.current;
    return () => {
      abortRef.current?.abort();
      for (const id of timers.values()) window.clearTimeout(id);
      timers.clear();
    };
  }, []);

  // Owner-only Ceus alert SSE stream (sole source of proactive alert popups).
  useEffect(() => {
    const es = new EventSource("/api/ceus/stream", { withCredentials: true });
    es.addEventListener("ready", (e: Event) => {
      try {
        const raw = (e as MessageEvent).data;
        if (raw) {
          const data = JSON.parse(raw);
          if (typeof data?.unread_count === "number") setUnreadCount(data.unread_count);
        }
      } catch {
        // Ignore malformed ready frame.
      }
      // Reload inbox on initial connect and every reconnect so no downtime alerts are missed.
      loadAlerts();
    });
    es.addEventListener("alert", (e: Event) => {
      try {
        const data = JSON.parse((e as MessageEvent).data);
        if (typeof data?.unread_count === "number") setUnreadCount(data.unread_count);
        const alert: CeusAlert | undefined = data?.alert;
        if (!alert) return;
        setAlerts(prev => {
          const rest = prev.filter(a => a.group_key !== alert.group_key && a.id !== alert.id);
          if (!includeDismissedRef.current && alert.dismissed_at) {
            return rest;
          }
          return [alert, ...rest]
            .sort((a, b) =>
              Number(b.status === "active") - Number(a.status === "active") ||
              Number(b.severity === "critical") - Number(a.severity === "critical") ||
              b.last_ms - a.last_ms
            )
            .slice(0, MAX_ALERT_LIST);
        });
        if (data?.popup) {
          pushToast({
            groupKey: alert.group_key,
            alertId: alert.id,
            eventId: alert.event_id,
            severity: alert.severity,
            title: alert.title,
            summary: alert.summary,
            occurrences: alert.occurrences,
            ts: alert.last_ts,
          });
        }
      } catch {
        // Ignore malformed alert payload.
      }
    });
    return () => es.close();
  }, [loadAlerts, pushToast]);

  useLayoutEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (open && !dialog.open) dialog.showModal();
    if (!open && dialog.open) dialog.close();
  }, [open]);

  useLayoutEffect(() => {
    const log = logRef.current;
    if (log && stickToEnd.current) log.scrollTop = messages.length || streaming ? log.scrollHeight : 0;
  }, [open, tab, messages, streamText, pending]);

  useLayoutEffect(() => {
    const input = composerRef.current;
    if (!input || !open) return;
    input.style.height = "auto";
    input.style.height = input.scrollHeight + "px";
  }, [open, tab, draft]);

  const closePanel = useCallback(() => {
    setOpen(false);
    setFocused(false);
    setHovered(false);
    setConfirmReset(false);
    window.setTimeout(() => fabRef.current?.focus(), 0);
  }, []);

  function openPanel(nextTab: CeusTab = "chat") {
    stickToEnd.current = true;
    setTab(nextTab);
    setFocused(false);
    setOpen(true);
    loadStatusAndHistory();
    loadAlerts();
  }

  function investigate(opts: { eventId: number | null; title: string; alertId?: number | null }) {
    if (opts.alertId) {
      apiFetch(`/api/ceus/alerts/${opts.alertId}/read`, { method: "POST" })
        .then(() => loadAlerts())
        .catch(() => {});
    }
    if (!open) openPanel();
    else setTab("chat");
    setToasts(prev => prev.filter(t => t.alertId !== opts.alertId));
    if (opts.eventId) {
      setAttachedEvent({ id: opts.eventId, label: `Event #${opts.eventId}` });
      setDraft(`Investigate event #${opts.eventId}: ${opts.title}`);
    } else {
      setAttachedEvent(null);
      setDraft(`Investigate alert: ${opts.title}`);
    }
    window.setTimeout(() => composerRef.current?.focus(), 40);
  }

  async function dismissToast(toast: ToastEntry) {
    clearToastTimer(toast.groupKey);
    setToasts(prev => prev.filter(t => t.groupKey !== toast.groupKey));
    try {
      const res = await apiFetch<{ unread_count: number }>(`/api/ceus/alerts/${toast.alertId}/dismiss`, { method: "POST" });
      setUnreadCount(res.unread_count);
      loadAlerts();
    } catch {
      // Toast already dismissed visually.
    }
  }

  async function sendMessage(overridePrompt?: string) {
    const prompt = (overridePrompt ?? draft).trim();
    if (!prompt || streaming || actionBusy || confirmReset || unavailable) return;
    historyVersion.current++;
    stickToEnd.current = true;
    setPending(prompt);
    setChatError("");
    setStreaming(true);
    setStreamText("");
    if (overridePrompt === undefined) setDraft("");
    let accepted = false;

    const controller = new AbortController();
    abortRef.current = controller;
    let receivedDone = false;

    try {
      const response = await fetch("/api/ceus/chat", {
        method: "POST",
        credentials: "same-origin",
        signal: controller.signal,
        headers: {
          "Content-Type": "application/json",
          "X-Requested-With": "muxceus",
        },
        body: JSON.stringify({
          message: prompt,
          selected_event_id: attachedEvent?.id ?? null,
        }),
      });
      if (response.status === 401) {
        window.dispatchEvent(new Event(SESSION_ENDED));
        return;
      }
      if (!response.ok) {
        const data = await response.json().catch(() => null);
        throw new Error(data?.detail || `Request failed (${response.status}).`);
      }
      if (!response.body) throw new Error("Streaming response unavailable.");

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buf = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const parsed = parseSseFrames(buf);
        buf = parsed.rest;
        for (const frame of parsed.frames) {
          let payload: Record<string, unknown>;
          try {
            payload = JSON.parse(frame.data);
          } catch {
            continue;
          }
          if (payload.user_message || frame.event === "done") accepted = true;
          if (frame.event === "start" && payload.user_message) {
            setPending("");
            const um = payload.user_message as CeusMessage;
            setMessages(prev => prev.some(m => m.id === um.id) ? prev : [...prev, um]);
            setAttachedEvent(null);
          } else if (frame.event === "delta" && typeof payload.text === "string") {
            setStreamText(prev => prev + payload.text);
          } else if (frame.event === "error") {
            if (payload.user_message) {
              const um = payload.user_message as CeusMessage;
              setMessages(prev => prev.some(m => m.id === um.id) ? prev : [...prev, um]);
            }
            if (payload.assistant_message) {
              const am = payload.assistant_message as CeusMessage;
              setMessages(prev => prev.some(m => m.id === am.id) ? prev : [...prev, am]);
            }
            if (!payload.assistant_message) setChatError(typeof payload.message === "string" ? payload.message : "Ceus could not complete the request.");
            receivedDone = true;
          } else if (frame.event === "done") {
            if (payload.assistant_message) {
              const am = payload.assistant_message as CeusMessage;
              setMessages(prev => prev.some(m => m.id === am.id) ? prev : [...prev, am]);
            }
            receivedDone = true;
          }
        }
      }
      if (!receivedDone && !controller.signal.aborted) {
        setChatError("Connection closed before Ceus finished replying.");
      }
    } catch (err) {
      if (!controller.signal.aborted) setChatError(errorMessage(err));
    } finally {
      if (!accepted && !controller.signal.aborted && !overridePrompt) setDraft(current => current || prompt);
      abortRef.current = null;
      setPending("");
      setStreaming(false);
      setStreamText("");
    }
  }

  async function resetConversation() {
    setActionBusy(true);
    setChatError("");
    try {
      await apiFetch("/api/ceus/reset", { method: "POST", body: JSON.stringify({ clear_messages: true }) });
      setMessages([]);
      setDraft("");
      stickToEnd.current = true;
      setConfirmReset(false);
      setAttachedEvent(null);
      await loadStatusAndHistory();
    } catch (err) {
      setChatError(errorMessage(err));
    } finally {
      setActionBusy(false);
    }
  }

  async function alertAction(path: string) {
    setAlertsError("");
    try {
      await apiFetch(path, { method: "POST" });
      await loadAlerts();
    } catch (err) {
      setAlertsError(errorMessage(err));
    }
  }

  const worker = status?.worker;
  const workerUnavailable = Boolean(status && (!status.enabled || !worker?.available));
  const unavailable = !status || workerUnavailable || !!statusError;
  const critical = toasts.some(t => t.severity === "critical");
  const showWelcome = !messages.length && !streaming && !attachedEvent && !!status;
  const replying = streamText ? "talking" : "thinking";
  const mood: Expression = streaming ? replying : statusError || workerUnavailable ? "asleep"
    : chatError || messages.at(-1)?.status === "error" ? "concerned"
    : focused || draft ? "listening" : greeting ? "happy" : "idle";
  const launcherMood: Expression = critical ? "concerned" : streaming ? replying
    : hovered || toasts[0]?.severity === "recovery" ? "happy"
    : toasts.length ? "concerned" : workerUnavailable ? "asleep" : "idle";
  const statusText = streaming ? (streamText ? "Replying…" : "Thinking…")
    : statusError || workerUnavailable ? "Offline" : !status ? "Connecting…" : "Online";
  const hasChat = messages.length > 0 || !!status?.state.conversation_id;

  return (
    <>
      {!open && toasts.length > 0 && (
        <div className="ceus-toasts" aria-label="Ceus notifications">
          {toasts.map(toast => (
            <div
              key={toast.groupKey}
              className="ceus-toast"
              data-severity={toast.severity}
              role={toast.severity === "critical" ? "alert" : "status"}
              aria-live={toast.severity === "critical" ? "assertive" : "polite"}
              onMouseEnter={() => {
                pausedToastsRef.current.add(toast.groupKey);
                clearToastTimer(toast.groupKey);
              }}
              onMouseLeave={() => {
                pausedToastsRef.current.delete(toast.groupKey);
                scheduleAutoHide(toast);
              }}
              onFocus={() => {
                pausedToastsRef.current.add(toast.groupKey);
                clearToastTimer(toast.groupKey);
              }}
              onBlur={e => {
                if (e.currentTarget.contains(e.relatedTarget as Node | null)) return;
                pausedToastsRef.current.delete(toast.groupKey);
                scheduleAutoHide(toast);
              }}
            >
              <div className="ceus-toast-head">
                <CeusMark mood={toast.severity === "recovery" ? "happy" : "concerned"} />
                <strong>{toast.title}</strong>
                {toast.occurrences > 1 && <span className="badge badge-slate">{toast.occurrences}×</span>}
                <button
                  type="button"
                  className="icon-btn"
                  aria-label={`Dismiss notification ${toast.title}`}
                  onClick={() => dismissToast(toast)}
                >
                  <X size={15} aria-hidden="true" />
                </button>
              </div>
              <div className="ceus-toast-summary">{toast.summary}</div>
              <div className="ceus-toast-actions">
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  onClick={() => investigate({ eventId: toast.eventId, title: toast.title, alertId: toast.alertId })}
                >
                  Investigate
                </button>
                <button type="button" className="btn btn-sm" onClick={() => openPanel("alerts")}>
                  Open inbox
                </button>
              </div>
            </div>
          ))}
        </div>
      )}

      <button
        ref={fabRef}
        type="button"
        className="ceus-fab"
        data-critical={critical ? "true" : undefined}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={unreadCount > 0 ? `Open Ceus assistant (${unreadCount} unread alerts)` : "Open Ceus assistant"}
        title="Ask Ceus"
        onPointerEnter={() => setHovered(true)}
        onPointerLeave={() => setHovered(false)}
        onClick={() => openPanel()}
      >
        <CeusMark mood={launcherMood} track={!open} />
        {unreadCount > 0 && <span className="ceus-fab-badge" aria-hidden="true">{unreadCount > 99 ? "99+" : unreadCount}</span>}
      </button>

      <dialog
        ref={dialogRef}
        className="ceus-dialog"
        aria-label="Ceus private assistant"
        onCancel={e => { e.preventDefault(); closePanel(); }}
        onClick={e => { if (e.target === e.currentTarget) closePanel(); }}
      >
        <div className="ceus-shell">
          <header className="ceus-header">
            {tab === "alerts" ? (
              <button type="button" className="icon-btn" onClick={() => setTab("chat")} aria-label="Back to chat">
                <ArrowLeft size={19} />
              </button>
            ) : <CeusMark mood={mood} />}
            <div className="ceus-title-wrap">
              <h2>{tab === "chat" ? "Ceus" : "Alerts"}</h2>
              {tab === "chat" && <span className="ceus-subtitle">
                <span className={`dot ${unavailable ? "dot-amber" : "dot-green"}`} />
                {statusText}
              </span>}
            </div>
            {tab === "chat" && <>
              {hasChat && <button type="button" className="icon-btn" title="New chat" aria-label="New chat"
                disabled={streaming || actionBusy} onClick={() => setConfirmReset(true)}><SquarePen size={17}/></button>}
              <button type="button" className="icon-btn ceus-bell" title="Alerts"
                aria-label={unreadCount ? `Alerts (${unreadCount} unread)` : "Alerts"}
                onClick={() => { setConfirmReset(false); setFocused(false); setTab("alerts"); loadAlerts(); }}>
                <Bell size={18}/>{unreadCount > 0 && <span className="ceus-count">{unreadCount > 99 ? "99+" : unreadCount}</span>}
              </button>
            </>}
            <button type="button" className="icon-btn" aria-label="Close Ceus" onClick={closePanel}><X size={20}/></button>
          </header>

          {tab === "chat" && (
            <div className="ceus-body">
              {statusError && (
                <div className="ceus-banner is-error" role="alert">Could not reach Ceus API: {statusError}</div>
              )}
              {workerUnavailable && !statusError && (
                <div className="ceus-banner is-warn" role="status">
                  {worker?.reason || "Ceus worker is offline. Alerts and history remain available."}
                </div>
              )}
              <div className="ceus-messages" ref={logRef} role="log" aria-live="polite" aria-label="Ceus conversation"
                onScroll={e => {
                  const el = e.currentTarget;
                  stickToEnd.current = el.scrollHeight - el.clientHeight - el.scrollTop < 50;
                }}>
                {showWelcome && (
                  <div className="ceus-welcome">
                    <div className="ceus-stage">
                      <CeusMark mood={mood} track={open}/>
                    </div>
                    <h3>Hey, I’m Ceus.</h3>
                    <p>What can I check on {hostLabel}?</p>
                    <div className="ceus-prompts">
                      {QUICK_PROMPTS.map(([Icon, label, question]) => (
                        <button key={label} type="button" disabled={unavailable} onClick={() => sendMessage(question)}>
                          <Icon size={17} aria-hidden="true" />{label}<ArrowUpRight size={16} aria-hidden="true" />
                        </button>
                      ))}
                    </div>
                  </div>
                )}
                {messages.map(msg => (
                  <article key={msg.id} className={`ceus-msg is-${msg.role}${msg.status === "error" ? " is-error" : ""}`}>
                    <span className="sr-only">{msg.role === "user" ? "You" : "Ceus"}</span>
                    <div className="ceus-text" title={fmtTime(msg.created_ts)}>
                      {msg.role === "user" ? msg.content : <CeusReply text={msg.content} />}
                    </div>
                    {msg.status === "truncated" && <small>Truncated</small>}
                    {msg.status === "cancelled" && <small>Cancelled</small>}
                  </article>
                ))}
                {pending && <article className="ceus-msg is-user"><div className="ceus-text">{pending}</div></article>}
                {streaming && <article className="ceus-msg is-assistant">
                  {streamText ? <div className="ceus-text is-streaming">{streamText}</div> :
                    <div className="ceus-thinking"><CeusMark mood="thinking"/>Checking…</div>}
                </article>}
              </div>

              {chatError && <div className="ceus-banner is-error" role="alert">{chatError}</div>}

              {confirmReset && (
                <div className="ceus-banner is-warn" role="alertdialog" aria-label="Start new conversation">
                  <div>Clear current chat history and start a fresh Ceus conversation?</div>
                  <div className="actions" style={{ marginTop: 8 }}>
                    <button type="button" className="btn btn-sm btn-danger" disabled={actionBusy} onClick={resetConversation}>
                      Clear &amp; start new
                    </button>
                    <button type="button" className="btn btn-sm" onClick={() => setConfirmReset(false)}>Cancel</button>
                  </div>
                </div>
              )}

              <form
                className="ceus-composer"
                onSubmit={e => { e.preventDefault(); sendMessage(); }}
              >
                {attachedEvent && (
                  <div className="ceus-context-chip">
                    <span>Attached: {attachedEvent.label}</span>
                    <button type="button" className="icon-btn" aria-label="Remove attached event" onClick={() => setAttachedEvent(null)}>
                      <X size={14} />
                    </button>
                  </div>
                )}
                <div className="ceus-composer-row">
                  <textarea ref={composerRef} id="ceus-input" aria-label="Message Ceus"
                    rows={1} maxLength={8000} placeholder="Ask Ceus…" value={draft}
                    onFocus={() => setFocused(true)} onBlur={() => setFocused(false)}
                    onChange={e => setDraft(e.target.value)}
                    onKeyDown={e => {
                      if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                        e.preventDefault();
                        sendMessage();
                      }
                    }}
                  />
                  {streaming ? (
                    <button type="button" className="ceus-send" aria-label="Stop response" onClick={() => abortRef.current?.abort()}>
                      <Square size={15} fill="currentColor" />
                    </button>
                  ) : (
                    <button type="submit" className="ceus-send" aria-label="Send message" disabled={!draft.trim() || actionBusy || confirmReset || unavailable}>
                      <ArrowUp size={20} strokeWidth={2.5} />
                    </button>
                  )}
                </div>
              </form>
            </div>
          )}

          {tab === "alerts" && (
            <div className="ceus-pane-scroll" role="region" aria-label="Alerts">
              <div className="ceus-pane-toolbar">
                <label className="check">
                  <input
                    type="checkbox"
                    checked={includeDismissed}
                    onChange={e => {
                      const next = e.target.checked;
                      includeDismissedRef.current = next;
                      setIncludeDismissed(next);
                      loadAlerts(next);
                    }}
                  />
                  Show dismissed
                </label>
                <div className="actions">
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={unreadCount === 0}
                    onClick={() => alertAction("/api/ceus/alerts/read-all")}
                  >
                    <CheckCheck size={14} aria-hidden="true" />Read all
                  </button>
                  <button
                    type="button"
                    className="btn btn-sm"
                    disabled={alerts.filter(a => !a.dismissed_at).length === 0}
                    onClick={() => alertAction("/api/ceus/alerts/dismiss-all")}
                  >
                    Dismiss all
                  </button>
                </div>
              </div>
              {alertsError && <div className="ceus-banner is-error" role="alert">{alertsError}</div>}
              {alerts.length === 0 ? (
                <div className="ceus-empty">
                  <CeusMark mood="happy" />
                  <h3>Inbox is clear</h3>
                  <p>New alerts and recoveries will appear here.</p>
                </div>
              ) : alerts.map(alert => (
                <article
                  key={alert.id}
                  className={`ceus-item${!alert.read_at ? " is-unread" : ""}${alert.severity === "critical" && alert.status === "active" ? " is-critical" : ""}`}
                >
                  <div className="ceus-item-head">
                    <span className={`badge ${alert.severity === "critical" ? "badge-rose" : alert.severity === "recovery" ? "badge-emerald" : "badge-amber"}`}>
                      {alert.severity}
                    </span>
                    <strong>{alert.title}</strong>
                    {alert.occurrences > 1 && <span className="badge badge-slate">{alert.occurrences}×</span>}
                  </div>
                  <p>{alert.summary}</p>
                  <div className="ceus-item-foot">
                    <span>{fmtTime(alert.last_ts)}{alert.event_id ? ` · #${alert.event_id}` : ""}</span>
                    <div className="actions">
                      <button
                        type="button"
                        className="btn btn-sm btn-primary"
                        onClick={() => investigate({ eventId: alert.event_id, title: alert.title, alertId: alert.id })}
                      >
                        Investigate
                      </button>
                      {!alert.read_at && (
                        <button type="button" className="btn btn-sm" onClick={() => alertAction(`/api/ceus/alerts/${alert.id}/read`)}>
                          Read
                        </button>
                      )}
                      {!alert.dismissed_at && (
                        <button type="button" className="btn btn-sm" onClick={() => alertAction(`/api/ceus/alerts/${alert.id}/dismiss`)}>
                          Dismiss
                        </button>
                      )}
                    </div>
                  </div>
                </article>
              ))}
            </div>
          )}

        </div>
      </dialog>
    </>
  );
}
