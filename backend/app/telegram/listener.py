"""Read-only Telegram listener. Run with:  python -m app.telegram.listener

Puts every new text message from the tenant's trusted chats onto the signal queue.
Edits and deletions are only logged: a signal changed after posting is ambiguous, and
the original is already queued. Messages sent while the listener was down are not
replayed; they would be stale anyway.
"""

import asyncio
import json
import logging
import os
from datetime import UTC, datetime

from redis.asyncio import Redis
from telethon import TelegramClient, errors, events

from app.core.config import Settings, get_settings
from app.core.secrets import SecretBox, SecretsUnavailable, get_secret_box
from app.core.status import LISTENER_HEARTBEAT_KEY, LISTENER_STATE_KEY
from app.db.session import get_session_factory
from app.telegram.client import ListenerLogin, make_listener_client, require_tenant, resolve_login
from app.telegram.forwarder import ChatSightings, SignalForwarder, load_trusted_chat_ids

logger = logging.getLogger("tradepilot.telegram")

# How often to look for a new login while there is none (or the stored one stopped working).
LOGIN_POLL_SECONDS = 10

_SESSION_GONE = (
    errors.AuthKeyUnregisteredError,
    errors.SessionRevokedError,
    errors.SessionExpiredError,
    errors.UserDeactivatedError,
    errors.UserDeactivatedBanError,
)


async def run_listener(settings: Settings, box: SecretBox | None = None) -> None:
    """Runs forever. Logs in with the dashboard login (or the terminal session file), waits
    while there is none, and reconnects whenever a login or logout happens on the dashboard."""
    tenant_id = require_tenant(settings)
    session_factory = get_session_factory()
    box = box or get_secret_box()
    redis = Redis.from_url(settings.redis_url, decode_responses=True)
    forwarder = SignalForwarder(
        tenant_id=tenant_id, queue=redis, queue_key=settings.signal_queue_key
    )
    sightings = ChatSightings(redis, tenant_id)
    warned_no_chats = False

    async def set_state(
        state: str, detail: str = "", login: ListenerLogin | None = None, user: str | None = None
    ) -> None:
        payload = {
            "state": state,
            "detail": detail,
            "source": login.source if login else None,
            "user": user,
            "at": datetime.now(UTC).isoformat(),
        }
        try:
            await redis.set(LISTENER_STATE_KEY, json.dumps(payload))
        except Exception:
            logger.debug("could not write listener state", exc_info=True)

    async def refresh_trusted_chats() -> None:
        nonlocal warned_no_chats
        ids = await asyncio.to_thread(load_trusted_chat_ids, session_factory, tenant_id)
        forwarder.set_trusted_chats(ids)
        await redis.set(
            LISTENER_HEARTBEAT_KEY,
            datetime.now(UTC).isoformat(),
            ex=max(settings.telegram_source_refresh_seconds, LOGIN_POLL_SECONDS) * 3,
        )
        if not ids and not warned_no_chats:
            logger.warning("no trusted chats yet; add one on the dashboard (Pengaturan)")
            warned_no_chats = True

    async def current_login() -> ListenerLogin | None:
        return await asyncio.to_thread(resolve_login, settings, session_factory, box, tenant_id)

    async def wait_for_new_login(previous: tuple[str, int] | None) -> None:
        while True:
            await asyncio.sleep(LOGIN_POLL_SECONDS)
            try:
                await refresh_trusted_chats()
                login = await current_login()
            except SecretsUnavailable:
                continue
            except Exception:
                logger.exception("could not check for a new Telegram login")
                continue
            if (login.fingerprint if login else None) != previous:
                return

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

    async def on_edited(event: events.MessageEdited.Event) -> None:
        if forwarder.is_trusted(event.chat_id):
            logger.warning(
                "message %s in chat %s was edited after posting; edit ignored",
                event.id,
                event.chat_id,
            )

    async def on_deleted(event: events.MessageDeleted.Event) -> None:
        if forwarder.is_trusted(event.chat_id):
            logger.warning(
                "message(s) %s in chat %s were deleted", event.deleted_ids, event.chat_id
            )

    async def listen(client: TelegramClient, login: ListenerLogin) -> None:
        """Until the connection drops or the login changes on the dashboard."""
        client.add_event_handler(on_new_message, events.NewMessage())
        client.add_event_handler(on_edited, events.MessageEdited())
        client.add_event_handler(on_deleted, events.MessageDeleted())
        me = await client.get_me()
        user = " ".join(p for p in (me.first_name, getattr(me, "last_name", None)) if p)
        logger.info(
            "listening as user id %s (%s login) for tenant %s (read-only)",
            me.id,
            login.source,
            tenant_id,
        )
        await set_state("listening", "", login, user or str(me.id))

        async def watch() -> None:
            while True:
                await asyncio.sleep(settings.telegram_source_refresh_seconds)
                try:
                    await refresh_trusted_chats()
                    latest = await current_login()
                except Exception:
                    logger.exception("could not refresh trusted chats; keeping the previous list")
                    continue
                if (latest.fingerprint if latest else None) != login.fingerprint:
                    logger.info("Telegram login changed on the dashboard; reconnecting")
                    await client.disconnect()
                    return

        watcher = asyncio.create_task(watch())
        try:
            await client.run_until_disconnected()
        finally:
            watcher.cancel()

    try:
        while True:
            try:
                await refresh_trusted_chats()
                login = await current_login()
            except SecretsUnavailable:
                logger.error("stored Telegram login cannot be decrypted (secrets key changed)")
                await set_state("error", "Login tersimpan tidak bisa dibaca: login ulang.")
                await wait_for_new_login(("broken", -1))
                continue
            except Exception:
                logger.exception("cannot read the Telegram login; retrying")
                await set_state("error", "Database atau Redis tidak bisa dihubungi.")
                await asyncio.sleep(LOGIN_POLL_SECONDS)
                continue

            if login is None:
                await set_state("waiting_login", "Belum login Telegram.")
                logger.info("not logged in to Telegram yet; log in on the dashboard (Koneksi)")
                await wait_for_new_login(None)
                continue

            await set_state("connecting", "", login)
            client = make_listener_client(settings, login)
            try:
                await client.connect()
                if not await client.is_user_authorized():
                    raise errors.AuthKeyUnregisteredError(request=None)
                await listen(client, login)
            except _SESSION_GONE:
                logger.warning("the %s Telegram login is no longer valid", login.source)
                await set_state(
                    "session_invalid", "Sesi Telegram tidak berlaku lagi: login ulang.", login
                )
                await client.disconnect()
                await wait_for_new_login(login.fingerprint)
            except Exception as exc:
                logger.exception("Telegram connection failed; retrying")
                await set_state("error", f"Koneksi Telegram gagal: {exc}", login)
                await client.disconnect()
                await asyncio.sleep(LOGIN_POLL_SECONDS)
            else:
                await client.disconnect()
    finally:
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
