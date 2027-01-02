# Muxceus

Self-hosted observability dashboard and guarded control plane for AI agents, models, gateways, Tailscale/SSH devices, host telemetry, and watched file changes.

- **Stack:** FastAPI + SQLite (WAL + FTS5) + React/Vite/TypeScript
- **Default bind:** `http://127.0.0.1:8090` (intended behind a private reverse proxy such as Tailscale Serve)
- **License:** [MIT](LICENSE)

## Screenshots

All screenshots use simulated data (`192.0.2.18`, `workstation`, and synthetic metrics), including the [phone layout](docs/crosshair/dark-overview-390.png).

| Screen | Dark | Light |
| --- | --- | --- |
| Sign in | [Dark sign-in](docs/crosshair/dark-login-1440.png) | [Light sign-in](docs/crosshair/light-login-1440.png) |
| Overview | [Dark overview](docs/crosshair/dark-overview-1440.png) | [Light overview](docs/crosshair/light-overview-1440.png) |

## Features

- **Crosshair overview:** 24h, 7d, and 30d reporting windows with interactive KPI cards, period-comparison area chart, logarithmic Agent activity heatmap, Model activity ring, Gateway activity card, service health gauge, live CPU/RAM/storage telemetry, active projects, and timeline feed.
- **Structured activity feed:** Role-clarified event labels, quick category/source/severity filters, persistent match buffer during live bursts, and run-specific model selection details.
- **Modular read-only collectors:** Optional integrations for T3 Code, Antigravity (CLI and desktop), Codex, Hermes, 9Router, systemd unit states/journals, Tailscale peer status, fail2ban, and SSH journal logs with bounded reader pooling and columnar cache decoding. Missing external sources are skipped gracefully.
- **Optional Ceus assistant:** Disabled by default (`MUXCEUS_CEUS_ENABLED=0`). When opted in, provides an owner-only floating chat panel, proactive alert inbox, and memory notes backed by an isolated non-root Unix-socket worker (`deploy/muxceus-ceus.service`) using zero tool permissions. See [docs/ceus-setup.md](docs/ceus-setup.md).
- **File watcher & safe rollback:** Debounced `watchfiles` monitoring under `MUXCEUS_WATCH_ROOT` with gzip pre-change snapshots, unified diffs, git HEAD fallback, and safety backups before restoring or deleting.
- **Guarded control plane:** Opt-in systemd restart allowlists, protected PID/process denylist, owner IP ban protection, confirmation modals, and immutable `control_audit` records.
- **Optional Discord notifications:** Direct REST API delivery for debounced batches and critical security/control alerts, disabled until explicitly configured and enabled.
- **Dark & light themes:** Graphite surfaces with selective Signal Lime (`#B4FF55`) accents in dark mode and sage/lime (`#347A16`) light mode, slim desktop scrollbars, short stagger/rolling-number animations, and full `prefers-reduced-motion` support. Custom SVG [logo](frontend/src/components/Brand.tsx), [favicon](frontend/public/favicon.svg), and bundled [welcome artwork](docs/crosshair/dashboard-art.md).

## Security

- Mandatory `scrypt` password + RFC 6238 TOTP 2FA with time-step replay protection.
- `HttpOnly` / `SameSite=Strict` session cookies (`Secure` over HTTPS origins) and bounded per-IP login rate limiting/lockout.
- Exact `Origin` CSRF checks plus `X-Requested-With: muxceus` requirement on mutating API calls.
- Localhost-only default IP allowlist; add trusted LAN/VPN/Tailscale IPs via `MUXCEUS_ALLOWED_IPS` or Settings.
- Re-authentication required to view the active TOTP QR code seed.
- Sensitive paths (`.env*`, keys, auth files, SSH/GPG dirs, DBs, backups, and `MUXCEUS_DATA_DIR`) and symlinks are metadata-only: never read, diffed, or snapshotted.

See [SECURITY.md](SECURITY.md) for the full security model and vulnerability reporting.

## Quick Start

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

cd frontend
npm ci
npm run build
cd ..

cp .env.example .env
# Edit .env as needed (host label, allowed IPs, watched directory, opt-in units, Discord)
set -a && source .env && set +a

.venv/bin/python -m backend.cli init-admin
.venv/bin/uvicorn backend.app:app --host 127.0.0.1 --port 8090 --no-access-log
```

First-run bootstrap credentials are written with mode `0600` to `<MUXCEUS_DATA_DIR>/initial-credentials.json` (default: `./data/initial-credentials.json`). Read them privately, sign in, enroll your authenticator app, and **delete that file**.

### Systemd Template

A hardened template unit is provided at [deploy/muxceus.service](deploy/muxceus.service). Adjust paths, user, and `/opt/muxceus/.env` for your host before enabling it.

## Configuration

All instance-specific settings are configured via environment variables documented in [.env.example](.env.example):

| Variable | Default | Purpose |
| --- | --- | --- |
| `MUXCEUS_HOST` / `MUXCEUS_PORT` | `127.0.0.1` / `8090` | Bind host and port |
| `MUXCEUS_HOST_LABEL` | system hostname | Label shown in sign-in, sidebar, and overview |
| `MUXCEUS_ORIGIN` | *(empty)* | Exact reverse-proxy origin for CSRF and `Secure` cookies |
| `MUXCEUS_TRUST_PROXY` | `1` | Trust `X-Forwarded-For`/`X-Forwarded-Proto` from `MUXCEUS_TRUSTED_PROXIES` |
| `MUXCEUS_TRUSTED_PROXIES` | `127.0.0.1,::1` | Extra reverse-proxy peer IPs |
| `MUXCEUS_DATA_DIR` | `./data` | SQLite DB, snapshots, settings, and bootstrap creds directory |
| `MUXCEUS_WATCH_ROOT` | `$HOME` | Directory monitored by `fs-watcher` and allowed for rollback |
| `MUXCEUS_WATCH_SEED_ROOTS` | `$WATCH_ROOT/projects` | Comma-separated baseline seed roots |
| `MUXCEUS_ALLOWED_IPS` | localhost only | Comma-separated owner IPs added to default allowlist |
| `MUXCEUS_SELF_IPS` | localhost only | Extra host self IPs protected from fail2ban bans |
| `MUXCEUS_SYSTEM_UNITS` / `MUXCEUS_USER_UNITS` | *(empty)* | Opt-in allowlisted systemd units for monitoring and restart |
| `MUXCEUS_MONITORED_PORTS` | *(empty)* | `unit.service:port` TCP health checks |
| `MUXCEUS_JOURNAL_UNITS` | *(empty)* | `unit.service:source:agent` journal tail targets |
| `MUXCEUS_DISCORD_BOT_TOKEN` | *(empty)* | Optional bot token (or use `MUXCEUS_DISCORD_TOKEN_ENV_FILES`) |
| `MUXCEUS_DISCORD_GUILD_ID` | *(empty)* | Optional target Discord server snowflake ID |
| `MUXCEUS_DISCORD_CHANNEL_NAME` | `muxceus` | Target Discord text channel name |
| `MUXCEUS_CEUS_ENABLED` | `0` | Opt in to the optional owner-only Ceus assistant UI and chat |
| `MUXCEUS_CEUS_OWNER` | `admin` | Username permitted to access `/api/ceus/*` |
| `MUXCEUS_CEUS_SOCKET` | `/run/muxceus-ceus/ceus.sock` | Unix socket for the isolated Ceus worker |

## CLI Helpers

```bash
.venv/bin/python -m backend.cli init-admin
.venv/bin/python -m backend.cli ensure-discord
.venv/bin/python -m backend.cli status
.venv/bin/python -m backend.cli reset-admin --reset-totp
```

## Tests

Run the backend suite against an isolated data directory. The Playwright suite uses simulated API responses and a mocked event stream — no admin login or running service is required.

```bash
MUXCEUS_DATA_DIR="$(mktemp -d)" .venv/bin/pytest -q

cd frontend
npm ci
npx playwright install chromium
UI_DIST="$(mktemp -d)"
npm run build -- --outDir "$UI_DIST"
UI_DIST="$UI_DIST" npm run test:ui
```

To reuse an existing Chromium binary, set `CHROMIUM_PATH`. Set `UI_SCREENSHOTS` to capture layout screenshots.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md).
