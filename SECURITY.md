# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability in Muxceus, please **do not** open a public issue with exploit details. Instead, report it privately via GitHub Security Advisories on the repository.

Please include:
- A concise description of the issue and affected endpoint/module.
- Reproduction steps or a minimal proof of concept.
- Any relevant configuration flags (without real secrets, IPs, or tokens).

## Security Model

Muxceus is designed as a **private, self-hosted** observability dashboard and guarded control plane:

- **Authentication:** `scrypt` password hashing, RFC 6238 TOTP 2FA with replay protection, `HttpOnly`/`SameSite=Strict` session cookies (`Secure` on HTTPS origins), and per-IP rate limiting/lockout.
- **Bootstrap credentials:** Generated once with mode `0600` at `<MUXCEUS_DATA_DIR>/initial-credentials.json`. Delete that file immediately after enrolling your authenticator app.
- **Network boundary:** Bind to `127.0.0.1` behind a trusted private reverse proxy (such as Tailscale Serve or WireGuard + TLS). By default, only localhost IPs are allowlisted until you add explicit owner IPs via `MUXCEUS_ALLOWED_IPS` or Settings.
- **CSRF protection:** State-mutating API requests require an exact `Origin` match (when `Origin` is present) and `X-Requested-With: muxceus`.
- **Sensitive files & symlinks:** `.env*`, credential files, private keys, SSH/GPG directories, databases, backups, and the Muxceus data directory are metadata-only. Symlinks and paths resolving outside `MUXCEUS_WATCH_ROOT` are never read, diffed, or snapshotted.
- **Guarded control plane:** Systemd restart units are empty by default and strictly allowlisted; critical system daemons and Muxceus ancestor PIDs cannot be killed; loopback, self IPs, and allowlisted owner IPs cannot be banned; every control action writes to `control_audit`.
- **TOTP seed viewing:** Viewing the active TOTP QR code requires re-entering the current admin password.

## Operational Recommendations

- Never expose Muxceus directly to the public internet without TLS and a private VPN/reverse proxy.
- Do not run with `MUXCEUS_TRUST_PROXY=1` behind untrusted hops.
- Run with the least privilege possible; only grant root/sudo access if you intentionally use host-level systemd/fail2ban controls.
- Keep `MUXCEUS_DATA_DIR` on mode `0700` and review `extra_ignore_substrings` for your host layout.
