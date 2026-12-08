import asyncio
import json
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.db.models import SignalSource, Tenant
from app.schemas.messages import IncomingSignalMessage
from app.telegram.client import TelegramNotConfigured, make_client, require_tenant
from app.telegram.forwarder import SignalForwarder, load_trusted_chat_ids
from tests.helpers import CHAT_ID, VALID_LONG


class FakeQueue:
    def __init__(self) -> None:
        self.items: list[tuple[str, str]] = []

    async def rpush(self, name: str, *values: str) -> int:
        self.items.extend((name, value) for value in values)
        return len(self.items)


def _forwarder(tenant_id: uuid.UUID | None = None) -> tuple[SignalForwarder, FakeQueue]:
    queue = FakeQueue()
    forwarder = SignalForwarder(tenant_id=tenant_id or uuid.uuid4(), queue=queue, queue_key="inbox")
    forwarder.set_trusted_chats({CHAT_ID})
    return forwarder, queue


def _forward(forwarder: SignalForwarder, **overrides: object) -> bool:
    kwargs: dict[str, object] = {
        "chat_id": int(CHAT_ID),
        "message_id": 42,
        "text": VALID_LONG,
        "sent_at": datetime(2026, 12, 8, 10, 0, tzinfo=UTC),
    }
    kwargs.update(overrides)
    return asyncio.run(forwarder.forward(**kwargs))  # type: ignore[arg-type]


def test_forwards_trusted_message_in_queue_format() -> None:
    tenant_id = uuid.uuid4()
    forwarder, queue = _forwarder(tenant_id)

    assert _forward(forwarder) is True
    [(key, payload)] = queue.items
    assert key == "inbox"
    message = IncomingSignalMessage.model_validate(json.loads(payload))
    assert message.tenant_id == tenant_id
    assert message.external_chat_id == CHAT_ID
    assert message.external_message_id == "42"
    assert message.received_at == datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
    assert "#BTCUSDT LONG" in message.text


@pytest.mark.parametrize(
    "overrides",
    [
        {"chat_id": -100999},
        {"chat_id": None},
        {"text": None},
        {"text": "   "},
        {"sent_at": datetime(2026, 12, 8, 10, 0)},  # naive time fails validation
    ],
)
def test_ignores_untrusted_empty_or_invalid(overrides: dict[str, object]) -> None:
    forwarder, queue = _forwarder()
    assert _forward(forwarder, **overrides) is False
    assert queue.items == []


def test_trust_list_can_change_at_runtime() -> None:
    forwarder, queue = _forwarder()
    forwarder.set_trusted_chats(set())
    assert _forward(forwarder) is False
    forwarder.set_trusted_chats({CHAT_ID})
    assert _forward(forwarder) is True


def test_loads_only_enabled_sources_of_the_tenant(
    session_factory: sessionmaker[Session], session: Session, tenant: Tenant, other_tenant: Tenant
) -> None:
    session.add(
        SignalSource(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            kind="telegram",
            external_chat_id="-100777",
            name="disabled",
            enabled=False,
        )
    )
    session.add(
        SignalSource(
            id=uuid.uuid4(),
            tenant_id=other_tenant.id,
            kind="telegram",
            external_chat_id="-100888",
            name="other tenant",
            enabled=True,
        )
    )
    session.commit()

    assert load_trusted_chat_ids(session_factory, tenant.id) == frozenset({CHAT_ID})


def test_listener_settings_are_required() -> None:
    settings = Settings(_env_file=None)
    with pytest.raises(TelegramNotConfigured, match="TELEGRAM_API_ID"):
        make_client(settings)
    with pytest.raises(TelegramNotConfigured, match="TELEGRAM_TENANT_ID"):
        require_tenant(settings)


def test_empty_telegram_env_values_do_not_break_startup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_API_ID", "")
    monkeypatch.setenv("TELEGRAM_TENANT_ID", "")
    settings = Settings(_env_file=None)
    assert settings.telegram_api_id is None
    assert settings.telegram_tenant_id is None


def test_api_hash_is_hidden_in_repr(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TELEGRAM_API_HASH", "supersecrethash")
    settings = Settings(_env_file=None)
    assert "supersecrethash" not in repr(settings)
    assert settings.telegram_api_hash is not None
    assert settings.telegram_api_hash.get_secret_value() == "supersecrethash"
