# Ceus Setup, Isolation & Rollback Guide

Ceus is Muxceus's **optional**, owner-only private observability assistant (disabled by default in Muxceus OSS). It runs through an isolated Unix-socket worker (`muxceus-ceus.service`) using a dedicated unprivileged OS account, a private `HOME` outside `/root`, and zero tool permissions.

> **Important:** The worker never reuses root's Antigravity CLI profile, T3 Code sessions, or tokens. Do not copy credentials from `/root`.

## 1. Create the dedicated unprivileged account & directories

```bash
sudo useradd --system --user-group \
  --home-dir /var/lib/muxceus-ceus \
  --create-home \
  --shell /usr/sbin/nologin \
  muxceus-ceus

sudo chmod 0700 /var/lib/muxceus-ceus
sudo install -d -o muxceus-ceus -g muxceus-ceus -m 0700 /var/lib/muxceus-ceus/workspace
sudo install -d -o root -g muxceus-ceus -m 0750 /opt/muxceus-ceus
```

## 2. Package the standalone worker outside `/root`

`backend/ceus_worker.py` uses only the Python standard library and needs no access to `/opt/muxceus`:

```bash
sudo install -o root -g muxceus-ceus -m 0750 \
  /opt/muxceus/backend/ceus_worker.py \
  /opt/muxceus-ceus/ceus_worker.py
```

Ensure the `agy` binary is installed as a standalone copy outside `/root` with mode `0755` (for example `/usr/local/bin/agy`). Do **not** create a symlink pointing back into `/root`: `InaccessiblePaths=/root` blocks traversing into `/root`, and symlinking defeats the isolation boundary.

```bash
# Example: replace /path/to/agy with the source executable outside or copied from /root
sudo install -o root -g root -m 0755 /path/to/agy /usr/local/bin/agy
```

If `agy` is a wrapper script referencing libraries or runtime files under `/root`, install the full self-contained executable/runtime outside `/root` as well. Repeat this copy whenever updating `agy`.

## 3. Authenticate `agy` separately as `muxceus-ceus`

Perform an independent login using the dedicated `HOME`:

```bash
sudo -u muxceus-ceus env \
  HOME=/var/lib/muxceus-ceus \
  XDG_CONFIG_HOME=/var/lib/muxceus-ceus/.config \
  XDG_DATA_HOME=/var/lib/muxceus-ceus/.local/share \
  XDG_CACHE_HOME=/var/lib/muxceus-ceus/.cache \
  /usr/local/bin/agy login
```

Verify available model identifiers (optional):

```bash
sudo -u muxceus-ceus env HOME=/var/lib/muxceus-ceus /usr/local/bin/agy models
```

If your CLI build lists a base model plus `--effort xhigh` instead of the variant IDs `gemini-helium-xhigh` / `gemini-4-hydrogen-xhigh`, set `CEUS_HELIUM_CLI_MODEL`, `CEUS_HYDROGEN_CLI_MODEL`, and `CEUS_CLI_EFFORT=xhigh` in `/etc/systemd/system/muxceus-ceus.service` (or a drop-in override).

## 4. Install and enable the hardened systemd unit

```bash
sudo install -m 0644 /opt/muxceus/deploy/muxceus-ceus.service /etc/systemd/system/muxceus-ceus.service
sudo systemctl daemon-reload
sudo systemctl enable --now muxceus-ceus.service
sudo systemctl status muxceus-ceus.service
```

Key security boundaries configured in the unit:
- Dedicated Unix socket `/run/muxceus-ceus/ceus.sock` (`0660`, group `muxceus-ceus`, directory `0750`). No TCP port.
- `ProtectHome=true`, `InaccessiblePaths=/root /home`, `ProtectSystem=strict`, `NoNewPrivileges=true`, empty capability bounding set.
- `MemoryHigh=768M`, `MemoryMax=1G`, `TasksMax=64`.
- Persistent CLI stream worker shuts down automatically after `CEUS_IDLE_TIMEOUT_SEC=600` seconds idle and resumes by explicit conversation ID on the next request.
- Every turn invokes `agy --no-server --mode plan --disable-slash-commands` with wildcard `permissions.deny` for `read_file(*)`, `write_file(*)`, `command(*)`, `mcp(*)`, `read_url(*)`, `execute_url(*)`, and `download_url(*)`. Prompts are passed via `stream-json` on `stdin`, never in `argv`.

## 5. Configure and activate the main Muxceus API + UI build

If the main Muxceus API runs as `root`, it can connect directly to `/run/muxceus-ceus/ceus.sock`. If it runs as a non-root user, add that user to the `muxceus-ceus` group.

Environment variables on the main Muxceus API service (Ceus is **disabled by default** until opted in):
- `MUXCEUS_CEUS_ENABLED=1` (defaults to `0` in Muxceus OSS; set to `1` to show the floating launcher and enable `/api/ceus/*` chat)
- `MUXCEUS_CEUS_SOCKET=/run/muxceus-ceus/ceus.sock` (default)
- `MUXCEUS_CEUS_OWNER=admin` (owner username allowed to access `/api/ceus/*`, default `admin`)

When enabled, proactive warning/critical/recovery alerts and the alert inbox work entirely inside Muxceus's database and event bus—even when `muxceus-ceus.service` is stopped or `agy` is not logged in. No AI requests are made until the owner explicitly asks.

To activate changes on the live dashboard (do these manually only when ready to deploy):

```bash
# 1. Build the frontend bundle into frontend/dist (served directly by the main API)
cd /opt/muxceus/frontend
npm run build

# 2. Restart the main Muxceus API service (confirm the actual unit name first)
sudo systemctl list-units --type=service '*muxceus*'
sudo systemctl restart muxceus.service

# 3. Verify local liveness
curl -fsS http://127.0.0.1:8090/api/health
```

## 6. Compaction, privacy, cloud processing & retention

### Native context auto-compaction vs storage-only compaction
- **Auto-resume & native context auto-compaction:** Chat automatically resumes the existing conversation ID using the active configured model (default `gemini-helium-xhigh`; `gemini-4-hydrogen-xhigh` and CLI overrides remain configurable via `CEUS_HELIUM_CLI_MODEL`, `CEUS_HYDROGEN_CLI_MODEL`, `CEUS_CLI_EFFORT`, and `PUT /api/ceus/model`), and Antigravity manages the live model context window automatically inside the resumed session.
- **Storage compaction (API only, `POST /api/ceus/compact`):** Calls `agy conversations compact --yes <conversation_id>` after stopping the idle worker process. This compacts **on-disk conversation storage only**; it does not trigger or replace native prompt-context compaction.

### Cloud processing of redacted context
When the owner explicitly sends a chat message, Ceus sends:
1. The sanitized user prompt (preserved verbatim after redaction),
2. Owner-saved `<owner_memory>` notes (up to 4,000 chars), and
3. A bounded, valid-JSON `<untrusted_muxceus_context>` snapshot containing only requested read-only domains:
   - **Routing (ID/EN):** Greetings, thanks, bare `Ceus`/`Muxceus`/`dashboard`, and ambiguous follow-ups skip bulk telemetry fallback (`scope: "none"`). Naming `Ceus`, `Muxceus`, or `dashboard` in an operational question does not auto-attach the help guide; explicit help/guide requests still include it. General `status`/`kondisi` queries load a compact health overview (`mode: "overview"`). Specific RAM/host, token, and error requests stay focused (error queries do not auto-attach services unless service or outage terms appear). Explicit `#<id>`, selected events, and `context_scope` remain authoritative.
   - **Snapshot budgets:** Ordinary single-domain and health-overview queries use a **4,000-char** JSON budget; explicit detail requests, `#<id>`/selected-event investigations, and multi-domain investigations retain up to **12,000 chars**. Null/empty optional fields are omitted to preserve useful counts, IDs, and truncation indicators (`partial`, `truncated`, `omitted_counts`) inside valid JSON.
   - **Response rules:** The concise system preamble preserves read-only, privacy, untrusted-data, memory, `#<id>` citation, and user-language rules while requiring direct answers that separate facts from inference, clarify ambiguous requests, and never treat missing, partial, truncated, or stale data as current.

All values are secret-redacted before transmission, sensitive file paths are reduced to metadata only, arbitrary `details_json` keys (including prompts, titles, notes, params, and targets) are dropped via a strict allowlist, and Devices/SSH and control-audit summaries omit IPs, ports, DNS names, raw commands, params, targets, and command details. Ceus host context never reads Discord bot tokens and skips Discord status lookup unless Discord is requested. Because `agy` runs against Google Antigravity's cloud models (`gemini-helium-xhigh` / `gemini-4-hydrogen-xhigh`), the redacted prompt and context are processed in the cloud for that turn.

### History retention
Ceus tables (`ceus_state`, `ceus_messages`, `ceus_memory`, `ceus_alerts`) live in `muxceus.db` and are **not** pruned automatically by `db.prune()` (which only prunes `events`, `file_changes`, `gateway_samples`, expired `sessions`, and old `snapshots`). Chat history persists until cleared via `POST /api/ceus/reset` (`clear_messages: true`) or manual DB cleanup; owner memory notes persist until edited or deleted.

## 7. Verification & test limits

1. Confirm no listening TCP port belongs to `muxceus-ceus`:
   ```bash
   sudo ss -tlnp | grep -i ceus || echo "No TCP listener (expected)"
   ```
2. Confirm socket permissions:
   ```bash
   ls -la /run/muxceus-ceus/ceus.sock
   ```
3. Confirm `muxceus-ceus` cannot read `/root`:
   ```bash
   sudo -u muxceus-ceus test ! -r /root && echo "Isolated from /root"
   ```
4. Sign into Muxceus as the configured owner and open the Ceus panel to check worker status and send a test prompt. Usage appears as one sanitized event per turn (`source=ceus`, `agent=antigravity`, `provider=google`, `gateway=ceus`, `project=muxceus`) with no Discord delivery.

### Automated test limits
- The Python suite runs against an isolated temporary `MUXCEUS_DATA_DIR` and a fake `agy` script (no live CLI, tokens, or systemd units).
- The Playwright UI suite runs against a temporary `UI_DIST` build with mocked API endpoints and mocked `EventSource` streams.
- Not verified by automated tests: live `muxceus-ceus.service` systemd sandboxing (`ProtectSystem=strict`, `InaccessiblePaths=/root`, non-root UID), real `agy` binary compatibility/model IDs/flags, live cloud responses and quotas, and native Antigravity context auto-compaction.

## 8. Rollback

To disable or remove Ceus completely without affecting Muxceus monitoring:

```bash
sudo systemctl disable --now muxceus-ceus.service
sudo rm -f /etc/systemd/system/muxceus-ceus.service
sudo systemctl daemon-reload
sudo rm -rf /opt/muxceus-ceus /var/lib/muxceus-ceus /run/muxceus-ceus
sudo userdel muxceus-ceus
```

Set `MUXCEUS_CEUS_ENABLED=0` on `muxceus.service` if you want the API to stay up with the assistant explicitly disabled. Existing Ceus SQLite tables (`ceus_state`, `ceus_messages`, `ceus_memory`, `ceus_alerts`) are isolated and do not interfere with core monitoring.
