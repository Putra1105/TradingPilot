"""Redis keys shared by the listener, the position monitor and the API (heartbeats and chats
seen by the listener). Nothing here is needed for trading decisions."""

import uuid

LISTENER_HEARTBEAT_KEY = "tradepilot:heartbeat:telegram_listener"
MONITOR_HEARTBEAT_KEY = "tradepilot:heartbeat:position_monitor"
HEARTBEAT_STALE_SECONDS = 180
SEEN_CHATS_TTL_SECONDS = 7 * 24 * 3600


def seen_chats_key(tenant_id: uuid.UUID) -> str:
    return f"tradepilot:seen_chats:{tenant_id}"


# JSON {"state", "detail", "source", "user", "at"} written by the Telegram listener:
# waiting_login, connecting, listening, session_invalid or error.
LISTENER_STATE_KEY = "tradepilot:telegram:listener_state"
