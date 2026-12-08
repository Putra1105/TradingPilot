"""Decide which Telegram messages reach the signal queue. Free of Telethon so it is testable."""

import json
import logging
import time
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Protocol

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.status import SEEN_CHATS_TTL_SECONDS, seen_chats_key
from app.db.models import SignalSource
from app.domain.enums import SourceKind
from app.schemas.messages import IncomingSignalMessage

logger = logging.getLogger(__name__)


class AsyncQueue(Protocol):
    async def rpush(self, name: str, *values: str) -> int: ...


class AsyncHashStore(Protocol):
    async def hset(self, name: str, key: str, value: str) -> int: ...
    async def expire(self, name: str, time: int) -> bool: ...


class ChatSightings:
    """Remember untrusted groups/channels that posted, so the dashboard can offer to trust
    them. Stores only chat id, title and time, in Redis, for a week."""

    MIN_INTERVAL_SECONDS = 60

    def __init__(self, store: AsyncHashStore, tenant_id: uuid.UUID) -> None:
        self.store = store
        self.key = seen_chats_key(tenant_id)
        self._last_written: dict[str, float] = {}

    async def note(
        self, chat_id: int | str, title: str | None, now: datetime | None = None
    ) -> bool:
        chat = str(chat_id)
        clock = time.monotonic()
        if clock - self._last_written.get(chat, -1e9) < self.MIN_INTERVAL_SECONDS:
            return False
        seen = (now or datetime.now(UTC)).isoformat()
        value = json.dumps({"chat_id": chat, "title": title, "last_seen": seen})
        await self.store.hset(self.key, chat, value)
        await self.store.expire(self.key, SEEN_CHATS_TTL_SECONDS)
        self._last_written[chat] = clock
        return True


def load_trusted_chat_ids(
    session_factory: sessionmaker[Session], tenant_id: uuid.UUID
) -> frozenset[str]:
    with session_factory() as session:
        rows = session.scalars(
            select(SignalSource.external_chat_id).where(
                SignalSource.tenant_id == tenant_id,
                SignalSource.kind == SourceKind.TELEGRAM,
                SignalSource.enabled.is_(True),
            )
        )
        return frozenset(rows)


class SignalForwarder:
    def __init__(self, *, tenant_id: uuid.UUID, queue: AsyncQueue, queue_key: str) -> None:
        self.tenant_id = tenant_id
        self.queue = queue
        self.queue_key = queue_key
        self.trusted_chat_ids: frozenset[str] = frozenset()

    def set_trusted_chats(self, chat_ids: Iterable[str]) -> None:
        new = frozenset(chat_ids)
        if new != self.trusted_chat_ids:
            logger.info("listening to %d trusted chat(s)", len(new))
        self.trusted_chat_ids = new

    def is_trusted(self, chat_id: int | str | None) -> bool:
        return chat_id is not None and str(chat_id) in self.trusted_chat_ids

    async def forward(
        self, *, chat_id: int | str | None, message_id: int, text: str | None, sent_at: datetime
    ) -> bool:
        """Queue one new message. Returns True if it was queued."""
        if not self.is_trusted(chat_id):
            logger.debug("ignored message %s from untrusted chat %s", message_id, chat_id)
            return False
        if not text or not text.strip():
            logger.debug("ignored message %s in chat %s: no text", message_id, chat_id)
            return False  # media without a caption, service messages
        try:
            message = IncomingSignalMessage(
                tenant_id=self.tenant_id,
                external_chat_id=str(chat_id),
                external_message_id=str(message_id),
                text=text,
                received_at=sent_at,
            )
        except ValidationError as exc:
            logger.warning("skipping message %s in chat %s: %s", message_id, chat_id, exc)
            return False
        await self.queue.rpush(self.queue_key, message.model_dump_json())
        logger.info("queued message %s from chat %s", message_id, chat_id)
        return True
