import type { TrackEvent } from "../types";

const names = new Map(Object.entries({
  codex: "Codex", antigravity: "Antigravity", hermes: "Hermes", t3code: "T3 Code",
  "9router": "9Router", "fs-watcher": "File watcher", "control-panel": "Control panel",
  ssh: "SSH", tailscale: "Tailscale", muxceus: "Muxceus", google: "Google", openai: "OpenAI",
  "hermes-dashboard": "Hermes dashboard", "hermes-gateway": "Hermes Gateway",
  "codex-gateway": "Codex Gateway", "agy-gateway": "Antigravity Gateway",
  ceus: "Ceus",
}));

export function displayName(id: string) {
  return names.get(id) ?? id;
}

const channels = new Map(Object.entries({
  "codex-t3": "T3 Code", "antigravity-t3": "T3 Code", "codex-cli": "CLI",
  "antigravity-cli": "CLI", "codex-mobile": "Codex Mobile", "antigravity-mobile": "Antigravity Mobile",
  "antigravity-remote": "Antigravity Remote", "antigravity-desktop": "Desktop (SSH)",
  "codex-gateway": "Discord", "agy-gateway": "Discord", "hermes-discord": "Discord",
  "hermes-cron": "Scheduled task", "hermes-local": "Local", "hermes-whatsapp": "WhatsApp",
  ceus: "Ceus",
  codex: "Unspecified", antigravity: "Unspecified",
}));

export function channelName(id: string) {
  return channels.get(id) ?? displayName(id);
}

const actions = new Map(Object.entries({
  create: "File created", modify: "File modified", delete: "File deleted",
  sensitive_create: "Sensitive file created", sensitive_modify: "Sensitive file modified",
  sensitive_delete: "Sensitive file deleted", thread_activity: "Thread updated",
  session_activity: "Session updated", conversation_activity: "Conversation updated",
  llm_request: "Model request", llm_error: "Model request failed", gateway_log: "Service log",
  gateway_error: "Service error", hermes_error: "Service error", service_state_change: "Service state changed",
  ssh_healthcheck: "SSH health check", ssh_login_accepted: "SSH login accepted", ssh_closed: "SSH disconnected",
  ceus_turn: "Ceus turn",
}));

function eventDetails(ev: TrackEvent): unknown {
  if (ev.details != null) return ev.details;
  if (!ev.details_json) return ev.details_json;
  try { return JSON.parse(ev.details_json); } catch { return ev.details_json; }
}

export function eventJson(ev: TrackEvent) {
  const { details_json, details, ...event } = ev;
  const data = eventDetails(ev);
  return JSON.stringify(data == null ? event : { ...event, details: data }, null, 2);
}

type Fact = [string, string];

export function presentEvent(ev: TrackEvent) {
  const details = eventDetails(ev);
  const field = (key: string) => {
    const value = details && typeof details === "object" && Reflect.get(details, key);
    return typeof value === "string" ? value.trim() : "";
  };
  const action = actions.get(ev.action) ?? ev.action.replaceAll("_", " ").replace(/^./, c => c.toUpperCase());
  const activity = ev.category === "agent" || ev.category === "model";
  const file = ev.source === "fs-watcher" || ev.category === "file";
  const service = ev.category === "gateway";
  const t3 = ev.source === "t3code" && activity;
  const selected = field("selected_model") || ev.selected_model;
  const facts: Fact[] = [];
  const add = (label: string, value?: string | null) => {
    if (value) facts.push([label, value]);
  };
  if (service) add("Service", displayName(ev.gateway || ev.source));
  if (activity || file) {
    const inferred = file || ev.confidence === "inferred";
    const agent = ev.agent && ev.confidence !== "unknown" ? displayName(ev.agent) : "";
    if (file && (ev.agent === "git" || ev.agent === "t3code")) {
      add("Possible tool", displayName(ev.agent));
    } else {
      add(inferred && agent ? "Possible agent" : "Agent", agent || (file ? "Unattributed" : "Not recorded"));
    }
  }
  if (activity) {
    add("Gateway", ev.gateway ? channelName(ev.gateway) : "Not recorded");
    add(t3 ? "Selected model" : "Model", selected || (ev.model !== "unknown" && ev.model) || "Not recorded");
    if (!t3 && ev.provider && ev.provider !== "unknown") add("Provider", displayName(ev.provider));
  }
  if (!activity && !file && !service) {
    add("Source", displayName(ev.gateway || ev.source));
    add("Device", ev.device_name || ev.device_ip);
  }
  add("Project", ev.project);
  let subject = ev.summary;
  if (file && ev.file_path) subject = ev.file_path;
  if (ev.category === "agent") {
    subject = field("title") || ev.summary.match(/^(?:Codex thread|Hermes \(.*?\) session) '(.*)' \[/s)?.[1] || ev.summary;
  }
  if (ev.source === "9router" && ev.action === "llm_request" && ev.input_tokens != null && ev.output_tokens != null) {
    const tokens = ev.input_tokens + (ev.cached_input_tokens ?? 0) + ev.output_tokens;
    subject = tokens.toLocaleString("en-US") + " tokens";
  }

  const context: Fact[] = [...facts];
  if (activity && ev.gateway) context.push(["Gateway ID", ev.gateway]);
  if (t3 && ev.provider) context.push(["T3 instance", ev.provider]);
  if (ev.status) context.push(["Status", ev.status]);
  if (ev.duration_ms != null) context.push(["Duration", (ev.duration_ms / 1000).toLocaleString("en-US") + " s"]);
  if (field("model_variant")) context.push(["Variant", field("model_variant")]);
  if (ev.device_ip && ev.device_name) context.push(["IP address", ev.device_ip]);
  if (ev.actor && ev.actor !== "unknown") context.push([file ? "Possible actor" : "Actor", ev.actor]);
  if (file && ev.confidence) context.push(["Attribution", ev.confidence === "exact" ? "Path match only" : ev.confidence]);
  context.push(["Recorded by", displayName(ev.source)]);
  return { action, subject, facts, context };
}
