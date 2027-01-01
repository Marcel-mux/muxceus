# Contributing

Thanks for contributing to Muxceus.

## Development Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

cd frontend
npm ci
npx playwright install chromium
```

## Running Tests

Always run backend tests against an isolated temporary data directory:

```bash
MUXCEUS_DATA_DIR="$(mktemp -d)" .venv/bin/pytest -q
```

Run frontend type checks, build, and Playwright UI tests (with mocked API/SSE responses):

```bash
cd frontend
npx tsc --noEmit
UI_DIST="$(mktemp -d)"
npm run build -- --outDir "$UI_DIST"
UI_DIST="$UI_DIST" npm run test:ui
```

## Guidelines

- Keep configuration environment-driven; never commit real hostnames, Tailscale domains, IP addresses, Discord IDs, tokens, or personal filesystem paths.
- Use RFC 5737 test IP addresses (`192.0.2.0/24`, `198.51.100.0/24`, `203.0.113.0/24`) in tests and fixtures.
- Add regression tests for security fixes, collector edge cases, and API validation changes.
- Preserve accessibility (WCAG 2.1 AA, keyboard navigation, `prefers-reduced-motion`).
