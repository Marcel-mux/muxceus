import { useCallback, useEffect, useState } from "react";
import type { TrackEvent } from "./types";

export const SESSION_ENDED = "muxceus:session-ended";

export function errorMessage(error: unknown) {
  return error instanceof Error ? error.message : "Could not complete the request. Please try again.";
}

export async function apiFetch<T = unknown>(url: string, options: RequestInit = {}): Promise<T> {
  const headers = new Headers(options.headers);
  headers.set("X-Requested-With", "muxceus");
  if (options.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  const response = await fetch(url, { ...options, headers, credentials: "same-origin" });
  if (response.status === 401 && url !== "/api/auth/login") {
    window.dispatchEvent(new Event(SESSION_ENDED));
  }
  const json = response.headers.get("content-type")?.includes("application/json");
  const data = json ? await response.json() : null;
  if (!response.ok) {
    const detail = data?.detail ?? data?.error;
    throw new Error(typeof detail === "string" ? detail : `Request failed (${response.status}). Please try again.`);
  }
  if (!json) throw new Error("Unexpected server response. Please try again.");
  return data as T;
}

interface Resource<T> {
  url: string;
  data: T | null;
  loading: boolean;
  error: string;
}

export function useResource<T>(url: string, intervalMs?: number, keepPreviousData = false) {
  const [state, setState] = useState<Resource<T>>({ url, data: null, loading: true, error: "" });
  const [version, setVersion] = useState(0);
  const reload = useCallback(() => setVersion(n => n + 1), []);
  useEffect(() => {
    const controller = new AbortController();
    let timer: number;
    async function load() {
      setState(prev => ({
        url,
        data: prev.url === url || keepPreviousData ? prev.data : null,
        loading: true,
        error: "",
      }));
      try {
        const data = await apiFetch<T>(url, { signal: controller.signal });
        if (!controller.signal.aborted) setState({ url, data, loading: false, error: "" });
      } catch (error) {
        if (!controller.signal.aborted) setState(prev => ({ ...prev, error: errorMessage(error), loading: false }));
      } finally {
        if (intervalMs && !controller.signal.aborted) timer = window.setTimeout(load, intervalMs);
      }
    }
    load();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [url, version, intervalMs, keepPreviousData]);
  if (state.url === url) return { ...state, reload };
  return { data: keepPreviousData ? state.data : null, error: "", loading: true, reload };
}

export function useEventStream(enabled: boolean, onEvent: (ev: TrackEvent) => void) {
  const [connected, setConnected] = useState(false);
  useEffect(() => {
    if (!enabled) return;
    const es = new EventSource("/api/stream", { withCredentials: true });
    es.addEventListener("ready", () => setConnected(true));
    es.onmessage = msg => {
      try {
        const ev: TrackEvent = JSON.parse(msg.data);
        if (ev?.id) onEvent(ev);
      } catch {
        // Ignore malformed messages without interrupting the stream.
      }
    };
    es.onerror = () => setConnected(false);
    return () => {
      es.close();
      setConnected(false);
    };
  }, [enabled, onEvent]);
  return connected;
}
