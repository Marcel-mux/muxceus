import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  Bell, Brain, CheckCheck, MessageSquare, Minimize2, Plus, RotateCcw,
  Send, Square, Trash2, TriangleAlert, X,
} from "lucide-react";
import { apiFetch, errorMessage, SESSION_ENDED } from "../api";
import { CeusMark } from "./CeusMark";
import { fmtNum, fmtTime } from "./ui";
import type {
  CeusAlert,
  CeusMemoryBudget,
  CeusMemoryItem,
  CeusMessage,
  CeusStatusResponse,
} from "../types";
import "./ceus.css";

type CeusTab = "chat" | "alerts" | "memory";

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

const DEFAULT_MODELS = [
  { id: "gemini-helium-xhigh", label: "Helium Extra", description: "Default high-reasoning model." },
  { id: "gemini-4-hydrogen-xhigh", label: "Hydrogen Extra", description: "Alternative high-reasoning model." },
];

const QUICK_PROMPTS = [
  "Summarize recent errors and service health",
  "How are tokens and host resources trending in the last 24h?",
  "Which projects changed recently?",
];

const TIMEFRAMES = [
  { value: "", label: "Auto" },
  { value: "1", label: "1h" },
  { value: "6", label: "6h" },
  { value: "24", label: "24h" },
  { value: "168", label: "7d" },
  { value: "720", label: "30d" },
];

function modelLabel(models: { id: string; label: string }[], id?: string | null) {
  if (!id) return "";
  return models.find(m => m.id === id)?.label ?? id;
}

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
  const [selectedModel, setSelectedModel] = useState("gemini-helium-xhigh");
  const [timeframe, setTimeframe] = useState("");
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

  const [memory, setMemory] = useState<CeusMemoryItem[]>([]);
  const [memoryBudget, setMemoryBudget] = useState<CeusMemoryBudget | null>(null);
  const [memoryDraft, setMemoryDraft] = useState("");
  const [memoryCat, setMemoryCat] = useState<"note" | "preference">("note");
  const [editingMemId, setEditingMemId] = useState<number | null>(null);
  const [editingMemText, setEditingMemText] = useState("");
  const [memoryError, setMemoryError] = useState("");

  const fabRef = useRef<HTMLButtonElement>(null);
  const dialogRef = useRef<HTMLDialogElement>(null);
  const composerRef = useRef<HTMLTextAreaElement>(null);
  const messagesEndRef = useRef<HTMLDivElement>(null);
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
    try {
      const [st, hist] = await Promise.all([
        apiFetch<CeusStatusResponse>("/api/ceus/status"),
        apiFetch<{ state: CeusStatusResponse["state"]; messages: CeusMessage[] }>("/api/ceus/history?limit=120"),
      ]);
      setStatus(st);
      setSelectedModel(st.state.selected_model || st.default_model);
      setMessages(hist.messages);
      setUnreadCount(st.unread_alerts);
      setStatusError("");
    } catch (err) {
      setStatusError(errorMessage(err));
    }
  }, []);

  const loadMemory = useCallback(async () => {
    try {
      const data = await apiFetch<{ items: CeusMemoryItem[]; budget: CeusMemoryBudget }>("/api/ceus/memory");
      setMemory(data.items);
      setMemoryBudget(data.budget);
      setMemoryError("");
    } catch (err) {
      setMemoryError(errorMessage(err));
    }
  }, []);

  // Load initial read-only state once on mount.
  useEffect(() => {
    loadStatusAndHistory();
    loadAlerts(false);
    loadMemory();
  }, [loadStatusAndHistory, loadAlerts, loadMemory]);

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

  useEffect(() => {
    if (open && tab === "chat") {
      messagesEndRef.current?.scrollIntoView({ behavior: "auto", block: "end" });
    }
  }, [open, tab, messages.length, streamText]);

  const closePanel = useCallback(() => {
    setOpen(false);
    setConfirmReset(false);
    window.setTimeout(() => fabRef.current?.focus(), 0);
  }, []);

  function openPanel(nextTab?: CeusTab) {
    if (nextTab) setTab(nextTab);
    setOpen(true);
    loadStatusAndHistory();
    loadAlerts();
    loadMemory();
  }

  function investigate(opts: { eventId: number | null; title: string; alertId?: number | null }) {
    if (opts.alertId) {
      apiFetch(`/api/ceus/alerts/${opts.alertId}/read`, { method: "POST" })
        .then(() => loadAlerts())
        .catch(() => {});
    }
    setTab("chat");
    setOpen(true);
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

  async function handleModelChange(nextModel: string) {
    setSelectedModel(nextModel);
    setChatError("");
    try {
      await apiFetch("/api/ceus/model", { method: "PUT", body: JSON.stringify({ model: nextModel }) });
    } catch (err) {
      setChatError(errorMessage(err));
    }
  }

  async function sendMessage(overridePrompt?: string) {
    const prompt = (overridePrompt ?? draft).trim();
    if (!prompt || streaming) return;
    setChatError("");
    setStreaming(true);
    setStreamText("");
    if (overridePrompt === undefined) setDraft("");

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
          model: selectedModel,
          selected_event_id: attachedEvent?.id ?? null,
          timeframe_hours: timeframe ? Number(timeframe) : null,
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
          if (frame.event === "start" && payload.user_message) {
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
            setChatError(typeof payload.message === "string" ? payload.message : "Ceus could not complete the request.");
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
      abortRef.current = null;
      setStreaming(false);
      setStreamText("");
    }
  }

  async function compactConversation() {
    setActionBusy(true);
    setChatError("");
    try {
      await apiFetch("/api/ceus/compact", { method: "POST" });
      await loadStatusAndHistory();
    } catch (err) {
      setChatError(errorMessage(err));
    } finally {
      setActionBusy(false);
    }
  }

  async function resetConversation() {
    setActionBusy(true);
    setChatError("");
    try {
      await apiFetch("/api/ceus/reset", { method: "POST", body: JSON.stringify({ clear_messages: true }) });
      setMessages([]);
      setConfirmReset(false);
      setAttachedEvent(null);
      await loadStatusAndHistory();
    } catch (err) {
      setChatError(errorMessage(err));
    } finally {
      setActionBusy(false);
    }
  }

  async function saveMemory(e: React.FormEvent) {
    e.preventDefault();
    if (!memoryDraft.trim()) return;
    setMemoryError("");
    try {
      const res = await apiFetch<{ item: CeusMemoryItem; budget: CeusMemoryBudget }>("/api/ceus/memory", {
        method: "POST",
        body: JSON.stringify({ content: memoryDraft.trim(), category: memoryCat }),
      });
      setMemory(prev => [...prev, res.item]);
      setMemoryBudget(res.budget);
      setMemoryDraft("");
    } catch (err) {
      setMemoryError(errorMessage(err));
    }
  }

  async function updateMemory(item: CeusMemoryItem) {
    if (!editingMemText.trim()) return;
    setMemoryError("");
    try {
      const res = await apiFetch<{ item: CeusMemoryItem; budget: CeusMemoryBudget }>(`/api/ceus/memory/${item.id}`, {
        method: "PUT",
        body: JSON.stringify({ content: editingMemText.trim(), category: item.category }),
      });
      setMemory(prev => prev.map(m => m.id === item.id ? res.item : m));
      setMemoryBudget(res.budget);
      setEditingMemId(null);
      setEditingMemText("");
    } catch (err) {
      setMemoryError(errorMessage(err));
    }
  }

  async function deleteMemory(id: number) {
    setMemoryError("");
    try {
      const res = await apiFetch<{ budget: CeusMemoryBudget }>(`/api/ceus/memory/${id}`, { method: "DELETE" });
      setMemory(prev => prev.filter(m => m.id !== id));
      setMemoryBudget(res.budget);
    } catch (err) {
      setMemoryError(errorMessage(err));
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

  const models = status?.models?.length ? status.models : DEFAULT_MODELS;
  const worker = status?.worker;
  const workerUnavailable = Boolean(status && (!status.enabled || !worker?.available));
  const hasCriticalToast = toasts.some(t => t.severity === "critical");
  const statusDot = streaming
    ? "dot-amber"
    : worker?.available ? "dot-green" : "dot-red";
  const statusText = streaming
    ? "Answering…"
    : !status ? "Checking…"
    : !status.enabled ? "Disabled"
    : worker?.available ? "Ready" : "Offline";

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
                <TriangleAlert size={15} aria-hidden="true" />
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
        data-critical={hasCriticalToast ? "true" : undefined}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={unreadCount > 0 ? `Open Ceus assistant (${unreadCount} unread alerts)` : "Open Ceus assistant"}
        onClick={() => openPanel()}
      >
        <CeusMark size={24} />
        <span className="ceus-fab-label">Ceus</span>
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
            <span className="ceus-brand-pill"><CeusMark size={20} /></span>
            <div className="ceus-title-wrap">
              <h2>Ceus</h2>
              <span className="ceus-subtitle">
                <span className={`dot ${statusDot}`} aria-hidden="true" />
                {statusText} · Read-only
              </span>
            </div>
            <button type="button" className="icon-btn" aria-label="Close Ceus" onClick={closePanel}>
              <X size={18} aria-hidden="true" />
            </button>
          </header>

          <div className="ceus-tabs" role="tablist" aria-label="Ceus sections">
            <button
              type="button"
              role="tab"
              className="ceus-tab"
              aria-selected={tab === "chat"}
              onClick={() => setTab("chat")}
            >
              <MessageSquare size={15} aria-hidden="true" />Chat
            </button>
            <button
              type="button"
              role="tab"
              className="ceus-tab"
              aria-selected={tab === "alerts"}
              onClick={() => { setTab("alerts"); loadAlerts(); }}
            >
              <Bell size={15} aria-hidden="true" />Alerts
              {unreadCount > 0 && <span className="ceus-tab-count">{unreadCount > 99 ? "99+" : unreadCount}</span>}
            </button>
            <button
              type="button"
              role="tab"
              className="ceus-tab"
              aria-selected={tab === "memory"}
              onClick={() => { setTab("memory"); loadMemory(); }}
            >
              <Brain size={15} aria-hidden="true" />Memory
            </button>
          </div>

          {tab === "chat" && (
            <div className="ceus-body" role="tabpanel" aria-label="Chat">
              <div className="ceus-controls-bar">
                <label className="sr-only" htmlFor="ceus-model">Model</label>
                <select
                  id="ceus-model"
                  className="select"
                  value={selectedModel}
                  disabled={streaming}
                  onChange={e => handleModelChange(e.target.value)}
                >
                  {models.map(m => <option key={m.id} value={m.id}>{m.label}</option>)}
                </select>
                <label className="sr-only" htmlFor="ceus-timeframe">Timeframe</label>
                <select
                  id="ceus-timeframe"
                  className="select ceus-tf"
                  value={timeframe}
                  disabled={streaming}
                  onChange={e => setTimeframe(e.target.value)}
                >
                  {TIMEFRAMES.map(t => <option key={t.value} value={t.value}>{t.label}</option>)}
                </select>
              </div>

              {statusError && (
                <div className="ceus-banner is-error" role="alert">Could not reach Ceus API: {statusError}</div>
              )}
              {workerUnavailable && (
                <div className="ceus-banner is-warn" role="status">
                  {worker?.reason || "Ceus worker is offline. Alerts and history remain available."}
                </div>
              )}
              {attachedEvent && (
                <div className="ceus-context-chip">
                  <span>Attached: {attachedEvent.label}</span>
                  <button
                    type="button"
                    className="icon-btn"
                    aria-label="Remove attached event"
                    onClick={() => setAttachedEvent(null)}
                  >
                    <X size={14} aria-hidden="true" />
                  </button>
                </div>
              )}

              <div className="ceus-messages" role="log" aria-live="polite" aria-label="Ceus conversation">
                {messages.length === 0 && !streaming && (
                  <div className="ceus-welcome">
                    <span className="ceus-brand-pill"><CeusMark size={22} /></span>
                    <h3>Ask Ceus about {hostLabel}</h3>
                    <p>Private read-only assistant. Answers in your language with live redacted telemetry and event IDs.</p>
                    <div className="ceus-prompts">
                      {QUICK_PROMPTS.map(p => (
                        <button
                          key={p}
                          type="button"
                          className="btn btn-sm"
                          disabled={workerUnavailable}
                          onClick={() => sendMessage(p)}
                        >
                          {p}
                        </button>
                      ))}
                    </div>
                  </div>
                )}

                {messages.map(msg => (
                  <article
                    key={msg.id}
                    className={`ceus-msg ${msg.role === "user" ? "is-user" : "is-assistant"}${msg.status === "error" ? " is-error" : ""}`}
                  >
                    <div>{msg.content}</div>
                    <div className="ceus-msg-meta">
                      <span>{msg.role === "user" ? "You" : "Ceus"}</span>
                      <span>{fmtTime(msg.created_ts)}</span>
                      {msg.role === "assistant" && msg.actual_model && <span>{modelLabel(models, msg.model) || msg.actual_model}</span>}
                      {msg.role === "assistant" && (msg.input_tokens != null || msg.output_tokens != null) && (
                        <span>
                          {fmtNum((msg.input_tokens ?? 0) + (msg.cached_input_tokens ?? 0) + (msg.output_tokens ?? 0))} tok
                        </span>
                      )}
                      {msg.status === "truncated" && <span className="badge badge-amber">Truncated</span>}
                      {msg.status === "cancelled" && <span className="badge badge-slate">Cancelled</span>}
                      {msg.cited_event_ids?.slice(0, 4).map(eid => (
                        <span key={eid} className="ceus-cite">#{eid}</span>
                      ))}
                    </div>
                  </article>
                ))}

                {streaming && (
                  <article className="ceus-msg is-assistant">
                    <div>{streamText || "Thinking…"}<span className="ceus-streaming-dot" aria-hidden="true" /></div>
                  </article>
                )}
                <div ref={messagesEndRef} />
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
                <div className="ceus-composer-row">
                  <label className="sr-only" htmlFor="ceus-input">Message Ceus</label>
                  <textarea
                    ref={composerRef}
                    id="ceus-input"
                    className="textarea"
                    rows={2}
                    maxLength={8000}
                    placeholder={workerUnavailable ? "Ceus worker offline — messages require muxceus-ceus.service" : "Ask about events, services, files, or tokens…"}
                    value={draft}
                    onChange={e => setDraft(e.target.value)}
                    onKeyDown={e => {
                      if (e.key === "Enter" && !e.shiftKey) {
                        e.preventDefault();
                        sendMessage();
                      }
                    }}
                  />
                  {streaming ? (
                    <button
                      type="button"
                      className="btn btn-danger"
                      aria-label="Stop response"
                      onClick={() => abortRef.current?.abort()}
                    >
                      <Square size={15} aria-hidden="true" />Stop
                    </button>
                  ) : (
                    <button
                      type="submit"
                      className="btn btn-primary"
                      aria-label="Send message"
                      disabled={!draft.trim() || actionBusy}
                    >
                      <Send size={15} aria-hidden="true" />Send
                    </button>
                  )}
                </div>
                <div className="ceus-composer-foot">
                  <span>Enter to send · Shift+Enter newline</span>
                  <div className="ceus-composer-tools">
                    <button
                      type="button"
                      className="btn btn-sm"
                      title="Compact on-disk conversation storage (separate from native context auto-compaction)"
                      disabled={streaming || actionBusy || !status?.state.conversation_id || workerUnavailable}
                      onClick={compactConversation}
                    >
                      <Minimize2 size={13} aria-hidden="true" />Compact storage
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={streaming || actionBusy || (messages.length === 0 && !status?.state.conversation_id)}
                      onClick={() => setConfirmReset(true)}
                    >
                      <RotateCcw size={13} aria-hidden="true" />New
                    </button>
                  </div>
                </div>
              </form>
            </div>
          )}

          {tab === "alerts" && (
            <div className="ceus-pane-scroll" role="tabpanel" aria-label="Alerts">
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
                <div className="ceus-welcome">
                  <Bell size={24} aria-hidden="true" />
                  <h3>Inbox is clear</h3>
                  <p>Grouped warnings, critical failures, and recoveries appear here automatically—even when Ceus CLI is offline.</p>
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

          {tab === "memory" && (
            <div className="ceus-pane-scroll" role="tabpanel" aria-label="Memory">
              <div className="ceus-budget">
                <span>Persistent owner notes (redacted)</span>
                <span>{memoryBudget ? `${memoryBudget.count}/${memoryBudget.max_count} · ${memoryBudget.chars}/${memoryBudget.max_chars}` : "–"}</span>
              </div>
              {memoryError && <div className="ceus-banner is-error" role="alert">{memoryError}</div>}
              <form className="ceus-memory-form" onSubmit={saveMemory}>
                <div className="actions">
                  <label className="sr-only" htmlFor="ceus-mem-cat">Category</label>
                  <select
                    id="ceus-mem-cat"
                    className="select"
                    value={memoryCat}
                    onChange={e => setMemoryCat(e.target.value as "note" | "preference")}
                  >
                    <option value="note">Note</option>
                    <option value="preference">Preference</option>
                  </select>
                </div>
                <label className="sr-only" htmlFor="ceus-mem-input">Memory note</label>
                <textarea
                  id="ceus-mem-input"
                  className="textarea"
                  maxLength={400}
                  placeholder="Add a note or preference for Ceus (no secrets)…"
                  value={memoryDraft}
                  onChange={e => setMemoryDraft(e.target.value)}
                />
                <div className="actions">
                  <button type="submit" className="btn btn-sm btn-primary" disabled={!memoryDraft.trim()}>
                    <Plus size={14} aria-hidden="true" />Save note
                  </button>
                </div>
              </form>

              {memory.length === 0 ? (
                <div className="ceus-welcome">
                  <Brain size={24} aria-hidden="true" />
                  <h3>No saved notes</h3>
                  <p>Save owner preferences or recurring host context. Notes never grant tool access.</p>
                </div>
              ) : memory.map(item => (
                <article key={item.id} className="ceus-item">
                  <div className="ceus-item-head">
                    <span className="badge badge-slate">{item.category}</span>
                    <span className="dim mono">{fmtTime(item.updated_ts)}</span>
                  </div>
                  {editingMemId === item.id ? (
                    <>
                      <textarea
                        className="textarea"
                        aria-label="Edit memory note"
                        maxLength={400}
                        value={editingMemText}
                        onChange={e => setEditingMemText(e.target.value)}
                      />
                      <div className="actions">
                        <button type="button" className="btn btn-sm btn-primary" onClick={() => updateMemory(item)}>Save</button>
                        <button type="button" className="btn btn-sm" onClick={() => setEditingMemId(null)}>Cancel</button>
                      </div>
                    </>
                  ) : (
                    <>
                      <p>{item.content}</p>
                      <div className="actions">
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() => { setEditingMemId(item.id); setEditingMemText(item.content); }}
                        >
                          Edit
                        </button>
                        <button
                          type="button"
                          className="btn btn-sm btn-danger"
                          aria-label={`Delete memory note ${item.id}`}
                          onClick={() => deleteMemory(item.id)}
                        >
                          <Trash2 size={13} aria-hidden="true" />Delete
                        </button>
                      </div>
                    </>
                  )}
                </article>
              ))}
            </div>
          )}
        </div>
      </dialog>
    </>
  );
}
