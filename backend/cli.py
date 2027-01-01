from __future__ import annotations

import argparse
import asyncio
import json

from backend.auth import ensure_bootstrap_admin, reset_admin_credentials
from backend.config import INITIAL_CREDS_FILE, load_settings
from backend.db import Database
from backend.discord_notifier import DiscordNotifier
from backend.event_bus import EventBus


def main() -> None:
    parser = argparse.ArgumentParser(description="Muxceus CLI helper")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init-admin", help="Create bootstrap admin credentials file (mode 0600) if none exist")
    rp = sub.add_parser("reset-admin", help="Rotate admin password or TOTP secret")
    rp.add_argument("--password", default=None)
    rp.add_argument("--reset-totp", action="store_true")
    sub.add_parser("ensure-discord", help="Ensure the configured Discord channel exists and send a test embed")
    sub.add_parser("status", help="Print DB & settings summary")

    args = parser.parse_args()
    db = Database()

    if args.cmd == "init-admin":
        res = ensure_bootstrap_admin(db)
        if res:
            print(f"Created bootstrap admin. Read credentials privately from: {INITIAL_CREDS_FILE}")
        else:
            print("Admin user already exists. Use reset-admin to rotate.")
    elif args.cmd == "reset-admin":
        res = reset_admin_credentials(db, new_password=args.password, reset_totp=args.reset_totp)
        print(json.dumps({"username": res["username"], "updated": res.get("updated"), "created": res.get("created"), "totp_rotated": bool(args.reset_totp)}))
    elif args.cmd == "ensure-discord":
        bus = EventBus(db)
        notifier = DiscordNotifier(db, bus)
        res = asyncio.run(notifier.send_test_message())
        print(json.dumps(res, indent=2))
    elif args.cmd == "status":
        cfg = load_settings()
        with db.read() as conn:
            ev_c = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
            fc_c = conn.execute("SELECT COUNT(*) FROM file_changes").fetchone()[0]
            au_c = conn.execute("SELECT COUNT(*) FROM control_audit").fetchone()[0]
        print(json.dumps({
            "db_path": str(db.path),
            "events": ev_c,
            "file_changes": fc_c,
            "control_audit": au_c,
            "discord_channel_id": db.get_discord_state("channel_id"),
            "retention_days": cfg.retention_days,
        }, indent=2))


if __name__ == "__main__":
    main()
