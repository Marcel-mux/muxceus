import json
from pathlib import Path

from backend.db import Database


def discord_bindings(
    db: Database | None, *, path: Path | None, key: str, field: str, remember: bool,
) -> set[str]:
    """Keep known bindings after Discord channels start new sessions."""
    known = set(db.get_state(key, [])) if db else set()
    previous_size = len(known)
    if not path:
        return known
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return known
    channels = state.get("channels") if isinstance(state, dict) else None
    if isinstance(channels, dict):
        for channel in channels.values():
            tid = channel.get(field) if isinstance(channel, dict) else None
            if isinstance(tid, str) and tid.strip():
                known.add(tid.strip())
    if remember and db and len(known) != previous_size:
        db.set_state(key, sorted(known))
    return known
