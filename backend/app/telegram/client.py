"""Telethon client setup and the one-off admin commands (login, list chats)."""

import contextlib
import os
import uuid
from pathlib import Path

from telethon import TelegramClient

from app.core.config import Settings


class TelegramNotConfigured(SystemExit):
    pass


def _credentials(settings: Settings) -> tuple[int, str]:
    if settings.telegram_api_id is None or settings.telegram_api_hash is None:
        raise TelegramNotConfigured(
            "Set TELEGRAM_API_ID and TELEGRAM_API_HASH in .env "
            "(create them at https://my.telegram.org > API development tools)."
        )
    return settings.telegram_api_id, settings.telegram_api_hash.get_secret_value()


def require_tenant(settings: Settings) -> uuid.UUID:
    if settings.telegram_tenant_id is None:
        raise TelegramNotConfigured(
            "Set TELEGRAM_TENANT_ID in .env (the id printed by `python -m app.cli add-tenant`)."
        )
    return settings.telegram_tenant_id


def session_file(settings: Settings) -> Path:
    return Path(f"{settings.telegram_session_name}.session")


def make_client(settings: Settings) -> TelegramClient:
    api_id, api_hash = _credentials(settings)
    session_file(settings).parent.mkdir(parents=True, exist_ok=True)
    return TelegramClient(settings.telegram_session_name, api_id, api_hash)


async def connect_authorized(settings: Settings) -> TelegramClient:
    client = make_client(settings)
    await client.connect()
    if not await client.is_user_authorized():
        await client.disconnect()
        raise TelegramNotConfigured(
            "Telegram is not logged in. Run `python -m app.cli telegram-login` first."
        )
    return client


async def login(settings: Settings) -> None:
    """Interactive: Telethon asks for the phone number, login code and 2FA password in the
    terminal. Run it yourself; the code and password are never stored by TradePilot."""
    client = make_client(settings)
    await client.start()
    me = await client.get_me()
    await client.disconnect()
    with contextlib.suppress(OSError):
        os.chmod(session_file(settings), 0o600)
    print(f"Logged in as {me.first_name} (user id {me.id}).")
    print(f"Session saved to {session_file(settings)}. Treat it like a password.")


async def list_chats(settings: Settings, limit: int = 200) -> None:
    client = await connect_authorized(settings)
    try:
        print(f"{'CHAT ID':>16}  {'TYPE':<8} NAME")
        async for dialog in client.iter_dialogs(limit=limit):
            kind = (
                "channel"
                if dialog.is_channel and not dialog.is_group
                else ("group" if dialog.is_group else "user")
            )
            print(f"{dialog.id:>16}  {kind:<8} {dialog.name}")
    finally:
        await client.disconnect()
