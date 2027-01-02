import path from "node:path";

export function heatmapFor(series, size) {
  return Object.fromEntries(["total", "agents", "files", "alerts"].map(metric => [
    metric, series.flatMap(bucket => Array.from({ length: size }, (_, i) =>
      Math.floor(bucket[metric] / size) + Number(i < bucket[metric] % size))),
  ]));
}

// All requests, including static assets, are handled in this browser context.
export async function mountConsole(page, { loggedIn = true, empty = false, root = process.env.UI_DIST || "dist", override } = {}) {
  const requests = [];
  const now = Date.now();
  const ts = new Date(now).toISOString();
  const device = { client_ip: "192.0.2.18", device_name: "workstation", host_label: "console-host", watch_root: "/srv/workspace", require_totp: true };
  const units = (empty ? [] : ["gateway-a", "proxy-b", "worker-c", "codex-bridge", "hermes-gateway", "mobile-sync", "bot-bridge", "avatar-svc", "t3code", "agent-daemon"]).map((name, i) => ({
    unit: name + ".service", scope: i < 8 ? "system" : "user", active_state: i === 2 ? "failed" : "active",
    sub_state: i === 2 ? "failed" : "running", pid: 1140 + i, mem_bytes: 133018098,
    listen_port: 5041, port_open: i !== 2, latency_ms: 0.43, allowlisted: true,
  }));
  const events = (empty ? [] : ["codex", "hermes", "9router", "ssh", "fs-watcher"]).map((source, i) => ({
    id: 37 - i, source, ts: new Date(now - 100000 * i).toISOString(), ts_ms: now - 100000 * i,
    action: ["thread_activity", "session_activity", "llm_error", "login", "modify"][i],
    category: ["agent", "agent", "model", "network", "file"][i], severity: i === 2 ? "warning" : "info",
    actor: "operator", project: "example-app", confidence: i === 4 ? "inferred" : "exact",
    model: i < 3 ? "example-model" : null, details_json: i === 0 ? "invalid" : "{}",
    summary: ["Updated the console event filter", "Session started from workstation", "Gateway request timed out", "New session on workstation", "Updated frontend/src/pages/OverviewPage.tsx"][i],
  }));
  const snapshots = { count: 241, total_gz_bytes: 4589630, quota_bytes: 2147483648 };
  const discord = { enabled: true, channel_name: "muxceus", guild_id: "test", channel_id: "local", token_available: true, sent_count: 5 };
  const settings = { retention_days: 30, watch_enabled: true, discord_enabled: true, discord_notify_file_changes: true, discord_debounce_seconds: 12, enforce_ip_allowlist: true, allowed_tailscale_ips: [device.client_ip], extra_ignore_substrings: [] };
  const files = empty ? [] : [1, 2].map(id => ({ id, ts, project: "example-app", op: "modify", file_path: "/srv/workspace/example-app/frontend/src/pages/LiveFeedPage.tsx", actor: "operator", confidence: "exact", size_after: 14500, snapshot_id: id, diff_summary: "-old\n+new" }));
  const series = (counts, offset) => counts.map((count, i) => {
    const n = empty ? 0 : count;
    return {
      bucket_ms: now - (offset - i) * 3600000, total: n,
      files: Math.floor(n / 4), alerts: Math.floor(n / (offset === 24 ? 11 : 8)),
      agents: Math.floor(n * (.22 + (i % 5) * .05)),
    };
  });
  const hourly = series([31, 42, 39, 37, 54, 71, 81, 79, 85, 104, 109, 93, 76, 66, 70, 82, 77, 54, 49, 61, 94, 98, 87, 88], 24);
  const previous = series([93, 71, 32, 29, 40, 51, 58, 55, 45, 40, 43, 50, 52, 48, 40, 33, 26, 19, 22, 30, 38, 42, 37, 30], 48);
  const total = key => hourly.reduce((sum, item) => sum + item[key], 0);
  const models = empty ? [] : ["atlas-2.0", "example-model", "local-model"].map((model, i) =>
    ({ model, provider: "local", calls: 43 - i * 7, tokens: 8100, input_tokens: 7600, cached_input_tokens: 4200, output_tokens: 500, cost_usd: 1.23, gateway: "9router", last_used: ts }));
  const gateways = empty ? [] : [
    { gateway: "antigravity-t3", runs: 14, errors: 0, input_tokens: 9000, cached_input_tokens: 3200, output_tokens: 400, cost_usd: 1.2 },
    { gateway: "codex-t3", runs: 12, errors: 1, input_tokens: 4200, cached_input_tokens: 18000, output_tokens: 310, cost_usd: 0.45 },
    { gateway: "9router", runs: 43, errors: 0, input_tokens: 7600, cached_input_tokens: 4200, output_tokens: 500, cost_usd: 1.23 },
  ];
  const modelShareSummary = {
    top: models.slice(0, 3).map(m => ({ model: m.model, provider: m.provider, calls: m.calls, tokens: m.tokens })),
    others: null,
    total_tokens: models.reduce((sum, m) => sum + m.tokens, 0),
    total_calls: models.reduce((sum, m) => sum + m.calls, 0),
  };
  const bans = { available: true, jails: [{jail: "sshd", currently_failed: 0, total_banned: 3, banned_ips: empty ? [] : ["192.0.2.87"]}] };
  const projectsList = empty ? [] : [
    {
      key: "demo-api", filter_key: "demo-api", name: "demo-api", path: "/home/dev/projects/demo-api",
      location: "workspace", exists: true, status: "active", sources: ["t3code", "workspace"], has_t3: true,
      git: { is_repo: true, branch: "main", dirty_count: 2, last_commit_at: ts },
      events: 905, agent_events: 434, file_changes: 471, alerts: 3, last_activity_ts: ts, last_activity_ms: now,
    },
    {
      key: "demo-web", filter_key: "demo-web", name: "demo-web", path: "/home/dev/projects/demo-web",
      location: "workspace", exists: true, status: "idle", sources: ["t3code", "workspace"], has_t3: true,
      git: { is_repo: true, branch: "main", dirty_count: 0, last_commit_at: ts },
      events: 0, agent_events: 0, file_changes: 0, alerts: 0, last_activity_ts: null, last_activity_ms: 0,
    },
    {
      key: "docs-site", filter_key: "docs-site", name: "docs-site", path: "/home/dev/.t3/projects/docs-site",
      location: "t3", exists: true, status: "idle", sources: ["t3-dir", "t3code"], has_t3: true,
      git: null,
      events: 0, agent_events: 0, file_changes: 0, alerts: 0, last_activity_ts: null, last_activity_ms: 0,
    },
  ];
  const ceusState = {
    conversation_id: null,
    selected_model: "gemini-helium-xhigh",
    last_compacted_at: null,
    updated_at: ts,
  };
  const ceusModels = [
    { id: "gemini-helium-xhigh", label: "Helium Extra", description: "Default high-reasoning model." },
    { id: "gemini-4-hydrogen-xhigh", label: "Hydrogen Extra", description: "Alternative high-reasoning model." },
  ];
  const ceusMessages = [];
  const ceusMemory = [];
  const ceusAlerts = [];
  const ceusBudget = () => ({
    count: ceusMemory.length,
    max_count: 40,
    chars: ceusMemory.reduce((s, m) => s + m.content.length, 0),
    max_chars: 4000,
    max_item_chars: 400,
  });
  const result = {
    "ceus/status": {
      enabled: true,
      state: ceusState,
      default_model: "gemini-helium-xhigh",
      models: ceusModels,
      worker: { available: true, state: "ready", reason: "", binary_present: true, busy: false, worker_alive: false, isolated_home: true, non_root: true },
      unread_alerts: 0,
      memory_budget: ceusBudget(),
    },
    "ceus/history": { state: ceusState, messages: ceusMessages },
    "ceus/memory": { items: ceusMemory, budget: ceusBudget() },
    "ceus/alerts": { alerts: ceusAlerts, unread_count: 0 },
    projects: {
      days: 0,
      summary: {
        total: projectsList.length,
        active: projectsList.filter(p => p.status === "active").length,
        idle: projectsList.filter(p => p.status === "idle").length,
        missing: 0,
        dirty_git: projectsList.filter(p => (p.git?.dirty_count ?? 0) > 0).length,
        in_t3: projectsList.filter(p => p.has_t3).length,
        system_buckets: empty ? 0 : 4,
        system_events: empty ? 0 : 120,
      },
      projects: projectsList,
    },
    overview: {
      days: 1, retention_days: 30, bucket_hours: 1,
      heatmap: heatmapFor(hourly, 6),
      activity_series: hourly, previous_activity_series: previous, recent_events: events, top_models: models, model_share_summary: modelShareSummary, by_gateway: gateways, snapshots, discord, db_size_bytes: 31245000,
      period_totals: { events: total("total"), alerts: total("alerts"), files: total("files"), agent_events: total("agents"), input_tokens: empty ? 0 : 121061, cached_input_tokens: empty ? 0 : 48200, output_tokens: empty ? 0 : 5360, cost_usd: empty ? 0 : 3.45 },
      units_summary: { units, active: Math.max(0, units.length - 1), total: units.length },
      devices_summary: { online: empty ? 0 : 3, total: empty ? 0 : 4 },
      host_telemetry: empty ? { cpu_percent: null, ram: null, storage: null } : {
        cpu_percent: 12.5,
        ram: { used_bytes: 6 * 1024 ** 3, total_bytes: 16 * 1024 ** 3 },
        storage: { used_bytes: 128 * 1024 ** 3, total_bytes: 256 * 1024 ** 3 },
      },
      top_projects: empty ? [] : ["example-app", "analytics", "web", "media-worker", "api", "docs"].map((project, i) => ({project, events: [643, 314, 225, 194, 151, 62][i]})),
    },
    events: { events },
    "agents-models": {
      by_agent: empty ? [] : [{ agent: "codex", runs: 28, errors: 1, input_tokens: 30500, cached_input_tokens: 12000, output_tokens: 0, cost_usd: 0 }],
      by_gateway: gateways,
      by_model: models,
      recent_runs: events,
    },
    devices: { devices: empty ? [] : [{ip: "192.0.2.22", hostname: "tablet", dns_name: "tablet.private.test", os: "linux", is_online: 1, is_owner: 0, tags_json: "[]", last_seen: ts}], fail2ban: bans, events },
    gateways: { gateways: units, events },
    files: { changes: files, projects: ["example-app"], snapshots, watch_root: device.watch_root },
    "controls/units": { units },
    "controls/processes": { processes: empty ? [] : [{pid: 451, comm: "worker", cmd: "worker start", cpu_pct: 0.2, rss_bytes: 20480, etime: "02:42", protected: false}] },
    "controls/bans": bans,
    "controls/audit": { audit: empty ? [] : [{id: 1, ts, user_id: "operator", client_ip: device.client_ip, action_type: "restart", target: "worker", result: "ok", detail: "Restarted worker"}] },
    settings: { settings, discord, snapshots, db_size_bytes: 31245000, watch_root: device.watch_root },
  };
  await page.addInitScript(() => {
    window.EventSource = class extends EventTarget {
      constructor(url) {
        super();
        this.url = url;
        if (url === "/api/ceus/stream") window.ceusStream = this;
        else window.testStream = this;
        setTimeout(() => this.dispatchEvent(new Event("ready")), 10);
      }
      close() {}
    };
  });
  await page.route("**/*", async route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.host !== "console.test") return route.abort();
    const staticFiles = [
      "/", "/favicon.svg", "/favicon-32.png", "/apple-touch-icon.png",
      "/manifest.webmanifest", "/sw.js", "/offline.html",
      "/icon-192.png", "/icon-512.png", "/icon-maskable-512.png",
    ];
    if (staticFiles.includes(url.pathname) || url.pathname.startsWith("/assets/")) {
      const contentType = url.pathname === "/manifest.webmanifest"
        ? "application/manifest+json"
        : url.pathname === "/sw.js" ? "text/javascript" : undefined;
      return route.fulfill({ path: path.join(root, url.pathname === "/" ? "index.html" : url.pathname), contentType });
    }
    const key = url.pathname.slice(5);
    const method = req.method();
    requests.push({ key, method, url });
    const custom = await override?.({ key, method, url, result, req });
    if (custom) return route.fulfill(custom);
    if (key === "auth/login") loggedIn = true;
    if (["auth/logout", "auth/rotate-totp", "auth/change-password"].includes(key)) loggedIn = false;
    if (key === "auth/me") return route.fulfill({ json: {...device, authenticated: loggedIn, username: "admin", is_ceus_owner: loggedIn, ceus_enabled: true} });
    if (key === "agents-models") result[key].days = Number(url.searchParams.get("days"));
    if (key.endsWith("/rollback-preview")) {
      const id = Number(key.split("/")[1]);
      return route.fulfill({json: {can_rollback: id === 1, reason: id === 1 ? "Restore saved snapshot." : "No saved version.", strategy: id === 1 ? "snapshot_restore" : "unavailable", file_change: files[id - 1], diff: "-new\n+old"}});
    }
    if (key === "auth/rotate-totp" || key === "auth/totp-qr") {
      const qr_data_uri = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='10' height='10'/%3E";
      return route.fulfill({json: key === "auth/rotate-totp" ? {qr_data_uri, totp_secret: "test-only"} : {qr_data_uri}});
    }
    if (key === "settings" && method === "PUT") Object.assign(settings, req.postDataJSON());
    if (method !== "GET") return route.fulfill({json: {ok: true, message: "Restored file", detail: "Action completed", settings, pruned: {events: 1, snapshots: 0}}});
    return key in result ? route.fulfill({json: result[key]}) : route.fulfill({status: 404, json: {detail: "Unknown test endpoint"}});
  });
  await page.goto("https://console.test/");
  return requests;
}
