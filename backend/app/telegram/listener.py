"""Read-only Telegram listener. Run with:  python -m app.telegram.listener

Puts every new text message from the tenant's trusted chats onto the signal queue.
Edits and deletions are only logged: a signal changed after posting is ambiguous, and
the original is already queued. Messages sent while the listener was down are not
replayed; they would be stale anyway.
"""

import asyncio
import logging
import os
from datetime import UTC, datetime

from redis.asyncio import Redis
from telethon import events

from app.core.config import Settings, get_settings
from app.core.status import LISTENER_HEARTBEAT_KEY
from app.db.session import get_session_factory
from app.telegram.client import connect_authorized, require_tenant
from app.telegram.forwarder import ChatSightings, SignalForwarder, load_trusted_chat_ids

logger = logging.getLogger("tradepilot.telegram")


async def run_listener(settings: Settings) -> None:
    tenant_id = require_tenant(settings)
    session_factory = get_session_factory()
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    forwarder = SignalForwarder(
        tenant_id=tenant_id, queue=redis, queue_key=settings.signal_queue_key
    )

    sightings = ChatSightings(redis, tenant_id)

    async def refresh_trusted_chats() -> None:
        ids = await asyncio.to_thread(load_trusted_chat_ids, session_factory, tenant_id)
        forwarder.set_trusted_chats(ids)
        await redis.set(
            LISTENER_HEARTBEAT_KEY,
            datetime.now(UTC).isoformat(),
            ex=settings.telegram_source_refresh_seconds * 3,
        )

    await refresh_trusted_chats()
    if not forwarder.trusted_chat_ids:
        logger.warning("no trusted chats yet; add one with `python -m app.cli add-source`")

    client = await connect_authorized(settings)

    @client.on(events.NewMessage())
    async def on_new_message(event: events.NewMessage.Event) -> None:
        try:
            await forwarder.forward(
                chat_id=event.chat_id,
                message_id=event.id,
                text=event.raw_text,
                sent_at=event.date,
            )
        except Exception:
            logger.exception("failed to queue message %s from chat %s", event.id, event.chat_id)
        if not forwarder.is_trusted(event.chat_id) and (event.is_group or event.is_channel):
            # Offered on the dashboard as a group that could be trusted. Never forwarded.
            try:
                chat = await event.get_chat()
                await sightings.note(event.chat_id, getattr(chat, "title", None))
            except Exception:
                logger.debug("could not record chat %s", event.chat_id, exc_info=True)

    @client.on(events.MessageEdited())
    async def on_edited(event: events.MessageEdited.Event) -> None:
        if forwarder.is_trusted(event.chat_id):
            logger.warning(
                "message %s in chat %s was edited after posting; edit ignored",
                event.id,
                event.chat_id,
            )

    @client.on(events.MessageDeleted())
    async def on_deleted(event: events.MessageDeleted.Event) -> None:
        if forwarder.is_trusted(event.chat_id):
            logger.warning(
                "message(s) %s in chat %s were deleted", event.deleted_ids, event.chat_id
            )

    async def refresh_loop() -> None:
        while True:
            await asyncio.sleep(settings.telegram_source_refresh_seconds)
            try:
                await refresh_trusted_chats()
            except Exception:
                logger.exception("could not refresh trusted chats; keeping the previous list")

    me = await client.get_me()
    logger.info("listening as user id %s for tenant %s (read-only)", me.id, tenant_id)
    refresher = asyncio.create_task(refresh_loop())
    try:
        await client.run_until_disconnected()
    finally:
        refresher.cancel()
        await client.disconnect()
        await redis.aclose()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # LISTENER_LOG_LEVEL=DEBUG shows every ignored message and why (Telethon stays at INFO).
    level = os.environ.get("LISTENER_LOG_LEVEL", "INFO").upper()
    for name in ("app.telegram", "tradepilot.telegram"):
        logging.getLogger(name).setLevel(level)
    asyncio.run(run_listener(get_settings()))


if __name__ == "__main__":
    main()
