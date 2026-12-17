"""Exchange API keys entered on the dashboard: check, store encrypted, read the account.

Read-only. A key is stored only after Binance accepted it, and the secret never leaves the
server again (the dashboard sees a masked hint).
"""

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.secrets import SecretBox, mask
from app.db.models import ExchangeCredential, TradeEvent
from app.exchange.binance_account import (
    BinanceAccountClient,
    BinanceApiError,
    FuturesAccount,
    KeyPermissions,
)

BINANCE_USDM = "BINANCE_USDM"

ClientFactory = Callable[[str, str], BinanceAccountClient]


class ConnectionProblem(Exception):
    """A user-facing problem with a connection; the message is shown on the dashboard."""


def record_connection_event(
    session: Session,
    tenant_id: uuid.UUID,
    entity_id: uuid.UUID,
    from_state: str | None,
    to_state: str,
    payload: dict[str, Any] | None = None,
) -> None:
    """Audit trail for connection changes. Never contains a key, hash, code or password."""
    session.add(
        TradeEvent(
            tenant_id=tenant_id,
            entity_type="connection",
            entity_id=entity_id,
            from_state=from_state,
            to_state=to_state,
            payload=payload,
        )
    )


def permission_warnings(permissions: dict[str, Any] | None) -> list[str]:
    if not permissions:
        return ["Izin API key belum bisa dicek."]
    warnings = []
    if permissions.get("withdrawals"):
        warnings.append(
            "Izin WITHDRAW aktif. Matikan di Binance: TradePilot tidak pernah memakainya, "
            "dan key yang bocor bisa dipakai menguras saldo."
        )
    if not permissions.get("ip_restricted"):
        warnings.append("API key tidak dibatasi IP. Sebaiknya batasi ke IP server ini saja.")
    if permissions.get("spot_trading"):
        warnings.append("Izin trading Spot & Margin aktif padahal tidak dipakai.")
    if not permissions.get("futures"):
        warnings.append(
            "Izin Futures belum aktif. Tidak perlu untuk membaca saldo, tapi dibutuhkan kalau "
            "live trading dibuka nanti."
        )
    return warnings


@dataclass
class BinanceStatus:
    connected: bool
    api_key_hint: str | None = None
    permissions: dict[str, Any] | None = None
    verified_at: datetime | None = None
    warnings: list[str] | None = None


def _get(session: Session, tenant_id: uuid.UUID) -> ExchangeCredential | None:
    return session.scalar(
        select(ExchangeCredential).where(
            ExchangeCredential.tenant_id == tenant_id,
            ExchangeCredential.exchange == BINANCE_USDM,
        )
    )


def binance_status(session: Session, tenant_id: uuid.UUID) -> BinanceStatus:
    row = _get(session, tenant_id)
    if row is None:
        return BinanceStatus(connected=False)
    return BinanceStatus(
        connected=True,
        api_key_hint=row.api_key_hint,
        permissions=row.permissions,
        verified_at=row.verified_at,
        warnings=permission_warnings(row.permissions),
    )


def _check_key(client: BinanceAccountClient) -> KeyPermissions | None:
    """The futures account must be readable. Key restrictions are nice to have: they live on
    the spot API, which some regions block."""
    try:
        client.account()
    except BinanceApiError as exc:
        raise ConnectionProblem(exc.friendly) from exc
    try:
        return client.permissions()
    except BinanceApiError:
        return None


def save_binance_key(
    session: Session,
    box: SecretBox,
    tenant_id: uuid.UUID,
    api_key: str,
    api_secret: str,
    client_factory: ClientFactory = BinanceAccountClient,
) -> BinanceStatus:
    with client_factory(api_key, api_secret) as client:
        permissions = _check_key(client)
    row = _get(session, tenant_id)
    previous = "CONNECTED" if row is not None else None
    if row is None:
        row = ExchangeCredential(id=uuid.uuid4(), tenant_id=tenant_id, exchange=BINANCE_USDM)
        session.add(row)
    row.api_key_encrypted = box.encrypt(api_key)
    row.api_secret_encrypted = box.encrypt(api_secret)
    row.api_key_hint = mask(api_key)
    row.permissions = permissions.as_dict() if permissions else None
    row.verified_at = datetime.now(UTC)
    record_connection_event(
        session,
        tenant_id,
        row.id,
        previous,
        "CONNECTED",
        {"exchange": BINANCE_USDM, "api_key": row.api_key_hint, "permissions": row.permissions},
    )
    session.flush()
    return binance_status(session, tenant_id)


def delete_binance_key(session: Session, tenant_id: uuid.UUID) -> bool:
    row = _get(session, tenant_id)
    if row is None:
        return False
    record_connection_event(
        session,
        tenant_id,
        row.id,
        "CONNECTED",
        "DISCONNECTED",
        {"exchange": BINANCE_USDM, "api_key": row.api_key_hint},
    )
    session.delete(row)
    session.flush()
    return True


def binance_account(
    session: Session,
    box: SecretBox,
    tenant_id: uuid.UUID,
    client_factory: ClientFactory = BinanceAccountClient,
) -> FuturesAccount:
    row = _get(session, tenant_id)
    if row is None:
        raise ConnectionProblem("Binance belum terhubung.")
    api_key = box.decrypt(row.api_key_encrypted)
    api_secret = box.decrypt(row.api_secret_encrypted)
    try:
        with client_factory(api_key, api_secret) as client:
            return client.snapshot()
    except BinanceApiError as exc:
        raise ConnectionProblem(exc.friendly) from exc
