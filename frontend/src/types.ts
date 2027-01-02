export type PageKey =
  | "overview"
  | "live"
  | "agents"
  | "projects"
  | "gateways"
  | "devices"
  | "files"
  | "controls"
  | "settings";

export interface AuthState {
  authenticated: boolean;
  username?: string;
  is_ceus_owner?: boolean;
  ceus_enabled?: boolean;
  require_totp: boolean;
  client_ip: string;
  device_name: string;
  host_label?: string;
  watch_root?: string;
}

export interface TrackEvent {
  id: number;
  ts: string;
  ts_ms: number;
  source: string;
  category: string;
  action: string;
  severity: "debug" | "info" | "warning" | "critical";
  actor: string;
  agent?: string | null;
  provider?: string | null;
  model?: string | null;
  gateway?: string | null;
  device_name?: string | null;
  device_ip?: string | null;
  project?: string | null;
  file_path?: string | null;
  confidence?: "exact" | "inferred" | "unknown" | null;
  status?: string | null;
  duration_ms?: number | null;
  input_tokens?: number | null;
  cached_input_tokens?: number | null;
  output_tokens?: number | null;
  cost_usd?: number | null;
  summary: string;
  details_json?: string | null;
  details?: unknown;
  selected_model?: string | null;
  discord_sent?: number;
}

export interface UnitStatus {
  unit: string;
  scope: "system" | "user";
  active_state: string;
  sub_state: string;
  pid: number;
  mem_bytes: number;
  active_since?: string;
  allowlisted?: boolean;
  listen_port?: number | null;
  port_open?: boolean;
  latency_ms?: number | null;
}

export interface DeviceRecord {
  ip: string;
  hostname: string;
  dns_name: string;
  os: string;
  tags_json: string;
  is_online: number;
  is_owner: number;
  first_seen: string;
  last_seen?: string | null;
  last_event_ts?: string | null;
}

export interface FileChangeRecord {
  id: number;
  event_id?: number | null;
  ts: string;
  ts_ms: number;
  file_path: string;
  project?: string | null;
  op: "create" | "modify" | "delete" | string;
  actor: string;
  agent?: string | null;
  confidence: "exact" | "inferred" | "unknown";
  size_before?: number | null;
  size_after?: number | null;
  is_sensitive: number;
  is_git_repo: number;
  git_root?: string | null;
  diff_summary?: string | null;
  snapshot_id?: number | null;
  rolled_back_at?: string | null;
}

export interface ProcessRecord {
  pid: number;
  ppid: number;
  user: string;
  cpu_pct: number;
  mem_pct: number;
  rss_bytes: number;
  etime: string;
  comm: string;
  cmd: string;
  protected: boolean;
  protected_reason: string;
}

export interface Fail2banStatus {
  available: boolean;
  jails: {
    jail: string;
    currently_failed: number;
    total_banned: number;
    banned_ips: string[];
  }[];
  error?: string;
}

export interface AuditRecord {
  id: number;
  ts: string;
  user_id: string;
  client_ip: string;
  device_name?: string | null;
  action_type: string;
  target: string;
  params_json?: string | null;
  result: string;
  detail: string;
}

export interface RuntimeSettings {
  retention_days: number;
  snapshot_quota_bytes: number;
  snapshot_max_file_bytes: number;
  file_debounce_seconds: number;
  discord_enabled: boolean;
  discord_guild_id: string;
  discord_channel_name: string;
  discord_debounce_seconds: number;
  discord_min_severity: string;
  discord_notify_file_changes: boolean;
  discord_notify_ssh_healthchecks: boolean;
  enforce_ip_allowlist: boolean;
  allowed_tailscale_ips: string[];
  extra_ignore_substrings: string[];
  session_ttl_hours: number;
  require_totp: boolean;
  watch_enabled: boolean;
}

export interface DiscordStatus {
  enabled: boolean;
  guild_id: string;
  channel_name: string;
  channel_id?: string | null;
  token_available: boolean;
  token_source?: string | null;
  sent_count: number;
  last_sent_at?: string | null;
  last_error?: string | null;
}

export interface SnapshotStats {
  count: number;
  total_orig_bytes: number;
  total_gz_bytes: number;
  quota_bytes: number;
}

export interface ProjectGitInfo {
  is_repo: boolean;
  branch: string | null;
  dirty_count: number;
  last_commit_at: string | null;
}

export interface ProjectRecord {
  key: string;
  filter_key: string;
  name: string;
  path: string;
  location: "workspace" | "nested" | "t3" | "external" | string;
  exists: boolean;
  status: "active" | "idle" | "missing" | string;
  sources: string[];
  has_t3: boolean;
  git: ProjectGitInfo | null;
  events: number;
  agent_events: number;
  file_changes: number;
  alerts: number;
  last_activity_ts: string | null;
  last_activity_ms: number;
}

export interface ProjectsResponse {
  days: number;
  summary: {
    total: number;
    active: number;
    idle: number;
    missing: number;
    dirty_git: number;
    in_t3: number;
    system_buckets: number;
    system_events: number;
  };
  projects: ProjectRecord[];
}

export interface CeusModelOption {
  id: string;
  label: string;
  description: string;
}

export interface CeusStateInfo {
  conversation_id: string | null;
  selected_model: string;
  last_compacted_at: string | null;
  updated_at: string | null;
}

export interface CeusWorkerInfo {
  available: boolean;
  state: "ready" | "busy" | "offline" | "unavailable" | "disabled" | string;
  reason: string;
  binary_present?: boolean;
  busy: boolean;
  worker_alive: boolean;
  idle_timeout_sec?: number;
  isolated_home?: boolean;
  non_root?: boolean;
}

export interface CeusMemoryBudget {
  count: number;
  max_count: number;
  chars: number;
  max_chars: number;
  max_item_chars: number;
}

export interface CeusStatusResponse {
  enabled: boolean;
  state: CeusStateInfo;
  default_model: string;
  models: CeusModelOption[];
  worker: CeusWorkerInfo;
  unread_alerts: number;
  memory_budget: CeusMemoryBudget;
}

export interface CeusMessage {
  id: number;
  conversation_id: string | null;
  role: "user" | "assistant";
  content: string;
  model: string | null;
  actual_model: string | null;
  status: "complete" | "error" | "cancelled" | "truncated" | string;
  error_code: string | null;
  selected_event_id: number | null;
  context_domains: string[];
  cited_event_ids: number[];
  input_tokens: number | null;
  cached_input_tokens: number | null;
  output_tokens: number | null;
  thinking_tokens: number | null;
  duration_ms: number | null;
  created_ts: string;
  created_ms: number;
}

export interface CeusMemoryItem {
  id: number;
  content: string;
  category: "note" | "preference" | string;
  created_ts: string;
  created_ms: number;
  updated_ts: string;
}

export interface CeusAlert {
  id: number;
  event_id: number | null;
  group_key: string;
  severity: "warning" | "critical" | "recovery";
  status: "active" | "recovered";
  source: string;
  category: string;
  action: string;
  title: string;
  summary: string;
  occurrences: number;
  first_ts: string;
  first_ms: number;
  last_ts: string;
  last_ms: number;
  dismissed_at: string | null;
  read_at: string | null;
}
